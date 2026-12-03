package org.albumhaven.shell.playback

import androidx.media3.common.Player

/**
 * A paused, loaded queue keeps its media card and the service behind it, in the shade and on the
 * lock screen with a working Play, until the user swipes the card away, presses Stop or another
 * player takes over. Playing, Media3 keeps the card itself; stopped, ended or failed, nothing is held.
 */
fun keepsPausedCard(playbackState: Int, playWhenReady: Boolean) =
    playbackState == Player.STATE_READY && !playWhenReady
