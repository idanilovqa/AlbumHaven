package org.albumhaven.shell.playback

import org.albumhaven.playback.engine.PcmCloseCodes
import org.albumhaven.playback.engine.PcmTransport
import org.albumhaven.playback.engine.PcmTransportListener

import org.albumhaven.playback.engine.FakeAhpcServer
import org.albumhaven.playback.engine.FakeDecoders
import org.albumhaven.playback.engine.MemoryKeptBytes
import org.albumhaven.playback.engine.PcmClientControl
import org.albumhaven.playback.engine.RATE
import org.albumhaven.playback.engine.RecordingSink
import org.albumhaven.playback.engine.Run
import org.albumhaven.playback.engine.SyntheticTrack

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.lang.ref.WeakReference
import java.util.concurrent.Executor

const val TEST_CLIENT_ID = "0c8f5a54-2d1e-4b7a-9a43-6f2d8b1c3e70"
const val TEST_DEVICE_ID = "6f1c8a51-2a2c-4d2f-9a61-0d4f1f2b6a01"

class FakeClaimApi : PlaybackClaimApi {
    val calls = mutableListOf<String>()
    val tracks = mutableListOf<ClaimTrack>()
    val takeovers = mutableListOf<Boolean>()
    val positions = mutableListOf<ClaimPosition?>()
    var acquireResponse: () -> ClaimResponse = { ClaimResponse.Granted("token-${++issued}") }
    var renewResponse: (String) -> ClaimResponse = { ClaimResponse.Granted(it) }
    var releaseAnswered = true
    private var issued = 0

    override fun acquire(
        clientId: String,
        claimToken: String?,
        track: ClaimTrack,
        takeover: Boolean,
        position: ClaimPosition?,
    ): ClaimResponse {
        check(clientId == TEST_CLIENT_ID)
        calls += "acquire:$claimToken"
        tracks += track
        takeovers += takeover
        positions += position
        return if (claimToken == null) acquireResponse() else renewResponse(claimToken)
    }

    override fun release(clientId: String, claimToken: String): Boolean {
        calls += "release:$claimToken"
        return releaseAnswered
    }
}

/** Records listen writes and answers each with [answer]. */
class FakeListenApi : ListenEffectApi {
    val posts = mutableListOf<Triple<ListenEffect, String, JSONObject>>()
    var answer: () -> ListenEffectResult = { ListenEffectResult.Answered(200, JSONObject().put("ok", true)) }

    override fun post(effect: ListenEffect, clientId: String, claimToken: String, body: JSONObject): ListenEffectResult {
        check(clientId == TEST_CLIENT_ID)
        posts += Triple(effect, claimToken, body)
        return answer()
    }
}

/** Runs queued work only when [drain] is called, like a busy network thread. */
class ManualExecutor : Executor {
    private val queued = ArrayDeque<Runnable>()
    override fun execute(command: Runnable) {
        queued += command
    }

    fun drain() {
        while (queued.isNotEmpty()) queued.removeFirst().run()
    }
}

/**
 * Drives [NativePlaybackController] on the test thread against the fake socket server and sink.
 * With [realTime], each five-millisecond step lets the sink take only five milliseconds of audio.
 */
class ControllerHarness(
    vararg tracks: SyntheticTrack,
    realTime: Boolean = false,
    claimIo: Executor = Executor { it.run() },
    listenIo: Executor = Executor { it.run() },
    failures: (RuntimeException) -> Unit = {},
    startGate: StartGate = StartGate.OPEN,
    /** Each output models an AudioTrack's quarter-second queue, which every step plays for its time. */
    private val outputModel: Boolean = false,
) {
    var now = 0L
    // Every stream is encoded (raw audio is never sent): the server streams it through [decoders].
    val server = FakeAhpcServer(tracks.toList())
    val decoders = FakeDecoders()
    val claims = FakeClaimApi()
    val listen = FakeListenApi()
    val sinks = mutableListOf<RecordingSink>()
    val events = mutableListOf<NativePlaybackEvent>()
    val warms = mutableListOf<Boolean>()

    /** The listen outbox, and the replays sent from it with how each is answered. */
    val outbox = ListenOutbox(MemoryOutboxStorage())
    val replays = mutableListOf<JSONObject>()
    var replayAnswer: () -> ListenEffectResult = { ListenEffectResult.Answered(200, JSONObject().put("ok", true)) }
    /** Each time kept listens started (true) or stopped (false) waiting for the server. */
    val listensWaiting = mutableListOf<Boolean>()

    /** Every [StartTiming] line the controller reported, in order. */
    val timings = mutableListOf<String>()
    var listener: PcmTransportListener? = null
    val handoverAnswers = mutableListOf<String>()
    var connects = 0
    var closes = 0

    /** Controls the socket refused, as OkHttp's does from the moment it fails. */
    var refusedSends = 0

    /** Android refuses every new output, as `AudioTrack.Builder.build()` can. */
    var outputUnavailable = false

    /** Runs as each output is asked for, before the engine that will own it is built. */
    var beforeOutput: (Int) -> Unit = {}

    /** False keeps a new socket connecting until the test opens it through [listener]. */
    var openOnConnect = true

    /** True fails every new socket at once, as with no network (airplane mode). */
    var refuseConnect = false

    /** The close code a refused socket reports: no network by default, or a refusal such as a lapsed sign-in. */
    var refuseCode = PcmTransportListener.ABNORMAL_CLOSURE

    /** When each socket was asked for, on the controller's clock. */
    val connectTimes = mutableListOf<Long>()

    /** Every stall line the controller logged, in order. */
    val stalls = mutableListOf<String>()

    val controller = NativePlaybackController(
        transports = { socketListener ->
            connects += 1
            connectTimes += now
            listener = socketListener
            if (refuseConnect) socketListener.onClosed(refuseCode)
            else if (openOnConnect) socketListener.onOpen()
            object : PcmTransport {
                override fun send(text: String) =
                    if (text.contains("handover-")) handoverAnswers.add(text) else server.receive(text).also { if (!it) refusedSends += 1 }
                override fun close() {
                    closes += 1
                }
            }
        },
        claimApi = claims,
        listenApi = listen,
        sinks = { rate ->
            beforeOutput(rate)
            if (outputUnavailable) throw UnsupportedOperationException("Cannot create AudioTrack")
            when {
                outputModel -> RecordingSink(rate, capacityFrames = rate / 4)
                else -> RecordingSink(rate, if (realTime) rate * STEP_MS.toInt() / 1000 else Int.MAX_VALUE)
            }.also(sinks::add)
        },
        io = claimIo,
        listenIo = listenIo,
        clock = { now },
        events = { events += it },
        clientId = TEST_CLIENT_ID,
        warmer = { socketConnection -> warms += socketConnection },
        deviceId = TEST_DEVICE_ID,
        wallClockMs = { 1_793_613_600_000L + now },
        failures = failures,
        startGate = startGate,
        startTimings = { timings += it },
        decoders = { _ -> decoders },
        codecs = { setOf(org.albumhaven.playback.decode.AudioCodec.MP3) },
        keptBytes = { MemoryKeptBytes() },
        outbox = outbox,
        replayApi = { body ->
            replays += body
            replayAnswer()
        },
        listenOrigin = "https://sandbox2.albumhaven.org",
        // The middle of the jitter range: every retry waits exactly its scheduled time.
        random = { 0.5 },
        stalls = { stalls += it },
        listensWaiting = { listensWaiting += it },
    )

    fun item(track: SyntheticTrack) = QueueItem(
        playbackRef = track.pcm.playbackRef,
        title = "Signal ${track.tag}",
        artist = "Android Acceptance",
        album = "Playback Ownership",
        artworkUrl = null,
        durationMs = track.frames * 1000 / track.sampleRate,
        trackNumber = track.tag.toString(),
        listenKey = "lk-${track.tag}",
    )

    fun load(revision: Long, vararg queue: SyntheticTrack, autoplay: Boolean = true, positionMs: Long = 0) =
        controller.loadQueue(QueueLoad(revision, queue.map(::item), 0, positionMs, null, autoplay))

    fun deliver() {
        val socket = listener ?: return
        while (server.outbox.isNotEmpty()) {
            when (val message = server.outbox.removeFirst()) {
                is String -> socket.onText(message)
                is ByteArray -> socket.onBinary(message)
            }
        }
    }

    fun step(ms: Long = STEP_MS) {
        now += ms
        if (outputModel) sinks.lastOrNull()?.let { it.advance((it.sampleRate * ms / 1000).toInt()) }
        deliver()
        controller.runOnce()
        // The decode threads report on the playback thread, which this test thread stands for.
        while (decoders.run()) Unit
        deliver()
    }

    fun runUntil(maxSteps: Int = 100_000, done: () -> Boolean) {
        repeat(maxSteps) {
            if (done()) return
            step()
        }
        error("playback did not reach the expected state; last ${events.takeLast(3)}")
    }

    fun state() = controller.snapshot.state

    /**
     * Runs the playback thread as [NativePlaybackController.start] does for [ms]: it wakes only when
     * the controller asks to be woken, and time jumps to then. Returns how many times it woke.
     */
    fun idleFor(ms: Long): Int {
        val until = now + ms
        var wakeups = 0
        while (now < until) {
            val waitMs = controller.runOnce()
            wakeups += 1
            while (decoders.run()) Unit
            deliver()
            // Work posted during the pass wakes the thread at once, as the task queue's poll does.
            if (controller.hasQueuedWork) continue
            now = if (waitMs >= until - now) until else now + waitMs
        }
        return wakeups
    }

    fun failed() = events.any { it is NativePlaybackEvent.Error }

    fun offline() = controller.snapshot.offline

    fun openCount() = server.texts.count { JSONObject(it).getString("type") == "open" }

    fun ownership() = events.filterIsInstance<NativePlaybackEvent.Ownership>().map { it.ownership }

    fun writes() = listen.posts.map { (effect, _, body) -> effect to body }

    /** Runs listen writes and their follow-ups until none is left, as the network would. */
    fun settleListening(listenIo: ManualExecutor) {
        repeat(20) {
            listenIo.drain()
            step()
        }
    }

    fun reasons() = events.filterIsInstance<NativePlaybackEvent.CurrentItem>().map { it.reason to it.snapshot.currentIndex }

    companion object {
        const val STEP_MS = 5L
    }
}

class NativePlaybackControllerTest {
    /** Longer than the engine keeps ahead (16 MiB of the fake codec, about 44 s, plus its rings), so the received audio runs out. */
    private val offlineSongFrames = 90L * RATE
    private val first = SyntheticTrack(tag = 1, frames = 3L * RATE)
    private val second = SyntheticTrack(tag = 2, frames = 2L * RATE)

    @Test
    fun claimsThenPlaysTheQueueGaplesslyAndReleasesAtTheEnd() {
        val harness = ControllerHarness(first, second)
        assertEquals(CommandResult.ACCEPTED, harness.load(1, first, second))
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }

        // The first open guesses CD rate; the refusal restarts the track on a 48 kHz engine.
        assertEquals(listOf(44_100, RATE), harness.sinks.map { it.sampleRate })
        assertEquals(emptyList<Run>(), harness.sinks[0].runs())
        assertEquals(listOf(Run(1, 0, first.frames), Run(2, 0, second.frames)), harness.sinks[1].runs())
        assertEquals(
            listOf(CurrentItemReason.LOAD to 0, CurrentItemReason.ADVANCE to 1),
            harness.reasons(),
        )
        // The claim goes once the listen writes for the end are done.
        harness.step()
        assertEquals(listOf("owned", "released"), harness.ownership())
        assertEquals(listOf("acquire:null", "acquire:token-1", "release:token-1"), harness.claims.calls)
        assertEquals(1, harness.connects)
        assertTrue(harness.server.texts.none { JSONObject(it).has("path") })
        assertTrue(harness.server.texts.filter { it.contains("\"open\"") }.all { it.contains("playbackRef") })
        assertEquals(emptyList<String>(), harness.server.violations)
        assertEquals(1, harness.controller.snapshot.currentIndex)
    }

    // A 16 MB heap holds one engine's twelve-second rings, not two: the restart at the server's
    // rate lets the guessed rate's engine go before the new one allocates.
    @Test
    fun aRestartAtTheServersRateLetsTheOldEngineGoBeforeTheNewOneIsBuilt() {
        val harness = ControllerHarness(first)
        harness.load(1, first)
        harness.step()
        val guessed = harness.engineRef()
        assertEquals(44_100, harness.sinks.single().sampleRate)
        var collected: Boolean? = null
        harness.beforeOutput = { collected = collectable(guessed) }
        harness.runUntil { harness.sinks.size == 2 }

        assertEquals(RATE, harness.sinks[1].sampleRate)
        assertEquals(true, collected)
    }

    private fun ControllerHarness.engineRef(): WeakReference<Any> =
        WeakReference(NativePlaybackController::class.java.getDeclaredField("engine").also { it.isAccessible = true }.get(controller)!!)

    private fun collectable(ref: WeakReference<Any>): Boolean {
        repeat(20) {
            if (ref.get() == null) return true
            System.gc()
            Thread.sleep(10)
        }
        return ref.get() == null
    }

    // playback.claim.takeover: Play while another device plays moves its song
    // here; the claim replaces the other device's and reports where this device's song is.
    // Play here on another device asks this one, which stops and says what sounds.
    @Test
    fun askedByPlayHereElsewhereItStopsAndAnswersTheSoundingItemAndItsPlaceWithoutGivingTheClaimBack() {
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }

        checkNotNull(harness.listener).onText("""{"type":"handover","requestId":"request-1"}""")
        harness.step()
        assertEquals("it stops only once told the press is still wanted", NativePlaybackState.PLAYING, harness.state())
        assertEquals("handover-wanted", org.json.JSONObject(harness.handoverAnswers.single()).getString("type"))
        harness.handoverAnswers.clear()
        checkNotNull(harness.listener).onText("""{"type":"handover-stop","requestId":"request-1"}""")
        harness.step()
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals("no answer before the paused output drained", emptyList<String>(), harness.handoverAnswers)
        harness.runUntil { harness.handoverAnswers.isNotEmpty() }

        val answer = org.json.JSONObject(harness.handoverAnswers.single())
        assertEquals("request-1", answer.getString("requestId"))
        assertEquals(long.pcm.playbackRef, answer.getJSONObject("track").getString("playbackRef"))
        assertEquals(30_000L, answer.getJSONObject("position").getLong("durationMs"))
        assertEquals(false, answer.getJSONObject("track").has("path"))
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals("no give-back follows the token it handed on", listOf("acquire:null"), harness.claims.calls)
        assertEquals(listOf("owned", "lost"), harness.ownership())
    }

    @Test
    fun aTakeoverQueueClaimsOnceAsATakeoverAndReportsWhereTheSongIs() {
        val harness = ControllerHarness(first)
        harness.controller.loadQueue(QueueLoad(1, listOf(harness.item(first)), 0, 1_000, null, autoplay = true, takeover = true))
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        assertEquals(listOf(true), harness.claims.takeovers)
        assertEquals(1_000L, harness.claims.positions.single()!!.ms)
        assertEquals(3_000L, harness.claims.positions.single()!!.durationMs)
    }

    @Test
    fun nothingIsHeardBeforeTheClaimAndARefusalClosesThePrefetchedStream() {
        val harness = ControllerHarness(first)
        harness.claims.acquireResponse = { ClaimResponse.Conflict }
        harness.load(1, first)
        repeat(20) { harness.step() }

        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals(listOf("blocked"), harness.ownership())
        assertTrue(harness.sinks.all { it.writtenFrames == 0 })
        assertNull(harness.server.streamPosition(1))
        assertEquals(emptyList<String>(), harness.server.violations)

        // A prefetch the server accepted is closed once its open is confirmed.
        val cdAudio = SyntheticTrack(tag = 4, frames = 3L * 44_100, sampleRate = 44_100)
        val accepted = ControllerHarness(cdAudio)
        accepted.claims.acquireResponse = { ClaimResponse.Conflict }
        accepted.load(1, cdAudio)
        repeat(20) { accepted.step() }
        assertTrue(accepted.sinks.all { it.writtenFrames == 0 })
        assertEquals(1, accepted.server.texts.count { JSONObject(it).getString("type") == "close" })
        assertNull(accepted.server.streamPosition(1))
        assertEquals(emptyList<String>(), accepted.server.violations)
    }

    @Test
    fun aPlayFillsItsBufferAndIsHeardOnlyOnceTheClaimIsGranted() {
        val claimIo = ManualExecutor()
        val harness = ControllerHarness(first, claimIo = claimIo)
        harness.load(1, first)
        repeat(20) { harness.step() }

        // Nothing starts without the server's answer: the stream fills its buffer, and nothing is heard.
        assertEquals(NativePlaybackState.BUFFERING, harness.state())
        assertTrue(harness.sinks.all { it.writtenFrames == 0 })

        claimIo.drain()
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        assertEquals(listOf(Run(1, 0, first.frames)), harness.sinks.last().runs())
    }

    @Test
    fun aClaimRefusedAfterAWaitWasNeverHeard() {
        val claimIo = ManualExecutor()
        val harness = ControllerHarness(first, claimIo = claimIo)
        harness.claims.acquireResponse = { ClaimResponse.Conflict }
        harness.load(1, first)
        repeat(20) { harness.step() }

        claimIo.drain()
        repeat(20) { harness.step() }

        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertTrue(harness.sinks.all { it.writtenFrames == 0 })
    }

    @Test
    fun aResumeWhileThePauseCheckpointIsInFlightKeepsTheSameClaim() {
        val listenIo = ManualExecutor()
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long, listenIo = listenIo)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        harness.controller.pause()
        harness.step()
        harness.controller.play(1)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        harness.runUntil(maxSteps = 4) { harness.claims.calls.size > 1 }

        assertEquals("the resume renews the claim the pause had not given back yet", listOf("acquire:null", "acquire:token-1"), harness.claims.calls)
        assertEquals(listOf("owned"), harness.ownership())
    }

    @Test
    fun listenWritesNameTheTrackByReferenceAndWaitForAPendingClaim() {
        val claimIo = ManualExecutor()
        val harness = ControllerHarness(first, claimIo = claimIo)
        harness.load(1, first)
        repeat(5) { harness.step() }
        assertTrue(harness.listen.posts.isEmpty())

        claimIo.drain()
        harness.step()
        val (effect, token, body) = harness.listen.posts.first()
        assertEquals(ListenEffect.NOW_PLAYING, effect)
        assertEquals("token-1", token)
        assertEquals(first.pcm.playbackRef, body.getString("playbackRef"))
        assertEquals("Signal 1", body.getString("title"))
        assertEquals("1", body.getString("track_number"))
        assertEquals(TEST_DEVICE_ID, body.getString("device_id"))
        assertEquals(TEST_CLIENT_ID, body.getJSONObject("request_origin").getString("origin_id"))
        assertTrue(harness.listen.posts.none { (_, _, sent) -> sent.has("path") || sent.has("cover_path") || sent.has("claimToken") })
    }

    @Test
    fun aPauseCheckpointIsKeptBeforeItIsSentAndGoesOnceTheServerAcceptsIt() {
        val listenIo = ManualExecutor()
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long, listenIo = listenIo)
        harness.controller.listenOwnerSeen("owner-1")
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        // The checkpoint waits for the now-playing write, as the web's does.
        harness.settleListening(listenIo)
        harness.controller.pause()
        repeat(5) { harness.step() }
        val kept = harness.outbox.records().single()
        assertEquals("owner-1", kept.owner)
        assertEquals("paused", kept.payload.getString("completion_reason"))
        assertTrue(harness.listen.posts.none { it.first == ListenEffect.COMPLETE })

        harness.settleListening(listenIo)
        assertEquals("paused", harness.writes().last().second.getString("completion_reason"))
        assertTrue(harness.outbox.records().isEmpty())
        assertTrue(harness.replays.isEmpty())
    }

    @Test
    fun aListenHeardAfterTheClaimLapsedIsKeptAndReplayedWithoutAClaim() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val other = SyntheticTrack(tag = 4, frames = 60L * RATE)
        val harness = ControllerHarness(long, other, realTime = true)
        harness.controller.listenOwnerSeen("owner-1")
        harness.controller.loadQueue(QueueLoad(1, listOf(harness.item(long).copy(resumeToken = "rt1.long")), 0, 0, null, true))
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        harness.claims.renewResponse = { ClaimResponse.Conflict }
        harness.runUntil { harness.ownership().contains("lost") }
        // Another track ends the listen while this client holds no claim: nothing can be sent live.
        harness.controller.loadQueue(QueueLoad(2, listOf(harness.item(other)), 0, 0, null, autoplay = false))
        repeat(5) { harness.step() }
        assertTrue(harness.listen.posts.none { it.first == ListenEffect.COMPLETE })
        val kept = harness.outbox.records().single()
        assertEquals("track-change", kept.payload.getString("completion_reason"))
        assertEquals("rt1.long", kept.resumeToken)

        harness.controller.networkAvailable()
        harness.step()
        val replayed = harness.replays.single()
        assertEquals(true, replayed.get("replay"))
        assertEquals("owner-1", replayed.getString("listenOwner"))
        assertEquals("rt1.long", replayed.getString("resumeToken"))
        assertFalse(replayed.has("playbackRef") || replayed.has("clientId") || replayed.has("claimToken"))
        assertTrue(harness.outbox.records().isEmpty())
    }

    @Test
    fun aNetworkReturningWithNoQueueLoadedReplaysAKeptListenWhoseWaitWasReported() {
        val harness = ControllerHarness(first)
        harness.outbox.keep(completionBody("5d1f6a0e-7a2b-4c3d-9e8f-1a2b3c4d5e6f", 1), "rt1.kept", "owner-1")
        harness.replayAnswer = { ListenEffectResult.Unreachable }
        harness.controller.listenOwnerSeen("owner-1")
        repeat(5) { harness.step() }
        // Nothing plays and the server cannot be reached: the listen stays kept, and its wait is
        // reported so the service keeps hearing the network for it.
        assertEquals(1, harness.replays.size)
        assertEquals(1, harness.outbox.records().size)
        assertEquals(listOf(true), harness.listensWaiting)

        harness.replayAnswer = { ListenEffectResult.Answered(200, JSONObject().put("ok", true)) }
        harness.controller.networkAvailable()
        repeat(3) { harness.step() }
        assertEquals("the network's return sends it without waiting out the backoff", 2, harness.replays.size)
        assertEquals("rt1.kept", harness.replays.last().getString("resumeToken"))
        assertTrue(harness.outbox.records().isEmpty())
        assertEquals(listOf(true, false), harness.listensWaiting)
    }

    @Test
    fun aListenWriteWithoutTheClaimIsNotSent() {
        val harness = ControllerHarness(first)
        harness.claims.acquireResponse = { ClaimResponse.Conflict }
        harness.load(1, first)
        repeat(20) { harness.step() }
        assertTrue(harness.listen.posts.isEmpty())
    }

    @Test
    fun aClaimReportingScrobblingUnavailableSendsOnlyTheCompletion() {
        val claimIo = ManualExecutor()
        // Last.fm never scrobbles a track of 30 s or less.
        val a = SyntheticTrack(tag = 1, frames = 32L * RATE)
        val harness = ControllerHarness(a, claimIo = claimIo)
        harness.claims.acquireResponse = { ClaimResponse.Granted("token-1", scrobblingAvailable = false) }
        harness.claims.renewResponse = { ClaimResponse.Granted(it, scrobblingAvailable = false) }
        harness.load(1, a)
        // The now-playing is built while the claim is requested and dropped once its answer arrives.
        repeat(5) { harness.step() }
        harness.runUntil {
            claimIo.drain()
            harness.state() == NativePlaybackState.ENDED
        }
        harness.step()

        assertEquals(listOf(ListenEffect.COMPLETE), harness.writes().map { it.first })
        assertTrue(harness.writes().single().second.getBoolean("scrobble_eligible"))
    }

    @Test
    fun theClaimIsReleasedOnlyAfterThePauseCheckpointFinishes() {
        val listenIo = ManualExecutor()
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long, listenIo = listenIo)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        harness.controller.pause()
        repeat(5) { harness.step() }
        assertEquals(listOf("acquire:null"), harness.claims.calls)

        harness.settleListening(listenIo)
        assertEquals(listOf("acquire:null", "release:token-1"), harness.claims.calls)
        val complete = harness.writes().last()
        assertEquals(ListenEffect.COMPLETE, complete.first)
        assertEquals("paused", complete.second.getString("completion_reason"))
        assertTrue(complete.second.getBoolean("finalized"))
    }

    @Test
    fun aGaplessAdvanceCompletesTheOutgoingListenWithExactlyItsHeardFrames() {
        // Both outlast 30 s, so each can scrobble.
        val a = SyntheticTrack(tag = 1, frames = 32L * RATE)
        val b = SyntheticTrack(tag = 2, frames = 31L * RATE)
        val harness = ControllerHarness(a, b)
        harness.load(1, a, b)
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        harness.step()

        val writes = harness.writes()
        val completes = writes.filter { it.first == ListenEffect.COMPLETE }.map { it.second }
        assertEquals(listOf(a.pcm.playbackRef, b.pcm.playbackRef), completes.map { it.getString("playbackRef") })
        assertEquals(listOf(32.0, 31.0), completes.map { it.getDouble("measured_listened_seconds") })
        assertTrue(completes.all { it.getString("completion_reason") == "ended" && it.getBoolean("finished_fully") })
        assertEquals(2, completes.map { it.getString("session_id") }.distinct().size)
        assertEquals(
            listOf(ListenEffect.NOW_PLAYING, ListenEffect.SCROBBLE, ListenEffect.COMPLETE),
            writes.filter { it.second.getString("playbackRef") == b.pcm.playbackRef }.map { it.first },
        )
        // Every listen's sequences only increase.
        writes.groupBy { it.second.getString("session_id") }.values.forEach { session ->
            val sequences = session.map { it.second.getLong("sequence") }
            assertEquals(sequences.sorted(), sequences)
        }
        assertEquals(listOf("acquire:null", "acquire:token-1", "release:token-1"), harness.claims.calls)
    }

    @Test
    fun anotherTrackEndsTheListenAsSkippedAndTheSameTrackKeepsIt() {
        val long = SyntheticTrack(tag = 3, frames = 40L * RATE)
        val harness = ControllerHarness(long, first)
        harness.load(1, long, first)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        // A reload of the same track continues its listen.
        harness.load(2, long, first, positionMs = harness.controller.snapshot.positionMs)
        repeat(10) { harness.step() }
        assertTrue(harness.writes().none { it.first == ListenEffect.COMPLETE })

        harness.controller.loadQueue(QueueLoad(3, listOf(harness.item(first)), 0, 0, null, true))
        repeat(10) { harness.step() }
        val complete = harness.writes().single { it.first == ListenEffect.COMPLETE }.second
        assertEquals("track-change", complete.getString("completion_reason"))
        assertTrue(complete.getBoolean("skipped"))
        assertEquals(long.pcm.playbackRef, complete.getString("playbackRef"))
        assertEquals(1, harness.writes().count { it.first == ListenEffect.NOW_PLAYING && it.second.getString("playbackRef") == long.pcm.playbackRef })
    }

    @Test
    fun aTrackChangeAtZeroKeepsTheOutgoingPositionAndTakesTheIncomingDurationAsTheWebDoes() {
        val long = SyntheticTrack(tag = 3, frames = 40L * RATE)
        val harness = ControllerHarness(long, first)
        harness.controller.loadQueue(QueueLoad(1, listOf(harness.item(long).copy(durationMs = 0)), 0, 0, null, true))
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        // Back to the start, then another track before anything more is heard: the outgoing
        // position is a real zero and its duration is unknown.
        harness.sinks.last().acceptFrames = 0
        harness.controller.seek(1, 0)
        harness.runUntil { harness.controller.snapshot.positionMs == 0L }
        harness.controller.loadQueue(QueueLoad(2, listOf(harness.item(first)), 0, 1_500, null, true))
        repeat(10) { harness.step() }

        val complete = harness.writes().single { it.first == ListenEffect.COMPLETE }.second
        assertEquals(long.pcm.playbackRef, complete.getString("playbackRef"))
        assertEquals(3.0, complete.getDouble("duration_seconds"), 0.0)
        // Only the stretch heard before the seek: none is made up from the incoming item's 1.5 s.
        val segments = complete.getJSONArray("segments")
        assertEquals(1, segments.length())
        assertEquals(0.0, segments.getJSONObject(0).getDouble("start_seconds"), 0.0)
        assertTrue(segments.getJSONObject(0).getDouble("end_seconds") >= 12.0)
    }

    @Test
    fun aRefreshedReferenceContinuesTheSameListenAndLaterWritesNameIt() {
        val long = SyntheticTrack(tag = 3, frames = 40L * RATE)
        // The same track under a fresh reference, as a reference retry or expiry reload sends it.
        val refreshed = SyntheticTrack(tag = 4, frames = 40L * RATE)
        val harness = ControllerHarness(long, refreshed)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        val item = harness.item(refreshed).copy(listenKey = harness.item(long).listenKey)
        harness.controller.loadQueue(QueueLoad(2, listOf(item), 0, harness.controller.snapshot.positionMs, null, true))
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 24 * RATE }
        harness.controller.pause()
        repeat(10) { harness.step() }

        val writes = harness.writes()
        assertEquals(listOf(ListenEffect.NOW_PLAYING, ListenEffect.SCROBBLE, ListenEffect.COMPLETE), writes.map { it.first })
        assertEquals(1, writes.map { it.second.getString("session_id") }.distinct().size)
        assertEquals(long.pcm.playbackRef, writes.first().second.getString("playbackRef"))
        assertTrue(writes.drop(1).all { it.second.getString("playbackRef") == refreshed.pcm.playbackRef })
        assertEquals("paused", writes.last().second.getString("completion_reason"))
    }

    @Test
    fun aShutdownMidPlaySendsTheUnloadCheckpointBeforeReleasingTheClaim() {
        val listenIo = ManualExecutor()
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long, listenIo = listenIo)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        harness.settleListening(listenIo)
        var finished = false
        harness.controller.shutdown { finished = true }
        repeat(5) { harness.step() }
        assertEquals(listOf("acquire:null"), harness.claims.calls)
        assertFalse(finished)

        listenIo.drain()
        harness.step()
        val (effect, token, body) = harness.listen.posts.last()
        assertEquals(ListenEffect.COMPLETE, effect)
        assertEquals("token-1", token)
        assertEquals("pagehide", body.getString("completion_reason"))
        assertTrue(body.getBoolean("finalized") && body.getBoolean("skipped") && !body.getBoolean("finished_fully"))
        assertEquals(listOf("acquire:null", "release:token-1"), harness.claims.calls)
        assertTrue(finished)
        assertEquals(NativePlaybackState.IDLE, harness.state())
    }

    @Test
    fun aShutdownReleasesTheClaimAfterItsBoundEvenWhenTheCheckpointIsStuck() {
        val listenIo = ManualExecutor()
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long, listenIo = listenIo)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        harness.settleListening(listenIo)
        var finished = false
        harness.controller.shutdown { finished = true }
        harness.step()
        harness.step(NativePlaybackController.SHUTDOWN_CHECKPOINT_MS - 10)
        assertFalse(finished)
        harness.step(10)
        assertTrue(finished)
        assertEquals("release:token-1", harness.claims.calls.last())

        // The checkpoint is sent once, late, or lost; never twice.
        listenIo.drain()
        assertEquals(1, harness.listen.posts.count { it.third.optString("completion_reason") == "pagehide" })
    }

    @Test
    fun aShutdownReleasesOutputBeforeWaitingForTheCheckpoint() {
        val listenIo = ManualExecutor()
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long, listenIo = listenIo)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        harness.settleListening(listenIo)
        var finished = false

        harness.controller.shutdown { finished = true }
        harness.step()

        assertFalse(finished)
        assertTrue("release" in harness.sinks.last().operations)
    }

    @Test
    fun aShutdownWhilePausedSendsNoUnloadCheckpoint() {
        val listenIo = ManualExecutor()
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long, listenIo = listenIo)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        harness.controller.pause()
        harness.step()
        harness.controller.shutdown()
        harness.settleListening(listenIo)

        val reasons = harness.writes().filter { it.first == ListenEffect.COMPLETE }.map { it.second.getString("completion_reason") }
        assertEquals(listOf("paused"), reasons)
        assertEquals(listOf("acquire:null", "release:token-1"), harness.claims.calls)
    }

    @Test
    fun theQueueEndsOnlyAfterTheOutputHasPlayedItsLastFrame() {
        val harness = ControllerHarness(first)
        harness.load(1, first)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        harness.sinks.last().pending = RATE / 4
        harness.runUntil { harness.sinks.last().writtenFrames.toLong() == first.frames }
        repeat(10) { harness.step() }
        assertEquals(NativePlaybackState.PLAYING, harness.state())

        harness.sinks.last().pending = 0
        harness.step()
        assertEquals(NativePlaybackState.ENDED, harness.state())
    }

    @Test
    fun theHandshakeWarmsBothConnectionsAndIdleTimeKeepsThemWarm() {
        val harness = ControllerHarness(first)
        harness.controller.warmConnections()
        harness.step()
        assertEquals(listOf(true), harness.warms)

        harness.load(1, first)
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        harness.step()
        harness.now += NativePlaybackController.KEEP_WARM_MS
        harness.step()
        // The socket stays open after a play, so only the HTTP connection needs warming.
        assertEquals(listOf(true, false), harness.warms)
    }

    @Test
    fun anUnavailableClaimReportsAnErrorInsteadOfPlaying() {
        val harness = ControllerHarness(first)
        harness.claims.acquireResponse = { ClaimResponse.Rejected(403) }
        harness.load(1, first)
        repeat(5) { harness.step() }

        assertEquals(NativePlaybackState.ERROR, harness.state())
        val error = harness.events.filterIsInstance<NativePlaybackEvent.Error>().single()
        assertEquals("ownership_unavailable", error.code)
        assertTrue(harness.sinks.all { it.writtenFrames == 0 })
    }

    @Test
    fun pauseReleasesTheClaimOnceItsListenWritesAreDoneAndPlayReacquiresAndResumesInPlace() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long)
        harness.load(1, long)
        harness.runUntil { harness.sinks.lastOrNull()?.writtenFrames ?: 0 >= RATE }

        harness.controller.pause()
        harness.step()
        val writtenAtPause = harness.sinks.last().writtenFrames
        repeat(20) { harness.step() }
        assertEquals(writtenAtPause, harness.sinks.last().writtenFrames)
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals(listOf("acquire:null", "release:token-1"), harness.claims.calls)

        assertEquals(CommandResult.ACCEPTED, harness.controller.play(1))
        harness.runUntil { harness.sinks.last().writtenFrames > writtenAtPause }
        assertEquals(listOf("acquire:null", "release:token-1", "acquire:null"), harness.claims.calls)
        assertEquals(listOf(Run(3, 0, harness.sinks.last().writtenFrames.toLong())), harness.sinks.last().runs())
        assertEquals(listOf("owned", "released", "owned"), harness.ownership())
    }

    /**
     * Paused with its claim given back, the phone hears of a press elsewhere only from the server's
     * `playback-claimed`: the page is told at once, and nothing of the phone sounds or asks the server.
     */
    @Test
    fun aClaimTakenElsewhereAfterItsPauseIsToldToThePageAtOnceAndChangesNothingHere() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long)
        harness.load(1, long)
        harness.runUntil { harness.sinks.lastOrNull()?.writtenFrames ?: 0 >= RATE }
        harness.controller.pause()
        repeat(20) { harness.step() }
        assertEquals(listOf("owned", "released"), harness.ownership())
        val written = harness.sinks.last().writtenFrames
        val calls = harness.claims.calls.toList()

        // As the server's handover hub sends it: json.dumps of {"type": "playback-claimed"}.
        checkNotNull(harness.listener).onText("""{"type": "playback-claimed"}""")
        harness.step()

        assertEquals(listOf("owned", "released", "claimed"), harness.ownership())
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        repeat(20) { harness.step() }
        assertEquals(written, harness.sinks.last().writtenFrames)
        assertEquals(calls, harness.claims.calls)
        assertEquals(emptyList<String>(), harness.handoverAnswers)
    }

    /** A plain press on another device asks a paused phone to yield; one contract for web, phone and server. */
    private fun yieldContract() =
        org.json.JSONObject(java.io.File("../../../tests/fixtures/playback-handover-yield-v1.json").readText())

    // Android's org.json has no similar(): the same keys with the same values.
    private fun assertSameMessage(expected: org.json.JSONObject, sent: String) {
        val actual = org.json.JSONObject(sent)
        assertEquals(expected.keys().asSequence().toSet(), actual.keys().asSequence().toSet())
        expected.keys().forEach { key -> assertEquals(key, expected.get(key), actual.get(key)) }
    }

    /** Paused with its listen writes still on their way, so the claim is not given back yet. */
    private fun pausedAfterASecond(long: SyntheticTrack): ControllerHarness {
        val harness = ControllerHarness(long, listenIo = ManualExecutor())
        harness.load(1, long)
        harness.runUntil { harness.sinks.lastOrNull()?.writtenFrames ?: 0 >= RATE }
        harness.controller.pause()
        repeat(20) { harness.step() }
        return harness
    }

    @Test
    fun pausedOnItsClaimItYieldsToAPressElsewhereOnceSilentAndItsNextPlayAsksTheServer() {
        val contract = yieldContract()
        val harness = pausedAfterASecond(SyntheticTrack(tag = 3, frames = 20L * RATE))
        val written = harness.sinks.last().writtenFrames
        assertEquals("the claim is not given back before its listen writes", listOf("acquire:null"), harness.claims.calls)

        checkNotNull(harness.listener).onText(contract.getJSONObject("ask").toString())
        harness.step()
        assertEquals("no word before the paused output drained", emptyList<String>(), harness.handoverAnswers)
        harness.runUntil { harness.handoverAnswers.isNotEmpty() }

        assertSameMessage(contract.getJSONObject("silent"), harness.handoverAnswers.single())
        assertEquals("no give-back follows the word it gave", listOf("acquire:null"), harness.claims.calls)
        assertEquals(written, harness.sinks.last().writtenFrames)
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals(CommandResult.ACCEPTED, harness.controller.play(1))
        harness.runUntil { harness.claims.calls.size > 1 }
        assertEquals("its own next Play asks the server", "acquire:null", harness.claims.calls.last())
    }

    @Test
    fun playingItDeclinesAPressElsewhereAndPlaysOn() {
        val contract = yieldContract()
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long)
        harness.load(1, long)
        harness.runUntil { harness.sinks.lastOrNull()?.writtenFrames ?: 0 >= RATE }

        checkNotNull(harness.listener).onText(contract.getJSONObject("ask").toString())
        harness.step()

        assertSameMessage(contract.getJSONObject("declined"), harness.handoverAnswers.single())
        assertEquals(NativePlaybackState.PLAYING, harness.state())
        assertEquals(listOf("acquire:null"), harness.claims.calls)
    }

    @Test
    fun aPlayWhileItsYieldDrainsDeclinesAndRenewsTheClaimItStillHolds() {
        val contract = yieldContract()
        val harness = pausedAfterASecond(SyntheticTrack(tag = 3, frames = 20L * RATE))
        val written = harness.sinks.last().writtenFrames

        checkNotNull(harness.listener).onText(contract.getJSONObject("ask").toString())
        harness.step()
        assertEquals(CommandResult.ACCEPTED, harness.controller.play(1))
        harness.runUntil { harness.handoverAnswers.isNotEmpty() }

        assertSameMessage(contract.getJSONObject("declined"), harness.handoverAnswers.single())
        harness.runUntil(maxSteps = 4) { harness.sinks.last().writtenFrames > written }
        harness.step()
        assertEquals("once it sounds it says it plays", listOf("acquire:null", "acquire:token-1"), harness.claims.calls)
    }

    @Test
    fun aPauseIsSilentWithinTheFadeAndPlayContinuesTheKeptQueueOnItsNextFrame() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long, outputModel = true)
        harness.load(1, long)
        harness.runUntil { harness.sinks.lastOrNull()?.heard?.frames ?: 0 >= RATE }
        val sink = harness.sinks.last()
        val opens = harness.server.texts.count { it.contains("\"open\"") }
        val heardAtCommand = sink.heard.frames
        val commandMs = harness.now

        harness.controller.pause()
        harness.runUntil { sink.operations.last() == "pause" }

        // Measured from the command: what is heard before silence, and when the output has paused.
        val heardToSilence = sink.heard.frames - heardAtCommand
        println("pause command to silence: ${heardToSilence * 1000.0 / RATE} ms of audio; output paused after ${harness.now - commandMs} ms")
        assertTrue("silent within one callback plus the fade", heardToSilence <= RATE * ControllerHarness.STEP_MS.toInt() / 1000 + sink.fadeFrames)
        assertTrue("the queue is kept", sink.unplayedAtPause.last() > RATE / 8)
        val written = sink.writtenFrames
        val heard = sink.heard.frames
        repeat(40) { harness.step() }
        assertEquals(written, sink.writtenFrames)
        assertEquals(heard, sink.heard.frames)
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        // The paused position is the frame the output stopped on, by its playback head.
        assertEquals(heard * 1000L / RATE, harness.controller.snapshot.positionMs)

        harness.server.decoding = false
        harness.controller.play(1)
        // The step that applies play comes after that step's callback, so the next callback plays.
        harness.step()
        harness.step()
        assertEquals("the kept queue plays at once", heard + RATE * ControllerHarness.STEP_MS.toInt() / 1000, sink.heard.frames)
        harness.server.decoding = true
        harness.server.decodeAll()
        harness.runUntil { sink.heard.frames >= 3 * RATE }

        val quietest = sink.heard.assertFadedStream(3, 0, sink.fadeFrames)
        assertEquals(listOf(heard - 1, heard), quietest)
        assertEquals(0, sink.silentlyPlayed)
        assertEquals(listOf(Run(3, 0, sink.writtenFrames.toLong())), sink.runs())
        assertEquals(1, harness.connects)
        assertEquals(opens, harness.server.texts.count { it.contains("\"open\"") })
        assertEquals(1, sink.operations.count { it == "flush" })
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aResumeAfterTheStreamLapsedReopensOnTheExactFrameTheOutputStoppedOn() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long, outputModel = true)
        harness.load(1, long)
        harness.runUntil { harness.sinks.lastOrNull()?.heard?.frames ?: 0 >= RATE }
        val sink = harness.sinks.last()
        // A stop between two whole milliseconds, which a millisecond position cannot name.
        sink.advance(7)
        harness.controller.pause()
        harness.runUntil { sink.operations.last() == "pause" }
        val heard = sink.heard.frames
        assertTrue(heard % (RATE / 1000) != 0)

        checkNotNull(harness.listener).onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        repeat(5) { harness.step() }
        harness.controller.play(1)
        harness.runUntil { sink.heard.frames >= 3 * RATE }

        assertEquals(2, harness.connects)
        assertTrue(harness.sinks.last() === sink)
        assertEquals(listOf(heard - 1, heard), sink.heard.assertFadedStream(3, 0, sink.fadeFrames))
    }

    @Test
    fun removingHeadphonesSilencesTheOutputAtOnce() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long, outputModel = true)
        harness.load(1, long)
        harness.runUntil { harness.sinks.lastOrNull()?.heard?.frames ?: 0 >= RATE }
        val sink = harness.sinks.last()

        harness.controller.pause(CommandSource.SYSTEM, silenceAtOnce = true)
        harness.deliver()
        harness.controller.runOnce()
        val heard = sink.heard.frames
        repeat(10) { harness.step() }

        assertEquals(heard, sink.heard.frames)
        assertEquals("pause", sink.operations.last())
        assertTrue("fade-out" !in sink.operations)
    }

    @Test
    fun heartbeatsEveryTenSecondsWithTheCurrentTrack() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { harness.now >= 25_000 }

        assertEquals(listOf("acquire:null", "acquire:token-1", "acquire:token-1"), harness.claims.calls)
        assertTrue(harness.claims.tracks.all { it.playbackRef == long.pcm.playbackRef && it.title == "Signal 3" })
    }

    @Test
    fun aLostClaimSilencesPlaybackAtOnce() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.claims.renewResponse = { ClaimResponse.Conflict }
        harness.load(1, long)
        harness.runUntil { harness.ownership().contains("lost") }
        val written = harness.sinks.last().writtenFrames
        repeat(50) { harness.step() }

        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals(written, harness.sinks.last().writtenFrames)
        assertEquals("pause", harness.sinks.last().operations.last())
    }

    @Test
    fun anUnreachableServerKeepsPlaybackPastItsLeaseAndAnotherDeviceTakingOverEndsIt() {
        val long = SyntheticTrack(tag = 3, frames = 120L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.claims.renewResponse = { ClaimResponse.Unreachable }
        harness.load(1, long)
        harness.runUntil { harness.now >= 2 * PlaybackClaimOwner.LEASE_MS }
        assertEquals(emptyList<String>(), harness.ownership().filter { it == "lost" })
        assertEquals(NativePlaybackState.PLAYING, harness.state())

        harness.claims.renewResponse = { ClaimResponse.Conflict }
        harness.runUntil { harness.ownership().contains("lost") }
        assertEquals(NativePlaybackState.PAUSED, harness.state())
    }

    @Test
    fun staleRevisionsAreRejectedAndNewerLoadsReplaceTheQueue() {
        val harness = ControllerHarness(first, second)
        assertEquals(CommandResult.NO_QUEUE, harness.controller.play(1))
        assertEquals(CommandResult.ACCEPTED, harness.load(2, first))
        assertEquals(CommandResult.STALE_REVISION, harness.load(2, second))
        assertEquals(CommandResult.STALE_REVISION, harness.load(1, second))
        assertEquals(CommandResult.STALE_REVISION, harness.controller.seek(1, 0))
        assertEquals(CommandResult.ACCEPTED, harness.controller.seek(2, 0))
        harness.runUntil { harness.sinks.lastOrNull()?.writtenFrames ?: 0 > 0 }

        assertEquals(CommandResult.ACCEPTED, harness.load(3, second))
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        val replacementStates = harness.events.filterIsInstance<NativePlaybackEvent.State>()
            .filter { it.snapshot.queueRevision == 3L }.map { it.snapshot.state }
        assertEquals(NativePlaybackState.LOADING, replacementStates.first())
        assertTrue(NativePlaybackState.PLAYING in replacementStates)
        assertEquals(3, harness.controller.snapshot.queueRevision)
        assertEquals(2, harness.sinks.last().runs().last().tag)
        assertEquals(Run(2, 0, second.frames), harness.sinks.last().runs().last())
    }

    @Test
    fun aPausedLoadHoldsItsPlaceWithoutClaimOrStream() {
        val harness = ControllerHarness(first)
        harness.load(1, first, autoplay = false, positionMs = 1_500)
        repeat(5) { harness.step() }

        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals(1_500, harness.controller.snapshot.positionMs)
        assertTrue(harness.claims.calls.isEmpty())
        assertEquals(0, harness.connects)

        harness.controller.play(1)
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        assertEquals(Run(1, RATE * 3 / 2L, first.frames - RATE * 3 / 2L), harness.sinks.last().runs().single())
    }

    @Test
    fun seekWhilePlayingCutsOverToTheRequestedFrame() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long)
        harness.load(1, long)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }

        harness.controller.seek(1, 10_000)
        harness.runUntil { harness.sinks.last().runs().size == 2 }
        val runs = harness.sinks.last().runs()
        assertEquals(10L * RATE, runs[1].start)
        assertTrue(harness.events.any { it is NativePlaybackEvent.Position && it.snapshot.positionMs >= 10_000 })
    }

    @Test
    fun everyPositionNamesTheMomentItWasRead() {
        val harness = ControllerHarness(first, outputModel = true)
        harness.load(1, first)
        harness.runUntil { harness.events.count { it is NativePlaybackEvent.Position } >= 2 }

        val (earlier, later) = harness.events.filterIsInstance<NativePlaybackEvent.Position>().takeLast(2).map { it.snapshot.positionAtMs!! }
        assertTrue("$earlier, then $later", later - earlier >= NativePlaybackController.POSITION_INTERVAL_MS)
        assertEquals(harness.controller.snapshot.positionAtMs, later)
    }

    @Test
    fun aSeekReportsItsTargetUntilItCutsOverAndNeverMovesBack() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long)
        harness.load(1, long)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        val before = harness.events.size

        harness.controller.seek(1, 10_000)
        harness.runUntil { harness.sinks.last().runs().size == 2 }
        harness.step()

        val positions = harness.events.drop(before).map { it.snapshot.positionMs }
        assertTrue(positions.isNotEmpty())
        assertTrue(positions.toString(), positions.all { it >= 10_000 })
    }

    @Test
    fun nextAndPreviousMoveWithinTheQueue() {
        val harness = ControllerHarness(first, second)
        harness.load(1, first, second, autoplay = false)
        harness.step()
        harness.controller.next(1)
        harness.step()
        assertEquals(1, harness.controller.snapshot.currentIndex)
        harness.controller.next(1)
        harness.step()
        assertEquals(1, harness.controller.snapshot.currentIndex)
        harness.controller.previous(1)
        harness.step()
        assertEquals(0, harness.controller.snapshot.currentIndex)
        assertEquals(
            listOf(CurrentItemReason.LOAD to 0, CurrentItemReason.NEXT to 1, CurrentItemReason.PREVIOUS to 0),
            harness.reasons(),
        )
    }

    @Test
    fun previousAndNextStayInsideTheirAlbumAndANaturalEndContinuesIntoTheNext() {
        val third = SyntheticTrack(tag = 4, frames = 2L * RATE)
        val harness = ControllerHarness(first, second, third)
        val items = listOf(harness.item(first), harness.item(second), harness.item(third).copy(queueGroup = 1))
        harness.controller.loadQueue(QueueLoad(1, items, 1, 0, null, autoplay = false))
        harness.step()
        harness.controller.previous(1)
        harness.step()
        // The web's previous is disabled on an album's first track: no restart, no event.
        harness.controller.previous(1)
        harness.step()
        harness.controller.next(1)
        harness.step()
        // Nor does its next leave the album.
        harness.controller.next(1)
        harness.step()
        assertEquals(
            listOf(CurrentItemReason.LOAD to 1, CurrentItemReason.PREVIOUS to 0, CurrentItemReason.NEXT to 1),
            harness.reasons(),
        )

        harness.controller.play(1)
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        assertEquals(CurrentItemReason.ADVANCE to 2, harness.reasons().last())
        assertEquals(listOf(Run(2, 0, second.frames), Run(4, 0, third.frames)), harness.sinks.last().runs())
    }

    @Test
    fun onlyANaturalEndIntoTheNextTrackOfTheSameAlbumLosesItsDecoderPadding() {
        // Each track: 1 200 silent frames, its content level, then 1 500 near-silent frames.
        fun padded(tag: Int, level: Float) = SyntheticTrack(tag = tag, frames = 2L * RATE) { frame ->
            if (frame < 1_200) 0f else if (frame < 2L * RATE - 1_500) level else 0.0001f
        }
        val albumFirst = padded(5, 0.25f)
        val albumSecond = padded(6, 0.5f)
        val nextAlbum = padded(7, 0.75f)
        val harness = ControllerHarness(albumFirst, albumSecond, nextAlbum)
        val items = listOf(harness.item(albumFirst), harness.item(albumSecond), harness.item(nextAlbum).copy(queueGroup = 1))
        harness.controller.loadQueue(QueueLoad(1, items, 0, 0, null, autoplay = true))
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }

        val written = harness.sinks.last().writtenLeft()
        assertEquals(written.lastIndexOf(0.25f) + 1, written.indexOf(0.5f))
        assertEquals(1_500 + 1_200, written.indexOf(0.75f) - written.lastIndexOf(0.5f) - 1)
    }

    /** The sink operations from the step that applied [command], and what the snapshot said right after it. */
    private fun ControllerHarness.applyNow(command: () -> Unit): Pair<List<String>, NativePlaybackSnapshot> {
        val before = sinks.last().operations.size
        val writtenBefore = sinks.last().writtenFrames
        command()
        controller.runOnce()
        // Nothing of the outgoing track may be written in the pass that applied the change.
        assertEquals(writtenBefore, sinks.last().writtenFrames)
        return sinks.last().operations.drop(before) to controller.snapshot
    }

    @Test
    fun aTrackChangeWhilePlayingSilencesTheOutgoingTrackAtOnceAndNamesTheNewOne() {
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val second = SyntheticTrack(tag = 2, frames = 11L * RATE)
        val harness = ControllerHarness(long, second, realTime = true)
        harness.load(1, long)
        // Long enough to count as a listen, so the skip completes it as a track change.
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 12 * RATE }
        val heard = harness.sinks.last().writtenFrames.toLong()
        // The new start's decoder is slow: the outgoing track must not bridge the wait.
        harness.server.decoding = false

        val (operations, snapshot) = harness.applyNow {
            harness.controller.loadQueue(QueueLoad(2, listOf(harness.item(second)), 0, 0, null, true))
        }
        assertEquals(listOf("pause", "flush"), operations.take(2))
        assertEquals("Signal 2", snapshot.items[snapshot.currentIndex!!].title)
        assertTrue(snapshot.state == NativePlaybackState.LOADING || snapshot.state == NativePlaybackState.BUFFERING)
        repeat(200) { harness.step() }
        assertEquals(heard, harness.sinks.last().runs().single { it.tag == 3 }.length)
        assertEquals(NativePlaybackState.BUFFERING, harness.state())

        harness.server.decoding = true
        harness.server.decodeAll()
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        harness.step()
        assertEquals(listOf(Run(3, 0, heard), Run(2, 0, second.frames)), harness.sinks.last().runs())
        val completes = harness.writes().filter { it.first == ListenEffect.COMPLETE }.map { it.second }
        assertEquals("track-change", completes.first().getString("completion_reason"))
        assertEquals(second.pcm.playbackRef, completes.last().getString("playbackRef"))
        assertEquals(11.0, completes.last().getDouble("measured_listened_seconds"), 0.0)
    }

    @Test
    fun aSystemSkipToThePreparedSuccessorSilencesTheOutgoingTrackAndPlaysOnWithoutReopening() {
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long, second, realTime = true)
        harness.load(1, long, second)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        val heard = harness.sinks.last().writtenFrames.toLong()
        val opens = harness.server.controls.filterIsInstance<PcmClientControl.Open>().size
        harness.server.decoding = false

        val before = harness.sinks.last().operations.size
        harness.controller.next(1, CommandSource.SYSTEM)
        harness.controller.runOnce()
        val operations = harness.sinks.last().operations.drop(before)
        val snapshot = harness.controller.snapshot
        assertEquals(listOf("pause", "flush"), operations.take(2))
        assertEquals(1, snapshot.currentIndex)
        // The successor was prepared, so it plays on at once from the same stream: nothing reopens,
        // and what that pass wrote is the successor's, from its first frame.
        assertEquals(Run(2, 0, harness.sinks.last().writtenFrames - heard), harness.sinks.last().runs().last())
        assertEquals(NativePlaybackState.PLAYING, snapshot.state)
        assertEquals(opens, harness.server.controls.filterIsInstance<PcmClientControl.Open>().size)
        val step = harness.events.filterIsInstance<NativePlaybackEvent.CurrentItem>().last()
        assertEquals(CurrentItemReason.NEXT to 1, step.reason to step.snapshot.currentIndex)

        harness.server.decoding = true
        harness.server.decodeAll()
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        assertEquals(listOf(Run(3, 0, heard), Run(2, 0, second.frames)), harness.sinks.last().runs())
    }

    @Test
    fun rapidRepeatedNextCommandsLandOnTheLastRequestedItemAndOnlyItIsHeard() {
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val third = SyntheticTrack(tag = 4, frames = 2L * RATE)
        val harness = ControllerHarness(long, second, third, realTime = true)
        harness.load(1, long, second, third)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= RATE }
        val heard = harness.sinks.last().writtenFrames.toLong()

        // A headset double press repeated: both arrive before the playback thread runs.
        harness.controller.next(1, CommandSource.SYSTEM)
        harness.controller.next(1, CommandSource.SYSTEM)
        harness.step()
        assertEquals(2, harness.controller.snapshot.currentIndex)
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }

        assertEquals(
            listOf(CurrentItemReason.LOAD to 0, CurrentItemReason.NEXT to 1, CurrentItemReason.NEXT to 2),
            harness.reasons(),
        )
        // The skipped-over track is never heard.
        assertEquals(listOf(Run(3, 0, heard), Run(4, 0, third.frames)), harness.sinks.last().runs())
    }

    @Test
    fun aStartTheServerNeverFeedsIsReopenedOnceThenFailsReadablyAndPlayRetries() {
        val long = SyntheticTrack(tag = 3, frames = 30L * RATE)
        val harness = ControllerHarness(long, second, realTime = true)
        harness.load(1, long, second)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        harness.server.decoding = false
        harness.controller.next(1, CommandSource.SYSTEM)
        harness.step()
        val skippedAt = harness.now

        val opens = { harness.server.texts.map(::JSONObject).count { it.getString("type") == "open" && it.getString("role") == "current" } }
        val startOpens = opens()
        harness.runUntil { opens() == startOpens + 1 }
        assertTrue(harness.now - skippedAt >= NativePlaybackController.START_STALL_MS)
        // Still the selected track, still buffering: never the previous title, never "playing".
        assertEquals(NativePlaybackState.BUFFERING, harness.state())
        assertEquals(1, harness.controller.snapshot.currentIndex)

        harness.runUntil { harness.state() == NativePlaybackState.ERROR }
        val error = harness.events.filterIsInstance<NativePlaybackEvent.Error>().single()
        assertEquals("start_stalled", error.code)
        assertEquals(1, error.snapshot.currentIndex)
        assertTrue(
            harness.events.filterIsInstance<NativePlaybackEvent.State>()
                .none { it.snapshot.state == NativePlaybackState.PLAYING && it.snapshot.currentIndex == 1 },
        )

        harness.server.decoding = true
        harness.controller.play(1)
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        assertEquals(Run(2, 0, second.frames), harness.sinks.last().runs().last())
    }

    @Test
    fun playOfAStreamPreparedWhilePausedReportsPlayingOnlyFromItsFirstFrame() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        harness.controller.pause()
        harness.step()
        // A paused seek prepares the new position; the server is slow to feed it.
        harness.server.decoding = false
        harness.controller.seek(1, 8_000)
        repeat(5) { harness.step() }

        harness.controller.play(1)
        repeat(200) { harness.step() }
        assertEquals(NativePlaybackState.BUFFERING, harness.state())
        harness.server.decoding = true
        harness.server.decodeAll()
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        assertEquals(8L * RATE, harness.sinks.last().runs().last().start)
    }

    @Test
    fun aPauseBeforeTheNewTrackIsHeardHoldsItsPlaceAndPlayStartsIt() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long, second)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        harness.server.decoding = false
        harness.controller.loadQueue(QueueLoad(2, listOf(harness.item(second)), 0, 500, null, true))
        harness.step()
        harness.controller.pause()
        harness.step()
        harness.server.decoding = true
        harness.server.decodeAll()
        repeat(10) { harness.step() }

        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals(500, harness.controller.snapshot.positionMs)
        assertTrue(harness.sinks.flatMap { it.runs() }.none { it.tag == 2 })
        harness.controller.play(2)
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        assertEquals(Run(2, RATE / 2L, second.frames - RATE / 2), harness.sinks.last().runs().last())
    }

    @Test
    fun aQueueChangeUnderThePlayingTrackKeepsItsAudioListenAndNamesTheNewSuccessor() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val second = SyntheticTrack(tag = 2, frames = 11L * RATE)
        val harness = ControllerHarness(long, first, second)
        harness.load(1, long, first)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }

        val queue = listOf(harness.item(long), harness.item(second))
        val position = harness.controller.snapshot.positionMs
        harness.controller.loadQueue(QueueLoad(2, queue, 0, position, null, true, keepCurrent = true))
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        harness.step()

        assertEquals(listOf(Run(3, 0, long.frames), Run(2, 0, second.frames)), harness.sinks.last().runs())
        val completes = harness.writes().filter { it.first == ListenEffect.COMPLETE }.map { it.second }
        assertEquals(listOf(long.pcm.playbackRef, second.pcm.playbackRef), completes.map { it.getString("playbackRef") })
        assertTrue(completes.all { it.getString("completion_reason") == "ended" })
        assertEquals(listOf(CurrentItemReason.LOAD to 0, CurrentItemReason.LOAD to 0, CurrentItemReason.ADVANCE to 1), harness.reasons())
    }

    @Test
    fun aShortLoopReplaysRetainedSamplesAndALongOneReopensItsDecoder() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long)
        harness.load(1, long)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        // 0.5 s to 3.5 s at 48 kHz, named short by the web.
        harness.controller.setLoop(1, LoopRange(24_000, 168_000, RATE, LoopKind.SHORT))
        harness.runUntil { harness.events.count { it is NativePlaybackEvent.LoopWrapped } == 2 }
        val sent = harness.server.texts.map(::JSONObject)
        val loopOpens = sent.filter { it.getString("type") == "open" && it.getString("role") == "continuity" }
        assertEquals(listOf(24_000L), loopOpens.map { it.getLong("startFrame") })
        val runs = harness.sinks.last().runs()
        assertEquals(listOf(Run(3, 0, 168_000), Run(3, 24_000, 144_000)), runs.take(2))
        assertTrue(sent.none { it.getString("type") == "promote" })
    }

    @Test
    fun loopPointsCountedAtAnotherRateWaitAndTheTracksOwnRateIsReported() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long)
        harness.load(1, long)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        assertEquals(RATE, harness.controller.snapshot.sampleRate)

        // Counted at 44.1 kHz for a 48 kHz track: no loop opens until the web recounts it.
        harness.controller.setLoop(1, LoopRange(44_100, 88_200, 44_100, LoopKind.LONG))
        repeat(50) { harness.step() }
        fun loopOpens() = harness.server.texts.map(::JSONObject)
            .filter { it.getString("type") == "open" && it.getString("role") == "continuity" }
        assertEquals(emptyList<Long>(), loopOpens().map { it.getLong("startFrame") })

        harness.controller.setLoop(1, LoopRange(48_000, 96_000, RATE, LoopKind.LONG))
        harness.runUntil { loopOpens().isNotEmpty() }
        assertEquals(listOf(48_000L), loopOpens().map { it.getLong("startFrame") })
    }

    @Test
    fun aRefusedReferenceIsReportedAsExpired() {
        val harness = ControllerHarness(first)
        harness.load(1, first)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        harness.listener!!.onClosed(PcmCloseCodes.MEDIA_NOT_FOUND)
        harness.runUntil { harness.state() == NativePlaybackState.ERROR }

        assertTrue(harness.events.any { it is NativePlaybackEvent.ReferenceExpired })
        // The error releases the claim once no listen write is in flight.
        harness.step()
        assertEquals("released", harness.ownership().last())
    }

    @Test
    fun anUnexpectedSocketCloseReconnectsAtTheHeardPosition() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        val writtenAtClose = harness.sinks.last().writtenFrames
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        harness.runUntil { harness.connects == 2 && harness.sinks.last().writtenFrames > writtenAtClose + RATE }

        assertEquals(NativePlaybackState.PLAYING, harness.state())
        assertFalse(harness.events.any { it is NativePlaybackEvent.Error })
    }

    @Test
    fun aNetworkChangeMidTrackPlaysOnWithoutAGap() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        val sink = harness.sinks.last()

        val operations = sink.operations.size
        // Wi-Fi to mobile data: the socket drops with what was in flight, and the next one connects.
        harness.server.disconnect()
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        harness.server.reconnect()
        harness.runUntil { sink.writtenFrames >= 20 * RATE || harness.events.any { it is NativePlaybackEvent.Error } }
        // The output never stopped across the switch: nothing was paused or flushed.
        assertFalse(sink.operations.drop(operations).any { it == "pause" || it == "flush" })
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.events.any { it is NativePlaybackEvent.Error } }

        assertFalse(harness.events.any { it is NativePlaybackEvent.Error })
        assertEquals(2, harness.connects)
        assertTrue(harness.sinks.last() === sink)
        assertEquals(listOf(Run(3, 0, long.frames)), sink.runs())
    }

    /**
     * CI, run 52152771469: playback stopped for good at a network change. A dead socket refuses every
     * send before its close reaches the playback thread, and a credit asked for in between was refused.
     */
    @Test
    fun aControlTheDyingSocketRefusesBeforeItsCloseIsReportedDoesNotStopPlayback() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        val sink = harness.sinks.last()
        val operations = sink.operations.size

        harness.server.disconnect()
        val refusedBefore = harness.refusedSends
        harness.runUntil { harness.refusedSends > refusedBefore }
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        harness.server.reconnect()
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.failed() }

        assertEquals(emptyList<NativePlaybackEvent>(), harness.events.filterIsInstance<NativePlaybackEvent.Error>())
        assertFalse(sink.operations.drop(operations).any { it == "flush" })
        assertEquals(2, harness.connects)
        assertTrue(harness.sinks.last() === sink)
        assertEquals(listOf(Run(3, 0, long.frames)), sink.runs())
    }

    /** Presses [press] three seconds into a song on a socket that refuses every send, reports its close, and connects the next. */
    private fun pressedOnADyingSocket(
        vararg queue: SyntheticTrack,
        seekTable: Boolean = true,
        press: (ControllerHarness) -> Unit,
    ): ControllerHarness {
        val harness = ControllerHarness(*queue, realTime = true)
        harness.server.sendsSeekTable = seekTable
        harness.load(1, *queue)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        harness.server.disconnect()
        press(harness)
        repeat(3) { harness.step() }
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        harness.server.reconnect()
        return harness
    }

    private fun ControllerHarness.playToTheEnd() {
        runUntil { state() == NativePlaybackState.ENDED || failed() }
        assertEquals(emptyList<NativePlaybackEvent>(), events.filterIsInstance<NativePlaybackEvent.Error>())
    }

    @Test
    fun aPausePressedOnADyingSocketHoldsAndPlayGoesOnFromIt() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = pressedOnADyingSocket(long) { it.controller.pause() }
        repeat(200) { harness.step() }
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertFalse(harness.failed())

        assertEquals(CommandResult.ACCEPTED, harness.controller.play(1))
        harness.playToTheEnd()
        assertEquals(listOf(Run(3, 0, long.frames)), harness.sinks.last().runs())
    }

    @Test
    fun aSeekPressedOnADyingSocketStillLandsWhereItWasPut() {
        val long = SyntheticTrack(tag = 3, frames = 300L * RATE)
        val targetMs = 290_000L
        for (seekTable in listOf(true, false)) {
            val harness = pressedOnADyingSocket(long, seekTable = seekTable) {
                assertEquals(CommandResult.ACCEPTED, it.controller.seek(1, targetMs))
            }
            harness.step()
            assertEquals("the head stays where it was put", targetMs, harness.controller.snapshot.positionMs)
            harness.playToTheEnd()
            val target = targetMs * RATE / 1000
            assertEquals(Run(3, target, long.frames - target), harness.sinks.last().runs().last())
        }
    }

    @Test
    fun aSeekIntoTheReceivedAudioPressedAsTheSocketDiesStillLandsThere() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        harness.server.disconnect()
        assertEquals(CommandResult.ACCEPTED, harness.controller.seek(1, 20_000))
        // The close is read right after the seek, before the new place has decoded.
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        harness.server.reconnect()
        harness.playToTheEnd()
        assertEquals(Run(3, 20L * RATE, 40L * RATE), harness.sinks.last().runs().last())
    }

    @Test
    fun nextOrAnotherSongPressedOnADyingSocketPlaysThatSong() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val following = SyntheticTrack(tag = 4, frames = 60L * RATE)
        val presses = listOf<(ControllerHarness) -> Unit>(
            { assertEquals(CommandResult.ACCEPTED, it.controller.next(1)) },
            { assertEquals(CommandResult.ACCEPTED, it.load(2, following)) },
        )
        for (press in presses) {
            val harness = pressedOnADyingSocket(long, following, press = press)
            harness.playToTheEnd()
            assertEquals(Run(4, 0, following.frames), harness.sinks.last().runs().last())
        }
    }

    /**
     * Owner report (2026-11-15): with Wi-Fi off the phone stopped at once. The first lost socket
     * detached, but its immediate reconnect failed too, and that second close failed the engine.
     */
    @Test
    fun aNetworkThatStaysDownPlaysTheReceivedAudioAndReconnectsWithBackoff() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        val sink = harness.sinks.last()
        val operations = sink.operations.size

        harness.refuseConnect = true
        harness.server.disconnect()
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        val cutAt = harness.now
        harness.runUntil { harness.now >= cutAt + 10_000 || harness.events.any { it is NativePlaybackEvent.Error } }
        assertFalse(harness.events.any { it is NativePlaybackEvent.Error })
        assertEquals(NativePlaybackState.PLAYING, harness.state())
        // Immediately, then after 0.5, 1, 2 and 4 seconds: about five failed attempts in ten seconds.
        assertTrue("reconnects during the outage: ${harness.connects - 1}", harness.connects - 1 in 4..6)
        assertEquals(emptyList<String>(), harness.ownership().filter { it == "lost" || it == "released" })

        harness.refuseConnect = false
        harness.server.reconnect()
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.events.any { it is NativePlaybackEvent.Error } }
        assertFalse(harness.events.any { it is NativePlaybackEvent.Error })
        assertFalse(sink.operations.drop(operations).any { it == "flush" })
        assertTrue(harness.sinks.last() === sink)
        assertEquals(listOf(Run(3, 0, long.frames)), sink.runs())
    }

    /**
     * Paused with the network gone, Play did not go on: paused, a failed reconnect gave the received
     * audio up, and an unanswered claim request ended in an error. Play during an outage now goes on at
     * once from the received audio, and once the server answers the rest of the song joins in place.
     */
    @Test
    fun pausedWithTheNetworkGonePlayGoesOnAtOnceFromTheReceivedAudioAndTheRestJoinsLater() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        val sink = harness.sinks.last()

        harness.refuseConnect = true
        harness.claims.acquireResponse = { ClaimResponse.Unreachable }
        harness.claims.renewResponse = { ClaimResponse.Unreachable }
        harness.claims.releaseAnswered = false
        harness.server.disconnect()
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        val cutAt = harness.now
        harness.runUntil { harness.now >= cutAt + 1_000 }
        harness.controller.pause()
        val pausedAt = harness.now
        // A reconnect attempt still on its way fails while paused.
        harness.runUntil { harness.now >= pausedAt + 30_000 }
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        val written = sink.writtenFrames

        assertEquals(CommandResult.ACCEPTED, harness.controller.play(1))
        val playedAt = harness.now
        harness.runUntil { harness.now >= playedAt + 3_000 || harness.events.any { it is NativePlaybackEvent.Error } }
        assertFalse(harness.events.any { it is NativePlaybackEvent.Error })
        assertTrue("no network is no reason to wait: it plays what it has", sink.writtenFrames > written)

        harness.refuseConnect = false
        harness.claims.renewResponse = { ClaimResponse.Granted(it) }
        harness.server.reconnect()
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.events.any { it is NativePlaybackEvent.Error } }
        assertFalse(harness.events.any { it is NativePlaybackEvent.Error })
        assertTrue(harness.sinks.last() === sink)
        assertEquals(listOf(Run(3, 0, long.frames)), sink.runs())
        assertTrue("the kept token renews", harness.claims.calls.contains("acquire:token-1"))
        assertFalse("no anonymous acquire after the first", harness.claims.calls.drop(1).contains("acquire:null"))
    }

    /** Cuts the network under a long song after 3 seconds; nothing the server could answer gets through. */
    private fun offlineAfterThreeSeconds(track: SyntheticTrack): ControllerHarness {
        val harness = ControllerHarness(track, realTime = true)
        harness.load(1, track)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        harness.refuseConnect = true
        harness.claims.acquireResponse = { ClaimResponse.Unreachable }
        harness.claims.renewResponse = { ClaimResponse.Unreachable }
        harness.claims.releaseAnswered = false
        harness.server.disconnect()
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        val cutAt = harness.now
        harness.runUntil { harness.now >= cutAt + 1_000 }
        return harness
    }

    /**
     * Owner retest B-D4 (2026-11-17): "On phone seeking did not seek, it just returned to where it is
     * playing." Offline, a seek into the received audio plays there at once.
     */
    @Test
    fun offlineASeekIntoTheReceivedAudioPlaysThere() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = offlineAfterThreeSeconds(long)
        val sink = harness.sinks.last()
        assertEquals(CommandResult.ACCEPTED, harness.controller.seek(1, 1_000))
        val seekedAt = harness.now
        harness.runUntil { harness.now >= seekedAt + 2_000 }
        assertFalse(harness.events.any { it is NativePlaybackEvent.Error })
        assertEquals(RATE.toLong(), sink.runs().last().start)
        assertTrue("it plays from there", harness.controller.snapshot.positionMs in 1_500L..3_500L)
        assertEquals(NativePlaybackState.PLAYING, harness.state())
    }

    /**
     * Owner retest B-D4: past the received audio, the head goes where the listener put it, makes no
     * sound and does not advance, playing or paused; Play keeps it there; the network back, it plays
     * from there.
     */
    @Test
    fun offlineASeekPastTheReceivedAudioHoldsTheHeadThereSilentlyUntilTheNetworkIsBack() {
        for (paused in listOf(false, true)) {
            val long = SyntheticTrack(tag = 3, frames = 300L * RATE)
            val harness = offlineAfterThreeSeconds(long)
            val sink = harness.sinks.last()
            if (paused) {
                harness.controller.pause()
                harness.runUntil { harness.state() == NativePlaybackState.PAUSED }
            }
            val targetMs = 290_000L
            assertEquals(CommandResult.ACCEPTED, harness.controller.seek(1, targetMs))
            val written = sink.writtenFrames
            val seekedAt = harness.now
            harness.runUntil { harness.now >= seekedAt + 5_000 }
            if (paused) {
                assertEquals(CommandResult.ACCEPTED, harness.controller.play(1))
                val playedAt = harness.now
                harness.runUntil { harness.now >= playedAt + 5_000 }
            }
            assertFalse("paused=$paused", harness.events.any { it is NativePlaybackEvent.Error })
            assertTrue("paused=$paused: still loaded", harness.sinks.last() === sink)
            assertTrue("paused=$paused: no sound", sink.writtenFrames - written <= RATE / 2)
            assertEquals("paused=$paused: the head stays where it was put", targetMs, harness.controller.snapshot.positionMs)

            harness.refuseConnect = false
            harness.claims.acquireResponse = { ClaimResponse.Granted("token-2") }
            harness.claims.renewResponse = { ClaimResponse.Granted(it) }
            harness.server.reconnect()
            if (paused) harness.controller.play(1)
            harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.events.any { it is NativePlaybackEvent.Error } }
            assertFalse("paused=$paused", harness.events.any { it is NativePlaybackEvent.Error })
            val target = targetMs * RATE / 1000
            assertEquals("paused=$paused", Run(3, target, long.frames - target), harness.sinks.last().runs().last())
        }
    }

    // ---- Android 3: a failed reconnect while offline no longer stops playback (owner answers, 2026-11-30) ----

    /** Cuts the network under a 90 s song after 3 s and plays on until the received audio (about a minute) runs out. */
    private fun outOfReceivedAudio(): ControllerHarness {
        val harness = offlineAfterThreeSeconds(SyntheticTrack(tag = 3, frames = offlineSongFrames))
        harness.runUntil { harness.offline() == OfflinePhase.WAITING || harness.failed() }
        return harness
    }

    /**
     * Offline, the received audio ran out and the phone went on "playing" silence: the card's bar
     * moved on, and the playback thread woke every five milliseconds. It now waits silently at the
     * place the sound stopped, paused rather than flushed, sleeps until its next retry, and retries
     * at most every thirty seconds.
     */
    @Test
    fun receivedAudioThatRunsOutOfflineWaitsSilentlyAtItsPlaceAndRetriesAtMostEveryThirtySeconds() {
        val harness = outOfReceivedAudio()
        val sink = harness.sinks.last()
        assertFalse(harness.failed())
        assertEquals(NativePlaybackState.BUFFERING, harness.state())
        assertEquals("paused, not flushed", listOf("write", "pause"), sink.operations.takeLast(2))
        val written = sink.writtenFrames
        val positionMs = harness.controller.snapshot.positionMs
        assertEquals(written * 1000L / RATE, positionMs)
        assertTrue("it sleeps until its next deadline", harness.controller.runOnce() > NativePlaybackController.RENDER_WAIT_MS)

        val attempts = harness.connectTimes.size
        harness.idleFor(5L * 60 * 1000)
        val gaps = harness.connectTimes.drop(attempts - 1).zipWithNext { earlier, later -> later - earlier }
        assertTrue("retries while waiting: $gaps", gaps.size >= 9)
        assertEquals(List(5) { 30_000L }, gaps.takeLast(5))
        // The first gap began while the test still stepped five milliseconds at a time.
        assertTrue(gaps.all { it <= 30_000L + ControllerHarness.STEP_MS })
        assertEquals("silent", written, sink.writtenFrames)
        assertEquals("the place holds still", positionMs, harness.controller.snapshot.positionMs)
        assertEquals(NativePlaybackState.BUFFERING, harness.state())
        assertEquals(OfflinePhase.WAITING, harness.offline())
        assertFalse(harness.failed())
    }

    /**
     * Back online after the received audio ran out, the phone asks the server before it sounds
     * (owner answer 5) and fetches the rest only once its claim is confirmed (answer 6); then the
     * song goes on from the very frame it stopped at, with no gap and no repeat.
     */
    @Test
    fun backOnlineAfterRunningOutItSoundsOnlyOnceTheServerConfirmsItsClaimAndJoinsTheRestWithoutAGap() {
        val harness = outOfReceivedAudio()
        val sink = harness.sinks.last()
        val written = sink.writtenFrames
        val opens = harness.openCount()
        harness.refuseConnect = false
        harness.server.reconnect()
        val back = harness.now
        harness.controller.networkAvailable()
        harness.step()
        assertEquals("Android's network signal connects at once", back + ControllerHarness.STEP_MS, harness.connectTimes.last())

        // The claim API still does not answer: nothing sounds, and the rest is not asked for.
        harness.runUntil { harness.now >= back + 5_000 }
        assertEquals(written, sink.writtenFrames)
        assertEquals(opens, harness.openCount())
        assertEquals(NativePlaybackState.BUFFERING, harness.state())

        harness.claims.renewResponse = { ClaimResponse.Granted(it) }
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.failed() }
        assertFalse(harness.failed())
        assertTrue(harness.sinks.last() === sink)
        assertEquals(listOf(Run(3, 0, offlineSongFrames)), sink.runs())
        assertTrue(
            harness.events.any {
                it is NativePlaybackEvent.State && it.snapshot.state == NativePlaybackState.PLAYING && it.snapshot.positionMs > 40_000
            },
        )
    }

    /** Back online after running out with another device playing meanwhile: it never sounds again and stays paused. */
    @Test
    fun backOnlineAfterRunningOutWithTheClaimTakenElsewhereItStaysSilentAndPaused() {
        val harness = outOfReceivedAudio()
        val sink = harness.sinks.last()
        val written = sink.writtenFrames
        harness.claims.renewResponse = { ClaimResponse.Conflict }
        harness.refuseConnect = false
        harness.server.reconnect()
        harness.controller.networkAvailable()
        harness.runUntil { harness.state() == NativePlaybackState.PAUSED }
        repeat(400) { harness.step() }

        assertEquals(written, sink.writtenFrames)
        assertTrue(harness.ownership().contains("lost"))
        assertNull(harness.offline())
        assertFalse(harness.failed())
    }

    /**
     * Back online while the received audio still plays: the claim is renewed when the socket opens,
     * not up to two seconds later, and the rest of the song is asked for only once it is (owner
     * answer 6). Meanwhile the received audio plays on.
     */
    @Test
    fun backOnlineWhilePlayingOnTheClaimIsRenewedAtOnceAndTheRestOpensOnlyAfterIt() {
        val long = SyntheticTrack(tag = 3, frames = offlineSongFrames)
        val harness = offlineAfterThreeSeconds(long)
        val sink = harness.sinks.last()
        harness.runUntil { harness.now >= 8_000 }
        val renewals = harness.claims.calls.size
        val opens = harness.openCount()
        harness.refuseConnect = false
        harness.server.reconnect()
        harness.controller.networkAvailable()
        harness.step()
        harness.step()
        assertTrue("renewed as the socket opened", harness.claims.calls.size > renewals)

        harness.runUntil { harness.now >= 13_000 }
        assertEquals("the rest waits for the claim", opens, harness.openCount())
        assertEquals(NativePlaybackState.PLAYING, harness.state())

        harness.claims.renewResponse = { ClaimResponse.Granted(it) }
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.failed() }
        assertFalse(harness.failed())
        assertTrue(harness.openCount() > opens)
        assertEquals(listOf(Run(3, 0, long.frames)), sink.runs())
    }

    @Test
    fun backOnlineWhilePlayingOnAClaimTakenElsewhereSilencesItAtOnce() {
        val long = SyntheticTrack(tag = 3, frames = offlineSongFrames)
        val harness = offlineAfterThreeSeconds(long)
        val sink = harness.sinks.last()
        harness.runUntil { harness.now >= 8_000 }
        val opens = harness.openCount()
        harness.claims.renewResponse = { ClaimResponse.Conflict }
        harness.refuseConnect = false
        harness.server.reconnect()
        val back = harness.now
        harness.controller.networkAvailable()
        harness.runUntil { harness.state() == NativePlaybackState.PAUSED }
        assertTrue("silenced within a pass of the answer", harness.now - back <= 3 * ControllerHarness.STEP_MS)
        val written = sink.writtenFrames
        repeat(100) { harness.step() }

        assertEquals(written, sink.writtenFrames)
        assertEquals(opens, harness.openCount())
        assertTrue(harness.ownership().contains("lost"))
    }

    /**
     * A socket lost under a stream that cannot play on (here one sent without a seek table, so its
     * received bytes cannot be cut at a frame they decode whole) failed after one reconnect with
     * "Playback could not connect." and the card vanished. It now waits like any outage, and
     * restarts at the frame it was heard to, fading up.
     */
    @Test
    fun aLostSocketThatCannotPlayOnWaitsInsteadOfFailingAndRestartsAtTheHeardFrame() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.server.sendsSeekTable = false
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        harness.refuseConnect = true
        harness.server.disconnect()
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        val cutAt = harness.now
        harness.runUntil { harness.now >= cutAt + 20_000 || harness.failed() }

        assertFalse(harness.failed())
        assertEquals(NativePlaybackState.BUFFERING, harness.state())
        assertEquals(OfflinePhase.WAITING, harness.offline())
        assertTrue("it kept retrying: ${harness.connects}", harness.connects >= 7)

        harness.refuseConnect = false
        harness.server.reconnect()
        harness.controller.networkAvailable()
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.failed() }
        assertFalse(harness.failed())
        val sink = harness.sinks.last()
        assertTrue("it fades up where it stopped", "fade-in" in sink.operations)
        assertEquals(listOf(Run(3, 0, long.frames)), sink.runs())
    }

    /** Waiting is for a network that may come back: a refused socket (a lapsed sign-in) still ends in its error. */
    @Test
    fun whileWaitingARefusedSocketStillEndsInItsError() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        harness.refuseConnect = true
        harness.server.disconnect()
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        harness.runUntil { harness.offline() == OfflinePhase.WAITING }
        harness.refuseCode = PcmCloseCodes.UNAUTHENTICATED
        harness.controller.networkAvailable()
        harness.runUntil { harness.state() == NativePlaybackState.ERROR }

        assertEquals("authentication_required", harness.events.filterIsInstance<NativePlaybackEvent.Error>().single().code)
        assertNull(harness.offline())
    }

    /**
     * Owner answer 4: ten minutes of waiting gives up, paused at the held place with the received
     * audio kept and the claim given back. Nothing wakes the phone afterwards; Play goes on.
     */
    @Test
    fun tenMinutesOfWaitingGiveUpPausedAtTheHeldPlaceAndLeaveNoTimer() {
        val harness = outOfReceivedAudio()
        harness.controller.warmConnections()
        val sink = harness.sinks.last()
        val positionMs = harness.controller.snapshot.positionMs
        val wakeups = harness.idleFor(OfflineRetry.WAIT_LIMIT_MS - 100)
        assertEquals(NativePlaybackState.BUFFERING, harness.state())
        // About twenty socket retries and as many claim retries, at most every thirty seconds, each one wake-up to
        // send and one for its answer; until now it woke every five milliseconds, 120,000 times in ten minutes.
        assertTrue("wake-ups in ten minutes of waiting: $wakeups", wakeups <= 90)

        harness.idleFor(200)
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals(OfflinePhase.GAVE_UP, harness.offline())
        assertEquals(positionMs, harness.controller.snapshot.positionMs)
        assertTrue("the received audio is kept", harness.sinks.last() === sink)
        harness.idleFor(1_000)
        assertEquals("released", harness.ownership().last())
        assertFalse(harness.failed())

        val connects = harness.connects
        val claimCalls = harness.claims.calls.size
        assertEquals("no timer is left", Long.MAX_VALUE, harness.controller.runOnce())
        assertEquals(1, harness.idleFor(60L * 60 * 1000))
        assertEquals(connects, harness.connects)
        assertEquals(claimCalls, harness.claims.calls.size)
        // The network signal never restarts a player that gave up.
        harness.controller.networkAvailable()
        harness.idleFor(1_000)
        assertEquals(connects, harness.connects)

        harness.refuseConnect = false
        harness.claims.acquireResponse = { ClaimResponse.Granted("token-2") }
        harness.claims.renewResponse = { ClaimResponse.Granted(it) }
        harness.server.reconnect()
        assertEquals(CommandResult.ACCEPTED, harness.controller.play(1))
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.failed() }
        assertFalse(harness.failed())
        assertEquals(listOf(Run(3, 0, offlineSongFrames)), sink.runs())
    }

    /**
     * Play pressed offline with nothing on the device ended at once in "Playback could not connect."
     * It now waits, retrying at once and after 0.5, 1, 2, 4 and 8 seconds, and gives up after thirty
     * seconds, paused and without an error (owner answers 3 and 4).
     */
    @Test
    fun playPressedOfflineWithNothingOnTheDeviceWaitsThirtySecondsThenPausesWithoutAnError() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.refuseConnect = true
        harness.claims.acquireResponse = { ClaimResponse.Unreachable }
        harness.load(1, long)
        harness.idleFor(OfflineRetry.FRESH_WAIT_LIMIT_MS - 1)
        assertFalse(harness.failed())
        assertEquals(NativePlaybackState.BUFFERING, harness.state())
        assertEquals(OfflinePhase.WAITING, harness.offline())
        assertEquals(listOf(0L, 500L, 1_500L, 3_500L, 7_500L, 15_500L), harness.connectTimes)

        harness.idleFor(10)
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals(OfflinePhase.GAVE_UP, harness.offline())
        assertFalse(harness.failed())

        harness.refuseConnect = false
        harness.claims.acquireResponse = { ClaimResponse.Granted("token-1") }
        harness.server.reconnect()
        harness.controller.play(1)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING || harness.failed() }
        assertFalse(harness.failed())
        assertNull(harness.offline())
    }

    @Test
    fun androidSayingTheNetworkIsBackRetriesAtOnceFromTheStartOfTheBackoff() {
        val harness = outOfReceivedAudio()
        harness.idleFor(2L * 60 * 1000)
        val signalled = harness.now
        harness.controller.networkAvailable()
        harness.idleFor(2_000)

        assertEquals(listOf(signalled, signalled + 500, signalled + 1_500), harness.connectTimes.filter { it >= signalled })
        assertEquals(NativePlaybackState.BUFFERING, harness.state())
    }

    @Test
    fun aSocketLostAgainRightAfterTheSpliceOpensReopensItFromTheSameFrame() {
        val long = SyntheticTrack(tag = 3, frames = 60L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= 3 * RATE }
        val sink = harness.sinks.last()

        harness.server.disconnect()
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        harness.server.reconnect()
        harness.runUntil { harness.connects == 2 }
        harness.step()
        // The new socket dies before the rest of the song arrives on it.
        harness.server.disconnect()
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        harness.server.reconnect()
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.events.any { it is NativePlaybackEvent.Error } }

        assertFalse(harness.events.any { it is NativePlaybackEvent.Error })
        assertEquals(3, harness.connects)
        assertTrue(harness.sinks.last() === sink)
        assertEquals(listOf(Run(3, 0, long.frames)), sink.runs())
    }

    @Test
    fun aNetworkChangeOnceTheWholeSongArrivedPlaysOnWithoutAGap() {
        // Two seconds of the fake codec all arrive at once, as a song's last minutes do.
        val whole = SyntheticTrack(tag = 4, frames = 2L * RATE)
        val harness = ControllerHarness(whole, second, realTime = true)
        harness.load(1, whole, second)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) >= RATE / 2 }
        val sink = harness.sinks.last()

        val operations = sink.operations.size
        harness.server.disconnect()
        harness.listener!!.onClosed(PcmTransportListener.ABNORMAL_CLOSURE)
        harness.server.reconnect()
        val successorStarted = whole.frames + RATE / 2
        harness.runUntil { sink.writtenFrames >= successorStarted || harness.events.any { it is NativePlaybackEvent.Error } }
        // The output never stopped across the switch or into the successor.
        assertFalse(sink.operations.drop(operations).any { it == "pause" || it == "flush" })
        harness.runUntil { harness.state() == NativePlaybackState.ENDED || harness.events.any { it is NativePlaybackEvent.Error } }

        assertFalse(harness.events.any { it is NativePlaybackEvent.Error })
        assertEquals(2, harness.connects)
        assertTrue(harness.sinks.last() === sink)
        assertEquals(listOf(Run(4, 0, whole.frames), Run(2, 0, second.frames)), sink.runs())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aNewDocumentReattachesToTheRunningQueueWithItsClaimAndRevision() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long, realTime = true)
        harness.load(3, long)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        val written = harness.sinks.last().writtenFrames

        harness.controller.documentDetached()
        harness.runUntil { harness.sinks.last().writtenFrames > written + RATE }
        assertEquals(NativePlaybackState.PLAYING, harness.state())
        assertEquals(3, harness.controller.snapshot.queueRevision)
        assertEquals(listOf("acquire:null"), harness.claims.calls.filter { !it.startsWith("acquire:token") })
        assertEquals(listOf("owned"), harness.ownership())

        // The adopting document drives the live revision; a document that starts its own queue counts from one.
        harness.controller.pause()
        harness.step()
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        assertEquals(CommandResult.ACCEPTED, harness.controller.play(3))
        harness.controller.documentDetached()
        assertEquals(CommandResult.ACCEPTED, harness.load(1, long))
        assertEquals(CommandResult.STALE_REVISION, harness.load(1, long))
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING && harness.controller.snapshot.queueRevision == 1L }
    }

    @Test
    fun systemCommandsNameTheirSourceAndWebCommandsDoNot() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long, second, realTime = true)
        harness.load(1, long, second)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }

        harness.controller.pause(CommandSource.SYSTEM)
        harness.step()
        val paused = harness.events.filterIsInstance<NativePlaybackEvent.State>().last()
        assertEquals(NativePlaybackState.PAUSED to CommandSource.SYSTEM, paused.snapshot.state to paused.source)

        harness.controller.next(1, CommandSource.SYSTEM)
        harness.step()
        val next = harness.events.filterIsInstance<NativePlaybackEvent.CurrentItem>().last()
        assertEquals(Triple(CurrentItemReason.NEXT, 1, CommandSource.SYSTEM), Triple(next.reason, next.snapshot.currentIndex, next.source))
        assertEquals(listOf(long.pcm.playbackRef, second.pcm.playbackRef), next.snapshot.items.map { it.playbackRef })
        // Like the web's skip, a system skip while paused starts the neighbour.
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }

        harness.controller.pause()
        harness.step()
        val webPause = harness.events.filterIsInstance<NativePlaybackEvent.State>().last()
        harness.controller.play(1)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        val resumed = harness.events.filterIsInstance<NativePlaybackEvent.State>().dropWhile { it !== webPause }
        assertTrue(resumed.size > 1 && resumed.all { it.source == CommandSource.WEB })
    }

    @Test
    fun aSkipWhilePausedOrEndedStartsPlayingTheNeighbour() {
        val harness = ControllerHarness(first, second)
        harness.load(1, first, second, autoplay = false)
        harness.step()
        assertEquals(NativePlaybackState.PAUSED, harness.state())
        harness.controller.next(1, CommandSource.SYSTEM)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        assertEquals(1, harness.controller.snapshot.currentIndex)
        assertEquals(listOf("acquire:null"), harness.claims.calls.take(1))

        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        harness.controller.previous(1, CommandSource.SYSTEM)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        assertEquals(0, harness.controller.snapshot.currentIndex)
    }

    @Test
    fun aCallbackAfterPendingCommandsSeesThemApplied() {
        val harness = ControllerHarness(first)
        harness.load(1, first)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        var observed: NativePlaybackState? = null
        harness.controller.pause(CommandSource.SYSTEM)
        harness.controller.afterPendingCommands { observed = harness.controller.snapshot.state }
        harness.step()
        assertEquals(NativePlaybackState.PAUSED, observed)
    }

    @Test
    fun shutdownStopsReleasesAndClosesTheSocket() {
        val harness = ControllerHarness(first)
        harness.load(1, first)
        harness.runUntil { harness.state() == NativePlaybackState.PLAYING }
        harness.controller.shutdown()
        harness.step()

        assertEquals(NativePlaybackState.IDLE, harness.state())
        assertEquals("release:token-1", harness.claims.calls.last())
        assertEquals(1, harness.closes)
    }

    /** The order the listen parity fixture's `refresh` step replays: a reloaded queue selects, then begins, the same listen. */
    @Test
    fun aRefreshedReferenceContinuesTheSameListen() {
        val a = SyntheticTrack(tag = 1, frames = 12L * RATE)
        val fresh = SyntheticTrack(tag = 6, frames = 12L * RATE)
        val harness = ControllerHarness(a, fresh)
        harness.load(1, a)
        harness.runUntil { harness.controller.snapshot.positionMs >= 2_000 }
        val refreshed = harness.item(fresh).copy(listenKey = harness.item(a).listenKey)
        harness.controller.loadQueue(QueueLoad(2, listOf(refreshed), 0, harness.controller.snapshot.positionMs, null, autoplay = true))
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }
        harness.step()

        val writes = harness.writes()
        assertEquals(1, writes.map { it.second.getString("session_id") }.distinct().size)
        assertEquals(1, writes.count { it.first == ListenEffect.NOW_PLAYING })
        val complete = writes.single { it.first == ListenEffect.COMPLETE }.second
        assertEquals(fresh.pcm.playbackRef, complete.getString("playbackRef"))
        assertEquals("ended", complete.getString("completion_reason"))
    }
}

class EncodedNativePlaybackControllerTest {
    private val first = SyntheticTrack(tag = 1, frames = 3L * RATE)
    private val second = SyntheticTrack(tag = 2, frames = 2L * RATE)

    /** Every accepted open, as (offered codecs, start frame); the first at the default rate is refused. */
    private fun ControllerHarness.opens(): List<Pair<List<String>, Long>> =
        server.texts.map(::JSONObject).filter { it.getString("type") == "open" }.map { open ->
            val codecs = open.optJSONArray("codecs")?.let { array -> (0 until array.length()).map(array::getString) }.orEmpty()
            codecs to open.getLong("startFrame")
        }

    @Test
    fun anEncodedQueuePlaysGaplesslyToItsEnd() {
        val harness = ControllerHarness(first, second)
        harness.load(1, first, second)
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }

        assertEquals(listOf(Run(1, 0, first.frames), Run(2, 0, second.frames)), harness.sinks.last().runs())
        assertTrue(harness.opens().all { (codecs, _) -> codecs == listOf("mp3") })
        assertTrue(harness.decoders.opened.isNotEmpty())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    // Owner decision (2026-12-08): raw audio is never sent, so a failed decoder's song reopens as FLAC.
    @Test
    fun aFailedDecoderReopensTheTrackAsFlacWhereItStopped() {
        val long = SyntheticTrack(tag = 3, frames = 20L * RATE)
        val harness = ControllerHarness(long)
        harness.load(1, long)
        harness.runUntil { (harness.sinks.lastOrNull()?.writtenFrames ?: 0) > RATE / 2 }
        harness.decoders.opened.last().failNext = true
        harness.runUntil { harness.state() == NativePlaybackState.ENDED }

        val (codecs, startFrame) = harness.opens().last()
        assertEquals(listOf("flac"), codecs)
        assertTrue("the reopen starts where playback stopped", startFrame > 0)
        assertEquals(listOf("mp3"), harness.opens().first().first)
        assertEquals(long.frames - 1, harness.sinks.flatMap { it.runs() }.maxOf { it.start + it.length - 1 })
    }

    // Owner report, 2026-12-01 (stable 12): over a mobile link the socket can stay open while nothing
    // arrives for longer than the received audio lasts. That is a stall, never a wait for the server:
    // playback stays wanted, plays both songs whole once the bytes come, the advance names the next
    // song, and each stall is one log line saying how long it was and what the socket brought.
    @Test
    fun aLinkThatKeepsItsSocketButDeliversNothingStallsWithoutWaitingForTheServerAndAdvancesToTheNextSong() {
        // Longer than the engine keeps ahead (16 MiB of the fake codec, about 44 s, plus its rings).
        val long = SyntheticTrack(tag = 3, frames = 90L * RATE)
        val next = SyntheticTrack(tag = 2, frames = 6L * RATE)
        val harness = ControllerHarness(long, next, realTime = true)
        harness.load(1, long, next)
        val states = mutableSetOf<NativePlaybackState>()
        var steps = 0
        // From 5 s to 65 s the socket stays open and delivers nothing: longer than the engine keeps ahead.
        while (harness.state() != NativePlaybackState.ENDED) {
            check(++steps < 100_000) { "playback did not end; last ${harness.events.takeLast(3)}" }
            harness.now += ControllerHarness.STEP_MS
            if (harness.now < 5_000 || harness.now >= 65_000) harness.deliver()
            harness.controller.runOnce()
            while (harness.decoders.run()) Unit
            states += harness.state()
            assertNull("an open socket is never a wait for the server", harness.offline())
        }

        assertTrue(harness.events.none { it is NativePlaybackEvent.Error })
        assertFalse(NativePlaybackState.PAUSED in states)
        assertEquals(1, harness.connects)
        assertEquals(listOf(CurrentItemReason.LOAD to 0, CurrentItemReason.ADVANCE to 1), harness.reasons())
        val runs = harness.sinks.last().runs()
        assertEquals(listOf(3, 2), runs.map { it.tag }.distinct())
        assertEquals(long.frames + next.frames, runs.sumOf { it.length })
        val stall = Regex("""stall item=0 positionMs=\d+ stalledMs=(\d+) receivedBytes=(\d+) socket=open""")
        val stalls = harness.stalls.map { checkNotNull(stall.matchEntire(it)) { "unexpected stall line: $it" }.groupValues }
        assertEquals(1, stalls.size)
        assertTrue("the stall lasted until the bytes came: ${stalls.single()[1]} ms", stalls.single()[1].toLong() in 5_000L..20_000L)
        assertTrue("the bytes that ended it are counted", stalls.single()[2].toLong() > 0)
    }
}
