package org.albumhaven.shell.playback

import androidx.media3.common.Player
import org.junit.Assert.assertEquals
import org.junit.Test

// Owner, 2026-12-03 ("Try re-posting"): One UI drops a paused card about a minute after the pause,
// Spotify's too. While paused, the app re-posts its own truthful notification so the card stays, as
// Paused with Play; it stops after a long limit, on a swipe or Stop, or when another player takes over.
class PausedCardRefreshTest {
    private class FakeTimer : RefreshTimer {
        var pending: (() -> Unit)? = null
        var delayMs = 0L
        var scheduled = 0

        override fun schedule(delayMs: Long, tick: () -> Unit) {
            check(pending == null) { "one timer at a time" }
            this.delayMs = delayMs
            pending = tick
            scheduled += 1
        }

        override fun cancel() {
            pending = null
        }

        fun fire(clock: Clock) {
            val tick = checkNotNull(pending) { "nothing scheduled" }
            clock.now += delayMs
            pending = null
            tick()
        }
    }

    private class Clock {
        var now = 1_000L
    }

    private val timer = FakeTimer()
    private val clock = Clock()
    private var refreshes = 0
    private var otherPlayerActive = false
    private val refresh = PausedCardRefresh(
        timer,
        clock = { clock.now },
        otherPlayerActive = { otherPlayerActive },
        refresh = { refreshes += 1 },
        intervalMs = 40_000L,
        limitMs = 8 * 60 * 60 * 1000L,
    )

    private fun paused() = refresh.onPlayerState(Player.STATE_READY, playWhenReady = false)
    private fun playing() = refresh.onPlayerState(Player.STATE_READY, playWhenReady = true)

    @Test
    fun aPausedQueueRePostsItsCardEveryIntervalOnOneTimer() {
        paused()
        assertEquals(40_000L, timer.delayMs)
        repeat(5) { timer.fire(clock) }
        assertEquals(5, refreshes)
        // A repeated paused report (a metadata or position change) neither restarts nor doubles the timer.
        paused()
        paused()
        assertEquals(6, timer.scheduled)
    }

    @Test
    fun playingBufferingStoppingEndingOrFailingCancelsTheRefresh() {
        for (state in listOf(Player.STATE_IDLE, Player.STATE_ENDED, Player.STATE_BUFFERING)) {
            paused()
            refresh.onPlayerState(state, playWhenReady = false)
            assertEquals("$state cancels", null, timer.pending)
        }
        paused()
        playing()
        assertEquals("playing cancels: Media3 keeps a playing card itself", null, timer.pending)
        assertEquals(0, refreshes)
    }

    @Test
    fun itStopsAfterTheLimitAndStartsAfreshOnlyAfterTheNextPause() {
        paused()
        while (timer.pending != null) timer.fire(clock)
        assertEquals("8 h at 40 s", 8 * 60 * 60 / 40 - 1, refreshes)
        paused()
        assertEquals("still the same pause", null, timer.pending)
        playing()
        paused()
        timer.fire(clock)
        assertEquals(8 * 60 * 60 / 40, refreshes)
    }

    @Test
    fun anotherPlayerTakingOverEndsTheRefreshUntilThisOnePlaysAgain() {
        paused()
        refresh.otherPlayerTookOver()
        assertEquals(null, timer.pending)
        paused()
        assertEquals("the pause the focus loss caused does not restart it", null, timer.pending)
        playing()
        paused()
        timer.fire(clock)
        assertEquals(1, refreshes)
    }

    @Test
    fun anotherAppPlayingAtATickEndsTheRefreshWithoutRePosting() {
        paused()
        timer.fire(clock)
        otherPlayerActive = true
        timer.fire(clock)
        assertEquals(1, refreshes)
        assertEquals(null, timer.pending)
    }

    @Test
    fun releasingCancelsThePendingTick() {
        paused()
        refresh.release()
        assertEquals(null, timer.pending)
        paused()
        assertEquals("a released refresh never schedules again", null, timer.pending)
    }
}
