package org.albumhaven.shell.playback

import android.os.Build
import androidx.media3.common.Player

/**
 * A paused, loaded queue keeps its media card and the service behind it, in the shade and on the
 * lock screen with a working Play, until the user swipes the card away, presses Stop or another
 * player takes over. Playing, Media3 keeps the card itself; stopped, ended or failed, nothing is held.
 */
fun keepsPausedCard(playbackState: Int, playWhenReady: Boolean) =
    playbackState == Player.STATE_READY && !playWhenReady

/**
 * Samsung's One UI hides a paused media player about a minute after the pause, from the shade, the
 * Now Bar and the lock screen, while the app's media notification stays posted (owner's phone,
 * 2026-12-04). Re-posting the same paused notification does not bring it back; only playing does.
 */
object PausedPlayerPolicy {
    var hidesPausedPlayer: Boolean = Build.MANUFACTURER.equals("samsung", ignoreCase = true)
        internal set
}

/** What the paused queue's notification shows on a system that hides a paused media player. */
enum class PausedCard {
    /** The media player Media3 posts: playing, or paused for less than [PLAIN_PAUSED_AFTER_MS]. */
    PLAYER,

    /** An ordinary "Paused" notification with the song, artist, cover, Play and Next, in the player's place. */
    PLAIN,

    /** Paused for [PAUSED_CARD_LIMIT_MS]: the service lets the notification go. */
    GONE,
}

/** The one pending step; [schedule] is called only with nothing pending. */
interface RefreshTimer {
    fun schedule(delayMs: Long, tick: () -> Unit)
    fun cancel()
}

/**
 * Owner, 2026-12-04: on One UI a pause shows the media player until just before One UI would hide
 * it, then the plain "Paused" notification for the rest of [limitMs] of that pause, then nothing.
 * Any play, stop, end or error brings the player back at once; only the next pause starts over.
 * One timer, stepped by [clock]'s elapsed time: a sleeping phone's timer may run late, so
 * [onScreenOn] takes any step that came due meanwhile. [changed] reports each new [card].
 */
class PausedCardSchedule(
    private val timer: RefreshTimer,
    private val clock: () -> Long,
    private val plainAfterMs: Long = PLAIN_PAUSED_AFTER_MS,
    private val limitMs: Long = PAUSED_CARD_LIMIT_MS,
    private val trace: (String) -> Unit = {},
    private val changed: (PausedCard) -> Unit,
) {
    var card = PausedCard.PLAYER
        private set

    /** When the current pause began; set until playback is wanted again, including once the card is gone. */
    private var pausedSinceMs: Long? = null
    private var released = false

    fun onPlayerState(playbackState: Int, playWhenReady: Boolean) {
        if (released) return
        if (keepsPausedCard(playbackState, playWhenReady)) {
            if (pausedSinceMs != null) return
            pausedSinceMs = clock()
            trace("paused: plain notification in $plainAfterMs ms")
            timer.schedule(plainAfterMs, ::step)
        } else {
            timer.cancel()
            pausedSinceMs = null
            show(PausedCard.PLAYER, "pause over (state $playbackState, play wanted $playWhenReady)")
        }
    }

    fun onScreenOn() {
        if (released || pausedSinceMs == null || card == PausedCard.GONE) return
        timer.cancel()
        step()
    }

    fun release() {
        released = true
        timer.cancel()
    }

    private fun step() {
        val pausedMs = clock() - (pausedSinceMs ?: return)
        when {
            pausedMs >= limitMs -> show(PausedCard.GONE, "paused for $pausedMs ms")
            pausedMs >= plainAfterMs -> {
                show(PausedCard.PLAIN, "paused for $pausedMs ms")
                timer.schedule(limitMs - pausedMs, ::step)
            }
            else -> timer.schedule(plainAfterMs - pausedMs, ::step)
        }
    }

    private fun show(next: PausedCard, why: String) {
        if (card == next) return
        card = next
        trace("$why: showing $next")
        changed(next)
    }
}

/** Five seconds before One UI's one-minute removal, measured on the owner's phone (see the pull request). */
const val PLAIN_PAUSED_AFTER_MS = 55_000L

/**
 * A day of one pause (owner, 2026-12-09, "Make it 24 hours"; six hours since 2026-12-04); then the
 * notification goes, and with it the foreground that keeps Android from freezing the app.
 */
const val PAUSED_CARD_LIMIT_MS = 24 * 60 * 60 * 1000L
