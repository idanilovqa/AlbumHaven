package org.albumhaven.shell

/*
 * The CI emulator job that runs a test: the legs of test_android_instrumentation in
 * .github/workflows/pr-gates.yml, listed in tests/ci/android-connected-jobs.json. Each leg selects its
 * tests by one of these (a comma-separated class list runs only its first entry). Every test carries
 * at least one, and a leg fails when a test it selects has no result in a flavor it runs
 * (scripts/ci/android_connected_job.py).
 */

/** API 29: playback notifications, but for the two paused-card cases that outlive the app. */
@Retention(AnnotationRetention.RUNTIME)
@Target(AnnotationTarget.CLASS, AnnotationTarget.FUNCTION)
annotation class PlaybackJob

/** API 29: network changes, downloads, the paused cards that outlive the app, and the cases that need API 29's WebView or battery question. */
@Retention(AnnotationRetention.RUNTIME)
@Target(AnnotationTarget.CLASS, AnnotationTarget.FUNCTION)
annotation class NetworkDownloadsJob

/** API 36: the shell and its page, the debug origin owning its port, a press on a page of a slow app, leaving for Settings, and returning to the app; the in-app update runs first, on the fresh emulator. */
@Retention(AnnotationRetention.RUNTIME)
@Target(AnnotationTarget.CLASS, AnnotationTarget.FUNCTION)
annotation class ShellJob

/** API 36: the battery prompt. */
@Retention(AnnotationRetention.RUNTIME)
@Target(AnnotationTarget.CLASS, AnnotationTarget.FUNCTION)
annotation class BatteryJob

/** API 36: the cases against the real server (scripts/ci/android-real-server-e2e.sh). */
@Retention(AnnotationRetention.RUNTIME)
@Target(AnnotationTarget.CLASS, AnnotationTarget.FUNCTION)
annotation class RealServerJob

/** API 36: returning to the app after songs played away, and opening it while the server is gone, against the real server; apart, as with these cases one leg outlasts its 15 minutes. */
@Retention(AnnotationRetention.RUNTIME)
@Target(AnnotationTarget.CLASS, AnnotationTarget.FUNCTION)
annotation class RealServerReturnJob
