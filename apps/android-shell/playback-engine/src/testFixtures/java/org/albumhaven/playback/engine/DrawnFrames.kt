package org.albumhaven.playback.engine

/** A frame the page recorded: its milliseconds after the press, null without a recorded time, and whether it shows the song. */
data class DrawnFrame(val afterMs: Long?, val showsSong: Boolean)

/**
 * When the song was first drawn, in milliseconds after the press; null while it may still be drawn in time, as the
 * page's clock stood at [answeredMs]. Fails when that frame was drawn at [limitMs] or later, or when the limit passed
 * without one. A frame without a time, or from before the press, is no proof.
 */
fun drawnInTimeMs(frames: List<DrawnFrame>, answeredMs: Long, limitMs: Long, state: () -> String): Long? {
    val drawnMs = frames.filter { it.showsSong }.mapNotNull { it.afterMs }.filter { it >= 0 }.minOrNull()
    if (drawnMs != null && drawnMs < limitMs) return drawnMs
    if (drawnMs != null) throw AssertionError("The song was drawn $drawnMs ms after the press. ${state()}")
    if (answeredMs >= limitMs) throw AssertionError("No frame since the press shows the song. ${state()}")
    return null
}
