package org.albumhaven.shell

import android.content.Intent
import android.graphics.Color
import android.provider.Settings
import android.view.View
import android.view.ViewTreeObserver
import android.webkit.WebView
import androidx.core.net.toUri
import androidx.core.view.isVisible
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.UiDevice
import androidx.webkit.WebViewFeature
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.io.File
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread

/**
 * Owner report (2026-12-07, 0.12.8): returning to the app showed a black screen for several
 * seconds, then "Connecting to albumhaven.org" and a slow full reload, instead of the library as
 * it was left. The resume watchdog replaced a page that did not answer in time and loaded it again
 * past its copy, under the Connecting screen.
 */
@ShellJob
@RunWith(AndroidJUnit4::class)
class ReturnToAppTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val device = UiDevice.getInstance(instrumentation)
    private val packageName = instrumentation.targetContext.packageName
    private val documents = AtomicInteger()

    /** Whether the page answers the shell's "draw and report alive" after a return. */
    @Volatile private var answersForeground = true

    /** How long the page's script holds its thread once it is shown again: a page still waking up. */
    @Volatile private var wakesAfterMs = 0

    /** How long each document after the first takes to arrive: a reload waiting for the network. */
    @Volatile private var reloadTakesMs = 0L
    private val origin = DeviceOrigin { request ->
        if (request.url.encodedPath != "/") return@DeviceOrigin null
        val reload = documents.incrementAndGet() > 1
        val response = DeviceOrigin.html(page(answersForeground, wakesAfterMs))
        if (reload && reloadTakesMs > 0) response.newBuilder().headersDelay(reloadTakesMs, TimeUnit.MILLISECONDS).build() else response
    }.start(DeviceOrigin.DEV_PORT)

    @Before
    fun setUp() {
        assumeTrue(
            "The stock API-29 emulator WebView has no message listener, so no page reports a copy or answers the probe",
            WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER),
        )
        // A picture left by an earlier run must not stand in for the one this run's leaving takes.
        LastScreen(instrumentation.targetContext.cacheDir, Runnable::run).clear()
    }

    @After
    fun tearDown() {
        origin.close()
        // The copy is the device's, not this test's: later tests open with none.
        AppCopies(ShellPreferences(instrumentation.targetContext)).reported(BuildConfig.DEV_ORIGIN, stored = false)
    }

    /**
     * Owner report (2026-12-19, production): the black screen on return came back several times in
     * two hours. A page that does not wake stays undrawn; the watchdog replaces it after 5 s and loads
     * it again, which waits for the old page's script (one renderer serves every page) and 2 s for the
     * network. The page as left shows the whole time: never
     * the black canvas, never Connecting.
     */
    @Test
    fun aPageThatDoesNotWakeIsLoadedAgainFromItsCopyWithoutConnecting() {
        answersForeground = false
        wakesAfterMs = 7_000
        reloadTakesMs = 2_000
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitForPage(scenario)
            val black = watchForBlack(forMs = 12_000) { leaveAndReturn(scenario, ::dropWhatThePageDrew) }
            // The watchdog replaces the silent page after 5 s; with a copy, nothing but the page shows.
            waitUntil("the page loaded again", timeoutMs = 20_000) {
                assertFalse("Connecting never shows while the page has a copy", read(scenario) { it.recovery.isVisible })
                documents.get() == 2 && read(scenario) { it.web.title == "replied" }
            }
            black.join()
            Thread.sleep(1_000)
            assertFalse(read(scenario) { it.recovery.isVisible || it.lastScreen.isVisible })
            black.assertNone()
        }
    }

    /**
     * A page that takes 2.5 s to wake has the page as left over it until it draws (owner,
     * 2026-12-19): never black. The WebView can draw what it last drew while the page's script is
     * busy, so black alone is no evidence; the picture must not come down before the page wakes.
     */
    @Test
    fun aPageSlowToWakeShowsThePageAsLeftUntilItDraws() {
        wakesAfterMs = 2_500
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitForPage(scenario)
            val black = watchForBlack(forMs = 5_000) { leaveAndReturn(scenario, ::dropWhatThePageDrew) }
            var uncoveredAsleepAtMs: Long? = null
            val back = System.currentTimeMillis()
            waitUntil("the page awake", timeoutMs = 8_000, everyMs = 20) {
                val (awake, covered) = read(scenario) { (it.web.title == "woke") to it.lastScreen.isVisible }
                if (!awake && !covered && uncoveredAsleepAtMs == null) uncoveredAsleepAtMs = System.currentTimeMillis() - back
                awake
            }
            assertNull("The picture came down ${uncoveredAsleepAtMs} ms after the return, before the page woke", uncoveredAsleepAtMs)
            waitUntil("the page drawn again", timeoutMs = 1_500, everyMs = 20) { !read(scenario) { it.lastScreen.isVisible } }
            black.join()
            black.assertNone()
            // It woke within the watchdog's 5 s: the same document, never loaded again.
            assertEquals(1, documents.get())
        }
    }

    /**
     * Android often ends the renderer, the app's largest process, while the app is away. The return
     * loads the page again, here waiting 2 s for the network, under the page as left: never black.
     */
    @Test
    fun aPageWhoseRendererEndedAwayLoadsAgainUnderThePageAsLeft() {
        reloadTakesMs = 2_000
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitForPage(scenario)
            var renderer: WebView? = null
            val black = watchForBlack(forMs = 5_000) {
                leaveAndReturn(scenario) {
                    scenario.onActivity {
                        renderer = it.findViewById(R.id.shell_web_view)
                        assertTrue("The renderer ends", renderer!!.webViewRenderProcess!!.terminate())
                    }
                    // The shell replaces the WebView whose renderer is gone.
                    waitUntil("the renderer gone") { read(scenario) { it.web !== renderer } }
                }
            }
            waitUntil("the page loaded again") { documents.get() == 2 && read(scenario) { it.web.title == "replied" && !it.lastScreen.isVisible } }
            black.join()
            assertFalse(read(scenario) { it.recovery.isVisible })
            black.assertNone()
        }
    }

    @Test
    fun aPageThatWakesIsKeptAsItWas() {
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitForPage(scenario)
            val marker = evaluate(scenario, "window.documentMarker")
            leaveAndReturn(scenario)
            // Past the watchdog: the same document, never reloaded, and nothing over it.
            Thread.sleep(6_000)
            assertEquals(1, documents.get())
            assertEquals(marker, evaluate(scenario, "window.documentMarker"))
            assertFalse(read(scenario) { it.recovery.isVisible || it.lastScreen.isVisible })
        }
    }

    /**
     * Owner report (2026-12-13, 0.12.32): a return still flashed black before the page, because
     * Android drops what the page drew while the app is away. A return shows the page as left, which
     * never holds a tap, until the page draws, within a second and a half; the screen is never black.
     * A page drawn before the first frame back takes the picture down in that frame: the screen
     * shows the page, so the picture's visibility alone is no evidence (CI, 0.12.198).
     */
    @Test
    fun aReturnShowsThePageAsLeftUntilItDrawsAndTapsReachThePage() {
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitForPage(scenario)
            var firstFrameBack: Pair<Boolean, Boolean>? = null
            val black = watchForBlack(forMs = 3_000) { firstFrameBack = firstFrameBack(scenario) }
            waitUntil("the page drawn again", timeoutMs = 1_500, everyMs = 20) { !read(scenario) { it.lastScreen.isVisible } }
            black.join()
            black.assertNone()
            // A hidden picture holds no tap whatever its clickable flag, which a picture taken down
            // resets (CI, run 51022548035: the page drew 167 ms after the picture showed, before the
            // first frame back). Only a picture on screen in that frame could hold one.
            val (shown, clickable) = firstFrameBack!!
            assertFalse("The picture never holds a tap (first frame back: shown=$shown clickable=$clickable)", shown && clickable)
            assertEquals(1, documents.get())
        }
    }

    /**
     * CI, 0.12.198: a return within a second of leaving came back before the picture's file was
     * written (its save waits behind other saves) and showed the black canvas. A picture is there for
     * a return from the moment it is copied, and from its file once that is written.
     */
    @Test
    fun aPictureIsThereForAReturnBeforeItsFileIsWritten() {
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitForPage(scenario)
            val directory = File(instrumentation.targetContext.cacheDir, "last-screen-test").apply { deleteRecursively(); mkdirs() }
            val saves = mutableListOf<Runnable>()
            val screens = LastScreen(directory, saves::add)
            var key: Triple<String, String, Int>? = null
            scenario.onActivity { activity ->
                val web = activity.findViewById<WebView>(R.id.shell_web_view)
                key = Triple("https://pictured.test", web.url!!, activity.resources.configuration.orientation)
                screens.capture(activity, web, key!!.first, key!!.second)
            }
            val (site, url, orientation) = key!!
            fun loaded() = run { var picture: Any? = null; scenario.onActivity { picture = screens.load(site, url, orientation) }; picture != null }
            waitUntil("the page pictured, its file not yet written") { saves.isNotEmpty() }
            assertTrue("A return before the file is written finds the picture", loaded())
            saves.forEach(Runnable::run)
            instrumentation.waitForIdleSync()
            assertTrue("Once written, the file serves it", loaded())
            directory.deleteRecursively()
        }
    }

    /** Leaves and returns; whether the first frame back shows the picture, and whether it holds taps. */
    private fun firstFrameBack(scenario: ActivityScenario<ShellActivity>, whileAway: () -> Unit = {}): Pair<Boolean, Boolean> {
        var firstFrameBack: Pair<Boolean, Boolean>? = null
        leaveAndReturn(scenario) {
            whileAway()
            scenario.onActivity { activity ->
                val tree = activity.window.decorView.viewTreeObserver
                tree.addOnPreDrawListener(object : ViewTreeObserver.OnPreDrawListener {
                    override fun onPreDraw(): Boolean {
                        val cover = activity.findViewById<View>(R.id.last_screen)
                        firstFrameBack = cover.isVisible to cover.isClickable
                        activity.window.decorView.viewTreeObserver.removeOnPreDrawListener(this)
                        return true
                    }
                })
            }
        }
        waitUntil("the first frame back") { firstFrameBack != null }
        return firstFrameBack!!
    }

    private class Screen(activity: ShellActivity) {
        val web: WebView = activity.findViewById(R.id.shell_web_view)
        val lastScreen: View = activity.findViewById(R.id.last_screen)
        val recovery: View = activity.findViewById(R.id.recovery_root)
    }

    private fun <T> read(scenario: ActivityScenario<ShellActivity>, read: (Screen) -> T): T {
        var value: Result<T>? = null
        scenario.onActivity { value = runCatching { read(Screen(it)) } }
        return value!!.getOrThrow()
    }

    private fun evaluate(scenario: ActivityScenario<ShellActivity>, script: String): String {
        var result: String? = null
        scenario.onActivity { it.findViewById<WebView>(R.id.shell_web_view).evaluateJavascript(script) { value -> result = value } }
        waitUntil("script result") { result != null }
        return result!!
    }

    /** The page answered over the bridge and reported its copy, and nothing covers it. */
    private fun waitForPage(scenario: ActivityScenario<ShellActivity>) = waitUntil("the page") {
        read(scenario) { it.web.title == "replied" && it.web.isShown && !it.recovery.isVisible && !it.lastScreen.isVisible }
    }

    /** Another app's screen covers this one until it stops, then Back returns to it. */
    private fun leaveAndReturn(scenario: ActivityScenario<ShellActivity>, whileAway: () -> Unit = {}) {
        scenario.onActivity { it.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, "package:$packageName".toUri())) }
        waitUntil("the app stopped") { scenario.state == Lifecycle.State.CREATED }
        whileAway()
        returning()
        device.pressBack()
        waitUntil("the app back", timeoutMs = 10_000, everyMs = 10) { scenario.state == Lifecycle.State.RESUMED }
    }

    /**
     * Samples the middle of the screen, from the moment Back returns to this app until [forMs]
     * after [during] started, for the black canvas the page draws on. The test pages and their
     * pictures are green; another app's screen is never pure black.
     */
    private inner class BlackWatch(private val forMs: Long) {
        private val started = System.currentTimeMillis()
        private val black = mutableListOf<Long>()
        @Volatile private var watching = false
        @Volatile private var samples = 0
        private val sampler = thread(name = "black-watch") {
            while (System.currentTimeMillis() - started < forMs) {
                if (!watching) {
                    Thread.sleep(5)
                    continue
                }
                val screen = instrumentation.uiAutomation.takeScreenshot() ?: continue
                val pixel = screen.getPixel(screen.width / 2, screen.height / 2)
                screen.recycle()
                samples += 1
                if (Color.red(pixel) < 8 && Color.green(pixel) < 8 && Color.blue(pixel) < 8) {
                    synchronized(black) { black += System.currentTimeMillis() - started }
                }
            }
        }

        fun start() {
            watching = true
        }

        fun join() = sampler.join()

        fun assertNone() {
            assertTrue("The screen was sampled ($samples times)", samples >= 20)
            synchronized(black) {
                assertTrue("Black at ${black.joinToString()} ms in $samples samples: a return never shows the black canvas", black.isEmpty())
            }
        }
    }

    private fun watchForBlack(forMs: Long, during: () -> Unit): BlackWatch {
        val watch = BlackWatch(forMs)
        returning = watch::start
        try {
            during()
        } finally {
            returning = {}
        }
        return watch
    }

    /**
     * Android asks an app in the background to give up memory, and the WebView then drops what the
     * page drew: nothing of it shows on return until the page draws again.
     */
    private fun dropWhatThePageDrew() {
        instrumentation.uiAutomation.executeShellCommand("am send-trim-memory $packageName COMPLETE").close()
        Thread.sleep(500)
    }

    /** Runs the moment Back is pressed to return to this app. */
    @Volatile private var returning: () -> Unit = {}

    private fun waitUntil(what: String, timeoutMs: Long = 20_000, everyMs: Long = 100, condition: () -> Boolean) {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            if (condition()) return
            Thread.sleep(everyMs)
        }
        throw AssertionError("Timed out waiting for $what")
    }

    private companion object {
        /**
         * A library page that handshakes, reports a copy of its last view, and, when [answers],
         * reports alive after drawing, as android-bridge-client.js does. Silent, it stands for a
         * page that has not woken. Shown again, its script holds its thread for [wakesAfterMs], so
         * nothing of it draws until then; then its title is "woke".
         */
        fun page(answers: Boolean, wakesAfterMs: Int) ="""<!doctype html><title>Library</title><body style="background:#2a6;min-height:100vh">Library
<script>
window.documentMarker = String(Math.random());
let next = 0;
const send = (name, payload) => AlbumHavenBridge.postMessage(JSON.stringify({
  protocol: 1, id: '6f0e2a5c-4c1f-4a3e-9f17-2b8f4f1f7b' + String(next++).padStart(2, '0'), type: 'command', name, payload,
}));
AlbumHavenBridge.onmessage = event => {
  const message = JSON.parse(event.data);
  if (message.name === 'bridge.handshake') { send('copy.state', { stored: true }); return; }
  if (message.name === 'copy.state') document.title = 'replied';
};
window.AlbumHavenForegroundHealth = token => {
  if ($answers) requestAnimationFrame(() => requestAnimationFrame(() => send('shell.foregroundReady', { token })));
  return true;
};
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible') return;
  const until = Date.now() + $wakesAfterMs;
  while (Date.now() < until) {}
  if ($wakesAfterMs > 0) document.title = 'woke';
});
send('bridge.handshake', { protocolMin: 1, protocolMax: 1 });
</script>"""
    }
}
