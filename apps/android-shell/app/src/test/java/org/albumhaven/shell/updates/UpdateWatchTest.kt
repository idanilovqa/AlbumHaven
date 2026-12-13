package org.albumhaven.shell.updates

import org.albumhaven.shell.updates.UpdateWatch.Next
import org.junit.Assert.assertEquals
import org.junit.Test

class UpdateWatchTest {
    private val watch = UpdateWatch(fromVersionCode = 41, sessionId = 7, startedAtMs = 1_000_000)

    @Test
    fun theNewVersionFollowsUpWheneverItRuns() {
        assertEquals(Next.FollowUp, watch.next(versionCode = 42, nowMs = watch.startedAtMs))
        assertEquals(Next.FollowUp, watch.next(versionCode = 42, nowMs = watch.startedAtMs + UpdateWatch.WATCH_MS * 10))
    }

    @Test
    fun theOldVersionChecksBrisklyWhileTheUserIsLikelyConfirmingThenSlowly() {
        assertEquals(Next.CheckAfter(UpdateWatch.FAST_CHECK_MS), watch.next(41, watch.startedAtMs))
        assertEquals(Next.CheckAfter(UpdateWatch.FAST_CHECK_MS), watch.next(41, watch.startedAtMs + UpdateWatch.FAST_WINDOW_MS - 1))
        assertEquals(Next.CheckAfter(UpdateWatch.SLOW_CHECK_MS), watch.next(41, watch.startedAtMs + UpdateWatch.FAST_WINDOW_MS))
        assertEquals(Next.CheckAfter(UpdateWatch.SLOW_CHECK_MS), watch.next(41, watch.startedAtMs + UpdateWatch.WATCH_MS - 1))
    }

    @Test
    fun theOldVersionGivesUpAfterTheWatchOrOnAClockThatMovedBack() {
        assertEquals(Next.GiveUp, watch.next(41, watch.startedAtMs + UpdateWatch.WATCH_MS))
        assertEquals(Next.GiveUp, watch.next(41, watch.startedAtMs - 1))
    }
}
