package org.albumhaven.shell.playback

import androidx.media3.common.Player
import org.junit.Assert.assertEquals
import org.junit.Test

// Owner, 2026-12-04: One UI hides a paused media player about a minute after the pause, and
// re-posting it changes nothing. A pause shows the player until just before then, the plain
// "Paused" notification for the rest of six hours, then nothing; any play brings the player back.
class PausedCardScheduleTest {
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
    private val shown = mutableListOf<PausedCard>()
    private val schedule = PausedCardSchedule(timer, clock = { clock.now }) { shown += it }

    private fun paused() = schedule.onPlayerState(Player.STATE_READY, playWhenReady = false)
    private fun playing() = schedule.onPlayerState(Player.STATE_READY, playWhenReady = true)

    @Test
    fun aPauseShowsThePlainNotificationJustBeforeOneUiHidesThePlayerThenNothingAfterSixHours() {
        assertEquals(55_000L, PLAIN_PAUSED_AFTER_MS)
        assertEquals(6 * 60 * 60 * 1000L, PAUSED_CARD_LIMIT_MS)
        paused()
        assertEquals(PausedCard.PLAYER, schedule.card)
        assertEquals(PLAIN_PAUSED_AFTER_MS, timer.delayMs)
        timer.fire(clock)
        assertEquals(PausedCard.PLAIN, schedule.card)
        assertEquals(PAUSED_CARD_LIMIT_MS - PLAIN_PAUSED_AFTER_MS, timer.delayMs)
        timer.fire(clock)
        assertEquals(PausedCard.GONE, schedule.card)
        assertEquals("nothing left to do", null, timer.pending)
        assertEquals(listOf(PausedCard.PLAIN, PausedCard.GONE), shown)
        assertEquals("one timer step each", 2, timer.scheduled)
    }

    @Test
    fun aRepeatedPausedReportNeitherRestartsNorDoublesTheTimer() {
        paused()
        clock.now += 30_000
        paused()
        paused()
        assertEquals(1, timer.scheduled)
        timer.fire(clock)
        assertEquals(PausedCard.PLAIN, schedule.card)
    }

    @Test
    fun playingBufferingStoppingEndingOrFailingBringsThePlayerBackAndCancelsTheStep() {
        for (state in listOf(Player.STATE_IDLE, Player.STATE_ENDED, Player.STATE_BUFFERING)) {
            paused()
            timer.fire(clock)
            assertEquals(PausedCard.PLAIN, schedule.card)
            schedule.onPlayerState(state, playWhenReady = false)
            assertEquals("$state shows the player", PausedCard.PLAYER, schedule.card)
            assertEquals("$state cancels", null, timer.pending)
        }
        paused()
        timer.fire(clock)
        playing()
        assertEquals(PausedCard.PLAYER, schedule.card)
        assertEquals(null, timer.pending)
    }

    @Test
    fun aShortPauseKeepsThePlayerAndTheNextPauseStartsAfresh() {
        paused()
        clock.now += 10_000
        playing()
        paused()
        assertEquals(PLAIN_PAUSED_AFTER_MS, timer.delayMs)
        assertEquals(emptyList<PausedCard>(), shown)
    }

    @Test
    fun afterSixHoursTheSamePauseStaysGoneUntilAPlay() {
        paused()
        timer.fire(clock)
        timer.fire(clock)
        paused()
        schedule.onScreenOn()
        assertEquals(PausedCard.GONE, schedule.card)
        assertEquals(null, timer.pending)
        playing()
        paused()
        timer.fire(clock)
        assertEquals(PausedCard.PLAIN, schedule.card)
    }

    @Test
    fun theScreenComingOnTakesAStepTheSleepingTimerMissed() {
        paused()
        // Asleep: the uptime timer has not fired, but elapsed time went on.
        clock.now += 5 * 60_000
        schedule.onScreenOn()
        assertEquals(PausedCard.PLAIN, schedule.card)
        assertEquals(PAUSED_CARD_LIMIT_MS - 5 * 60_000, timer.delayMs)
        clock.now += PAUSED_CARD_LIMIT_MS
        schedule.onScreenOn()
        assertEquals(PausedCard.GONE, schedule.card)
    }

    @Test
    fun theScreenComingOnEarlyKeepsTheRemainingWait() {
        paused()
        clock.now += 20_000
        schedule.onScreenOn()
        assertEquals(PausedCard.PLAYER, schedule.card)
        assertEquals(PLAIN_PAUSED_AFTER_MS - 20_000, timer.delayMs)
        schedule.onScreenOn()
        assertEquals("still one timer", 3, timer.scheduled)
        playing()
        schedule.onScreenOn()
        assertEquals(null, timer.pending)
    }

    @Test
    fun releasingCancelsThePendingStep() {
        paused()
        schedule.release()
        assertEquals(null, timer.pending)
        playing()
        paused()
        assertEquals("a released schedule never schedules again", null, timer.pending)
    }
}
