package org.albumhaven.shell.playback

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ListenReplayTest {
    private val origin = "https://music.example.test"
    private val older = "00000000-0000-4000-8000-000000000001"
    private val newer = "00000000-0000-4000-8000-000000000002"

    private var now = 0L
    private val outbox = ListenOutbox(MemoryOutboxStorage())

    /** Replays held until the test answers them, as the network would. */
    private val sent = mutableListOf<JSONObject>()
    private val answers = ArrayDeque<(ListenEffectResult) -> Unit>()
    private val replay = ListenReplay(
        outbox = outbox,
        origin = origin,
        send = { body, done ->
            sent += body
            answers += done
        },
        clock = { now },
        jitter = { 0.5 },
    )

    private fun answer(result: ListenEffectResult) = answers.removeFirst()(result)

    private val ok = ListenEffectResult.Answered(200, JSONObject().put("ok", true))
    private val mismatch = ListenEffectResult.Answered(403, JSONObject().put("ok", false).put("error", "listen_owner_mismatch"))

    @Test
    fun replaysOldestFirstOneAtATimeByResumeTokenWithoutAClaim() {
        outbox.keep(completionBody(newer, 4, startedAtUnix = 2_000), "rt1.newer", "owner-1")
        outbox.keep(completionBody(older, 2, startedAtUnix = 1_000), null, "owner-1")
        replay.ownerSeen("owner-1")

        assertEquals(1, sent.size)
        val first = sent.single()
        assertEquals(older, first.getString("session_id"))
        assertEquals(true, first.get("replay"))
        assertEquals("owner-1", first.getString("listenOwner"))
        // Without a resume token the track is still named by its reference.
        assertEquals("ref-a.sig", first.getString("playbackRef"))
        assertFalse(first.has("clientId") || first.has("claimToken"))

        // Nothing more is sent while one replay is in flight.
        replay.retryNow()
        assertEquals(1, sent.size)

        answer(ok)
        assertEquals(2, sent.size)
        val second = sent[1]
        assertEquals(newer, second.getString("session_id"))
        assertEquals("rt1.newer", second.getString("resumeToken"))
        assertFalse(second.has("playbackRef"))
        assertFalse(second.has("clientId") || second.has("claimToken"))
        assertEquals(listOf("$TEST_DEVICE_ID:$newer"), outbox.records().map { it.key })

        answer(ok)
        assertTrue(outbox.records().isEmpty())
        assertNull(replay.nextDeadlineMs())
    }

    @Test
    fun anOwnerMismatchKeepsTheRecordAndSkipsItUntilTheOwnerChanges() {
        outbox.keep(completionBody(older, 1, startedAtUnix = 1_000), null, "owner-1")
        outbox.keep(completionBody(newer, 1, startedAtUnix = 2_000), null, "owner-1")
        replay.ownerSeen("owner-1")
        answer(mismatch)
        // The next record is tried; the mismatched one stays.
        assertEquals(newer, sent[1].getString("session_id"))
        answer(ok)
        assertEquals(listOf("$TEST_DEVICE_ID:$older"), outbox.records().map { it.key })
        replay.retryNow()
        now += 60_000
        replay.tick()
        assertEquals(2, sent.size)
        assertNull(replay.nextDeadlineMs())

        // Another account, then this one again: the record is tried once more.
        replay.ownerSeen("owner-2")
        replay.ownerSeen("owner-1")
        assertEquals(3, sent.size)
        assertEquals(older, sent[2].getString("session_id"))
    }

    @Test
    fun anUnansweredReplayBacksOffAndHonoursRetryAfter() {
        outbox.keep(completionBody(older, 1), null, "owner-1")
        replay.ownerSeen("owner-1")
        answer(ListenEffectResult.Unreachable)
        assertEquals(5_000L, replay.nextDeadlineMs())
        now = 4_999
        replay.tick()
        assertEquals(1, sent.size)
        now = 5_000
        replay.tick()
        assertEquals(2, sent.size)

        answer(ListenEffectResult.Answered(503, JSONObject()))
        // Doubled: 10 s from now.
        assertEquals(15_000L, replay.nextDeadlineMs())
        now = 15_000
        replay.tick()
        answer(ListenEffectResult.Answered(429, JSONObject(), retryAfterMs = 42_000))
        assertEquals(57_000L, replay.nextDeadlineMs())
        assertEquals(1, outbox.records().size)

        // The network coming back sends it at once.
        replay.retryNow()
        assertEquals(4, sent.size)
        answer(ok)
        assertTrue(outbox.records().isEmpty())
    }

    @Test
    fun anyOtherAnswerMarksTheRecordFailedAndNeverReplaysItAgain() {
        outbox.keep(completionBody(older, 1, startedAtUnix = 1_000), null, "owner-1")
        outbox.keep(completionBody(newer, 1, startedAtUnix = 2_000), null, "owner-1")
        replay.ownerSeen("owner-1")
        answer(ListenEffectResult.Answered(400, JSONObject().put("ok", false).put("error", "invalid_playback_ref")))
        assertEquals(newer, sent[1].getString("session_id"))
        answer(ok)

        val kept = outbox.records().single()
        assertEquals("$TEST_DEVICE_ID:$older", kept.key)
        assertTrue(kept.failed)
        replay.retryNow()
        replay.ownerSeen("owner-2")
        replay.ownerSeen("owner-1")
        assertEquals(2, sent.size)
        assertNull(replay.nextDeadlineMs())
    }

    @Test
    fun recordsOfAnotherOwnerWaitUntilThatOwnerIsCurrent() {
        outbox.keep(completionBody(older, 1), null, "owner-2")
        replay.ownerSeen("owner-1")
        replay.retryNow()
        assertTrue(sent.isEmpty())
        assertNull(replay.nextDeadlineMs())
        assertEquals(1, outbox.records().size)

        replay.ownerSeen("owner-2")
        assertEquals("owner-2", sent.single().getString("listenOwner"))
    }

    @Test
    fun nothingIsSentBeforeAnOwnerIsKnown() {
        outbox.keep(completionBody(older, 1), null, "owner-1")
        replay.start()
        assertTrue(sent.isEmpty())
        assertNull(replay.nextDeadlineMs())
    }

    @Test
    fun startReplaysOnceTheOwnerIsKnownFromAnEarlierRun() {
        outbox.ownerSeen(origin, "owner-1")
        outbox.keep(completionBody(older, 1), null, "owner-1")
        val restarted = ListenReplay(outbox, origin, { body, _ -> sent += body }, { now })
        restarted.start()
        assertEquals(1, sent.size)
    }

    @Test
    fun theThirtySecondTimerRunsOnlyWhileRecordsWait() {
        replay.ownerSeen("owner-1")
        assertNull(replay.nextDeadlineMs())

        // A record stored while the replay is idle, as a listen kept without a claim.
        now = 1_000
        outbox.keep(completionBody(older, 1), null, "owner-1")
        assertEquals(31_000L, replay.nextDeadlineMs())
        now = 30_999
        replay.tick()
        assertTrue(sent.isEmpty())
        now = 31_000
        replay.tick()
        assertEquals(1, sent.size)
        // No timer while the replay is in flight.
        assertNull(replay.nextDeadlineMs())
        answer(ok)
        assertNull(replay.nextDeadlineMs())
    }
}
