package org.albumhaven.shell

import android.view.MotionEvent
import android.view.View
import android.view.Window
import android.webkit.WebView
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.UiDevice
import androidx.webkit.WebViewFeature
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.atomic.AtomicInteger

/**
 * CI, run 51991451243: a tap on the sign-in button clicked nothing, as the busy app took so long over
 * the finger's down that UiDevice.click's press became a long press. Here the app takes a second over
 * it, longer than Android's long-press limit, once the page has been given the down.
 */
@ShellJob
@RunWith(AndroidJUnit4::class)
class ScreenPressTest {
    private val instrumentation = InstrumentationRegistry.getInstrumentation()
    private val origin = DeviceOrigin { DeviceOrigin.html(PAGE) }.start(DeviceOrigin.DEV_PORT)

    @After
    fun tearDown() = origin.close()

    @Test
    fun aPressClicksThePagesButtonHoweverLongTheAppTakesOverIt() = withSlowApp { scenario, x, y ->
        assertTrue("the press was delivered", instrumentation.pressScreen(x, y))
        waitUntil("the button's click") { title(scenario) == "tapped" }
    }

    /** The control: the same slow app makes UiDevice.click a long press, so the case above would see one. */
    @Test
    fun uiDevicesClickIsALongPressInTheSameSlowApp() = withSlowApp { scenario, x, y ->
        assertTrue("the click was delivered", UiDevice.getInstance(instrumentation).click(x, y))
        Thread.sleep(2_000)
        assertEquals("the page's title, still the one from before the click", "replied", title(scenario))
    }

    /** Shows the page, makes the app take [HOLD_MS] over each finger's down, and gives the button's place. */
    private fun withSlowApp(test: (ActivityScenario<ShellActivity>, Int, Int) -> Unit) {
        assumeTrue(
            "The stock API-29 emulator WebView has no message listener, so the shell shows no page",
            WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER),
        )
        ActivityScenario.launch(ShellActivity::class.java).use { scenario ->
            waitUntil("the page") {
                var shown = false
                scenario.onActivity { activity ->
                    val web = activity.findViewById<WebView>(R.id.shell_web_view)
                    shown = web.title == "replied" && web.isShown && web.hasWindowFocus() &&
                        activity.findViewById<View>(R.id.recovery_root).visibility != View.VISIBLE
                }
                shown
            }
            val downs = AtomicInteger()
            val place = IntArray(2)
            scenario.onActivity { activity ->
                val handled: Window.Callback = activity.window.callback
                activity.window.callback = object : Window.Callback by handled {
                    override fun dispatchTouchEvent(event: MotionEvent): Boolean =
                        handled.dispatchTouchEvent(event).also {
                            if (event.actionMasked == MotionEvent.ACTION_DOWN) {
                                downs.incrementAndGet()
                                Thread.sleep(HOLD_MS)
                            }
                        }
                }
                val web = activity.findViewById<WebView>(R.id.shell_web_view)
                web.getLocationOnScreen(place)
                place[0] += web.width / 2
                place[1] += web.height / 2
            }
            test(scenario, place[0], place[1])
            assertEquals("downs the app was slow over", 1, downs.get())
        }
    }

    private fun title(scenario: ActivityScenario<ShellActivity>): String? {
        var title: String? = null
        scenario.onActivity { title = it.findViewById<WebView>(R.id.shell_web_view).title }
        return title
    }

    private companion object {
        const val HOLD_MS = 1_000L

        /** The library page with a button across its middle; a click titles it `tapped`. */
        const val PAGE = DeviceOrigin.LIBRARY_PAGE +
            "<button style=\"position:fixed;left:10%;top:25%;width:80%;height:50%\">Sign in</button>"
    }
}
