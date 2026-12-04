package org.albumhaven.shell.playback

import androidx.media3.common.Player

/**
 * A paused, loaded queue keeps its media card and the service behind it, in the shade and on the
 * lock screen with a working Play, until the user swipes the card away, presses Stop or another
 * player takes over. Playing, Media3 keeps the card itself; stopped, ended or failed, nothing is held.
 */
fun keepsPausedCard(playbackState: Int, playWhenReady: Boolean) =
    playbackState == Player.STATE_READY && !playWhenReady

/** The one pending refresh tick; [schedule] is called only with nothing pending. */
interface RefreshTimer {
    fun schedule(delayMs: Long, tick: () -> Unit)
    fun cancel()
}

/**
 * One UI drops a paused media card, its Now Bar and status chip about a minute after the pause, and
 * Spotify's goes the same way (owner, 2026-12-03). While a pause keeps its card, [refresh] re-posts the
 * app's own media notification every [intervalMs] on one timer, so One UI shows it again, still
 * honestly Paused with Play. It stops when the pause ends (play, Stop, a swipe that stops the
 * player, an end or an error), after [limitMs] of one pause, or when another player took audio focus
 * from this one; only the next pause after a play starts it again. [trace] reports each decision.
 */
class PausedCardRefresh(
    private val timer: RefreshTimer,
    private val clock: () -> Long,
    private val intervalMs: Long = PAUSED_CARD_REFRESH_MS,
    private val limitMs: Long = PAUSED_CARD_REFRESH_LIMIT_MS,
    private val trace: (String) -> Unit = {},
    private val refresh: () -> Unit,
) {
    /** When the current pause began; set until playback is wanted again, including after the refresh gave up. */
    private var pausedSinceMs: Long? = null
    private var released = false

    fun onPlayerState(playbackState: Int, playWhenReady: Boolean) {
        if (keepsPausedCard(playbackState, playWhenReady)) {
            if (pausedSinceMs != null || released) return
            pausedSinceMs = clock()
            trace("paused: refreshing the card every $intervalMs ms")
            timer.schedule(intervalMs, ::tick)
        } else {
            if (pausedSinceMs != null) trace("pause over (state $playbackState, play wanted $playWhenReady): refresh stopped")
            timer.cancel()
            // Only a play makes the next pause a new one; a stop or an error clears the card anyway.
            pausedSinceMs = null
        }
    }

    /** Another player took audio focus: this pause no longer refreshes its card. */
    fun otherPlayerTookOver() {
        trace("another player took audio focus: refresh stopped")
        timer.cancel()
        if (pausedSinceMs == null) pausedSinceMs = clock()
    }

    fun release() {
        released = true
        timer.cancel()
    }

    private fun tick() {
        val since = pausedSinceMs ?: return
        if (clock() - since >= limitMs) {
            trace("paused for ${limitMs} ms: refresh stopped")
            return
        }
        refresh()
        timer.schedule(intervalMs, ::tick)
    }
}

/** Below One UI's paused-card removal; measured on the owner's phone (see the pull request). */
const val PAUSED_CARD_REFRESH_MS = 40_000L

/** Six hours of one pause (owner, 2026-12-04); after that One UI removes the card as it does for any app. */
const val PAUSED_CARD_REFRESH_LIMIT_MS = 6 * 60 * 60 * 1000L
