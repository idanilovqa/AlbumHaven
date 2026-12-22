package org.albumhaven.shell

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdatePageWindowTest {
    private val shownAt = 5_000_000L

    @Test
    fun everyLaunchOpensThePageUntilTheUpdatedAppHasShownIt() {
        assertTrue(UpdatePageWindow.open(shownAtMs = null, nowMs = 0))
        assertTrue(UpdatePageWindow.open(shownAtMs = null, nowMs = Long.MAX_VALUE))
    }

    @Test
    fun aRelaunchRightAfterTheUpdateStillOpensThePage() {
        assertTrue(UpdatePageWindow.open(shownAt, shownAt))
        assertTrue(UpdatePageWindow.open(shownAt, shownAt + 1_500))
        assertTrue(UpdatePageWindow.open(shownAt, shownAt + UpdatePageWindow.WINDOW_MS - 1))
    }

    @Test
    fun laterLaunchesOpenHomeAsAFullRestartDoes() {
        assertFalse(UpdatePageWindow.open(shownAt, shownAt + UpdatePageWindow.WINDOW_MS))
        assertFalse(UpdatePageWindow.open(shownAt, shownAt - 1))
    }
}
