package org.albumhaven.shell.playback

import java.util.concurrent.Executor
import java.util.concurrent.atomic.AtomicReference

/** Path-free metadata `PUT /playback/state` mirrors to other clients. */
data class ClaimTrack(
    val playbackRef: String,
    val title: String,
    val artist: String,
    val album: String,
    val artworkUrl: String?,
)

/** Where the claim's song is, so another client can take it over there. */
data class ClaimPosition(val ms: Long, val durationMs: Long)

sealed interface ClaimResponse {
    /** [scrobblingAvailable] is the answer's `scrobbling.available`; null when it does not say. */
    data class Granted(val claimToken: String, val scrobblingAvailable: Boolean? = null) : ClaimResponse

    /** Another client holds the account's playback claim (HTTP 409). */
    data object Conflict : ClaimResponse

    /** The session, CSRF token, reference or claim token was refused. */
    data class Rejected(val status: Int) : ClaimResponse

    /** No answer, or one from an overloaded server (5xx, 429); the lease may still be valid. */
    data object Unreachable : ClaimResponse
}

/** Blocking calls to the server-backed playback claim (music_app/routes/playback_control_asgi.py). */
interface PlaybackClaimApi {
    /**
     * [takeover] (`playback.claim.takeover`) replaces another client's live claim of this account
     * and library; only a fresh claim asks for it. [position] is reported for other clients.
     */
    fun acquire(
        clientId: String,
        claimToken: String?,
        track: ClaimTrack,
        takeover: Boolean = false,
        position: ClaimPosition? = null,
    ): ClaimResponse
    /** Gives the claim back; false when the server never answered, so its lease may still run. */
    fun release(clientId: String, claimToken: String): Boolean
}

enum class ClaimOutcome { GRANTED, BLOCKED, UNAVAILABLE }

sealed interface ClaimEvent {
    data object Owned : ClaimEvent
    data object Released : ClaimEvent
    data object Blocked : ClaimEvent
    data object Lost : ClaimEvent
}

/**
 * Acquires, heartbeats every ten seconds, and releases the native client's claim.
 * Every method runs on the playback thread; HTTP runs on [io] and its answers return
 * through [post]. The token stays in memory only.
 */
class PlaybackClaimOwner(
    private val api: PlaybackClaimApi,
    private val clientId: String,
    private val io: Executor,
    private val post: (Runnable) -> Unit,
    private val clock: () -> Long,
    private val events: (ClaimEvent) -> Unit,
    /** Varies each retry's wait (see [OfflineRetry]); a value in [0, 1). */
    private val random: () -> Double = Math::random,
    /** Where the playing song is now, sent with every acquire and renewal; null when unknown. */
    private val position: () -> ClaimPosition? = { null },
) {
    private var token: String? = null
    private var track: ClaimTrack? = null

    /** The pending acquire replaces another client's claim: a Play press while that client plays. */
    private var takeover = false

    /** A start the server did not answer plays on what it has while it asks again: no network is no reason to wait. */
    private var withoutServer = false
    private var epoch = 0L
    var acquiring = false
        private set
    private var renewing = false
    private var nextRenewMs = 0L

    /** Requests in a row nobody answered; each retry waits longer (see [OfflineRetry]). */
    private var unanswered = 0

    /** When [confirm] last asked: a request sent before it and lost is sent again at once, not after its wait. */
    private var confirmAskedMs = Long.MIN_VALUE

    /** Until when the held claim, or a start without the server, may sound: until the server says another plays. */
    private var soundUntilMs = 0L

    /** When an acquire nobody answered is sent again; null while none waits. */
    private var acquireRetryAtMs: Long? = null

    /** A token whose give-back the server never answered: its lease may still run there, so the next acquire renews it. */
    private var unansweredRelease: String? = null

    /** The token given back last: Play here on another device can still ask the phone that just paused. */
    private var releasedToken: String? = null
    private val waiters = mutableListOf<(ClaimOutcome) -> Unit>()

    /** Told when a start the server did not answer may sound: the owner then starts what it has buffered. */
    var onStartedWithoutServer: () -> Unit = {}

    // Set by [close]; a grant answered after it is given back by its own request.
    @Volatile private var closed = false

    /** A granted token whose answer the playback thread has not read yet. */
    private val unreadGrant = AtomicReference<String?>(null)

    val owned: Boolean get() = token != null

    /**
     * Sound needs the claim, or a start the server could not be asked about. A phone that died blocks nobody:
     * a press elsewhere asks it and starts when it says nothing. [clock] counts deep sleep too.
     */
    fun maySound(): Boolean = (token != null || withoutServer) && clock() < soundUntilMs

    /** Whether the held claim's latest answer says listens can reach Last.fm; null when unknown. */
    var scrobblingAvailable: Boolean? = null
        private set

    /** The held claim token, for the owner's own listen writes only; never leaves native memory. */
    val heldToken: String? get() = token

    /**
     * Answers once whether this client owns playback: at once when the claim is held or none is
     * being requested, otherwise when the pending acquisition settles.
     */
    fun awaitOwnership(onResult: (ClaimOutcome) -> Unit) {
        when {
            token != null -> onResult(ClaimOutcome.GRANTED)
            acquiring -> waiters += onResult
            else -> onResult(ClaimOutcome.UNAVAILABLE)
        }
    }

    /** Requests ownership for [claimTrack]; [onResult] runs once on the playback thread. */
    fun acquire(claimTrack: ClaimTrack, onResult: (ClaimOutcome) -> Unit) = acquire(claimTrack, false, onResult)

    /** As [acquire]; with [takeOver] the claim replaces another client's live one. */
    fun acquire(claimTrack: ClaimTrack, takeOver: Boolean, onResult: (ClaimOutcome) -> Unit) {
        track = claimTrack
        releasedToken = null
        if (token != null) {
            onResult(ClaimOutcome.GRANTED)
            return
        }
        waiters += onResult
        if (takeOver) takeover = true
        if (acquiring) return
        acquiring = true
        sendAcquire(claimTrack)
    }

    private fun sendAcquire(claimTrack: ClaimTrack) {
        val requestEpoch = epoch
        val sentMs = clock()
        val takingOver = takeover
        // A takeover asks for a fresh claim; a token whose give-back went unanswered is no better.
        val offered = unansweredRelease.also { unansweredRelease = null }.takeUnless { takingOver }
        val at = position()
        io.execute {
            var response = call { api.acquire(clientId, offered, claimTrack, takingOver, at) }
            // A refused token was taken over or its claim already ended; only an anonymous acquire says which.
            if (offered != null && (response is ClaimResponse.Conflict || response is ClaimResponse.Rejected)) {
                response = call { api.acquire(clientId, null, claimTrack, false, at) }
            }
            if (response is ClaimResponse.Granted) {
                unreadGrant.set(response.claimToken)
                // A closed owner never reads the answer, so the grant goes back from here.
                if (closed) unreadGrant.getAndSet(null)?.let(::giveBack)
            }
            post(Runnable { acquired(requestEpoch, sentMs, response, offered) })
        }
    }

    /**
     * Play here on another device asked this one: the token to answer with, after
     * which this client no longer owns playback and gives nothing back, so no save of it lands later.
     * If nobody took over, its next acquire is a new claim, which voids that answer: it never sounds
     * beside a taker still on its way. Asked again, it answers with that token. Null when it holds none.
     */
    fun handOver(): String? {
        val held = token
        if (held == null) return releasedToken
        drop()
        unansweredRelease = null
        releasedToken = held
        events(ClaimEvent.Lost)
        return held
    }

    /**
     * After an outage the owner asks the server before it sounds or fetches more: a held claim renews
     * now, and an acquire nobody answered is sent again now. [onResult] runs once the server answers,
     * with [ClaimOutcome.GRANTED] only if the claim is still this client's; no answer keeps it waiting
     * for the next retry. With no claim held or asked for, it answers [ClaimOutcome.UNAVAILABLE] at once.
     */
    fun confirm(onResult: (ClaimOutcome) -> Unit) {
        if (token == null && !acquiring) return onResult(ClaimOutcome.UNAVAILABLE)
        waiters += onResult
        unanswered = 0
        confirmAskedMs = clock()
        if (token != null) nextRenewMs = minOf(nextRenewMs, clock())
        else acquireRetryAtMs?.let { acquireRetryAtMs = minOf(it, clock()) }
    }

    /** The claim mirrors [claimTrack] at once. */
    fun updateTrack(claimTrack: ClaimTrack) {
        track = claimTrack
        publishNow()
    }

    /**
     * The song or its place changed: the claim says so now, not up to ten seconds later, so a device
     * that takes over without this one's answer starts there. One renewal is in flight at a time.
     */
    fun publishNow() {
        if (token != null) nextRenewMs = minOf(nextRenewMs, clock())
    }

    /**
     * Heartbeats a held claim every ten seconds, and retries a renewal the server did not answer
     * after two seconds, then longer (see [OfflineRetry]). Losing the network gives nothing up: the
     * claim outlives its lease, whose token the server renews until another device claims, so only a
     * refusal gives it up.
     */
    fun tick() {
        val now = clock()
        acquireRetryAtMs?.let { at ->
            if (now < at) return
            acquireRetryAtMs = null
            sendAcquire(track ?: return)
            return
        }
        val held = token ?: return
        if (renewing || now < nextRenewMs) return
        val claimTrack = track ?: return
        renewing = true
        nextRenewMs = now + HEARTBEAT_MS
        val requestEpoch = epoch
        val at = position()
        io.execute {
            val response = call { api.acquire(clientId, held, claimTrack, false, at) }
            post(Runnable { renewed(requestEpoch, now, response) })
        }
    }

    /** When [tick] next has work: a held claim's next heartbeat or retry, or an unanswered acquire's retry; none while one is in flight. */
    fun nextDeadlineMs(): Long? = when {
        token == null -> acquireRetryAtMs
        // The renewal's answer wakes the playback thread.
        renewing -> null
        else -> nextRenewMs
    }

    /** Gives the claim back now; an expired claim needs no answer. The owner calls it once listen writes drain. */
    fun release() {
        val held = token
        if (held != null) releasedToken = held
        val wasActive = held != null || acquiring
        drop()
        if (held != null) {
            io.execute {
                if (!giveBack(held)) post(Runnable { if (token == null && !acquiring && !closed) unansweredRelease = held })
            }
        }
        if (wasActive) events(ClaimEvent.Released)
    }

    /**
     * Releases the claim for good, as its retired owner stops: a grant still on its way back is
     * given back by whichever of this and its own request sees the other last.
     */
    fun close() {
        closed = true
        release()
        unreadGrant.getAndSet(null)?.let { token -> io.execute { giveBack(token) } }
    }

    /**
     * A request that cannot even be built, such as one whose cookie OkHttp refuses, is refused: unlike
     * a lost one, sending it again cannot help.
     */
    private inline fun call(request: () -> ClaimResponse): ClaimResponse = try {
        request()
    } catch (_: RuntimeException) {
        ClaimResponse.Rejected(0)
    }

    private fun giveBack(token: String): Boolean = try {
        api.release(clientId, token)
    } catch (_: RuntimeException) {
        // The server lease expires on its own.
        false
    }

    private fun drop() {
        epoch += 1
        token = null
        withoutServer = false
        scrobblingAvailable = null
        acquiring = false
        takeover = false
        acquireRetryAtMs = null
        renewing = false
        unanswered = 0
        settle(ClaimOutcome.UNAVAILABLE)
    }

    private fun acquired(requestEpoch: Long, sentMs: Long, response: ClaimResponse, offered: String?) {
        // A grant [close] already gave back is not this owner's any more.
        if (response is ClaimResponse.Granted && !unreadGrant.compareAndSet(response.claimToken, null)) return
        if (requestEpoch != epoch) {
            // Released while the acquisition was in flight: give the orphan back at once.
            if (response is ClaimResponse.Granted) io.execute { giveBack(response.claimToken) }
            return
        }
        acquiring = false
        // An unanswered takeover is sent again as one; any answer settles it.
        if (response != ClaimResponse.Unreachable) {
            takeover = false
            unanswered = 0
        }
        val played = withoutServer
        if (response != ClaimResponse.Unreachable) withoutServer = false
        when (response) {
            is ClaimResponse.Granted -> {
                token = response.claimToken
                scrobblingAvailable = response.scrobblingAvailable
                nextRenewMs = sentMs + HEARTBEAT_MS
                soundUntilMs = sentMs + SOUND_WITHOUT_SERVER_MS
                events(ClaimEvent.Owned)
                settle(ClaimOutcome.GRANTED)
            }
            ClaimResponse.Conflict -> {
                // Played without the server while another device took over: it stops, as a lost claim does.
                events(if (played) ClaimEvent.Lost else ClaimEvent.Blocked)
                settle(ClaimOutcome.BLOCKED)
            }
            is ClaimResponse.Rejected -> {
                if (played) events(ClaimEvent.Lost)
                settle(ClaimOutcome.UNAVAILABLE)
            }
            ClaimResponse.Unreachable -> {
                // No answer is neither a refusal nor a grant: the play sounds at once on what it has and asks
                // again until answered, the offered token its best credential.
                if (offered != null) unansweredRelease = offered
                acquiring = true
                acquireRetryAtMs = retryAtMs(sentMs)
                if (!withoutServer) {
                    withoutServer = true
                    soundUntilMs = sentMs + SOUND_WITHOUT_SERVER_MS
                    onStartedWithoutServer()
                }
            }
        }
    }

    private fun renewed(requestEpoch: Long, sentMs: Long, response: ClaimResponse) {
        if (requestEpoch != epoch) return
        renewing = false
        if (response != ClaimResponse.Unreachable) unanswered = 0
        when (response) {
            is ClaimResponse.Granted -> {
                token = response.claimToken
                scrobblingAvailable = response.scrobblingAvailable
                soundUntilMs = sentMs + SOUND_WITHOUT_SERVER_MS
                // An owner waiting to sound again after an outage may now.
                settle(ClaimOutcome.GRANTED)
            }
            // The server no longer recognizes this claim: another client owns playback now.
            ClaimResponse.Conflict, is ClaimResponse.Rejected -> {
                drop()
                events(ClaimEvent.Lost)
            }
            // No answer is not a refusal, however long it lasts: retried two seconds after it was sent, then
            // longer. That also holds back a publishNow: a dead network is not asked in a tight loop.
            ClaimResponse.Unreachable -> nextRenewMs = retryAtMs(sentMs)
        }
    }

    /** When to send again a request sent at [sentMs] that nobody answered. */
    private fun retryAtMs(sentMs: Long): Long =
        if (sentMs < confirmAskedMs) clock() else sentMs + OfflineRetry.claimDelayMs(++unanswered, random)

    private fun settle(outcome: ClaimOutcome) {
        val pending = waiters.toList()
        waiters.clear()
        pending.forEach { it(outcome) }
    }

    companion object {
        const val HEARTBEAT_MS = 10_000L

        /** The server's thirty-second lease, counted from when the request left this device. */
        const val LEASE_MS = 30_000L

        /** How long the claim, or a start without the server, may sound with no answer: until another device plays. */
        const val SOUND_WITHOUT_SERVER_MS = 24L * 60 * 60 * 1000
    }
}
