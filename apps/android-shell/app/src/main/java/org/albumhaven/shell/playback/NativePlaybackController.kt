package org.albumhaven.shell.playback

import org.albumhaven.playback.engine.PcmCloseCodes
import org.albumhaven.playback.engine.PcmTransport
import org.albumhaven.playback.engine.PcmTransportFactory
import org.albumhaven.playback.engine.PcmTransportListener

import org.albumhaven.playback.engine.AhpcControlCodec
import org.albumhaven.playback.engine.NativePcmEngine
import org.albumhaven.playback.engine.PcmBoundaryKind
import org.albumhaven.playback.engine.PcmControlSender
import org.albumhaven.playback.engine.PcmEngineConfig
import org.albumhaven.playback.engine.PcmEngineEvent
import org.albumhaven.playback.engine.PcmSink
import org.albumhaven.playback.engine.PcmTrack
import org.albumhaven.playback.engine.KeptBytesStore
import org.albumhaven.playback.engine.TrackCache

import org.albumhaven.playback.decode.AudioCodec
import org.albumhaven.playback.decode.EncodedDecoders
import androidx.annotation.VisibleForTesting
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.Executor
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.math.roundToLong

/**
 * One `playback.loadQueue` entry; [playbackRef] and [listenKey] are opaque and path-free. A
 * refreshed reference keeps the track's [listenKey], so it continues the same listen. Items of one
 * [queueGroup] are one web playback queue (an album): previous and next stay inside it, as the
 * web's own skips do, while a natural end continues into the next group. [resumeToken] is the
 * track's non-expiring, account-bound identity, the only handle the restorable queue keeps, from
 * which `POST /playback/refs/resume` issues a fresh reference.
 */
data class QueueItem(
    val playbackRef: String,
    val title: String,
    val artist: String,
    val album: String,
    val artworkUrl: String?,
    val durationMs: Long,
    val trackNumber: String = "",
    val listenKey: String,
    val queueGroup: Int = 0,
    val resumeToken: String? = null,
    /** The album's release year as the web shows it; empty when unknown. */
    val year: String = "",
    /** The artist as the web's card names it, shown on the media card; empty when it is [artist]. */
    val displayArtist: String = "",
) {
    /** The track to stream; a re-encoded file changes its duration, and with it the key it is kept under. */
    fun pcmTrack() = PcmTrack(playbackRef, durationMs / 1000.0, cacheKey = "$listenKey:$durationMs")

    fun claimTrack() = ClaimTrack(playbackRef, title, artist, album, artworkUrl)

    fun listenTrack() = ListenTrack(listenKey, playbackRef, title, artist, album, trackNumber, resumeToken)

    companion object {
        private const val MAX_TEXT_CHARS = 512
        private const val MAX_URL_CHARS = 2_048

        /** Same bounds `PUT /playback/state` applies to mirrored track text. */
        fun isDisplayText(value: String): Boolean = value.length <= MAX_TEXT_CHARS && value.none { it.code < 32 }

        /** `POST /playback/refs` resume tokens: unpadded base64url fields joined by dots. */
        fun isResumeToken(value: String): Boolean = RESUME_TOKEN.matches(value)

        /** The web's opaque, path-free track identity, which stays the same when a reference is refreshed. */
        fun isListenKey(value: String): Boolean = LISTEN_KEY.matches(value)

        /** A `POST /playback/refs` reference: opaque base64url text with dots and padding. */
        fun isPlaybackRef(value: String): Boolean = PLAYBACK_REF.matches(value)

        private val PLAYBACK_REF = Regex("^[A-Za-z0-9_.=-]{1,2048}$")
        private val RESUME_TOKEN = Regex("^[A-Za-z0-9_.-]{1,512}$")
        private val LISTEN_KEY = Regex("^[A-Za-z0-9_.-]{1,128}$")

        /** A same-origin absolute path without query, which is all the claim mirror accepts. */
        fun isArtworkPath(value: String): Boolean =
            value.length <= MAX_URL_CHARS && value.startsWith("/") && !value.startsWith("//") &&
                value.none { it.code < 33 || it == '\\' || it == '?' || it == '#' }
    }
}

/** The web's loop kinds (`dispatchActiveStreamingLoop`). */
enum class LoopKind(val wire: String) {
    SHORT("short-loop"),
    LONG("long-loop"),
    WHOLE_TRACK("whole-track-repeat"),
    ;

    companion object {
        fun of(wire: String): LoopKind? = entries.firstOrNull { it.wire == wire }
    }
}

/**
 * A loop range in frames of the track at [sampleRate], the rate Android reported for it, so every
 * loop point lands on the exact sample the web chose; [kind] is the web's when it names one.
 */
data class LoopRange(val startFrame: Long, val endFrame: Long, val sampleRate: Int, val kind: LoopKind? = null) {
    /** Replayed from retained PCM: the web's kind, or the worklet's own rule of at most five seconds. */
    val short: Boolean
        get() = kind?.let { it == LoopKind.SHORT }
            ?: (endFrame - startFrame <= PcmEngineConfig.SHORT_LOOP_MAX_SECONDS.toLong() * sampleRate)
}

/**
 * [keepCurrent] says the current item is the one already playing: only the queue around it
 * changes, as when the web's queue changes under the playing track. [takeover] says Play was
 * pressed while another client plays: this client's claim replaces that client's.
 */
data class QueueLoad(
    val queueRevision: Long,
    val items: List<QueueItem>,
    val currentIndex: Int,
    val positionMs: Long,
    val loop: LoopRange?,
    val autoplay: Boolean,
    val keepCurrent: Boolean = false,
    val takeover: Boolean = false,
)

enum class NativePlaybackState(val wire: String) {
    IDLE("idle"),
    LOADING("loading"),
    BUFFERING("buffering"),
    PLAYING("playing"),
    PAUSED("paused"),
    ENDED("ended"),
    ERROR("error"),
    ;

    /** Playback is wanted: starting, waiting for audio or heard. */
    val wanted: Boolean get() = this == LOADING || this == BUFFERING || this == PLAYING
}

/** Path-free state reported by the handshake, `playback.snapshot` and every event. */
data class NativePlaybackSnapshot(
    val clientId: String,
    val state: NativePlaybackState,
    val queueRevision: Long,
    val currentIndex: Int?,
    val positionMs: Long,
    val durationMs: Long,
    /** The applied queue's display metadata, for system media controls; never sent to the web. */
    val items: List<QueueItem> = emptyList(),
    /** The current item's own sample rate once Android knows it; loop points are counted in it. */
    val sampleRate: Int? = null,
    /** Set while play waits for the server, or once that wait gave up; the media card says so. */
    val offline: OfflinePhase? = null,
    /** When [positionMs] was read, on the phone's wall clock: a page that gets it late adds the time since. */
    val positionAtMs: Long? = null,
)

/** Who asked for a change: the web document, or Android's own media controls, focus and routes. */
enum class CommandSource { WEB, SYSTEM }

enum class CurrentItemReason(val wire: String) {
    LOAD("load"),
    ADVANCE("advance"),
    NEXT("next"),
    PREVIOUS("previous"),
}

sealed interface NativePlaybackEvent {
    val snapshot: NativePlaybackSnapshot

    /** [source] is [CommandSource.SYSTEM] when Android's media controls changed the state, so the web can follow. */
    data class State(
        override val snapshot: NativePlaybackSnapshot,
        val source: CommandSource = CommandSource.WEB,
    ) : NativePlaybackEvent
    data class Position(override val snapshot: NativePlaybackSnapshot) : NativePlaybackEvent
    data class CurrentItem(
        override val snapshot: NativePlaybackSnapshot,
        val reason: CurrentItemReason,
        val source: CommandSource = CommandSource.WEB,
    ) : NativePlaybackEvent
    data class LoopWrapped(override val snapshot: NativePlaybackSnapshot) : NativePlaybackEvent
    data class Ownership(override val snapshot: NativePlaybackSnapshot, val ownership: String) : NativePlaybackEvent
    data class Error(override val snapshot: NativePlaybackSnapshot, val code: String, val message: String) :
        NativePlaybackEvent
    data class ReferenceExpired(override val snapshot: NativePlaybackSnapshot) : NativePlaybackEvent
}

enum class CommandResult { ACCEPTED, STALE_REVISION, NO_QUEUE }

/**
 * The native playback owner: one queue, one [NativePcmEngine] per native rate, one PCM
 * socket and the server claim. Commands may come from any thread; all state lives on the
 * playback thread, which [start] runs and tests drive through [runOnce]. It knows nothing
 * of the WebView, so a Media3 player can adapt it unchanged. As the claim owner it also sends
 * the listen writes ([ListenSessions]), whether or not a web document is attached.
 */
class NativePlaybackController(
    private val transports: PcmTransportFactory,
    claimApi: PlaybackClaimApi,
    private val listenApi: ListenEffectApi,
    private val sinks: (sampleRate: Int) -> PcmSink,
    io: Executor,
    private val listenIo: Executor,
    private val clock: () -> Long,
    private val events: (NativePlaybackEvent) -> Unit,
    val clientId: String = UUID.randomUUID().toString(),
    private val warmer: ConnectionWarmer = ConnectionWarmer {},
    /** This installation's listen device, kept like the browser's per-profile one. */
    deviceId: String = UUID.randomUUID().toString(),
    private val wallClockMs: () -> Long = System::currentTimeMillis,
    /** Starts the playback thread; the Android service runs it at audio priority. */
    private val startThread: (Runnable) -> Unit = { Thread(it, "AlbumHavenPlayback").start() },
    /** Hears each failure that stopped playback on the playback thread, so it can be logged. */
    private val failures: (RuntimeException) -> Unit = {},
    /** Audio focus: every start asks it, so nothing claims, announces or plays over a call. */
    private val startGate: StartGate = StartGate.OPEN,
    /** Hears one path-free [StartTiming] line per user-initiated start, on the playback thread, once it is heard or given up. */
    startTimings: (String) -> Unit = {},
    /** Builds the decoders for encoded streams around the playback thread's task queue; null keeps server PCM. */
    decoders: ((post: (Runnable) -> Unit) -> EncodedDecoders)? = null,
    /** The codecs whose decoders passed their self-check; the server streams these encoded. */
    private val codecs: () -> Set<AudioCodec> = { emptySet() },
    /** Recently played tracks on the device; a cached track starts with no server round trip. */
    private val cache: TrackCache? = null,
    /** Where streams keep their bytes for seeks inside them; the [cache] unless a test says otherwise. */
    private val keptBytes: KeptBytesStore? = cache,
    /** Keeps every completion on the device until the server has it; null keeps none. */
    private val outbox: ListenOutbox? = null,
    /** Sends the kept listens again, without the claim. */
    private val replayApi: ListenReplayApi = ListenReplayApi { ListenEffectResult.Unreachable },
    /** The origin this controller plays for, whose last `listenOwner` stamps and selects kept listens. */
    listenOrigin: String = "",
    /** Varies each retry's wait while the server cannot be reached (see [OfflineRetry]); a value in [0, 1). */
    private val random: () -> Double = Math::random,
    /** Hears one path-free line per stall of the heard output: how long it lasted and what the socket delivered meanwhile. */
    private val stalls: (String) -> Unit = {},
    /**
     * Hears, on the playback thread, when kept listens start (true) or stop (false) waiting for the
     * server, so the network is watched for them even while nothing plays.
     */
    private val listensWaiting: (Boolean) -> Unit = {},
) {
    private val decoders: EncodedDecoders? = decoders?.invoke { task -> post(task) }

    /**
     * Codecs whose decoder failed in this session. Raw audio is never sent (owner decision, 2026-12-08):
     * their songs stream as another passing codec, else as FLAC unless FLAC itself failed.
     */
    private val failedCodecs = mutableSetOf<AudioCodec>()

    /** When the output last ran dry while playing, on [clock]; a recent stall asks for 320 kbps FLAC. */
    private var lastStallAtMs: Long? = null

    private val tasks = LinkedBlockingQueue<Runnable>()
    private val timing = StartTiming(startTimings)

    /** Work queued since the last [runOnce], which wakes the playback thread at once; for tests that run it themselves. */
    @VisibleForTesting
    internal val hasQueuedWork: Boolean get() = tasks.isNotEmpty()

    @Volatile private var running = false

    /** Set once [shutdown] let go of everything; later work, such as a late claim answer, is dropped. */
    @Volatile private var retired = false

    private val revisionLock = Any()
    private var acceptedRevision = 0L

    /** A new document counts revisions from one; its first queue replaces the running one whatever its revision. */
    private var documentRestarted = false

    // Set while a command task runs, so the events it causes name who asked for them.
    private var source = CommandSource.WEB

    @Volatile var snapshot = NativePlaybackSnapshot(clientId, NativePlaybackState.IDLE, 0, null, 0, 0)
        private set

    private val claims = PlaybackClaimOwner(claimApi, clientId, io, ::post, clock, ::onClaimEvent, random) {
        // Where the song is, so another device can take it over there.
        queue.getOrNull(index)?.durationMs?.takeIf { it > 0 }?.let { ClaimPosition(positionMs().coerceIn(0, it), it) }
    }

    init {
        // No network is no reason to wait: a start the server did not answer plays on what is buffered.
        claims.onStartedWithoutServer = { startWhenReady() }
    }

    /** The loaded queue's Play replaces another client's claim: pressed while that client plays. */
    private var takeOverOnPlay = false

    private val replay = outbox?.let { ListenReplay(it, listenOrigin, ::sendReplay, clock) }

    private val listens = ListenSessions(
        deviceId = deviceId,
        originId = clientId,
        writer = ::sendListen,
        canEmit = { claims.owned || claims.acquiring },
        playingDurationSeconds = { (queue.getOrNull(index)?.durationMs ?: 0) / 1000.0 },
        wallClockMs = wallClockMs,
        elapsedMs = clock,
        scrobblingUnavailable = { claims.scrobblingAvailable == false },
        // A listen heard before any owner was seen is kept under none and never replayed automatically.
        keeper = { body, resumeToken -> outbox?.keep(body, resumeToken, replay?.owner.orEmpty()) },
    )

    // Frames and underruns of the current item already handed to [listens].
    private var listenedFrames = 0L
    private var listenedUnderruns = 0

    // Playback-thread state.
    private var queue: List<QueueItem> = emptyList()
    private var revision = 0L
    private var index = -1
    private var state = NativePlaybackState.IDLE
    private var heldPositionMs = 0L

    /** The exact frame a paused stream lapsed at, so the stream reopened for [heldPositionMs] resumes on it. */
    private var heldFrame: HeldFrame? = null
    private var loop: LoopRange? = null
    private var wantPlay = false

    private var engine: NativePcmEngine? = null
    private var sink: PcmSink? = null
    private var lastGeneration = 0L
    private var loaded = false
    private var pendingRateChange = false
    private var recoveryAttempted = false
    private val rates = LinkedHashMap<String, Int>()
    private var preferredRate = DEFAULT_RATE

    private var transport: PcmTransport? = null
    private var transportEpoch = 0L
    private var transportOpen = false
    private var lastCloseCode: Int? = null

    /** Failed connects in a row while the server cannot be reached, and when the next one is due. */
    private var reconnectAttempts = 0
    private var reconnectAtMs: Long? = null

    /**
     * Play is wanted but nothing more can sound until the server answers, or that wait gave up (owner
     * answers, 2026-11-30): silent at the held place, retrying until [waitUntilMs].
     */
    private var offline: OfflinePhase? = null
    private var waitUntilMs: Long? = null

    /** Silent after an outage: nothing sounds again until the server confirms the claim (owner answer 5). */
    private var confirmBeforeSound = false

    /** Whether anything sounded since the last Play: a wait that follows sound may last longer. */
    private var heardSincePlay = false
    private var lastPositionEventMs = 0L

    /** Set once the engine drained the queue; [ended] waits until the output has played it. */
    private var endDrainUntilMs: Long? = null

    // Ownership is kept after pause, stop and end until the listen writes for them drain.
    private var releasePending = false
    private var effectsInFlight = 0

    // Set once [shutdown] stopped playback; the claim goes when the listen writes drain or this passes.
    private var shutdownDeadlineMs: Long? = null
    private var shutdownFinished: () -> Unit = {}

    // Connections stay warm for a while after the handshake and after this client last owned playback.
    private var warmUntilMs: Long? = null
    private var lastWarmMs = 0L

    // Measured listening of the current item, in the sink's accepted-frame coordinates.
    private var measuring = false
    private var itemMarker = 0L
    private var itemHeardBase = 0L
    private var itemUnderruns = 0

    /**
     * A stall of the heard output (an underrun after its first frame, also a gap before the next song):
     * when it began, and the socket bytes since. The line names the item where sound came back.
     */
    private var stallSinceMs: Long? = null
    private var stallBytes = 0L

    /** Accepted frame where a queued successor took over; [advanced] has not applied it yet. */
    private var boundaryFrame: Long? = null

    /** A skip promotes the prepared successor itself; its boundary is not a natural advance. */
    private var skippingToPrepared = false

    /**
     * While a started item waits for its first frame as the owner: since when, and whether it was
     * already reopened once. A start the server never feeds is retried once, then fails readably.
     */
    private var startWaitSinceMs: Long? = null
    private var startRetried = false

    /** Whether the loaded stream has rendered its first frame, so resuming it is heard at once. */
    private var firstFrameHeard = false

    // ---- Commands (any thread) ----

    /**
     * [start] is timed if the load autoplays: by default the web's track selection, arriving now;
     * the shell's own resume names when it asked for the queue's references and when they came.
     */
    fun loadQueue(load: QueueLoad, start: StartCommand = StartCommand(StartKind.SELECT, CommandSource.WEB, clock())): CommandResult {
        synchronized(revisionLock) {
            if (load.queueRevision <= acceptedRevision && !documentRestarted) return CommandResult.STALE_REVISION
            acceptedRevision = load.queueRevision
            documentRestarted = false
        }
        post { applyLoad(load, start) }
        return CommandResult.ACCEPTED
    }

    fun play(queueRevision: Long, from: CommandSource = CommandSource.WEB): CommandResult {
        val start = StartCommand(StartKind.PLAY, from, clock())
        return revisioned(queueRevision, from) { requestPlay(start) }
    }

    fun seek(queueRevision: Long, positionMs: Long, from: CommandSource = CommandSource.WEB) =
        revisioned(queueRevision, from) { seekTo(positionMs) }

    fun next(queueRevision: Long, from: CommandSource = CommandSource.WEB): CommandResult {
        val start = StartCommand(StartKind.NEXT, from, clock())
        return revisioned(queueRevision, from) { step(+1, start) }
    }

    fun previous(queueRevision: Long, from: CommandSource = CommandSource.WEB): CommandResult {
        val start = StartCommand(StartKind.PREVIOUS, from, clock())
        return revisioned(queueRevision, from) { step(-1, start) }
    }

    fun setLoop(queueRevision: Long, range: LoopRange?) = revisioned(queueRevision) { applyLoop(range) }

    /**
     * Fades the output out at once and pauses on the next frame it holds; [silenceAtOnce] cuts it
     * at once instead, as output that went to the speaker when headphones were removed must be.
     */
    fun pause(from: CommandSource = CommandSource.WEB, silenceAtOnce: Boolean = false) = post(from) {
        startGate.dropHeldStart()
        pauseNow(silenceAtOnce)
    }

    fun stop(from: CommandSource = CommandSource.WEB) = post(from) {
        startGate.dropHeldStart()
        stopNow()
    }

    /**
     * Audio focus pauses playback for a moment; unlike [pause], a start held for its return stays.
     * It pauses only if the gate no longer holds focus when it runs, so a start that took focus back
     * after it was posted keeps playing.
     */
    fun interrupt() = post(CommandSource.SYSTEM) { if (!startGate.holdsFocus()) pauseNow() }

    /**
     * Android reports a usable network: playback that waits for the server, or plays on from received
     * audio without it, connects now and starts its backoff over, and kept listens are replayed without
     * waiting out theirs. A player that gave up stays paused.
     */
    fun networkAvailable() = post {
        if (wantPlay && (offline != null || engine?.takeIf { loaded }?.detached == true)) retryNow()
        replaying()?.retryNow()
    }

    /**
     * Focus came back: the start the gate held for it plays. If a pause, stop or loss dropped it,
     * a player already stopped reported nothing new, so the gate hears of the stop now.
     */
    fun resumeHeldStart() = post(CommandSource.SYSTEM) {
        if (startGate.takeResume()) requestPlay() else if (!state.wanted) startGate.stopped(state)
    }

    /**
     * A new document of the same origin re-attaches to the running queue: playback, the claim and
     * the applied revision continue, so the document can adopt them from its handshake snapshot.
     * A document counts revisions from one, so its first queue replaces this one whatever its revision.
     */
    fun documentDetached() {
        synchronized(revisionLock) { documentRestarted = true }
    }

    /**
     * Runs [callback] on the playback thread once every command sent before it has been applied; a
     * retired controller applies none, so it answers at once.
     */
    fun afterPendingCommands(callback: Runnable) = post(Barrier(callback))

    /** Warms the connections a first start needs, then keeps them warm while nothing plays. */
    fun warmConnections() = post {
        warmUntilMs = clock() + KEEP_WARM_FOR_MS
        warm()
    }

    /** `GET /playback/state` named the account and library listens now belong to. */
    fun listenOwnerSeen(owner: String) = post { replay?.ownerSeen(owner) }

    fun start() {
        if (running) return
        running = true
        // Listens kept by an earlier run go out once this origin's owner is known.
        post { replay?.start() }
        startThread(
            Runnable {
                while (!retired) {
                    val waitMs = runOnce()
                    if (waitMs > 0 && !retired) tasks.poll(waitMs, TimeUnit.MILLISECONDS)?.let(::guarded)
                }
            },
        )
    }

    /**
     * Stops playback without waiting: a listen heard mid-play ends with the web's unload checkpoint,
     * and the claim, the socket and the playback thread go once the listen writes drain, or after
     * [SHUTDOWN_CHECKPOINT_MS], so none is refused for a released claim. [finished] then runs on the
     * playback thread, after the claim release has been handed to its executor. A later shutdown
     * waits for the same moment, and once the controller is retired its [finished] runs at once.
     */
    fun shutdown(finished: () -> Unit = {}) = post(Barrier {
        if (retired) return@Barrier finished()
        val earlier = shutdownFinished
        shutdownFinished = {
            earlier()
            finished()
        }
        if (shutdownDeadlineMs != null) return@Barrier
        measureListening()
        // Kept even without the claim; the unload is sent live only while this client may emit.
        if (wantPlay) {
            listens.unload(positionMs() / 1000.0, (queue.getOrNull(index)?.durationMs ?: 0) / 1000.0)
        }
        stopNow(keepPosition = true)
        releaseOutput()
        releasePending = false
        warmUntilMs = null
        shutdownDeadlineMs = clock() + SHUTDOWN_CHECKPOINT_MS
    })

    // ---- Playback thread ----

    /**
     * Runs queued work and one render pass, then returns how long the thread may wait for new
     * work: not at all after a render, briefly while it feeds the output, otherwise until the next
     * heartbeat, keep-warm or shutdown deadline.
     */
    fun runOnce(): Long {
        var task: Runnable? = tasks.poll()
        while (task != null && !retired) {
            guarded(task)
            task = tasks.poll()
        }
        if (retired) {
            dropRetiredWork()
            return Long.MAX_VALUE
        }
        var written = 0
        guarded {
            claims.tick()
            maybeAnswerHandover()
            maybeAnswerYield()
            maybeReconnect()
            maybeGiveUp()
            maybeRecoverStalledStart()
            // A stream may buffer while the claim is requested; only the claim's holder, or a start the server
            // could not be asked about, is heard. A fade that can no longer be heard ends at once: the claim
            // is given back only after it.
            val wasPausing = pausing()
            // The pass that runs dry still writes its last frames: only a later pass's audio ends a stall.
            val stalled = stallSinceMs != null
            val audible = mayBeHeard()
            if (loaded && wasPausing && !audible) engine?.pause(immediate = true)
            written = if (loaded && audible) engine?.render(RENDER_CHUNK_FRAMES) ?: 0 else 0
            // Resumed on the claim its pause kept: only once it sounds does it say it plays again.
            if (written > 0 && renewOnceHeard) {
                renewOnceHeard = false
                claims.publishNow()
            }
            if (written > 0) soundedAgain()
            if (written > 0 && stalled) stallEnded()
            if (wasPausing && !pausing()) pauseSettled()
            if (timing.awaitingAudible) sink?.let { timing.heard(clock(), it.heardFrames()) }
            maybeFinishDrainedQueue()
            maybeEmitPosition()
            maybeRelease()
            maybeKeepWarm()
            replaying()?.tick()
            reportListensWaiting()
            maybeFinishShutdown()
        }
        return if (written > 0) 0 else waitMs()
    }

    private fun waitMs(): Long {
        if (retired) return Long.MAX_VALUE
        // A fading pause is polled closely, so the output pauses soon after its fade reaches silence.
        if (loaded && pausing()) return PAUSE_POLL_MS
        // Waiting for the server, nothing renders: it wakes only for its deadlines, as a paused player does.
        if (loaded && mayBeHeard() && offline == null) return RENDER_WAIT_MS
        val next = listOfNotNull(
            claims.nextDeadlineMs(),
            handoverAnswer?.atMs,
            pendingYield?.atMs,
            reconnectAtMs,
            waitUntilMs,
            shutdownDeadlineMs,
            warmUntilMs?.let { minOf(it, lastWarmMs + KEEP_WARM_MS) },
            replaying()?.nextDeadlineMs(),
        ).minOrNull() ?: return Long.MAX_VALUE
        return (next - clock()).coerceAtLeast(1)
    }

    private fun pausing() = engine?.pausing == true

    /** The output faded out and stopped: the paused position is now the frame its playback head stopped on. */
    private fun pauseSettled() {
        if (!loaded || wantPlay) return
        heldPositionMs = positionMs()
        emit { NativePlaybackEvent.Position(it) }
    }

    /** A failure on the playback thread, such as a dead audio output, stops playback rather than the process. */
    private fun guarded(task: Runnable) {
        try {
            task.run()
        } catch (failure: RuntimeException) {
            failures(failure)
            outputFailed()
        }
    }

    private fun post(task: Runnable) {
        tasks.offer(task)
        if (retired) dropRetiredWork()
    }

    private class Barrier(callback: Runnable) : Runnable by callback

    /** A retired controller runs nothing more; only the barriers callers wait on still answer. */
    private fun dropRetiredWork() {
        while (true) {
            val task = tasks.poll() ?: return
            if (task is Barrier) task.run()
        }
    }

    private fun post(task: () -> Unit) = post(Runnable(task))

    private fun post(from: CommandSource, task: () -> Unit) = post {
        source = from
        try {
            task()
        } finally {
            source = CommandSource.WEB
        }
    }

    private fun revisioned(queueRevision: Long, from: CommandSource = CommandSource.WEB, task: () -> Unit): CommandResult {
        synchronized(revisionLock) {
            if (acceptedRevision == 0L) return CommandResult.NO_QUEUE
            if (queueRevision != acceptedRevision) return CommandResult.STALE_REVISION
        }
        post(from) { if (queueRevision == revision) task() }
        return CommandResult.ACCEPTED
    }

    private fun applyLoad(load: QueueLoad, start: StartCommand) {
        if (load.keepCurrent && keepCurrent(load)) return
        measureListening()
        val outgoing = queue.getOrNull(index)
        val outgoingPositionMs = positionMs()
        // An explicit selection silences the outgoing track at once; only a natural end is gapless.
        unload("replacement")
        resetItemMeasurement()
        wantPlay = false
        queue = load.items
        revision = load.queueRevision
        index = load.currentIndex
        loop = load.loop
        heldPositionMs = load.positionMs
        recoveryAttempted = false
        changeListenTrack(outgoing, outgoingPositionMs)
        emit { NativePlaybackEvent.CurrentItem(it, CurrentItemReason.LOAD) }
        takeOverOnPlay = load.autoplay && load.takeover
        if (load.autoplay) {
            requestPlay(start)
        } else {
            retireClaim()
            setState(NativePlaybackState.PAUSED)
        }
    }

    /** Whether the item after [itemIndex] is the next track of the same album: one web queue is one `queueGroup`. */
    private fun consecutiveAlbumSuccessor(itemIndex: Int): Boolean =
        queue.getOrNull(itemIndex + 1)?.queueGroup?.let { it == queue.getOrNull(itemIndex)?.queueGroup } == true

    /** The web keeps playing a track whose queue changed under it; only the queue around it is replaced. */
    private fun keepCurrent(load: QueueLoad): Boolean {
        val playingItem = queue.getOrNull(index) ?: return false
        val incoming = load.items[load.currentIndex]
        val current = engine?.takeIf { loaded } ?: return false
        if (incoming.listenKey != playingItem.listenKey) return false
        queue = load.items
        revision = load.queueRevision
        index = load.currentIndex
        claims.updateTrack(incoming.claimTrack())
        val successor = queue.getOrNull(index + 1)?.pcmTrack()
        // A successor prepared for the old queue is not heard yet; what plays next must be the one this queue names.
        if (current.preparedSuccessor.let { it != null && it != successor }) current.setQueuedNext(null)
        current.setQueuedNext(successor, consecutiveAlbumSuccessor(index))
        emit { NativePlaybackEvent.CurrentItem(it, CurrentItemReason.LOAD) }
        return true
    }

    /**
     * A started item the server has not fed while this client owned playback for
     * [START_STALL_MS] is reopened once; a second such stall ends in a readable error, from which
     * play tries again. Time spent waiting for the claim does not count.
     */
    private fun maybeRecoverStalledStart() {
        val since = startWaitSinceMs ?: return
        if (!loaded || !wantPlay) {
            startWaitSinceMs = null
            return
        }
        val now = clock()
        // Silent by rule (waiting for the server's answer) is not stalled.
        if (!mayBeHeard()) {
            startWaitSinceMs = now
            return
        }
        if (now - since < START_STALL_MS) return
        if (!startRetried) {
            startRetried = true
            unload("start-stalled")
            startEngineAt(index, heldPositionMs)
            return
        }
        unload("start-stalled")
        wantPlay = false
        retireClaim()
        setState(NativePlaybackState.ERROR)
        emit { NativePlaybackEvent.Error(it, "start_stalled", "The track did not start. Press play to try again.") }
    }

    /** [start] is the user's command being timed; a start focus held back resumes untimed. */
    private fun requestPlay(start: StartCommand? = null) {
        val item = queue.getOrNull(index) ?: return
        if (wantPlay && state != NativePlaybackState.PAUSED) return
        start?.let { timing.begin(it, index, clock()) }
        // Held for the gate, the queue waits paused; a skip has already silenced the old track.
        if (!startGate.mayStart()) {
            timing.finish("focus_refused", clock())
            retireClaim()
            setState(NativePlaybackState.PAUSED)
            return
        }
        timing.mark(StartTiming.Stage.GATE, clock())
        wantPlay = true
        releasePending = false
        startRetried = false
        heardSincePlay = false
        // A replaced or resumed item reports loading, so its first frame is a fresh `playing`.
        setState(NativePlaybackState.LOADING)
        // Play is a reason to try the server again now, from the start of the backoff.
        retryNow()
        if (transportOpen) timing.socketOpen(clock(), reused = true)
        // Paused on received audio after a socket opened: the server confirms the claim before the rest is fetched.
        engine?.takeIf { loaded && transportOpen && it.detached }?.let(::reconnected)
        // The stream fills its cushion while the claim is requested; nothing plays before it is granted.
        if (transportOpen && !loaded) startEngineAt(index, heldPositionMs)
        val requestRevision = revision
        val requestIndex = index
        val takeOver = takeOverOnPlay.also { takeOverOnPlay = false }
        // A claim its pause has not given back yet answers at once; the server hears it plays once it sounds.
        renewOnceHeard = claims.owned && !takeOver
        claims.acquire(item.claimTrack(), takeOver) { outcome ->
            if (!wantPlay || revision != requestRevision || index != requestIndex) return@acquire
            when (outcome) {
                ClaimOutcome.GRANTED -> {
                    timing.mark(StartTiming.Stage.CLAIM, clock())
                    confirmBeforeSound = false
                    startWhenReady()
                }
                ClaimOutcome.BLOCKED -> {
                    wantPlay = false
                    // Another client owns playback: what was buffered is never heard.
                    unload("ownership-blocked")
                    setState(NativePlaybackState.PAUSED)
                }
                ClaimOutcome.UNAVAILABLE -> {
                    wantPlay = false
                    unload("ownership-unavailable")
                    setState(NativePlaybackState.ERROR)
                    emit { NativePlaybackEvent.Error(it, "ownership_unavailable", "Playback ownership is unavailable.") }
                }
            }
        }
        // A claim already held starts from what is buffered now.
        startWhenReady()
        listens.begin(item.listenTrack(), heldPositionMs / 1000.0)
    }

    /**
     * Playback is heard only while it holds the claim, or when the server could not be asked: no network is no
     * reason to wait. A play fills its buffer while it asks.
     */
    private fun mayBeHeard(): Boolean = claims.maySound() && !confirmBeforeSound

    /**
     * Starts or resumes once the socket is ready, or the stream plays on without one, and the claim
     * is held or being asked for.
     */
    private fun startWhenReady() {
        if (!wantPlay || !mayBeHeard() || !(transportOpen || engine?.detached == true)) return
        val current = engine
        if (loaded && current != null) {
            heldFrame = null
            // Read while the output is still paused: a stream that already rendered is heard without a new write.
            if (timing.active) sink?.let { timing.outputReady(it.heardFrames(), queued = firstFrameHeard) }
            current.play()
            if (state == NativePlaybackState.LOADING || state == NativePlaybackState.PAUSED) {
                // A stream prepared while paused is heard only from its first frame.
                if (firstFrameHeard) {
                    setState(NativePlaybackState.PLAYING)
                } else {
                    startWaitSinceMs = clock()
                    setState(NativePlaybackState.BUFFERING)
                }
            }
        } else {
            startEngineAt(index, heldPositionMs)
        }
    }

    private fun startEngineAt(itemIndex: Int, positionMs: Long, playWhenReady: Boolean = true) {
        val item = queue.getOrNull(itemIndex) ?: return
        val rate = rates[item.playbackRef] ?: preferredRate
        // A restart of the same item keeps what was already heard of it.
        if (measuring) itemHeardBase = itemRenderedFrames()
        val current = engineFor(rate)
        heldPositionMs = positionMs
        // A stream that lapsed while paused reopens on the very frame it stopped at, fading up.
        val paused = heldFrame?.takeIf {
            it.playbackRef == item.playbackRef && it.sampleRate == rate && it.frame * 1000 / rate == positionMs
        }
        heldFrame = null
        pendingRateChange = false
        loaded = true
        firstFrameHeard = false
        endDrainUntilMs = null
        current.start(item.pcmTrack(), paused?.frame ?: msToFrames(positionMs, rate), playWhenReady, fadeIn = paused != null)
        if (timing.active) {
            timing.streamOpened(clock())
            sink?.let { timing.outputReady(it.heardFrames(), queued = false) }
        }
        startMeasuring()
        queue.getOrNull(itemIndex + 1)?.let { current.setQueuedNext(it.pcmTrack(), consecutiveAlbumSuccessor(itemIndex)) }
        loop?.let { applyEngineLoop(current, it, rate) }
        if (playWhenReady) {
            startWaitSinceMs = clock()
            if (state != NativePlaybackState.PLAYING) setState(NativePlaybackState.BUFFERING)
        }
    }

    private fun engineFor(rate: Int): NativePcmEngine {
        // No local here may keep the old engine: its rings must be collectable before the new ones are allocated.
        if (sink?.sampleRate == rate) engine?.let { return it }
        releaseOutput()
        val sender = PcmControlSender { control ->
            val open = transport
            if (!transportOpen || open == null) return@PcmControlSender false
            // A socket that died refuses sends before its close reaches this thread. The control is lost with
            // the socket, as one already in flight is; [transportClosed] then decides what plays on.
            open.send(AhpcControlCodec.encode(control))
            true
        }
        val newSink = sinks(rate)
        // Android opens rates the PCM socket refuses; such an output is let go before it is ever used.
        val created = try {
            NativePcmEngine(
                PcmEngineConfig(rate), newSink, sender, lastGeneration, clock,
                decoders = decoders,
                codecs = { (codecs() - failedCodecs).ifEmpty { setOf(AudioCodec.FLAC) - failedCodecs } },
                quality = { lowBitrateWanted(rate) },
                cache = cache,
                keptBytes = keptBytes,
                events = ::onEngineEvent,
            )
        } catch (refused: RuntimeException) {
            newSink.release()
            throw refused
        }
        sink = newSink
        engine = created
        preferredRate = rate
        return created
    }

    /**
     * `chooseStreamingQuality`: within a minute of a stall a FLAC stream comes as 320 kbps MP3. Its
     * rate is the FLAC's own only up to 48 kHz, so higher-rate engines keep the original.
     */
    private fun lowBitrateWanted(rate: Int): String? {
        val stall = lastStallAtMs ?: return null
        return if (rate <= LOW_BITRATE_MAX_RATE && clock() - stall < RECENT_STALL_MS) "320" else null
    }

    private fun onEngineEvent(event: PcmEngineEvent) {
        when (event) {
            is PcmEngineEvent.StartAccepted -> timing.mark(StartTiming.Stage.METADATA, clock())
            is PcmEngineEvent.StartPcmReceived -> timing.mark(StartTiming.Stage.FIRST_PCM, clock())
            is PcmEngineEvent.FirstFrame -> {
                recoveryAttempted = false
                startWaitSinceMs = null
                firstFrameHeard = true
                timing.written(clock())
                setState(NativePlaybackState.PLAYING)
            }
            // Out of received audio with no socket: it waits silently instead of rendering silence. Handled in
            // the render pass that ran out, so a stream resumed after it is never paused by a late task.
            is PcmEngineEvent.AwaitingSocket -> {
                if (measuring) itemUnderruns += 1
                if (loaded && wantPlay) waitForServer()
            }
            is PcmEngineEvent.Buffering ->
                if (wantPlay) setState(if (event.active) NativePlaybackState.BUFFERING else NativePlaybackState.PLAYING)
            is PcmEngineEvent.Boundary -> when (event.kind) {
                // A skip to the prepared successor moves to it itself.
                PcmBoundaryKind.QUEUED_NEXT -> if (!skippingToPrepared) {
                    // Nothing of the successor is written yet, so this frame splits the two listens.
                    boundaryFrame = sink?.let(::acceptedFrames)
                    post { advanced() }
                }
                PcmBoundaryKind.SEEK -> emit { NativePlaybackEvent.Position(it) }
                PcmBoundaryKind.LOOP -> emit { NativePlaybackEvent.LoopWrapped(it) }
            }
            is PcmEngineEvent.Ended -> {
                val output = sink
                val queuedMs = if (output == null) 0 else output.pendingFrames() * 1000L / output.sampleRate
                endDrainUntilMs = clock() + queuedMs + END_DRAIN_MARGIN_MS
            }
            is PcmEngineEvent.RateChangeRequired -> {
                remember(event.track.playbackRef, event.sampleRate)
                pendingRateChange = true
            }
            is PcmEngineEvent.StartRateRequired -> {
                remember(event.track.playbackRef, event.sampleRate)
                val requested = heldPositionMs
                val requestRevision = revision
                val requestIndex = index
                post {
                    if (loaded && revision == requestRevision && index == requestIndex) {
                        startEngineAt(index, requested, wantPlay)
                    }
                }
            }
            is PcmEngineEvent.Failed -> post { failed(event) }
            is PcmEngineEvent.DecoderFailed -> failedCodecs += event.codec
            is PcmEngineEvent.Underrun -> {
                if (measuring) itemUnderruns += 1
                if (firstFrameHeard) {
                    lastStallAtMs = clock()
                    if (stallSinceMs == null) {
                        stallSinceMs = lastStallAtMs
                        stallBytes = 0
                    }
                }
            }
        }
    }

    private fun advanced() {
        if (index + 1 >= queue.size) {
            boundaryFrame = null
            return
        }
        val boundary = boundaryFrame
        // Everything written before the boundary is the outgoing item's, played or still queued.
        measureListening(itemHeardBase + ((boundary ?: itemMarker) - itemMarker).coerceAtLeast(0))
        val outgoing = queue[index]
        index += 1
        heldPositionMs = 0
        resetItemMeasurement()
        if (boundary != null) {
            measuring = true
            itemMarker = boundary
        }
        queue[index].let { claims.updateTrack(it.claimTrack()) }
        queue.getOrNull(index + 1)?.let { engine?.setQueuedNext(it.pcmTrack(), consecutiveAlbumSuccessor(index)) }
        advanceListen(outgoing)
        emit { NativePlaybackEvent.CurrentItem(it, CurrentItemReason.ADVANCE) }
    }

    /** Ends the queue once the output has played its last frame, so neither ear nor listen loses the tail. */
    private fun maybeFinishDrainedQueue() {
        val until = endDrainUntilMs ?: return
        if (!wantPlay) return
        if ((sink?.pendingFrames() ?: 0) > 0 && clock() < until) return
        endDrainUntilMs = null
        ended()
    }

    private fun ended() {
        val hasNext = index + 1 < queue.size
        measureListening()
        if (hasNext && (pendingRateChange || wantPlay)) {
            // A successor at another native rate starts on a new engine after this one drains.
            val outgoing = queue[index]
            index += 1
            resetItemMeasurement()
            queue[index].let { claims.updateTrack(it.claimTrack()) }
            advanceListen(outgoing)
            emit { NativePlaybackEvent.CurrentItem(it, CurrentItemReason.ADVANCE) }
            startEngineAt(index, 0)
            return
        }
        // The server already completed the drained stream, so nothing is closed.
        if (measuring) itemHeardBase = itemRenderedFrames()
        measuring = false
        loaded = false
        wantPlay = false
        heldPositionMs = queue.getOrNull(index)?.durationMs ?: 0
        sink?.pause()
        listens.ended(heldPositionMs / 1000.0, heldPositionMs / 1000.0)
        retireClaim()
        setState(NativePlaybackState.ENDED)
    }

    private fun failed(event: PcmEngineEvent.Failed) {
        if (!loaded) return
        val position = positionMs()
        loaded = false
        heldPositionMs = position
        val closeCode = lastCloseCode
        // A lost socket under a stream that cannot play on keeps its place, to the frame its stopped engine
        // names: paused, the next play reconnects; playing, it waits for the server and restarts there.
        if (event.code == "socket-closed" && (!wantPlay || closeCode !in REFUSED_CLOSE_CODES)) {
            val stopped = engine
            val item = queue.getOrNull(index)
            heldFrame = if (stopped != null && item != null) HeldFrame(item.playbackRef, preferredRate, stopped.timelineFrame) else null
            if (wantPlay) waitForServer()
            return
        }
        // A failed decoder's codec is no longer offered, so the stream reopens as server PCM where it stopped.
        if (event.code == "decoder-failed" && wantPlay && !recoveryAttempted) {
            recoveryAttempted = true
            startEngineAt(index, position)
            return
        }
        wantPlay = false
        retireClaim()
        setState(NativePlaybackState.ERROR)
        when (closeCode) {
            PcmCloseCodes.MEDIA_NOT_FOUND -> emit { NativePlaybackEvent.ReferenceExpired(it) }
            PcmCloseCodes.UNAUTHENTICATED, PcmCloseCodes.FORBIDDEN ->
                emit { NativePlaybackEvent.Error(it, "authentication_required", "Sign in again to play.") }
            else -> emit { NativePlaybackEvent.Error(it, event.code, event.message) }
        }
    }

    /** [gaveUp] marks a pause the wait for the server ended in, which the media card names. */
    private fun pauseNow(silenceAtOnce: Boolean = false, gaveUp: Boolean = false) {
        if (state == NativePlaybackState.IDLE || state == NativePlaybackState.ENDED) return
        measureListening()
        engine?.takeIf { loaded }?.pause(immediate = silenceAtOnce || !mayBeHeard())
        if (loaded) heldPositionMs = positionMs()
        if (wantPlay) listens.pause(heldPositionMs / 1000.0)
        wantPlay = false
        // A drained queue still plays its tail; the next play resumes it and ends the queue.
        if (endDrainUntilMs != null) {
            endDrainUntilMs = null
            sink?.pause()
        }
        // Paused, it gives the claim back once its listen writes drain: another device may start, and its own
        // next Play asks the server. A press elsewhere before then asks this one, which yields once silent.
        renewOnceHeard = false
        reconnectAtMs = null
        // A pause is no stall: the silence it starts is wanted.
        stallSinceMs = null
        retireClaim()
        setState(NativePlaybackState.PAUSED, if (gaveUp) OfflinePhase.GAVE_UP else null)
    }

    /** [keepPosition] holds the heard position, so the queue a shutdown leaves resumes there. */
    private fun stopNow(keepPosition: Boolean = false) {
        val position = if (keepPosition) positionMs() else 0
        unload("stopped")
        wantPlay = false
        heldPositionMs = position
        retireClaim()
        setState(NativePlaybackState.IDLE)
    }

    /** The output failed: it is let go at the heard position, and the next play opens a new one. */
    private fun outputFailed() {
        // What the failed output already played still counts, if it can still say.
        runCatching {
            measureListening()
            if (loaded) heldPositionMs = positionMs()
            if (measuring) itemHeardBase = itemRenderedFrames()
        }
        measuring = false
        loaded = false
        releaseOutput()
        if (retired) return
        wantPlay = false
        retireClaim()
        setState(NativePlaybackState.ERROR)
        emit { NativePlaybackEvent.Error(it, "output_failed", "Playback stopped unexpectedly. Press play to try again.") }
    }

    /** Frees the engine's PCM rings and its sink; a later engine continues the same socket's generations. */
    private fun releaseOutput() {
        val current = engine ?: return
        engine = null
        sink = null
        lastGeneration = maxOf(lastGeneration, current.generation)
        try {
            current.release()
        } catch (_: RuntimeException) {
            // A dead output may refuse even its release; nothing more can be done with it.
        }
    }

    private fun seekTo(positionMs: Long) {
        val item = queue.getOrNull(index) ?: return
        val target = positionMs.coerceIn(0, maxOf(0, item.durationMs))
        measureListening()
        listens.seek(item.listenTrack(), positionMs() / 1000.0, target / 1000.0, wantPlay)
        heldPositionMs = target
        val current = engine
        if (loaded && current != null) {
            val rate = sink?.sampleRate ?: preferredRate
            if (wantPlay) {
                current.seek(msToFrames(target, rate))
                loop?.let { applyEngineLoop(current, it, rate) }
            } else if (transportOpen) {
                startEngineAt(index, target, playWhenReady = false)
            } else if (current.detached) {
                // Offline the received audio stays: it is sought on the device, or the head waits
                // silently past it for the network (owner retest B-D4, 2026-11-17).
                current.seek(msToFrames(target, rate))
            } else {
                unload("seek-paused")
            }
        }
        if (state == NativePlaybackState.ENDED) setState(NativePlaybackState.PAUSED)
        // A seek while waiting needs the server anyway: it asks now.
        if (offline == OfflinePhase.WAITING) retryNow()
        claims.publishNow()
        emit { NativePlaybackEvent.Position(it) }
    }

    /**
     * The web's previous and next (`playCompactQueueOffset`): the neighbouring item of the same
     * queue group, with no restart of the current item and no step past the group's ends. Like the
     * web's, a skip always plays, also from a paused, ended or failed player.
     */
    private fun step(direction: Int, start: StartCommand) {
        val target = index + direction
        val reason = if (direction > 0) CurrentItemReason.NEXT else CurrentItemReason.PREVIOUS
        if (target !in queue.indices || index !in queue.indices || queue[target].queueGroup != queue[index].queueGroup) return
        if (direction > 0 && skipToPrepared()) return
        measureListening()
        val outgoing = queue.getOrNull(index)
        val outgoingPositionMs = positionMs()
        // A skip silences the outgoing track at once and names the new one before any of it is heard.
        unload("replacement")
        index = target
        heldPositionMs = 0
        resetItemMeasurement()
        recoveryAttempted = false
        changeListenTrack(outgoing, outgoingPositionMs)
        queue[index].let { claims.updateTrack(it.claimTrack()) }
        emit { NativePlaybackEvent.CurrentItem(it, reason, source = source) }
        wantPlay = false
        requestPlay(start)
    }

    /**
     * Next while playing with the successor already prepared: it is heard at once, on the same
     * stream and claim, instead of after a new stream opens and fills.
     */
    private fun skipToPrepared(): Boolean {
        val current = engine?.takeIf { loaded && wantPlay && claims.owned && state == NativePlaybackState.PLAYING } ?: return false
        val outgoing = queue[index]
        if (current.preparedSuccessor != queue[index + 1].pcmTrack()) return false
        val outgoingPositionMs = positionMs()
        measureListening()
        skippingToPrepared = true
        val skipped = try {
            current.skipToPrepared()
        } finally {
            skippingToPrepared = false
        }
        if (!skipped) return false
        index += 1
        heldPositionMs = 0
        resetItemMeasurement()
        // Everything written from here on is the successor's.
        sink?.let {
            measuring = true
            itemMarker = acceptedFrames(it)
        }
        recoveryAttempted = false
        changeListenTrack(outgoing, outgoingPositionMs)
        queue[index].let { claims.updateTrack(it.claimTrack()) }
        queue.getOrNull(index + 1)?.let { current.setQueuedNext(it.pcmTrack(), consecutiveAlbumSuccessor(index)) }
        emit { NativePlaybackEvent.CurrentItem(it, CurrentItemReason.NEXT, source = source) }
        return true
    }

    private fun applyLoop(range: LoopRange?) {
        loop = range
        val current = engine?.takeIf { loaded } ?: return
        val rate = sink?.sampleRate ?: return
        if (range == null) current.clearLoop() else applyEngineLoop(current, range, rate)
    }

    /** A loop counted at another rate waits: the web recounts it once it hears this track's rate. */
    private fun applyEngineLoop(current: NativePcmEngine, range: LoopRange, rate: Int) {
        if (range.sampleRate == rate) current.setLoop(range.startFrame, range.endFrame, range.short)
    }

    /** Stops the item's stream and discards its unplayed PCM, so nothing more of it is heard. */
    private fun unload(reason: String) {
        if (measuring) itemHeardBase = itemRenderedFrames()
        measuring = false
        boundaryFrame = null
        endDrainUntilMs = null
        startWaitSinceMs = null
        // A gap a natural advance waits through is a stall; one a replaced or stopped stream leaves is not.
        stallSinceMs = null
        if (loaded) engine?.stop(reason)
        loaded = false
        pendingRateChange = false
    }

    // ---- Socket ----

    private fun ensureTransport() {
        if (transport != null) return
        val epoch = ++transportEpoch
        transportOpen = false
        lastCloseCode = null
        transport = transports.connect(object : PcmTransportListener {
            override fun onOpen() = post { if (epoch == transportEpoch) transportOpened() }
            // Controls reach a stopped engine too, so it can close a stream the server confirms late.
            override fun onText(text: String) = post {
                if (epoch == transportEpoch && !answerHandover(text) && !heardClaimedElsewhere(text)) engine?.onServerText(text)
            }
            override fun onBinary(bytes: ByteArray) =
                post {
                    if (epoch == transportEpoch && loaded) {
                        if (stallSinceMs != null) stallBytes += bytes.size
                        engine?.onBinary(bytes)
                    }
                }
            override fun onClosed(code: Int) = post { if (epoch == transportEpoch) transportClosed(code) }
        })
    }

    /**
     * Play here on another device asks this one over the socket: it asks whether the
     * press is still wanted. Told to stop, it falls silent
     * at once and, once the paused output's last buffer has left the device, answers the item it
     * sounded and where, so the two never sound at once. A skip silences the outgoing item at
     * once and a gapless move changes the item at its boundary, so the queue's current item is the one
     * that sounds. With nothing sounding or wanted it says it is silent, and nobody waits for it.
     * True when [text] was the handover's and not the stream's.
     */
    private fun answerHandover(text: String): Boolean {
        if (!text.contains("\"handover")) return false
        val message = runCatching { JSONObject(text) }.getOrNull() ?: return false
        val requestId = message.optString("requestId")
        when (message.optString("type")) {
            "handover-done" -> {
                val playsOn = stoppedForHandover && !message.optBoolean("takenOver", true) && !wantPlay
                stoppedForHandover = false
                // A press refused after it stopped never leaves it stopped.
                if (playsOn) {
                    handoverAnswer = null
                    requestPlay()
                }
                return true
            }
            "handover" -> {
                // It stops for nothing yet: the question may have waited until the press was over.
                val wanted = JSONObject().put("type", "handover-wanted").put("requestId", requestId)
                transport?.send(wanted.toString())
                return true
            }
            "handover-stop" -> Unit
            "handover-yield" -> {
                if (pausedOnClaim()) pendingYield = PendingYield(clock() + HANDOVER_DRAIN_MS, requestId)
                else declineYield(requestId)
                return true
            }
            else -> return false
        }
        val wasPlaying = wantPlay
        val item = queue.getOrNull(index)
        val token = if (item == null) null else claims.handOver()
        if (item == null || token == null) {
            if (!wantPlay) {
                val silent = JSONObject().put("type", "handover-silent").put("requestId", requestId)
                handoverAnswer = HandoverAnswer(clock() + HANDOVER_DRAIN_MS, silent.toString())
            }
            return true
        }
        stoppedForHandover = stoppedForHandover || wasPlaying
        // Read once paused: what is still in the sink is not heard, so it is not skipped there.
        val heardMs = positionMs()
        val position = if (item.durationMs > 0) {
            JSONObject().put("ms", heardMs.coerceIn(0, item.durationMs)).put("durationMs", item.durationMs)
        } else {
            JSONObject.NULL
        }
        val track = JSONObject()
            .put("playbackRef", item.playbackRef)
            .put("title", item.title)
            .put("artist", item.artist)
            .put("album", item.album)
            .put("artworkUrl", item.artworkUrl ?: JSONObject.NULL)
        val answer = JSONObject()
            .put("type", "handover-answer")
            .put("requestId", requestId)
            .put("claimToken", token)
            .put("track", track)
            .put("position", position)
        handoverAnswer = HandoverAnswer(clock() + HANDOVER_DRAIN_MS, answer.toString())
        return true
    }

    /** Sends the answer once the output drained; none when it was played again meanwhile. */
    private fun maybeAnswerHandover() {
        val pending = handoverAnswer ?: return
        if (clock() < pending.atMs) return
        handoverAnswer = null
        if (!wantPlay) transport?.send(pending.text)
    }

    private class HandoverAnswer(val atMs: Long, val text: String)

    /** Paused with the claim still its own: the one state in which it yields to another device's press. */
    private fun pausedOnClaim() = !wantPlay && claims.owned

    /**
     * A press on another device asked this paused one whether nothing of it sounds. Only from the output's
     * real state, as for Play here: once the paused output's last buffer has left the device, a fade
     * included, and only if it is still paused on its claim, it drops the claim and says so, so its own next
     * Play asks the server. Played again meanwhile, or no longer holding the claim, it declines.
     */
    private fun maybeAnswerYield() {
        val pending = pendingYield ?: return
        if (clock() < pending.atMs) return
        if (pausedOnClaim() && pausing()) {
            pendingYield = PendingYield(clock() + HANDOVER_DRAIN_MS, pending.requestId)
            return
        }
        pendingYield = null
        if (!pausedOnClaim()) {
            declineYield(pending.requestId)
            return
        }
        releasePending = false
        claims.handOver()
        transport?.send(JSONObject().put("type", "handover-silent").put("requestId", pending.requestId).toString())
    }

    /**
     * Another client of the account took playback (the server's `playback-claimed`): the page reads what
     * plays now, as a browser does on its own socket, rather than at its next heartbeat. A phone that paused
     * and gave its claim back hears of a press elsewhere only this way. True when [text] was this message.
     */
    private fun heardClaimedElsewhere(text: String): Boolean {
        if (!text.contains("\"playback-claimed\"")) return false
        if (runCatching { JSONObject(text).optString("type") }.getOrNull() != "playback-claimed") return false
        emit { NativePlaybackEvent.Ownership(it, "claimed") }
        return true
    }

    private fun declineYield(requestId: String) {
        transport?.send(JSONObject().put("type", "handover-declined").put("requestId", requestId).toString())
    }

    private class PendingYield(val atMs: Long, val requestId: String)

    private var pendingYield: PendingYield? = null

    /** A Play on the claim its pause kept tells the server it plays again once its first frames are written. */
    private var renewOnceHeard = false

    private var handoverAnswer: HandoverAnswer? = null

    /** It was playing when Play here elsewhere stopped it, and has not heard how that press ended. */
    private var stoppedForHandover = false

    private fun transportOpened() {
        transportOpen = true
        reconnectAtMs = null
        timing.socketOpen(clock(), reused = false)
        val current = engine?.takeIf { loaded }
        if (wantPlay && (offline != null || current?.detached == true)) return reconnected(current)
        reconnectAttempts = 0
        // A paused stream that kept its received audio through the lost socket hands over to one opened here.
        if (current?.resume() == true) return
        if (!wantPlay) return
        if (loaded) startWhenReady() else startEngineAt(index, heldPositionMs)
    }

    /**
     * Back on a socket after an outage. The server confirms the claim before anything more is fetched or
     * heard (owner answers 5 and 6, 2026-11-30): a stream still playing on from received audio keeps
     * playing meanwhile, and one that waits silently fades up only once it is confirmed. Refused, the
     * claim is lost and the player pauses silently.
     */
    private fun reconnected(current: NativePcmEngine?) {
        // A stream that cannot play on reopens at its held frame now, and is heard only once confirmed.
        if (current == null) startEngineAt(index, heldPositionMs)
        val epoch = transportEpoch
        val requestRevision = revision
        val requestIndex = index
        claims.confirm { outcome ->
            if (!wantPlay || epoch != transportEpoch || revision != requestRevision || index != requestIndex) return@confirm
            if (outcome != ClaimOutcome.GRANTED) return@confirm pauseNow(silenceAtOnce = true)
            reconnectAttempts = 0
            confirmBeforeSound = false
            engine?.takeIf { loaded }?.resume()
            startWhenReady()
        }
    }

    private fun transportClosed(code: Int) {
        transport = null
        transportOpen = false
        lastCloseCode = code
        if (loaded) {
            // A network change ends the socket mid-track: the received audio plays on while it
            // reconnects. A reconnect that fails while it is down keeps it playing on; the next
            // attempt waits a little longer each time (owner decision 2026-11-15: losing the
            // network never stops playback). A paused stream keeps its received audio too, and
            // reconnects once played (owner retest B-P3, 2026-11-17).
            val engine = engine
            if (code !in REFUSED_CLOSE_CODES && engine != null && (engine.redetach() ?: engine.detach()) != null) {
                if (wantPlay) scheduleReconnect()
                return
            }
            engine?.onTransportClosed(code)
        } else if (wantPlay && state != NativePlaybackState.PLAYING) {
            // No network is no error: a start, or a stream waiting to reopen, waits and retries.
            if (code !in REFUSED_CLOSE_CODES) return waitForServer()
            wantPlay = false
            retireClaim()
            setState(NativePlaybackState.ERROR)
            emit { NativePlaybackEvent.Error(it, "authentication_required", "Sign in again to play.") }
        }
    }

    /**
     * Nothing more can sound until the server answers: the output pauses where the sound stopped, without
     * a flush, and it retries on the backoff. It gives up after [OfflineRetry.WAIT_LIMIT_MS] once something
     * was heard since Play, otherwise after [OfflineRetry.FRESH_WAIT_LIMIT_MS] (owner answer 4).
     */
    private fun waitForServer() {
        if (offline != OfflinePhase.WAITING) {
            waitUntilMs = clock() + if (heardSincePlay) OfflineRetry.WAIT_LIMIT_MS else OfflineRetry.FRESH_WAIT_LIMIT_MS
        }
        startWaitSinceMs = null
        engine?.takeIf { loaded }?.pause(immediate = true)
        setState(NativePlaybackState.BUFFERING, OfflinePhase.WAITING)
        confirmBeforeSound = true
        if (transport == null && reconnectAtMs == null) scheduleReconnect()
    }

    /**
     * Audio was written: once the server confirmed the claim after a wait, it plays again and the wait and
     * its notice end. The pass that ran out of received audio wrote its last frames before the wait began.
     */
    private fun soundedAgain() {
        heardSincePlay = true
        if (offline == null || confirmBeforeSound) return
        reconnectAttempts = 0
        if (firstFrameHeard) setState(NativePlaybackState.PLAYING)
    }

    /** The wait ran out: paused where it stopped, the received audio kept, the claim given back, nothing left to wake for. */
    private fun maybeGiveUp() {
        val until = waitUntilMs ?: return
        if (clock() < until) return
        closeTransport()
        warmUntilMs = null
        pauseNow(silenceAtOnce = true, gaveUp = true)
    }

    /** Asks the server again now, from the start of the backoff. */
    private fun retryNow() {
        if (transport != null) return
        reconnectAttempts = 0
        reconnectAtMs = null
        scheduleReconnect()
    }

    private fun scheduleReconnect() {
        val delay = OfflineRetry.socketDelayMs(reconnectAttempts, random)
        reconnectAttempts += 1
        if (delay == 0L) ensureTransport() else reconnectAtMs = clock() + delay
    }

    private fun maybeReconnect() {
        val at = reconnectAtMs ?: return
        if (clock() < at) return
        reconnectAtMs = null
        if (wantPlay) ensureTransport()
    }

    private fun closeTransport() {
        transportEpoch += 1
        transport?.close()
        transport = null
        transportOpen = false
        reconnectAttempts = 0
        reconnectAtMs = null
    }

    // ---- Ownership and listen writes ----

    /** Pause, stop, end and errors release ownership once the listen writes for them drain. */
    private fun retireClaim() {
        if (!claims.owned) {
            releasePending = false
            claims.release()
            return
        }
        releasePending = true
    }

    private fun maybeRelease() {
        // Released is what lets another device sound: never during this one's fade.
        if (!releasePending || effectsInFlight > 0 || pausing()) return
        releasePending = false
        claims.release()
    }

    private fun maybeFinishShutdown() {
        val deadline = shutdownDeadlineMs ?: return
        if (effectsInFlight > 0 && clock() < deadline) return
        shutdownDeadlineMs = null
        claims.close()
        closeTransport()
        releaseOutput()
        retired = true
        // Shutdowns that already waited finish first; one posted since runs at once after them.
        shutdownFinished()
        dropRetiredWork()
    }

    /** One listen write as the owner, once a pending claim settles; [done] runs on the playback thread. */
    private fun sendListen(effect: ListenEffect, body: JSONObject, done: (ListenWriteOutcome) -> Unit) {
        effectsInFlight += 1
        // A write that follows from this one is queued before the claim may go.
        fun finish(outcome: ListenWriteOutcome) = try {
            done(outcome)
        } finally {
            effectsInFlight -= 1
        }
        claims.awaitOwnership { outcome ->
            val token = claims.heldToken
            when {
                // Without a claim the server refuses the write, as it answers the web's with 403.
                outcome != ClaimOutcome.GRANTED || token == null -> finish(ListenWriteOutcome.Refused)
                // Built while the claim was requested; its answer says Last.fm cannot take it.
                effect != ListenEffect.COMPLETE && claims.scrobblingAvailable == false -> finish(ListenWriteOutcome.LastfmUnavailable)
                else -> listenIo.execute {
                    // A request that cannot even be built, such as one OkHttp refuses, is as unanswered as a lost one.
                    val result = try {
                        listenApi.post(effect, clientId, token, body)
                    } catch (_: RuntimeException) {
                        ListenEffectResult.Unreachable
                    }
                    post {
                        val written = ListenWriteOutcome.of(result)
                        if (written == ListenWriteOutcome.Accepted) listenWritten(effect, body)
                        finish(written)
                    }
                }
            }
        }
    }

    /**
     * The server took a live listen write: a completion's kept record goes, unless a newer
     * checkpoint was kept meanwhile, and the server being reachable sends the other kept listens.
     */
    private fun listenWritten(effect: ListenEffect, body: JSONObject) {
        if (effect == ListenEffect.COMPLETE) outbox?.accepted(body)
        replaying()?.retryNow()
    }

    private var keptListensWaiting = false

    private fun reportListensWaiting() {
        val waiting = replaying()?.hasWaiting == true
        if (waiting == keptListensWaiting) return
        keptListensWaiting = waiting
        listensWaiting(waiting)
    }

    /** Kept listens replay only while the controller runs: a shutdown sends none it has not already started. */
    private fun replaying() = replay?.takeIf { shutdownDeadlineMs == null }

    /** One replay on the listen executor; [done] runs on the playback thread. */
    private fun sendReplay(body: JSONObject, done: (ListenEffectResult) -> Unit) {
        listenIo.execute {
            val result = try {
                replayApi.replay(body)
            } catch (_: RuntimeException) {
                ListenEffectResult.Unreachable
            }
            post { done(result) }
        }
    }

    /** The web's `setCurrentPlayerTrack`: another track ends the listen of the one left. */
    private fun changeListenTrack(outgoing: QueueItem?, outgoingPositionMs: Long) {
        val incoming = queue.getOrNull(index)
        // The outgoing position is the outgoing item's, also at zero; an unknown duration falls back to
        // the incoming item's, as the web's snapshot does.
        val durationMs = outgoing?.durationMs?.takeIf { it > 0 } ?: incoming?.durationMs ?: 0
        listens.select(incoming?.listenTrack(), outgoingPositionMs / 1000.0, durationMs / 1000.0)
    }

    /** The web's gapless boundary: the outgoing listen ends complete and the incoming one starts. */
    private fun advanceListen(outgoing: QueueItem) {
        val incoming = queue[index].listenTrack()
        val durationSeconds = outgoing.durationMs / 1000.0
        listens.advance(if (durationSeconds > 0) durationSeconds else positionMs() / 1000.0, durationSeconds, incoming)
    }

    /** Hands the item's frames heard since the last call, and any new underrun, to the current listen. */
    private fun measureListening(frames: Long = itemRenderedFrames()) {
        val rate = sink?.sampleRate ?: return
        if (frames > listenedFrames && listens.heard(frames - listenedFrames, rate)) listenedFrames = frames
        if (itemUnderruns > listenedUnderruns) {
            listenedUnderruns = itemUnderruns
            listens.underrun()
        }
    }

    private fun warm() {
        lastWarmMs = clock()
        warmer.warm(socketConnection = transport == null)
    }

    private fun maybeKeepWarm() {
        val until = warmUntilMs ?: return
        val now = clock()
        when {
            // The owner's own requests keep its connections warm.
            claims.owned -> {
                warmUntilMs = now + KEEP_WARM_FOR_MS
                lastWarmMs = now
            }
            now >= until -> warmUntilMs = null
            now - lastWarmMs >= KEEP_WARM_MS -> warm()
        }
    }

    // ---- Measured listening ----

    private fun acceptedFrames(output: PcmSink): Long = output.heardFrames() + output.pendingFrames()

    private fun startMeasuring() {
        val output = sink ?: return
        measuring = true
        itemMarker = acceptedFrames(output)
        boundaryFrame = null
    }

    /**
     * The output plays again after a stall: one line says how long it was silent and how many bytes the
     * socket brought meanwhile, so a device log tells a link that delivered nothing from a phone that did not play.
     */
    private fun stallEnded() {
        val since = stallSinceMs ?: return
        stallSinceMs = null
        val socket = if (transportOpen) "open" else "closed"
        stalls("stall item=$index positionMs=${positionMs()} stalledMs=${clock() - since} receivedBytes=$stallBytes socket=$socket")
    }

    private fun resetItemMeasurement() {
        measuring = false
        itemHeardBase = 0
        itemUnderruns = 0
        listenedFrames = 0
        listenedUnderruns = 0
        boundaryFrame = null
    }

    /** Frames of the current item heard so far; a pending boundary caps them at the successor's start. */
    private fun itemRenderedFrames(): Long {
        val output = sink
        if (!measuring || output == null) return itemHeardBase
        val heard = minOf(output.heardFrames(), boundaryFrame ?: Long.MAX_VALUE)
        return itemHeardBase + (heard - itemMarker).coerceAtLeast(0)
    }

    // ---- Ownership, state and position ----

    private fun onClaimEvent(event: ClaimEvent) {
        val ownership = when (event) {
            ClaimEvent.Owned -> "owned"
            ClaimEvent.Released -> "released"
            ClaimEvent.Blocked -> "blocked"
            ClaimEvent.Lost -> "lost"
        }
        if (event == ClaimEvent.Lost) {
            // Another client owns playback now; this one must fall silent at once, and stay silent.
            startGate.dropHeldStart()
            releasePending = false
            measureListening()
            if (loaded) heldPositionMs = positionMs()
            wantPlay = false
            engine?.takeIf { loaded }?.pause(immediate = true)
            setState(NativePlaybackState.PAUSED)
        }
        if (event == ClaimEvent.Lost || event == ClaimEvent.Blocked) listens.ownershipLost(heldPositionMs / 1000.0)
        emit { NativePlaybackEvent.Ownership(it, ownership) }
    }

    /**
     * [phase] is the wait for the server the state belongs to: buffering keeps the current one, and
     * any other state ends a wait unless it names how.
     */
    private fun setState(next: NativePlaybackState, phase: OfflinePhase? = offline.takeIf { next == NativePlaybackState.BUFFERING }) {
        // A start not heard yet ends as whatever stopped it: a pause, a stop, an error or the end.
        if (!next.wanted) timing.finish(next.wire, clock())
        if (phase != OfflinePhase.WAITING) {
            waitUntilMs = null
            confirmBeforeSound = false
        }
        val phaseChanged = phase != offline
        offline = phase
        if (state == next && !phaseChanged) {
            refreshSnapshot()
            return
        }
        state = next
        if (!next.wanted) startGate.stopped(next)
        emit { NativePlaybackEvent.State(it, source) }
    }

    private fun maybeEmitPosition() {
        if (!loaded || (state != NativePlaybackState.PLAYING && state != NativePlaybackState.BUFFERING)) return
        val now = clock()
        if (now - lastPositionEventMs < POSITION_INTERVAL_MS) return
        lastPositionEventMs = now
        emit { NativePlaybackEvent.Position(it) }
        listens.position(positionMs() / 1000.0)
    }

    private fun positionMs(): Long {
        val current = engine
        val output = sink
        // A seek reports its target until its PCM takes over, so the seekbar never jumps back.
        if (!loaded || current == null || output == null || current.seekPending) return heldPositionMs
        val frames = (current.timelineFrame - output.pendingFrames()).coerceAtLeast(0)
        return frames * 1000 / output.sampleRate
    }

    private fun refreshSnapshot(): NativePlaybackSnapshot = NativePlaybackSnapshot(
        clientId = clientId,
        state = state,
        queueRevision = revision,
        currentIndex = index.takeIf { it in queue.indices },
        positionMs = positionMs(),
        durationMs = queue.getOrNull(index)?.durationMs ?: 0,
        items = queue,
        sampleRate = currentSampleRate(),
        offline = offline,
        positionAtMs = wallClockMs(),
    ).also { snapshot = it }

    /** The current item's rate: its output's once it was heard, or the rate the server named for it. */
    private fun currentSampleRate(): Int? {
        val item = queue.getOrNull(index) ?: return null
        return sink?.sampleRate?.takeIf { loaded && firstFrameHeard } ?: rates[item.playbackRef]
    }

    private fun emit(build: (NativePlaybackSnapshot) -> NativePlaybackEvent) {
        measureListening()
        events(build(refreshSnapshot()))
    }

    private fun remember(playbackRef: String, rate: Int) {
        rates[playbackRef] = rate
        if (rates.size > MAX_KNOWN_RATES) rates.remove(rates.keys.first())
    }

    private fun msToFrames(positionMs: Long, rate: Int): Long = positionMs * rate / 1000

    private class HeldFrame(val playbackRef: String, val sampleRate: Int, val frame: Long)

    companion object {
        /** Most albums are CD audio; a wrong guess costs one refused open, as on the web. */
        const val DEFAULT_RATE = 44_100

        /** `STREAMING_RECENT_STALL_MS`. */
        const val RECENT_STALL_MS = 60_000L

        /** `fallback_sample_rate`: a 320 kbps MP3 keeps the source rate up to 48 kHz. */
        const val LOW_BITRATE_MAX_RATE = 48_000
        const val RENDER_CHUNK_FRAMES = 4_096
        /** How long the thread waits for work while it feeds the output. */
        const val RENDER_WAIT_MS = 5L
        const val PAUSE_POLL_MS = 1L
        const val POSITION_INTERVAL_MS = 250L
        const val MAX_KNOWN_RATES = 512

        /** OkHttp keeps an idle pooled connection for five minutes. */
        const val KEEP_WARM_MS = 4L * 60 * 1000

        /** How long connections stay warm after the handshake or after this client last owned playback. */
        const val KEEP_WARM_FOR_MS = 30L * 60 * 1000
        const val END_DRAIN_MARGIN_MS = 500L
        /** What a paused output may still have in the device's own buffers; not measured on a device. */
        const val HANDOVER_DRAIN_MS = 250L
        /** How long an owned start may wait for its first PCM before it is reopened, then failed. */
        const val START_STALL_MS = 15_000L
        /** How long a shutdown keeps the claim for the listen writes still in flight. */
        const val SHUTDOWN_CHECKPOINT_MS = 3_000L
        private val REFUSED_CLOSE_CODES = setOf(
            PcmCloseCodes.UNAUTHENTICATED,
            PcmCloseCodes.FORBIDDEN,
            PcmCloseCodes.MEDIA_NOT_FOUND,
        )
    }
}
