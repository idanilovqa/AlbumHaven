package org.albumhaven.shell.playback

import androidx.media3.common.Player
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

// Owner, build 14: the paused card must stay, in the shade and on the lock screen, until the user
// swipes it away, presses Stop or another player takes over; leaving the app does not end it.
class PausedMediaCardTest {
    @Test
    fun aPausedLoadedQueueKeepsItsCardAndService() {
        assertTrue(keepsPausedCard(Player.STATE_READY, playWhenReady = false))
    }

    @Test
    fun nothingElseIsHeldForTheCard() {
        // Playing, Media3 keeps the card itself; buffering, stopped, ended or failed, nothing is held.
        assertFalse(keepsPausedCard(Player.STATE_READY, playWhenReady = true))
        assertFalse(keepsPausedCard(Player.STATE_BUFFERING, playWhenReady = false))
        assertFalse(keepsPausedCard(Player.STATE_IDLE, playWhenReady = false))
        assertFalse(keepsPausedCard(Player.STATE_ENDED, playWhenReady = false))
    }
}
