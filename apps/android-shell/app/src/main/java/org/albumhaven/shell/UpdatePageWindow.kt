package org.albumhaven.shell

/**
 * How long, after an in-app update, a launch opens the page Update was pressed on rather than Home.
 * Until the updated app has shown it, every launch does: Android can end that app's first process
 * before the page draws. Once shown, launches still do for [WINDOW_MS], because the system may
 * start the app again right after an update (One UI relaunches it from its launcher entry, clearing
 * the task, a second or two after the app reopened itself), and that launch must not lose the page.
 */
internal object UpdatePageWindow {
    const val WINDOW_MS = 2L * 60 * 1000

    /** Whether a launch at [nowMs] opens the kept page first shown at [shownAtMs] (null: not shown yet). */
    fun open(shownAtMs: Long?, nowMs: Long): Boolean = shownAtMs == null || nowMs - shownAtMs in 0 until WINDOW_MS
}
