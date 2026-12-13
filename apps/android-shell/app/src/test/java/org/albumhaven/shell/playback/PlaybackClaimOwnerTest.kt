package org.albumhaven.shell.playback

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PlaybackClaimOwnerTest {
    private val api = FakeClaimApi()
    private val io = ArrayDeque<Runnable>()
    private val posted = ArrayDeque<Runnable>()
    private val events = mutableListOf<ClaimEvent>()
    private var now = 0L
    // The middle of the jitter range: every retry waits exactly its scheduled time.
    private val owner = PlaybackClaimOwner(api, TEST_CLIENT_ID, io::addLast, posted::addLast, { now }, events::add, { 0.5 })
    /** The first retry of a request nobody answered (see [OfflineRetry]); later ones wait longer. */
    private val firstRetryMs = OfflineRetry.claimDelayMs(1) { 0.5 }
    private val track = ClaimTrack("opaque-ref", "Signal A", "Android Acceptance", "Playback Ownership", null)

    private fun drain() {
        while (io.isNotEmpty() || posted.isNotEmpty()) {
            io.removeFirstOrNull()?.run()
            posted.removeFirstOrNull()?.run()
        }
    }

    @Test
    fun aHeldClaimIsDueAtItsNextHeartbeat() {
        assertNull(owner.nextDeadlineMs())
        owner.acquire(track) {}
        drain()
        assertEquals(PlaybackClaimOwner.HEARTBEAT_MS, owner.nextDeadlineMs())

        now = PlaybackClaimOwner.HEARTBEAT_MS
        owner.tick()
        // The heartbeat is in flight; its answer decides what is due next.
        assertNull(owner.nextDeadlineMs())
        drain()
        assertEquals(2 * PlaybackClaimOwner.HEARTBEAT_MS, owner.nextDeadlineMs())
    }

    // playback.claim.takeover: Play while another device plays moves its song here.
    @Test
    fun aTakeoverAcquireAsksOnceToReplaceTheOtherClaimAndEveryRequestReportsWhereTheSongIs() {
        var heard: ClaimPosition? = ClaimPosition(61_000, 300_000)
        val reporting = PlaybackClaimOwner(api, TEST_CLIENT_ID, io::addLast, posted::addLast, { now }, events::add, { 0.5 }) { heard }
        val outcomes = mutableListOf<ClaimOutcome>()
        reporting.acquire(track, true, outcomes::add)
        drain()
        assertEquals(listOf(ClaimOutcome.GRANTED), outcomes)
        assertEquals(listOf(true), api.takeovers)
        assertEquals(listOf<ClaimPosition?>(ClaimPosition(61_000, 300_000)), api.positions)

        heard = ClaimPosition(71_000, 300_000)
        now = PlaybackClaimOwner.HEARTBEAT_MS
        reporting.tick()
        drain()
        assertEquals("a renewal never takes over again", listOf(true, false), api.takeovers)
        assertEquals(ClaimPosition(71_000, 300_000), api.positions.last())
    }

    // A takeover after a seek or a skip got the place of up to ten seconds before.
    @Test
    fun aSeekOrASkipIsPublishedAtOnceOneRenewalAtATime() {
        owner.acquire(track) {}
        drain()
        now = 1_000
        owner.publishNow()
        assertEquals(1_000L, owner.nextDeadlineMs())
        owner.tick()
        assertNull("one in flight", owner.nextDeadlineMs())
        now = 1_100
        owner.updateTrack(track.copy(playbackRef = "next-ref"))
        drain()
        assertEquals("then the newest", 1_100L, owner.nextDeadlineMs())
    }

    // The phone that just paused still answers Play here on another device.
    @Test
    fun handOverNamesTheHeldTokenOrTheOneJustGivenBack() {
        owner.acquire(track) {}
        drain()
        val held = owner.heldToken
        owner.release()
        drain()
        assertEquals("just paused", held, owner.handOver())

        owner.acquire(track) {}
        drain()
        val playing = owner.heldToken
        assertEquals("playing", playing, owner.handOver())
    }

    @Test
    fun anUnansweredTakeoverIsSentAgainAsOneAndAnAnswerSettlesIt() {
        api.acquireResponse = { ClaimResponse.Unreachable }
        owner.acquire(track, true) {}
        drain()
        api.acquireResponse = { ClaimResponse.Granted("token-taken") }
        now = firstRetryMs
        owner.tick()
        drain()
        assertEquals(listOf(true, true), api.takeovers)
        assertTrue(owner.owned)

        owner.release()
        drain()
        owner.acquire(track) {}
        drain()
        assertEquals("a later Play is an ordinary acquire", false, api.takeovers.last())
    }

    @Test
    fun concurrentRequestsShareOneAcquisition() {
        val outcomes = mutableListOf<ClaimOutcome>()
        owner.acquire(track, outcomes::add)
        owner.acquire(track, outcomes::add)
        drain()

        assertEquals(listOf("acquire:null"), api.calls)
        assertEquals(listOf(ClaimOutcome.GRANTED, ClaimOutcome.GRANTED), outcomes)
        assertTrue(owner.owned)
        assertEquals(listOf<ClaimEvent>(ClaimEvent.Owned), events)
    }

    @Test
    fun aClaimGrantedAfterReleaseIsGivenBackAtOnce() {
        val outcomes = mutableListOf<ClaimOutcome>()
        owner.acquire(track, outcomes::add)
        owner.release()
        drain()

        assertEquals(listOf("acquire:null", "release:token-1"), api.calls)
        assertEquals(listOf(ClaimOutcome.UNAVAILABLE), outcomes)
        assertFalse(owner.owned)
        assertEquals(listOf<ClaimEvent>(ClaimEvent.Released), events)
    }

    @Test
    fun heartbeatRenewsEveryTenSecondsAndRetriesAnUnansweredOne() {
        owner.acquire(track) {}
        drain()
        now = 9_999
        owner.tick()
        drain()
        assertEquals(listOf("acquire:null"), api.calls)

        api.renewResponse = { ClaimResponse.Unreachable }
        now = 10_000
        owner.tick()
        drain()
        now = 11_000
        owner.tick()
        drain()
        api.renewResponse = { ClaimResponse.Granted(it) }
        now = 12_000
        owner.tick()
        drain()

        assertEquals(listOf("acquire:null", "acquire:token-1", "acquire:token-1"), api.calls)
        now = 12_000 + PlaybackClaimOwner.LEASE_MS - 1
        owner.tick()
        assertTrue(owner.owned)
    }

    @Test
    fun aRenewalTheServerAnswersAfterTheLeaseKeepsTheClaim() {
        owner.acquire(track) {}
        drain()
        now = PlaybackClaimOwner.HEARTBEAT_MS
        owner.tick()
        // The server stalls past the lease; the renewal in flight decides, not the clock.
        now = PlaybackClaimOwner.LEASE_MS + 5_000
        owner.tick()
        assertTrue(owner.owned)
        assertNull(owner.nextDeadlineMs())

        drain()
        assertTrue(owner.owned)
        assertEquals(listOf<ClaimEvent>(ClaimEvent.Owned), events)
        assertEquals(listOf("acquire:null", "acquire:token-1"), api.calls)
    }

    @Test
    fun pastTheLeaseOneMoreRenewalIsAskedAndOnlyARefusalLosesTheClaim() {
        owner.acquire(track) {}
        drain()
        now = PlaybackClaimOwner.LEASE_MS
        owner.tick()
        drain()
        assertTrue(owner.owned)
        assertEquals(listOf("acquire:null", "acquire:token-1"), api.calls)

        // Owner decision 2026-11-15: losing the network never stops playback. With no answer the
        // claim outlives its lease, retried after two seconds, then longer; the server renews a lapsed token
        // until another device claims, and only that refusal loses it.
        api.renewResponse = { ClaimResponse.Unreachable }
        now = 2 * PlaybackClaimOwner.LEASE_MS
        owner.tick()
        drain()
        assertTrue(owner.owned)
        assertEquals(now + firstRetryMs, owner.nextDeadlineMs())
        now += firstRetryMs - 1
        owner.tick()
        drain()
        assertEquals("no renewal before the retry is due", 3, api.calls.size)
        now += 1
        owner.tick()
        drain()
        assertTrue(owner.owned)
        assertEquals(4, api.calls.size)

        api.renewResponse = { ClaimResponse.Conflict }
        // The next retry waits longer (Android 3, owner answer 3).
        now = checkNotNull(owner.nextDeadlineMs())
        owner.tick()
        drain()
        assertFalse(owner.owned)
        assertEquals(listOf(ClaimEvent.Owned, ClaimEvent.Lost), events)
    }

    @Test
    fun aReleaseTheServerNeverAnsweredHandsItsTokenToTheNextAcquire() {
        owner.acquire(track) {}
        drain()
        api.releaseAnswered = false
        owner.release()
        drain()
        assertFalse(owner.owned)

        // Its lease may still run on the server, which refuses an anonymous acquire until it ends.
        val outcomes = mutableListOf<ClaimOutcome>()
        owner.acquire(track, outcomes::add)
        drain()
        assertEquals(listOf("acquire:null", "release:token-1", "acquire:token-1"), api.calls)
        assertEquals(listOf(ClaimOutcome.GRANTED), outcomes)
        assertEquals("token-1", owner.heldToken)
    }

    @Test
    fun aHandedOverTokenTheServerRefusesFallsBackToAnAnonymousAcquire() {
        owner.acquire(track) {}
        drain()
        api.releaseAnswered = false
        owner.release()
        drain()
        api.renewResponse = { ClaimResponse.Conflict }
        val outcomes = mutableListOf<ClaimOutcome>()
        owner.acquire(track, outcomes::add)
        drain()
        assertEquals(listOf("acquire:null", "release:token-1", "acquire:token-1", "acquire:null"), api.calls)
        assertEquals(listOf(ClaimOutcome.GRANTED), outcomes)
        assertEquals("token-2", owner.heldToken)
    }

    @Test
    fun anUnansweredAcquireIsSentAgainAfterTwoSecondsThenLongerWithTheHandedOverTokenUntilTheServerAnswers() {
        owner.acquire(track) {}
        drain()
        api.releaseAnswered = false
        owner.release()
        drain()
        api.renewResponse = { ClaimResponse.Unreachable }
        val outcomes = mutableListOf<ClaimOutcome>()
        owner.acquire(track, outcomes::add)
        drain()
        // No answer is not a refusal: the request stays pending, so the player may be heard meanwhile.
        assertTrue(owner.acquiring)
        assertFalse(owner.owned)
        assertEquals(emptyList<ClaimOutcome>(), outcomes)
        assertEquals(firstRetryMs, owner.nextDeadlineMs())
        owner.tick()
        drain()
        assertEquals(3, api.calls.size)

        now = firstRetryMs
        owner.tick()
        drain()
        api.renewResponse = { ClaimResponse.Granted(it) }
        now = firstRetryMs + 4_000
        owner.tick()
        drain()
        assertEquals(
            listOf("acquire:null", "release:token-1", "acquire:token-1", "acquire:token-1", "acquire:token-1"),
            api.calls,
        )
        assertEquals(listOf(ClaimOutcome.GRANTED), outcomes)
        assertEquals("token-1", owner.heldToken)
    }

    @Test
    fun anUnansweredAcquireEndsOnlyWithAnAnswerOrARelease() {
        api.acquireResponse = { ClaimResponse.Unreachable }
        val outcomes = mutableListOf<ClaimOutcome>()
        owner.acquire(track, outcomes::add)
        drain()
        assertTrue(owner.acquiring)

        // Another device took over meanwhile: its answer is the first that counts.
        api.acquireResponse = { ClaimResponse.Conflict }
        now = firstRetryMs
        owner.tick()
        drain()
        assertEquals(listOf(ClaimOutcome.BLOCKED), outcomes)
        assertFalse(owner.acquiring)
        assertNull(owner.nextDeadlineMs())

        api.acquireResponse = { ClaimResponse.Unreachable }
        owner.acquire(track, outcomes::add)
        drain()
        owner.release()
        assertEquals(listOf(ClaimOutcome.BLOCKED, ClaimOutcome.UNAVAILABLE), outcomes)
        assertNull(owner.nextDeadlineMs())
        now = 10 * firstRetryMs
        owner.tick()
        drain()
        assertEquals(listOf("acquire:null", "acquire:null", "acquire:null"), api.calls)
    }

    @Test
    fun everyAcquireAndHeartbeatAnswerSaysAfreshWhetherListensReachLastfm() {
        assertNull(owner.scrobblingAvailable)
        api.acquireResponse = { ClaimResponse.Granted("token-1", scrobblingAvailable = false) }
        owner.acquire(track) {}
        drain()
        assertEquals(false, owner.scrobblingAvailable)

        api.renewResponse = { ClaimResponse.Granted(it, scrobblingAvailable = true) }
        now = 10_000
        owner.tick()
        drain()
        assertEquals(true, owner.scrobblingAvailable)

        // An answer that does not say is unknown, and a claim given up knows nothing.
        api.renewResponse = { ClaimResponse.Granted(it) }
        now = 20_000
        owner.tick()
        drain()
        assertNull(owner.scrobblingAvailable)
        api.renewResponse = { ClaimResponse.Granted(it, scrobblingAvailable = true) }
        now = 30_000
        owner.tick()
        drain()
        owner.release()
        assertNull(owner.scrobblingAvailable)
    }

    @Test
    fun releaseOfAnUnheldClaimSendsNothing() {
        owner.release()
        drain()

        assertTrue(api.calls.isEmpty())
        assertTrue(events.isEmpty())
    }

    // No network is no reason to wait, and no reason to stop: a dead phone blocks nobody, as a press elsewhere
    // asks it and starts when it says nothing.
    @Test
    fun aClaimMaySoundThroughAnOutageUntilTheServerSaysAnotherPlays() {
        assertFalse("nothing before the grant", owner.maySound())
        owner.acquire(track) {}
        drain()
        api.renewResponse = { ClaimResponse.Unreachable }

        now = 60L * 60 * 1000
        owner.tick()
        drain()
        assertTrue("an hour without the server, it still sounds", owner.maySound())

        api.renewResponse = { ClaimResponse.Conflict }
        now += firstRetryMs
        owner.tick()
        drain()
        assertFalse("another device plays now", owner.maySound())
        assertEquals(ClaimEvent.Lost, events.last())
    }

    @Test
    fun aStartTheServerDidNotAnswerSoundsAtOnceAndHoldsTheClaimOnceAnswered() {
        var started = 0
        owner.onStartedWithoutServer = { started += 1 }
        api.acquireResponse = { ClaimResponse.Unreachable }
        owner.acquire(track) {}
        drain()
        assertTrue("it plays on what it has", owner.maySound())
        assertEquals(1, started)

        now = firstRetryMs
        owner.tick()
        drain()
        assertEquals("told once", 1, started)
        api.acquireResponse = { ClaimResponse.Granted("token-late") }
        now = firstRetryMs + 4_000
        owner.tick()
        drain()
        assertEquals("token-late", owner.heldToken)
        assertTrue(owner.maySound())
    }

    @Test
    fun aStartTheServerDidNotAnswerStopsOnceAnotherDevicePlayedMeanwhile() {
        api.acquireResponse = { ClaimResponse.Unreachable }
        owner.acquire(track) {}
        drain()
        assertTrue(owner.maySound())

        api.acquireResponse = { ClaimResponse.Conflict }
        now = firstRetryMs
        owner.tick()
        drain()
        assertFalse(owner.maySound())
        assertEquals("it stops, as a lost claim does", ClaimEvent.Lost, events.last())
    }

    @Test
    fun aClaimGivenBackMayNotSound() {
        owner.acquire(track) {}
        drain()
        owner.release()
        assertFalse(owner.maySound())
    }

    /** Android 3 (owner answer 3, 2026-11-30): unanswered requests wait longer each time, up to thirty seconds. */
    @Test
    fun unansweredRenewalsAreRetriedAfterTwoSecondsThenLongerUpToThirty() {
        owner.acquire(track) {}
        drain()
        api.renewResponse = { ClaimResponse.Unreachable }
        now = PlaybackClaimOwner.HEARTBEAT_MS
        val retries = mutableListOf<Long>()
        repeat(8) {
            val sent = now
            owner.tick()
            drain()
            val due = checkNotNull(owner.nextDeadlineMs())
            retries += due - sent
            now = due
        }
        assertEquals(listOf(2_000L, 4_000L, 8_000L, 15_000L, 30_000L, 30_000L, 30_000L, 30_000L), retries)

        // Any answer starts the schedule over.
        api.renewResponse = { ClaimResponse.Granted(it) }
        owner.tick()
        drain()
        api.renewResponse = { ClaimResponse.Unreachable }
        now = checkNotNull(owner.nextDeadlineMs())
        owner.tick()
        drain()
        assertEquals(now + firstRetryMs, owner.nextDeadlineMs())
    }

    /**
     * Back on a socket after an outage, the owner asks before it sounds: a held claim renews at once,
     * and only the server's grant answers; no answer keeps it waiting, a refusal loses the claim.
     */
    @Test
    fun aConfirmRenewsAHeldClaimAtOnceAndAnswersOnlyWithTheServersVerdict() {
        owner.acquire(track) {}
        drain()
        api.renewResponse = { ClaimResponse.Unreachable }
        now = PlaybackClaimOwner.HEARTBEAT_MS
        owner.tick()
        drain()
        now += 500
        val outcomes = mutableListOf<ClaimOutcome>()
        owner.confirm(outcomes::add)
        assertEquals("due now, not at its retry", now, owner.nextDeadlineMs())
        owner.tick()
        drain()
        assertEquals("no answer is no verdict", emptyList<ClaimOutcome>(), outcomes)
        assertTrue(owner.owned)

        api.renewResponse = { ClaimResponse.Granted(it) }
        now = checkNotNull(owner.nextDeadlineMs())
        owner.tick()
        drain()
        assertEquals(listOf(ClaimOutcome.GRANTED), outcomes)

        api.renewResponse = { ClaimResponse.Conflict }
        owner.confirm(outcomes::add)
        owner.tick()
        drain()
        assertEquals(listOf(ClaimOutcome.GRANTED, ClaimOutcome.UNAVAILABLE), outcomes)
        assertEquals(ClaimEvent.Lost, events.last())
    }

    /** A renewal lost before the network came back is sent again as soon as it is answered, not after its wait. */
    @Test
    fun aConfirmWhileARenewalIsInFlightSendsAgainAtOnceIfThatOneIsLost() {
        owner.acquire(track) {}
        drain()
        api.renewResponse = { ClaimResponse.Unreachable }
        now = PlaybackClaimOwner.HEARTBEAT_MS
        owner.tick()
        now += 100
        owner.confirm {}
        drain()
        assertEquals(now, owner.nextDeadlineMs())
    }

    @Test
    fun aConfirmSendsAnUnansweredAcquireAgainAtOnceAndAnswersWithItsGrant() {
        api.acquireResponse = { ClaimResponse.Unreachable }
        owner.acquire(track) {}
        drain()
        assertTrue(owner.maySound())
        now = 500
        val outcomes = mutableListOf<ClaimOutcome>()
        owner.confirm(outcomes::add)
        assertEquals(500L, owner.nextDeadlineMs())

        api.acquireResponse = { ClaimResponse.Granted("token-late") }
        owner.tick()
        drain()
        assertEquals(listOf(ClaimOutcome.GRANTED), outcomes)
        assertEquals("token-late", owner.heldToken)
    }

    @Test
    fun aConfirmWithNoClaimHeldOrAskedForAnswersAtOnce() {
        val outcomes = mutableListOf<ClaimOutcome>()
        owner.confirm(outcomes::add)
        assertEquals(listOf(ClaimOutcome.UNAVAILABLE), outcomes)
        assertNull(owner.nextDeadlineMs())
    }
}
