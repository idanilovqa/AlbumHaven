package org.albumhaven.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The shell's reconnect rules (owner, 2026-12-22): a full screen with Retry only when the app itself
 * cannot load, a quiet reconnect beneath it, and no attempt in the background.
 */
class ReconnectTest {
    /** Plays the activity: carries out each [Step], keeps the one pending wake, counts the loads. */
    private class Shell {
        val reconnect = Reconnect()
        var now = 0L
        var loads = mutableListOf<Long>()
        var screen: Screen? = null
        var wakeAt: Long? = null

        fun apply(step: Step) {
            if (step.load) loads += now
            if (step.hide) screen = null
            step.screen?.let { screen = it }
            wakeAt = step.wakeAt
        }

        /** Runs every wake due up to [seconds], in order, as the main thread's handler would. */
        fun until(seconds: Double, onLoad: (Shell) -> Unit = {}) {
            val end = (seconds * 1000).toLong()
            while (true) {
                val due = wakeAt ?: break
                if (due > end) break
                now = due
                val before = loads.size
                apply(reconnect.wake(now))
                if (loads.size > before) onLoad(this)
            }
            now = end
        }

        fun at(seconds: Double) = apply { now = (seconds * 1000).toLong() }
        private inline fun apply(block: Shell.() -> Unit): Shell = also(block)
    }

    private fun shellWithFailedOpen(failure: Failure = Failure.NETWORK): Shell = Shell().apply {
        apply(reconnect.foreground(now))
        apply(reconnect.started(now, connecting = true))
        apply(reconnect.failed(failure, now))
    }

    @Test
    fun aFailureRetriesQuietlyAfterTwoFourEightSixteenThenEveryThirtySeconds() {
        val shell = shellWithFailedOpen()
        assertEquals(Screen.CANT_CONNECT, shell.screen)
        // Each attempt fails at once (refused): the pauses double up to 30 s.
        shell.until(130.0) { it.apply(it.reconnect.failed(Failure.NETWORK, it.now)) }
        assertEquals(listOf(2_000L, 6_000L, 14_000L, 30_000L, 60_000L, 90_000L, 120_000L), shell.loads)
        assertEquals("no attempt text or counter: the same screen throughout", Screen.CANT_CONNECT, shell.screen)
    }

    @Test
    fun serverOffThenOnOpensOnItsOwnAndAFreshFailureStartsAtTwoSecondsAgain() {
        val shell = shellWithFailedOpen()
        shell.until(10.0) { it.apply(it.reconnect.failed(Failure.NETWORK, it.now)) }
        assertEquals(listOf(2_000L, 6_000L), shell.loads)
        // The server is back: the attempt at 14 s answers.
        shell.until(14.0)
        assertEquals(14_000L, shell.loads.last())
        shell.at(14.3).apply(shell.reconnect.answered(shell.now, signIn = false))
        assertNull(shell.screen)
        assertNull("nothing runs once it opened", shell.wakeAt)

        shell.at(100.0).apply(shell.reconnect.failed(Failure.NETWORK, shell.now))
        assertEquals(102_000L, shell.wakeAt)
    }

    @Test
    fun aSlowServerAnsweringAtFortySecondsGetsExactlyOneLoadAndTheCalmScreenAtFifteen() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = true))
        shell.loads += 0
        shell.until(14.9)
        assertEquals("Connecting stays until 15 s", null, shell.screen)
        shell.until(15.0)
        assertEquals(Screen.CANT_CONNECT, shell.screen)
        shell.until(40.0)
        shell.apply(shell.reconnect.answered(shell.now, signIn = false))
        assertEquals("the waiting load is never replaced before 60 s", listOf(0L), shell.loads)
        assertNull(shell.screen)
        assertNull(shell.wakeAt)
    }

    @Test
    fun aSilentServerIsAskedAgainOnlyAfterSixtySecondsOfWaiting() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = true))
        shell.until(200.0)
        assertEquals(listOf(60_000L, 120_000L, 180_000L), shell.loads)
        assertEquals(Screen.CANT_CONNECT, shell.screen)
    }

    @Test
    fun aLoadBeneathACopyShowsNoCalmScreen() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = false))
        shell.until(59.0)
        assertNull(shell.screen)
        assertTrue(shell.loads.isEmpty())
    }

    @Test
    fun retryTappedOnTheScreenLoadsAtOnceShowsConnectingAndCannotBeTappedTwice() {
        val shell = shellWithFailedOpen()
        shell.at(1.0).apply(shell.reconnect.retryTapped(shell.now))
        assertEquals(listOf(1_000L), shell.loads)
        assertEquals(Screen.CONNECTING, shell.screen)
        shell.at(1.2).apply(shell.reconnect.retryTapped(shell.now))
        assertEquals("a second tap while connecting does nothing", listOf(1_000L), shell.loads)
        // It waits as any load does: the calm screen 15 s after the tap.
        shell.until(16.0)
        assertEquals(Screen.CANT_CONNECT, shell.screen)
    }

    @Test
    fun retryTappedDuringASilentLoadReplacesItAtOnce() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = true))
        shell.until(20.0)
        assertEquals(Screen.CANT_CONNECT, shell.screen)
        shell.apply(shell.reconnect.retryTapped(shell.now))
        assertEquals(listOf(20_000L), shell.loads)
        assertEquals(Screen.CONNECTING, shell.screen)
        // The tapped attempt owns the next 60 s.
        shell.until(79.0)
        assertEquals(listOf(20_000L), shell.loads)
    }

    @Test
    fun nothingRunsInTheBackgroundAndComingBackTriesAtOnce() {
        val shell = shellWithFailedOpen()
        shell.at(1.0).apply(shell.reconnect.background())
        assertNull(shell.wakeAt)
        shell.until(300.0)
        assertTrue(shell.loads.isEmpty())
        shell.apply(shell.reconnect.foreground(shell.now))
        assertEquals(listOf(300_000L), shell.loads)
    }

    @Test
    fun aFailureInTheBackgroundWaitsForTheFront() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = true))
        shell.apply(shell.reconnect.background())
        shell.at(5.0).apply(shell.reconnect.failed(Failure.NETWORK, shell.now))
        assertNull(shell.wakeAt)
        shell.at(50.0).apply(shell.reconnect.foreground(shell.now))
        assertEquals(listOf(50_000L), shell.loads)
    }

    @Test
    fun comingToTheFrontReplacesAWaitingLoadOnlyAfterFifteenSeconds() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = true))
        shell.apply(shell.reconnect.background())
        shell.at(10.0).apply(shell.reconnect.foreground(shell.now))
        assertTrue("a load waiting 10 s keeps going", shell.loads.isEmpty())
        assertEquals("its calm screen still comes at 15 s", 15_000L, shell.wakeAt)
        shell.apply(shell.reconnect.background())
        shell.at(16.0).apply(shell.reconnect.foreground(shell.now))
        assertEquals(listOf(16_000L), shell.loads)
    }

    @Test
    fun theNetworksReturnTriesAtOnceAndRestartsThePauses() {
        val shell = shellWithFailedOpen()
        shell.until(10.0) { it.apply(it.reconnect.failed(Failure.NETWORK, it.now)) }
        assertEquals(listOf(2_000L, 6_000L), shell.loads)
        shell.at(11.0).apply(shell.reconnect.networkUsable(shell.now))
        assertEquals(11_000L, shell.loads.last())
        shell.apply(shell.reconnect.failed(Failure.NETWORK, shell.now))
        assertEquals(13_000L, shell.wakeAt)
    }

    @Test
    fun theNetworksReturnReplacesAWaitingLoadAtOnce() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = true))
        shell.at(3.0).apply(shell.reconnect.networkUsable(shell.now))
        assertEquals(listOf(3_000L), shell.loads)
    }

    @Test
    fun theNetworksReturnDoesNothingToAnOpenPage() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = true))
        shell.at(1.0).apply(shell.reconnect.answered(shell.now, signIn = false))
        shell.at(5.0).apply(shell.reconnect.networkUsable(shell.now))
        shell.at(6.0).apply(shell.reconnect.foreground(shell.now))
        assertTrue(shell.loads.isEmpty())
        assertNull(shell.wakeAt)
    }

    @Test
    fun aServerErrorPageIsAFailureLikeAnyOther() {
        val shell = shellWithFailedOpen(Failure.SERVER)
        assertEquals(Screen.CANT_CONNECT, shell.screen)
        assertEquals(2_000L, shell.wakeAt)
    }

    @Test
    fun aCertificateErrorShowsItsOwnScreenAndIsNeverRetriedByTimer() {
        val shell = shellWithFailedOpen(Failure.INSECURE)
        assertEquals(Screen.INSECURE, shell.screen)
        assertNull(shell.wakeAt)
        shell.until(600.0)
        assertTrue(shell.loads.isEmpty())
        // A new network, coming to the front or Retry try it again, once each.
        shell.apply(shell.reconnect.networkUsable(shell.now))
        shell.apply(shell.reconnect.failed(Failure.INSECURE, shell.now))
        shell.apply(shell.reconnect.background())
        shell.at(700.0).apply(shell.reconnect.foreground(shell.now))
        shell.apply(shell.reconnect.failed(Failure.INSECURE, shell.now))
        shell.apply(shell.reconnect.retryTapped(shell.now))
        shell.apply(shell.reconnect.failed(Failure.INSECURE, shell.now))
        assertEquals(listOf(600_000L, 700_000L, 700_000L), shell.loads)
        assertEquals(Screen.INSECURE, shell.screen)
        assertNull(shell.wakeAt)
    }

    @Test
    fun noTimerRunsWhileTheSignInPageIsLoaded() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = true))
        shell.at(1.0).apply(shell.reconnect.answered(shell.now, signIn = true))
        shell.at(30.0).apply(shell.reconnect.failed(Failure.NETWORK, shell.now))
        assertEquals(Screen.CANT_CONNECT, shell.screen)
        assertNull("a reload would drop what was typed into the form", shell.wakeAt)
        shell.until(300.0)
        assertTrue(shell.loads.isEmpty())
        shell.apply(shell.reconnect.retryTapped(shell.now))
        assertEquals(listOf(300_000L), shell.loads)
    }

    @Test
    fun aRetryTappedAfterTheAppOpenedDoesNothing() {
        val shell = Shell()
        shell.apply(shell.reconnect.foreground(0))
        shell.apply(shell.reconnect.started(0, connecting = true))
        shell.at(1.0).apply(shell.reconnect.answered(shell.now, signIn = false))
        val step = shell.reconnect.retryTapped(2_000)
        assertFalse(step.load)
    }
}
