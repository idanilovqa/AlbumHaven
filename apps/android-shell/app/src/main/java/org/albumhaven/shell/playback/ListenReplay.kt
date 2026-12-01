package org.albumhaven.shell.playback

import org.json.JSONObject

/** Blocking `POST /playback/session/complete` of one kept listen, with the session's cookies and no claim. */
fun interface ListenReplayApi {
    fun replay(body: JSONObject): ListenEffectResult
}

/** What a replay's answer means for its record. */
sealed interface ReplayOutcome {
    /** The server has the listen: the record goes. */
    data object Accepted : ReplayOutcome

    /** The record belongs to another account or library: kept, and skipped until the known owner changes. */
    data object OwnerMismatch : ReplayOutcome

    /** No answer, 429 or 5xx: sent again after a backoff, or after [retryAfterMs]. */
    data class Transient(val retryAfterMs: Long?) : ReplayOutcome

    /** Any other answer: kept as failed, never replayed automatically. */
    data object Refused : ReplayOutcome

    companion object {
        const val OWNER_MISMATCH_ERROR = "listen_owner_mismatch"

        fun of(result: ListenEffectResult): ReplayOutcome {
            if (result is ListenEffectResult.Answered && result.status == 403 && result.data.optString("error") == OWNER_MISMATCH_ERROR) {
                return OwnerMismatch
            }
            return when (val outcome = ListenWriteOutcome.of(result)) {
                ListenWriteOutcome.Accepted -> Accepted
                is ListenWriteOutcome.Transient -> Transient(outcome.retryAfterMs)
                else -> Refused
            }
        }
    }
}

/**
 * Replays the [outbox]'s listens of the owner [origin] last answered with, oldest
 * `started_at_unix` first and one request at a time. Replay needs no claim: the server checks
 * the record's `listenOwner` instead, and names the track by its resume token, because the
 * payload's playback reference expires after 24 hours. Triggers: [start], a newly seen owner,
 * [retryNow] (the network came back, or a live listen write was accepted) and a 30 s timer
 * ([nextDeadlineMs], [tick]) that runs only while records wait. Not thread-safe: the playback
 * thread owns it, and [send] calls its `done` back on that thread.
 */
class ListenReplay(
    private val outbox: ListenOutbox,
    private val origin: String,
    private val send: (body: JSONObject, done: (ListenEffectResult) -> Unit) -> Unit,
    private val clock: () -> Long,
    private val jitter: () -> Double = Math::random,
) {
    /**
     * The owner token new records are stamped with; null until this origin has answered one. Read
     * from the outbox on use, so building a controller on the main thread reads no files.
     */
    val owner: String? get() = outbox.knownOwner(origin)

    private var inFlight = false
    private var attempts = 0
    private var retryAtMs = 0L
    private var timerAtMs: Long? = null

    /** Records the server said belong to another owner, skipped while [owner] stays the same. */
    private val mismatched = mutableSetOf<String>()

    /** Whether a kept listen of the current owner waits for the server, including one being sent. */
    val hasWaiting: Boolean get() = next() != null

    fun start() = trigger()

    /** `GET /playback/state` answered [value]; a different owner may make other records sendable. */
    fun ownerSeen(value: String) {
        if (value == owner) return
        outbox.ownerSeen(origin, value)
        mismatched.clear()
        trigger()
    }

    /** The server is reachable again: a backoff is cut short. */
    fun retryNow() {
        attempts = 0
        trigger()
    }

    /** When the backoff or the 30 s timer next sends a waiting record; null while none waits or one is in flight. */
    fun nextDeadlineMs(): Long? {
        if (inFlight || next() == null) return null
        if (attempts > 0) return retryAtMs
        return timerAtMs ?: (clock() + TIMER_MS).also { timerAtMs = it }
    }

    fun tick() {
        val due = nextDeadlineMs() ?: return
        if (clock() >= due) trigger()
    }

    private fun trigger() {
        timerAtMs = null
        if (inFlight || (attempts > 0 && clock() < retryAtMs)) return
        val record = next() ?: return
        inFlight = true
        send(body(record)) { result ->
            inFlight = false
            settle(record, ReplayOutcome.of(result))
        }
    }

    private fun settle(record: ListenRecord, outcome: ReplayOutcome) {
        when (outcome) {
            ReplayOutcome.Accepted -> outbox.accepted(record.key, record.sequence)
            ReplayOutcome.OwnerMismatch -> mismatched += record.key
            ReplayOutcome.Refused -> outbox.markFailed(record.key, record.sequence)
            is ReplayOutcome.Transient -> {
                attempts += 1
                val backoff = RETRY_BASE_MS.toDouble() * (1L shl minOf(attempts - 1, 16))
                retryAtMs = clock() + (outcome.retryAfterMs ?: minOf(RETRY_MAX_MS, Math.round(backoff * (0.8 + 0.4 * jitter()))))
                return
            }
        }
        attempts = 0
        trigger()
    }

    // The playback loop asks for the next deadline on every pass, so the oldest sendable record is
    // looked up again only after the outbox or the skipped records changed.
    private var nextRevision = -1L
    private var nextSkipped = -1
    private var nextRecord: ListenRecord? = null

    private fun next(): ListenRecord? {
        val revision = outbox.revision
        if (revision != nextRevision || mismatched.size != nextSkipped) {
            val current = owner
            nextRecord = if (current == null) null else outbox.records()
                .filter { it.owner == current && !it.failed && it.key !in mismatched }
                .minWithOrNull(compareBy<ListenRecord>({ it.startedAtUnix }, { it.key }))
            nextRevision = revision
            nextSkipped = mismatched.size
        }
        return nextRecord
    }

    private fun body(record: ListenRecord) = JSONObject(record.payload.toString()).apply {
        remove("clientId")
        remove("claimToken")
        record.resumeToken?.let { token ->
            remove("playbackRef")
            put("resumeToken", token)
        }
        put("replay", true)
        put("listenOwner", record.owner)
    }

    private companion object {
        const val TIMER_MS = 30_000L
        const val RETRY_BASE_MS = 5_000L
        const val RETRY_MAX_MS = 300_000L
    }
}
