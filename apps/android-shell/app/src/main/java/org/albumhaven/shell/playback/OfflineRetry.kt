package org.albumhaven.shell.playback

import kotlin.math.roundToLong

/**
 * Why play is wanted but nothing more can sound: the server cannot be reached. [wire] is the
 * `offline` field of the bridge's state events.
 */
enum class OfflinePhase(val wire: String) {
    /** Silent at the held place, retrying; it plays on by itself once the server confirms its claim. */
    WAITING("waiting"),

    /** The wait ran out: paused at the held place, with no retries left until Play. */
    GAVE_UP("gave-up"),
}

/**
 * How long the phone waits and retries while it cannot reach the server (owner answers 3 and 4,
 * 2026-11-30). One schedule serves the playback socket and the claim, so the radio is woken
 * rarely, and a short Wi-Fi to mobile-data switch still recovers within a second.
 */
object OfflineRetry {
    /** The wait before each retry after the last failure: at once, then longer, up to thirty seconds. */
    private val DELAYS_MS = longArrayOf(0, 500, 1_000, 2_000, 4_000, 8_000, 15_000, 30_000)

    /** The claim's first retry keeps its two seconds; later ones follow the same schedule. */
    private const val CLAIM_FIRST_STEP = 3

    /** Each wait varies by up to this share either way, so devices that lost one network do not retry in step. */
    private const val JITTER = 0.2

    /** Waiting after the sound stopped gives up after ten minutes, so music never starts by itself much later. */
    const val WAIT_LIMIT_MS = 10L * 60 * 1000

    /** Play pressed with nothing to sound gives up sooner: the listener is looking at the screen. */
    const val FRESH_WAIT_LIMIT_MS = 30_000L

    /** The wait before connect [attempt] of a run, counted from zero, the first at once; [random] is in [0, 1). */
    fun socketDelayMs(attempt: Int, random: () -> Double): Long = jittered(attempt, random)

    /** The wait after [unanswered] claim requests in a row went unanswered, from one. */
    fun claimDelayMs(unanswered: Int, random: () -> Double): Long = jittered(CLAIM_FIRST_STEP + unanswered - 1, random)

    private fun jittered(step: Int, random: () -> Double): Long {
        val base = DELAYS_MS[step.coerceIn(0, DELAYS_MS.lastIndex)]
        return (base * (1 - JITTER + 2 * JITTER * random())).roundToLong()
    }
}
