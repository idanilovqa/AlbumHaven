package org.albumhaven.shell.playback

import org.json.JSONArray
import org.json.JSONObject
import java.time.Instant
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.UUID
import kotlin.math.max

/**
 * The path-free identity and display metadata a listen write names its track by. [listenKey] is
 * the web's opaque track identity, which decides "same track" as the browser's path does;
 * [playbackRef] only names the track to the server and may be refreshed mid-listen. [resumeToken]
 * never expires, so a listen kept on the device names its track by it when it is replayed later.
 */
data class ListenTrack(
    val listenKey: String,
    val playbackRef: String,
    val title: String,
    val artist: String,
    val album: String,
    val trackNumber: String,
    val resumeToken: String? = null,
)

/**
 * Keeps a completion on the device before it is sent, and also when it cannot be sent, so the
 * listen is replayed later ([ListenOutbox]); [resumeToken] is the track's, when it has one.
 */
fun interface ListenKeeper {
    fun keep(body: JSONObject, resumeToken: String?)
}

/** Sends one listen write; [done] runs later with how the server answered it. */
fun interface ListenWriter {
    fun send(effect: ListenEffect, body: JSONObject, done: (ListenWriteOutcome) -> Unit)
}

/**
 * The listen sessions of the native owner: the now-playing, scrobble and completion writes the
 * web listen session sends in a browser (music_app/static/js/runtime/player-listen-session-helpers.js
 * as driven by player-loop-playback.js), built from the same playback transitions with the same
 * thresholds, `rendered-pcm-v1` measurement, segments, sequences and retry backoff. Each public method
 * is one of the web player's handlers; tests/fixtures/listen-sessions-v1.json holds the writes
 * both implementations must produce. Not thread-safe: the playback thread owns it.
 */
class ListenSessions(
    private val deviceId: String,
    private val originId: String,
    private val writer: ListenWriter,
    /** Whether this client owns, or is acquiring, the playback claim. */
    private val canEmit: () -> Boolean,
    /** The duration of the item now playing, which the web reads from its playback snapshot. */
    private val playingDurationSeconds: () -> Double,
    private val wallClockMs: () -> Long = System::currentTimeMillis,
    private val newId: () -> String = { UUID.randomUUID().toString() },
    /** The monotonic clock retry backoff is measured on, as the web's `listenWriteClockMs`. */
    private val elapsedMs: () -> Long = { System.nanoTime() / 1_000_000 },
    /** A uniform value in [0, 1) that spreads retries, as the web's `listenWriteRetryJitter`. */
    private val jitter: () -> Double = Math::random,
    /** The claim's latest answer says listens cannot reach Last.fm, as the web's `isScrobblingUnavailableAtClaim`. */
    private val scrobblingUnavailable: () -> Boolean = { false },
    /** Receives every completion the listen should persist, before it is sent and whether or not [canEmit]. */
    private val keeper: ListenKeeper = ListenKeeper { _, _ -> },
) {
    private var current: Session? = null
    private var selection = 0L

    // The measured listening of the item being heard, bound to its session on the first frames.
    private var measuredTrack: ListenTrack? = null
    private var measuredSession: Session? = null

    /**
     * `setCurrentPlayerTrack`: [incoming] becomes the item heard, and another track ends the listen
     * of the one left at [outgoingPositionSeconds] of [outgoingDurationSeconds].
     */
    fun select(incoming: ListenTrack?, outgoingPositionSeconds: Double, outgoingDurationSeconds: Double) {
        if (incoming != null && current?.track?.listenKey != incoming.listenKey) {
            trackChange(outgoingPositionSeconds, outgoingDurationSeconds)
        }
        measureItem(incoming)
    }

    /** A new item is heard; frames before it belong to the previous one. */
    private fun measureItem(track: ListenTrack?) {
        measuredTrack = track
        measuredSession = null
    }

    /** Records frames actually heard; false when no listen could take them yet, so they count later. */
    fun heard(frames: Long, sampleRate: Int): Boolean {
        val track = measuredTrack ?: return false
        if (frames <= 0 || sampleRate <= 0) return false
        val session = measuredSession ?: run {
            val active = current ?: newSession(track).also { current = it }
            if (active.track.listenKey != track.listenKey) return false
            active.also { measuredSession = it }
        }
        if (session.completion != Completion.NONE) return true
        val elapsed = frames.toDouble() / sampleRate
        session.measuredTotal += elapsed
        session.contiguous += elapsed
        session.longest = max(session.longest, session.contiguous)
        return true
    }

    /** An output underrun breaks contiguous listening. */
    fun underrun() {
        measuredSession?.contiguous = 0.0
    }

    /** `beginStreamingPlayerListenSession`: playback of [track] starts or resumes at [positionSeconds]. */
    fun begin(track: ListenTrack, positionSeconds: Double) {
        selection += 1
        val session = resume(track, positionSeconds)
        retryWritesNow(session)
        sendNowPlaying(track, session)
    }

    /** `handleStreamingPlaybackPosition`: the item heard has played up to [positionSeconds]. */
    fun position(positionSeconds: Double) {
        val session = current ?: return
        if (session.segmentActive) session.positionSeconds = max(session.segmentStart, positionSeconds)
        session.durationSeconds = round3(playingDurationSeconds())
        retryNowPlaying(session)
        scrobble(session)
    }

    /** `pausePlayerPlaybackForHandoff`: closes the listen, scrobbles it if due and checkpoints it. */
    fun pause(positionSeconds: Double) {
        val token = ++selection
        val session = current
        closeSegment(session, positionSeconds)
        if (session != null) markPaused(session)
        val isCurrentPause = { token == selection && session === current }
        scrobble(session).then {
            if (isCurrentPause() && session != null) persistPaused(session)
        }
    }

    /** `setPlayerPlaybackHead`. */
    fun seek(track: ListenTrack, fromSeconds: Double, toSeconds: Double, playing: Boolean) {
        closeSegment(current, fromSeconds)
        if (playing) resume(track, toSeconds)
    }

    /** `handleStreamingPlaybackBoundary`: the queued successor took over gaplessly and is the item heard now. */
    fun advance(outgoingPositionSeconds: Double, outgoingDurationSeconds: Double, incoming: ListenTrack) {
        current?.let { outgoing ->
            current = null
            finalize(outgoing, "ended", outgoingPositionSeconds, outgoingDurationSeconds, finishedFully = true)
        }
        sendNowPlaying(incoming, resume(incoming, 0.0))
        measureItem(incoming)
    }

    /** `handleStreamingPlaybackEnded`. */
    fun ended(positionSeconds: Double, durationSeconds: Double) {
        current?.let { finalize(it, "ended", positionSeconds, durationSeconds, finishedFully = true) }
    }

    /** The open stretch ends no earlier than its last known position; zero is a real position. */
    private fun trackChange(positionSeconds: Double, durationSeconds: Double) {
        current?.let {
            finalize(it, "track-change", max(positionSeconds, it.positionSeconds), durationSeconds, finishedFully = false)
        }
    }

    /**
     * `flushListenSessionOnUnload('pagehide')`: the owner goes away mid-play, so the listen ends
     * with the final checkpoint the browser stages with its unload handoff. A paused listen was
     * already checkpointed and the browser stages none for it, so the caller sends this only while playing.
     */
    fun unload(positionSeconds: Double, durationSeconds: Double) {
        val session = current ?: return
        if (session.completion == Completion.PENDING || session.completion == Completion.DONE) return
        current = null
        closeSegment(session, positionSeconds)
        session.durationSeconds = round3(if (durationSeconds > 0) durationSeconds else session.durationSeconds)
        val endedAt = session.pausedAt.ifEmpty { iso(wallClockMs()) }
        session.completion = Completion.PENDING
        if (shouldPersist(session)) {
            val body = nowPlayingBody(session.track, session)
            measuredFields(session, advance = true, finalized = true).forEach(body::put)
            body.put("ended_at", endedAt)
                .put("duration_seconds", session.durationSeconds)
                .put("total_listened_seconds", round3(session.listenedSeconds()))
                .put("max_contiguous_seconds", round3(session.longestSegmentSeconds()))
                .put("finished_fully", false)
                .put("skipped", true)
                .put("completion_reason", "pagehide")
                .put("scrobble_eligible", canScrobble(session))
                .put("scrobbled", session.scrobbled)
                .put("segments", session.segmentsJson())
            complete(session, body) {}
        }
        session.completion = Completion.DONE
        session.pausedAt = ""
    }

    /** `losePlaybackOwnership`. */
    fun ownershipLost(positionSeconds: Double) {
        val session = current
        closeSegment(session, positionSeconds)
        if (session != null && session.pausedAt.isEmpty()) markPaused(session)
    }

    // ---- The web listen session helpers ----

    private fun newSession(track: ListenTrack): Session {
        val now = wallClockMs()
        return Session(track, newId(), iso(now), Math.floorDiv(now, 1000L))
    }

    /** `resumeListenSessionPlayback`; a refreshed reference names the same listen's track from now on. */
    private fun resume(track: ListenTrack, positionSeconds: Double): Session {
        val session = current ?: newSession(track).also { current = it }
        if (session.track.listenKey == track.listenKey) session.track = track
        session.pausedAt = ""
        if (!session.segmentActive) {
            session.segmentActive = true
            session.segmentStart = max(0.0, positionSeconds)
            session.positionSeconds = session.segmentStart
        }
        return session
    }

    private fun closeSegment(session: Session?, positionSeconds: Double) {
        if (session == null) return
        session.contiguous = 0.0
        if (!session.segmentActive) return
        val end = max(0.0, positionSeconds)
        val start = max(0.0, session.segmentStart)
        session.segmentActive = false
        session.segmentStart = 0.0
        if (end > start) session.segments += round3(start) to round3(end)
    }

    private fun markPaused(session: Session) {
        session.contiguous = 0.0
        session.pausedAt = iso(wallClockMs())
    }

    private fun duration(session: Session): Double =
        if (session.durationSeconds > 0) session.durationSeconds else playingDurationSeconds()

    private fun canScrobble(session: Session): Boolean {
        val duration = duration(session)
        // An unknown duration, or a track of 30 s or less, never scrobbles.
        if (duration <= MAX_UNSCROBBLABLE_DURATION_SECONDS) return false
        val threshold = minOf(duration * 0.5, MAX_SCROBBLE_THRESHOLD_SECONDS)
        return session.measuredTotal >= threshold || session.longest >= threshold
    }

    private fun shouldPersist(session: Session): Boolean {
        // Every listen here is measured, and the server judges a measured listen on its measured audio alone.
        val listened = session.measuredTotal
        if (listened > MIN_RECORDED_LISTEN_SECONDS) return true
        // A track of ten seconds or less is recorded once it was heard to its end.
        val duration = duration(session)
        return duration > 0 && duration <= MIN_RECORDED_LISTEN_SECONDS && listened > 0 &&
            listened >= duration - HEARD_TO_END_TOLERANCE_SECONDS
    }

    /** `noteListenWriteFailure`. */
    private fun noteFailure(session: Session, effect: ListenEffect, outcome: ListenWriteOutcome) {
        when (outcome) {
            ListenWriteOutcome.Accepted -> Unit
            ListenWriteOutcome.LastfmUnavailable -> session.lastfmUnavailable = true
            ListenWriteOutcome.Refused -> session.retries.getOrPut(effect, ::Retry).final = true
            is ListenWriteOutcome.Transient -> {
                val retry = session.retries.getOrPut(effect, ::Retry)
                retry.attempts += 1
                val backoff = RETRY_BASE_MS.toDouble() * (1L shl minOf(retry.attempts - 1, 16))
                val jittered = minOf(RETRY_MAX_MS, Math.round(backoff * (0.8 + 0.4 * jitter())))
                retry.at = elapsedMs() + (outcome.retryAfterMs ?: jittered)
            }
        }
    }

    /** `isListenWriteDue`: a claim reporting scrobbling unavailable stops the listen's now-playing and scrobble. */
    private fun isDue(session: Session, effect: ListenEffect): Boolean {
        if (scrobblingUnavailable()) session.lastfmUnavailable = true
        if (session.lastfmUnavailable) return false
        val retry = session.retries[effect] ?: return true
        return !retry.final && elapsedMs() >= retry.at
    }

    /** `retryListenWritesNow`: a start or resume sends a backed-off write at its next trigger. */
    private fun retryWritesNow(session: Session) {
        session.retries.values.forEach { it.at = 0 }
    }

    /** `maybeRetryNowPlaying`: a now-playing that failed transiently is sent again once due. */
    private fun retryNowPlaying(session: Session) {
        if ((session.retries[ListenEffect.NOW_PLAYING]?.attempts ?: 0) > 0) sendNowPlaying(session.track, session)
    }

    /** Sends [body] naming the track by the listen's newest reference. */
    private fun send(effect: ListenEffect, session: Session, body: JSONObject, done: (ListenWriteOutcome) -> Unit) {
        writer.send(effect, body.put("playbackRef", session.track.playbackRef), done)
    }

    /**
     * A completion is kept on the device first, so neither a failed write nor a lapsed claim loses
     * the listen; it is sent live only while [canEmit], exactly as before, and false says it was not.
     */
    private fun complete(
        session: Session,
        body: JSONObject,
        emit: Boolean = canEmit(),
        done: (ListenWriteOutcome) -> Unit,
    ): Boolean {
        body.put("playbackRef", session.track.playbackRef)
        keeper.keep(JSONObject(body.toString()), session.track.resumeToken)
        if (!emit) return false
        send(ListenEffect.COMPLETE, session, body, done)
        return true
    }

    private fun sendNowPlaying(track: ListenTrack, session: Session): Pending {
        session.nowPlayingRequest?.let { return it }
        if (session.nowPlayingSent) return Pending.settled(true)
        if (!isDue(session, ListenEffect.NOW_PLAYING)) return Pending.settled(false)
        if (!canEmit()) return Pending.settled(false)
        val body = nowPlayingBody(track, session)
        if (track.artist.isEmpty() || track.title.isEmpty()) return Pending.settled(false)
        val request = Pending()
        session.nowPlayingRequest = request
        writer.send(ListenEffect.NOW_PLAYING, body) { outcome ->
            val accepted = outcome == ListenWriteOutcome.Accepted
            if (accepted) session.nowPlayingSent = true else noteFailure(session, ListenEffect.NOW_PLAYING, outcome)
            if (session.nowPlayingRequest === request) session.nowPlayingRequest = null
            request.settle(accepted)
        }
        return request
    }

    /** `maybeScrobbleListenSession`; a transiently failed scrobble is sent again, unchanged, once due. */
    private fun scrobble(session: Session?): Pending {
        if (session == null) return Pending.settled(false)
        session.scrobbleRequest?.let { return it }
        if (session.scrobbled || !canScrobble(session) || session.scrobblePending ||
            !isDue(session, ListenEffect.SCROBBLE) || !canEmit()
        ) {
            return Pending.settled(false)
        }
        session.scrobblePending = true
        val body = session.scrobbleBody ?: nowPlayingBody(session.track, session).also { body ->
            measuredFields(session, advance = true).forEach(body::put)
            body.put("total_listened_seconds", round3(session.listenedSeconds()))
            body.put("max_contiguous_seconds", round3(session.longestSegmentSeconds()))
            body.put("segments", session.segmentsJson())
            session.scrobbleBody = body
        }
        val request = Pending()
        session.scrobbleRequest = request
        send(ListenEffect.SCROBBLE, session, body) { outcome ->
            val accepted = outcome == ListenWriteOutcome.Accepted
            if (accepted) session.scrobbled = true else noteFailure(session, ListenEffect.SCROBBLE, outcome)
            session.scrobblePending = false
            if (session.scrobbleRequest === request) session.scrobbleRequest = null
            request.settle(accepted)
        }
        return request
    }

    /** `persistPausedListenSession`: a finalized checkpoint the same listen may continue after. */
    private fun persistPaused(session: Session) {
        Pending.all(session.nowPlayingRequest, session.scrobbleRequest).then {
            if (session !== current || !shouldPersist(session)) return@then
            session.scrobbleBody = null
            val body = nowPlayingBody(session.track, session)
            measuredFields(session, advance = true, finalized = true).forEach(body::put)
            body.put("ended_at", session.pausedAt.ifEmpty { iso(wallClockMs()) })
                .put("total_listened_seconds", round3(session.listenedSeconds()))
                .put("max_contiguous_seconds", round3(session.longestSegmentSeconds()))
                .put("finished_fully", false)
                .put("skipped", false)
                .put("completion_reason", "paused")
                .put("scrobble_eligible", canScrobble(session))
                .put("scrobbled", session.scrobbled)
                .put("segments", session.segmentsJson())
            complete(session, body) {}
        }
    }

    /** `finalizeListenSession`: the listen ends; a failed completion is not retried. */
    private fun finalize(
        session: Session,
        reason: String,
        positionSeconds: Double,
        durationSeconds: Double,
        finishedFully: Boolean,
    ) {
        if (session.completion == Completion.PENDING || session.completion == Completion.DONE) return
        if (current === session) current = null
        session.completion = Completion.PENDING
        Pending.all(session.nowPlayingRequest).then {
            closeSegment(session, positionSeconds)
            session.durationSeconds = round3(durationSeconds)
            val endedAt = session.pausedAt.ifEmpty { iso(wallClockMs()) }
            if (!shouldPersist(session)) {
                session.completion = Completion.DONE
                session.pausedAt = ""
                return@then
            }
            val eligible = canScrobble(session)
            // The listen's end is its last chance: a backed-off scrobble is sent once more without waiting.
            // Whether the completion is sent live is decided here, before the scrobble it waits for, as before.
            val emit = canEmit()
            val scrobbling = eligible && !session.scrobbled && emit
            if (scrobbling) retryWritesNow(session)
            val scrobbled = if (scrobbling) scrobble(session) else Pending.settled(false)
            scrobbled.then {
                val body = session.completionBody ?: nowPlayingBody(session.track, session).also { body ->
                    measuredFields(session, advance = true, finalized = true).forEach(body::put)
                    body.put("ended_at", endedAt)
                        .put("duration_seconds", session.durationSeconds)
                        .put("total_listened_seconds", round3(session.listenedSeconds()))
                        .put("max_contiguous_seconds", round3(session.longestSegmentSeconds()))
                        .put("finished_fully", finishedFully)
                        .put("skipped", !finishedFully)
                        .put("completion_reason", reason)
                        .put("scrobble_eligible", eligible)
                        .put("scrobbled", session.scrobbled)
                        .put("segments", session.segmentsJson())
                    session.completionBody = body
                }
                val sent = complete(session, body, emit) { outcome ->
                    session.completion = if (outcome == ListenWriteOutcome.Accepted) Completion.DONE else Completion.FAILED
                    session.pausedAt = ""
                }
                if (!sent) {
                    session.completion = Completion.DONE
                    session.pausedAt = ""
                }
            }
        }
    }

    /** `buildNowPlayingPayload` with the track named by its reference instead of its path. */
    private fun nowPlayingBody(track: ListenTrack, session: Session): JSONObject {
        val body = JSONObject()
        measuredFields(session).forEach(body::put)
        return body
            .put("playbackRef", track.playbackRef)
            .put("title", track.title)
            .put("artist", track.artist)
            .put("album", track.album)
            .put("album_artist", track.artist)
            .put("duration_seconds", round3(if (session.durationSeconds > 0) session.durationSeconds else playingDurationSeconds()))
            .put("started_at", session.startedAt)
            .put("started_at_unix", session.startedAtUnix)
            .put("track_number", track.trackNumber)
            .put(
                "request_origin",
                JSONObject().put("client_kind", "private_web").put("origin_type", "browser_tab").put("origin_id", originId),
            )
    }

    /** `buildMeasuredCompletionFields`. */
    private fun measuredFields(session: Session, advance: Boolean = false, finalized: Boolean = false): Map<String, Any> {
        if (advance) session.sequence += 1
        session.finalized = session.finalized || finalized
        return linkedMapOf(
            "measurement_version" to MEASUREMENT_VERSION,
            "device_id" to deviceId,
            "session_id" to session.sessionId,
            "sequence" to session.sequence,
            "finalized" to session.finalized,
            "measured_listened_seconds" to round3(session.measuredTotal),
            "max_measured_contiguous_seconds" to round3(session.longest),
        )
    }

    private enum class Completion { NONE, PENDING, DONE, FAILED }

    /** One now-playing or scrobble write's backoff, as the web's `session.writeRetries[effect]`. */
    private class Retry {
        var attempts = 0
        var at = 0L
        var final = false
    }

    private class Session(
        var track: ListenTrack,
        val sessionId: String,
        val startedAt: String,
        val startedAtUnix: Long,
    ) {
        var measuredTotal = 0.0
        var contiguous = 0.0
        var longest = 0.0
        var sequence = 0L
        var finalized = false
        var durationSeconds = 0.0
        val segments = mutableListOf<Pair<Double, Double>>()
        var segmentActive = false
        var segmentStart = 0.0
        /** The last known position of the open stretch. */
        var positionSeconds = 0.0
        var pausedAt = ""
        var scrobbled = false
        var scrobblePending = false
        var scrobbleRequest: Pending? = null
        var scrobbleBody: JSONObject? = null
        var nowPlayingSent = false
        var nowPlayingRequest: Pending? = null
        var completion = Completion.NONE
        var completionBody: JSONObject? = null
        var lastfmUnavailable = false
        val retries = mutableMapOf<ListenEffect, Retry>()

        /**
         * `reportedListenSegments`: the closed stretches and the open one up to its last known
         * position, which stays open, so the next report extends it.
         */
        private fun reported(): List<Pair<Double, Double>> =
            if (segmentActive && positionSeconds > segmentStart) {
                segments + (round3(segmentStart) to round3(positionSeconds))
            } else {
                segments
            }

        fun listenedSeconds() = reported().sumOf { (start, end) -> max(0.0, end - start) }

        fun longestSegmentSeconds() = reported().maxOfOrNull { (start, end) -> max(0.0, end - start) } ?: 0.0

        fun segmentsJson() = JSONArray().also { array ->
            reported().forEach { (start, end) -> array.put(JSONObject().put("start_seconds", start).put("end_seconds", end)) }
        }
    }

    /** A write's outcome that later steps wait for, as the web awaits the write's promise. */
    private class Pending {
        private var outcome: Boolean? = null
        private val waiters = mutableListOf<(Boolean) -> Unit>()

        fun then(action: (Boolean) -> Unit) {
            val settled = outcome
            if (settled == null) waiters += action else action(settled)
        }

        fun settle(value: Boolean) {
            outcome = value
            waiters.toList().also { waiters.clear() }.forEach { it(value) }
        }

        companion object {
            fun settled(value: Boolean) = Pending().also { it.outcome = value }

            fun all(vararg pending: Pending?): Pending {
                val waiting = pending.filterNotNull()
                val combined = Pending()
                var left = waiting.size
                if (left == 0) return settled(true)
                waiting.forEach { it.then { if (--left == 0) combined.settle(true) } }
                return combined
            }
        }
    }

    companion object {
        const val MEASUREMENT_VERSION = "rendered-pcm-v1"
        private const val MIN_RECORDED_LISTEN_SECONDS = 10.0
        /** How far short of its duration a track's heard audio may fall and still have been heard to the end. */
        private const val HEARD_TO_END_TOLERANCE_SECONDS = 0.25
        /** Last.fm never scrobbles a track this short, however much of it was heard. */
        private const val MAX_UNSCROBBLABLE_DURATION_SECONDS = 30.0
        /** Last.fm counts a listen after half the track or four minutes, whichever comes first. */
        private const val MAX_SCROBBLE_THRESHOLD_SECONDS = 240.0
        private const val RETRY_BASE_MS = 5_000L
        private const val RETRY_MAX_MS = 300_000L
        private val ISO = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'").withZone(ZoneOffset.UTC)

        /** `Math.round(value * 1000) / 1000`. */
        fun round3(value: Double): Double = Math.round(value * 1000) / 1000.0

        /** `Date.prototype.toISOString`. */
        fun iso(epochMs: Long): String = ISO.format(Instant.ofEpochMilli(epochMs))
    }
}
