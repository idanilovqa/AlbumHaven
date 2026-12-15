package org.albumhaven.shell

import android.content.Intent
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
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.atomic.AtomicInteger

/**
 * Owner report (2026-12-07, 0.12.8): returning to the app showed a black screen for several
 * seconds, then "Connecting to albumhaven.org" and a slow full reload, instead of the library as
 * it was left. The resume watchdog replaced a page that did not answer in time and loaded it again
 * past its copy, under the Connecting screen.
 */
@RunWith(AndroidJUnit4::class)
class ReturnToAppTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val device = UiDevice.getInstance(instrumentation)
    private val packageName = instrumentation.targetContext.packageName
    private val documents = AtomicInteger()

    /** Whether the page answers the shell's "draw and report alive" after a return. */
    @Volatile private var answersForeground = true
    private val origin = DeviceOrigin { request ->
        if (request.url.encodedPath != "/") return@DeviceOrigin null
        documents.incrementAndGet()
        DeviceOrigin.html(page(answersForeground))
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

    @Test
    fun aPageThatDoesNotWakeIsLoadedAgainFromItsCopyWithoutConnecting() {
        answersForeground = false
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitForPage(scenario)
            leaveAndReturn(scenario)
            // The watchdog replaces the silent page after 5 s; with a copy, nothing but the page shows.
            waitUntil("the page loaded again", timeoutMs = 20_000) {
                assertFalse("Connecting never shows while the page has a copy", read(scenario) { it.recovery.isVisible })
                documents.get() == 2 && read(scenario) { it.web.title == "replied" }
            }
            Thread.sleep(1_000)
            assertFalse(read(scenario) { it.recovery.isVisible || it.lastScreen.isVisible })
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
     * Android drops what the page drew while the app is away. The first frame back shows the page
     * as left, which never holds a tap, and gives way to the page within a second.
     */
    @Test
    fun aReturnShowsThePageAsLeftUntilItDrawsAndTapsReachThePage() {
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitForPage(scenario)
            var firstFrameBack: Pair<Boolean, Boolean>? = null
            leaveAndReturn(scenario) {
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
            assertEquals("The first frame back shows the page as left, never the black canvas", true, firstFrameBack!!.first)
            assertFalse("The picture never holds a tap", firstFrameBack!!.second)
            waitUntil("the page drawn again", timeoutMs = 1_500, everyMs = 20) { !read(scenario) { it.lastScreen.isVisible } }
            assertEquals(1, documents.get())
        }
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
        device.pressBack()
        waitUntil("the app back", timeoutMs = 10_000, everyMs = 10) { scenario.state == Lifecycle.State.RESUMED }
    }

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
         * page that has not woken.
         */
        fun page(answers: Boolean) = """<!doctype html><title>Library</title><body style="background:#2a6;min-height:100vh">Library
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
send('bridge.handshake', { protocolMin: 1, protocolMax: 1 });
</script>"""
    }
}
