package org.albumhaven.shell

/** Why the page did not load: refused, reset or no network; a server error page; a certificate the shell refuses. */
enum class Failure { NETWORK, SERVER, INSECURE }

/** The full screen the shell shows over a page that has not loaded. */
enum class Screen { CONNECTING, CANT_CONNECT, INSECURE }

/**
 * What the shell does next: start a load of the page now ([load]), show [screen] or hide the screen
 * ([hide]), and wake [Reconnect] at [wakeAt] (milliseconds, null for no wake).
 */
data class Step(val load: Boolean = false, val screen: Screen? = null, val hide: Boolean = false, val wakeAt: Long? = null)

/**
 * The shell's reconnect rules (owner, 2026-12-22), on the main thread with the time passed in. The
 * full screen with Retry shows only when the app itself cannot load; beneath it the page loads again
 * quietly: at once when a validated network returns or the app comes to the front, else after 2, 4, 8,
 * 16 and then every 30 s, one attempt at a time and never in the background. A load still waiting for
 * an answer is not a failure: the timer replaces it only after [WAIT_LIMIT_MS], and after [CALM_MS] its
 * Connecting screen turns into the calm one while it goes on. A certificate error is never retried by
 * timer, and nothing reloads the sign-in page by timer, which would drop what was typed into it.
 */
class Reconnect {
    private var foreground = false
    private var failure: Failure? = null
    private var waitingSince: Long? = null
    private var screen: Screen? = null
    private var pauses = 0
    private var retryAt: Long? = null
    private var onSignIn = false

    /** A load the shell started itself (open, sandbox switch, renderer gone); [connecting] when it shows the Connecting screen. */
    fun started(now: Long, connecting: Boolean): Step {
        failure = null
        waitingSince = now
        screen = if (connecting) Screen.CONNECTING else null
        onSignIn = false
        return Step(wakeAt = nextWake())
    }

    /** The page committed without a failure: the app opened. */
    fun answered(now: Long, signIn: Boolean): Step {
        failure = null
        waitingSince = null
        screen = null
        pauses = 0
        retryAt = null
        onSignIn = signIn
        return Step(hide = true)
    }

    fun failed(failure: Failure, now: Long): Step {
        this.failure = failure
        waitingSince = null
        screen = if (failure == Failure.INSECURE) Screen.INSECURE else Screen.CANT_CONNECT
        retryAt = if (failure == Failure.INSECURE || onSignIn) null else now + PAUSES_MS[minOf(pauses++, PAUSES_MS.lastIndex)]
        return Step(screen = screen, wakeAt = nextWake())
    }

    fun wake(now: Long): Step {
        if (!foreground) return Step()
        val since = waitingSince
        if (since != null) {
            if (now - since >= WAIT_LIMIT_MS) return load(now)
            if (screen == Screen.CONNECTING && now - since >= CALM_MS) {
                screen = Screen.CANT_CONNECT
                return Step(screen = screen, wakeAt = nextWake())
            }
        } else if (retryAt?.let { now >= it } == true) {
            return load(now)
        }
        return Step(wakeAt = nextWake())
    }

    /** A validated network came up: whatever is wrong is tried again at once, with the pauses from the start. */
    fun networkUsable(now: Long): Step {
        if (!foreground || (failure == null && waitingSince == null)) return Step(wakeAt = nextWake())
        pauses = 0
        return load(now)
    }

    fun foreground(now: Long): Step {
        foreground = true
        val since = waitingSince
        return when {
            failure != null -> load(now)
            since != null && now - since > CALM_MS -> load(now)
            else -> Step(wakeAt = nextWake())
        }
    }

    fun background(): Step {
        foreground = false
        return Step()
    }

    /** Only the screen's Retry starts this; the Connecting screen it shows has none, so it cannot be tapped twice. */
    fun retryTapped(now: Long): Step {
        if (screen != Screen.CANT_CONNECT && screen != Screen.INSECURE) return Step(wakeAt = nextWake())
        return load(now, connecting = true)
    }

    private fun load(now: Long, connecting: Boolean = false): Step {
        failure = null
        waitingSince = now
        retryAt = null
        if (connecting) screen = Screen.CONNECTING
        return Step(load = true, screen = if (connecting) screen else null, wakeAt = nextWake())
    }

    private fun nextWake(): Long? {
        if (!foreground) return null
        val since = waitingSince ?: return retryAt
        return if (screen == Screen.CONNECTING) since + CALM_MS else since + WAIT_LIMIT_MS
    }

    companion object {
        const val CALM_MS = 15_000L
        const val WAIT_LIMIT_MS = 60_000L
        private val PAUSES_MS = longArrayOf(2_000L, 4_000L, 8_000L, 16_000L, 30_000L)
    }
}
