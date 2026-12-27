package org.albumhaven.shell

import android.os.Bundle
import android.os.Parcel
import android.view.View
import android.widget.Button
import android.webkit.WebView
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.webkit.WebSettingsCompat
import androidx.webkit.WebViewFeature
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.net.InetSocketAddress
import java.net.Socket
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

private const val HANDSHAKE_PAGE = """<!doctype html><title>Smoke</title>
<a id="external" href="https://example.com/">external</a>
<script>
document.title = window.AlbumHavenBridge ? 'bridge-present' : 'bridge-absent';
if (window.AlbumHavenBridge) {
  const handshakeId = '6f0e2a5c-4c1f-4a3e-9f17-2b8f4f1f7a10';
  // Keep only the handshake's response: playback and update events may follow it.
  AlbumHavenBridge.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.type !== 'response' || message.id !== handshakeId) return;
    window.reply = event.data;
    document.title = 'replied';
  };
  AlbumHavenBridge.postMessage(JSON.stringify({
    protocol: 1, id: handshakeId, type: 'command',
    name: 'bridge.handshake', payload: { protocolMin: PROTOCOL_MIN, protocolMax: PROTOCOL_MAX },
  }));
}
</script>"""

/** Runs against the debug dev origin: -PalbumHavenDevOrigin=http://127.0.0.1:18765. */
@RunWith(AndroidJUnit4::class)
class ShellSmokeTest {
    private var server: DeviceOrigin? = null

    /**
     * The test's one page server on the debug build's port; it is free again once [stopServer] returns.
     * It answers each connection by itself: the WebView also opens connections it sends nothing on, and
     * a server reading them in turn never reached the page's request, or never stopped (CI, runs
     * 51138201776 and 51135583709).
     */
    private fun serve(protocolMin: Int = 1, protocolMax: Int = 1) {
        check(server == null) { "A second server would leave the first holding ${DeviceOrigin.DEV_PORT}" }
        val body = HANDSHAKE_PAGE
            .replace("PROTOCOL_MIN", protocolMin.toString())
            .replace("PROTOCOL_MAX", protocolMax.toString())
        server = DeviceOrigin { DeviceOrigin.html(body) }.start(DeviceOrigin.DEV_PORT)
    }

    private fun stopServer() {
        try {
            server?.close()
        } finally {
            server = null
        }
    }

    @After
    fun tearDown() = stopServer()

    private fun <T> onActivity(scenario: ActivityScenario<ShellActivity>, read: (ShellActivity) -> T): T {
        var value: Result<T>? = null
        scenario.onActivity { value = runCatching { read(it) } }
        return value!!.getOrThrow()
    }

    private fun waitUntil(what: String, condition: () -> Boolean) {
        val deadline = System.currentTimeMillis() + 20_000
        while (System.currentTimeMillis() < deadline) {
            if (condition()) return
            Thread.sleep(100)
        }
        throw AssertionError("Timed out waiting for $what")
    }

    private fun evaluate(scenario: ActivityScenario<ShellActivity>, script: String): String {
        val latch = CountDownLatch(1)
        var result = ""
        scenario.onActivity {
            it.findViewById<WebView>(R.id.shell_web_view).evaluateJavascript(script) { value ->
                result = value
                latch.countDown()
            }
        }
        assertTrue(latch.await(10, TimeUnit.SECONDS))
        return result
    }

    private fun webTitle(scenario: ActivityScenario<ShellActivity>): String? =
        onActivity(scenario) { it.findViewById<WebView>(R.id.shell_web_view).title }

    private fun recoveryVisible(scenario: ActivityScenario<ShellActivity>): Boolean =
        onActivity(scenario) { it.findViewById<View>(R.id.recovery_root).visibility == View.VISIBLE }

    private fun actionLabel(scenario: ActivityScenario<ShellActivity>): String? =
        onActivity(scenario) { activity ->
            activity.findViewById<Button>(R.id.recovery_action).takeIf { it.visibility == View.VISIBLE }?.text?.toString()
        }

    private fun alertVisible(scenario: ActivityScenario<ShellActivity>): Boolean =
        onActivity(scenario) { it.findViewById<View>(R.id.recovery_alert).visibility == View.VISIBLE }

    private fun requireBridgeSupport() {
        assumeTrue(
            "The stock API-29 emulator WebView has no message listener",
            WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER),
        )
    }

    @Test
    @NetworkDownloadsJob
    fun outdatedWebViewFailsClosedWithoutLoadingTheSite() {
        assumeTrue(!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER))
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            assertTrue(recoveryVisible(scenario))
            assertEquals(null, actionLabel(scenario))
            assertEquals(null, onActivity(scenario) { it.findViewById<WebView>(R.id.shell_web_view).url })
        }
    }

    @Test
    @ShellJob
    fun thePageMayAskForPasskeysAsThisApp() {
        requireBridgeSupport()
        assumeTrue(WebViewFeature.isFeatureSupported(WebViewFeature.WEB_AUTHENTICATION))
        serve()
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            assertEquals(
                WebSettingsCompat.WEB_AUTHENTICATION_SUPPORT_FOR_APP,
                onActivity(scenario) {
                    WebSettingsCompat.getWebAuthenticationSupport(it.findViewById<WebView>(R.id.shell_web_view).settings)
                },
            )
        }
    }

    @Test
    @ShellJob
    fun handshakeNegotiatesOverRealBridge() {
        requireBridgeSupport()
        serve()
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitUntil("bridge reply and hidden recovery") {
                webTitle(scenario) == "replied" && !recoveryVisible(scenario)
            }
            val reply = JSONObject(evaluate(scenario, "window.reply").let { JSONObject("{\"v\":$it}").getString("v") })
            val payload = reply.getJSONObject("payload")
            assertTrue(payload.getBoolean("ok"))
            assertEquals(BuildConfig.CHANNEL, payload.getString("variant"))
            assertEquals(BuildConfig.DEV_ORIGIN, payload.getString("origin"))
            assertEquals("idle", payload.getJSONObject("playback").getString("state"))
        }
    }

    @Test
    @ShellJob
    fun aConnectionThatSendsNothingHoldsUpNeitherThePageNorTheStop() {
        requireBridgeSupport()
        serve()
        Socket().use { silent ->
            silent.connect(InetSocketAddress("127.0.0.1", DeviceOrigin.DEV_PORT), 2_000)
            ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
                waitUntil("page beside a silent connection") { webTitle(scenario) == "replied" }
            }
            stopServer()
        }
    }

    @Test
    @ShellJob
    fun incompatibleWebShowsUpdateRequired() {
        requireBridgeSupport()
        serve(protocolMin = 9, protocolMax = 9)
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitUntil("update required") { alertVisible(scenario) }
            // Debug builds trust the debug key, so they carry an updater and offer Check for update.
            assertEquals("Check for update", actionLabel(scenario))
        }
    }

    @Test
    @ShellJob
    fun connectionFailureRecoversThroughRetry() {
        requireBridgeSupport()
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitUntil("recovery") { alertVisible(scenario) && actionLabel(scenario) == "Retry" }
            serve()
            scenario.onActivity { it.findViewById<View>(R.id.recovery_action).performClick() }
            waitUntil("page after retry") { webTitle(scenario) == "replied" && !recoveryVisible(scenario) }
        }
    }

    @Test
    @ShellJob
    fun activityRecreationKeepsThePageAndRenegotiates() {
        requireBridgeSupport()
        serve()
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitUntil("first handshake") { webTitle(scenario) == "replied" }
            scenario.recreate()
            waitUntil("recreated page") { webTitle(scenario) == "replied" && !recoveryVisible(scenario) }
            assertTrue(onActivity(scenario) { it.findViewById<WebView>(R.id.shell_web_view).url }.orEmpty().startsWith(BuildConfig.DEV_ORIGIN))
        }
    }

    @Test
    @ShellJob
    fun savedStateStaysSmallAfterALongHistory() {
        requireBridgeSupport()
        serve()
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitUntil("page") { webTitle(scenario) == "replied" }
            // About 600 KB of history state, as the session that crashed the app at stop held.
            evaluate(scenario, "for (let i = 0; i < 150; i++) history.pushState({ f: 'x'.repeat(4000) }, '', '/?artist=' + i); 'ok'")
            val bytes = onActivity(scenario) { activity ->
                val state = Bundle()
                InstrumentationRegistry.getInstrumentation().callActivityOnSaveInstanceState(activity, state)
                val parcel = Parcel.obtain()
                try {
                    parcel.writeBundle(state)
                    parcel.dataSize()
                } finally {
                    parcel.recycle()
                }
            }
            assertTrue("Saved state is $bytes bytes", bytes < 16 * 1024)
        }
    }

    @Test
    @ShellJob
    fun externalNavigationLeavesTheWebViewOnItsOrigin() {
        requireBridgeSupport()
        serve()
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitUntil("page") { webTitle(scenario) == "replied" }
            evaluate(scenario, "location.href = 'https://example.com/'")
            Thread.sleep(1_000)
            assertTrue(onActivity(scenario) { it.findViewById<WebView>(R.id.shell_web_view).url }.orEmpty().startsWith(BuildConfig.DEV_ORIGIN))
        }
    }
}
