package org.albumhaven.shell

import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Rect
import android.os.SystemClock
import android.view.View
import android.widget.Button
import android.widget.TextView
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import kotlin.math.abs

/**
 * What the app shows when it is opened and the server is gone, against the real server (see
 * [RealServerPhone]): the saved library with its line, or, with no saved page, the app's own screen
 * with Retry. Each case leaves its pictures in the job's reports.
 */
@RealServerReturnJob
@RunWith(AndroidJUnit4::class)
class OpeningWithoutServerTest {
    private val phone = RealServerPhone().start()
    private var scenario: ActivityScenario<ShellActivity>? = null

    @After
    fun tearDown() {
        phone.setServerGone(false)
        scenario?.close()
        phone.close()
    }

    /**
     * FTC-SHELL-031: the usual opening, from the saved page. The library shows at once, "Server
     * unavailable" stands in the header with no Retry anywhere, and goes by itself once the server
     * answers again.
     */
    @Test
    fun ftcShell031ASavedLibraryOpensWithItsLineAndTheLineGoesByItself() {
        val before = phone.launch().also { scenario = it }
        // Leaving the screen saves the page.
        before.moveToState(Lifecycle.State.CREATED)
        Thread.sleep(SAVE_MS)
        before.moveToState(Lifecycle.State.RESUMED)
        phone.waitShowing(before, "the page saved on the phone") { pageSaved(before) }
        before.close()

        phone.setServerGone(true)
        val app = phone.launch().also { scenario = it }
        assertEquals("the page comes from the phone", "cache", phone.js(app, "document.querySelector('meta[name=\"album-haven-app-copy\"]')?.content"))
        phone.waitShowing(app, "the line in the header") { phone.visible(app, LINE, "Server unavailable") }
        phone.picture("opening-saved-page")
        assertFalse("a Retry button", phone.visible(app, "button", "Retry"))
        assertFalse("the app's own screen", shown(app, R.id.recovery_root))

        phone.setServerGone(false)
        phone.waitShowing(app, "the line gone by itself", LINE_GOES_MS) { !phone.visible(app, LINE) }
        phone.picture("opening-saved-page-server-back")
    }

    /**
     * FTC-SHELL-032: the opening with no saved page, as the first one or after signing out. The app's
     * own screen says "Can't connect to the server" with Retry, a press changes nothing around the
     * button, and once the server is back a tap opens the library.
     */
    @Test
    fun ftcShell032WithoutASavedPageTheAppsOwnRetryOpensTheLibrary() {
        val before = phone.launch().also { scenario = it }
        phone.js(before, "AlbumHavenAppCopy.forget().then(() => { window.copyForgotten = true; }); true")
        phone.waitShowing(before, "the saved page deleted") { phone.js(before, "window.copyForgotten === true") == true }
        // Gone before the app closes: leaving the screen would save the page anew.
        phone.setServerGone(true)
        before.close()

        val app = ActivityScenario.launch(ShellActivity::class.java).also { scenario = it }
        waitUntil("the app's own screen with Retry", 30_000) { shown(app, R.id.recovery_alert) && shown(app, R.id.recovery_action) }
        var words = ""
        var button = Rect()
        app.onActivity {
            val retry = it.findViewById<Button>(R.id.recovery_action)
            words = "${it.findViewById<TextView>(R.id.recovery_alert_title).text} / ${retry.text}"
            val place = IntArray(2)
            retry.getLocationOnScreen(place)
            button = Rect(place[0], place[1], place[0] + retry.width, place[1] + retry.height)
        }
        assertEquals("Can\u2019t connect to the server / Retry", words)
        val resting = phone.picture("opening-no-saved-page")
        val held = phone.instrumentation.holdScreen(button.centerX(), button.centerY()) {
            waitUntil("the button pressed", 5_000) {
                var pressed = false
                app.onActivity { pressed = it.findViewById<View>(R.id.recovery_action).isPressed }
                pressed
            }
            Thread.sleep(SETTLE_MS)
            phone.picture("opening-no-saved-page-retry-held")
        }
        assertEquals("pixels around the button changed by the press", 0, changedAround(button, resting, held))

        phone.setServerGone(false)
        assertTrue("tap on Retry", phone.instrumentation.pressScreen(button.centerX(), button.centerY()))
        // Only Retry shows this; the app's own quiet attempts leave the words standing.
        waitUntil("Connecting as the answer to the tap", 5_000) { shown(app, R.id.recovery_loading) }
        phone.waitLibrary(phone.screen(app))
    }

    /**
     * FTC-SHELL-030: with the server gone, "Can't connect to the server" shows with Retry. Held down,
     * the button has the app's own pressed colour and nothing around it changes: no highlight of the
     * browser's. Once the server is back, a tap asks it at once and the library opens.
     *
     * The page is the real one, with the library already open; the test puts its start screen up as a
     * failed first load does. What the press does from there is the app's own.
     */
    @Test
    fun ftcShell030RetryShowsOnlyTheAppsPressedColourAndATapReconnects() {
        val app = phone.launch().also { scenario = it }
        phone.setServerGone(true)
        showFailedStart(app)
        val button = phone.placeOnScreen(phone.screen(app), RETRY)
        val restingColour = appColour(app)
        val resting = phone.picture("retry-resting")
        assertColour("the button at rest", restingColour, resting.inside(button))

        val (held, heldColour) = heldPicture(app, button)
        assertNotEquals("a press shows", restingColour, heldColour)
        assertColour("the button held down", heldColour, held.inside(button))
        assertEquals("pixels around the button changed by the press", 0, changedAround(button, resting, held))
        assertTrue("the press taken back asked nothing", phone.visible(app, RETRY, "Retry"))

        // Shown anew, its own next check of the server is 10 s away: what asks it now is the tap.
        showFailedStart(app)
        phone.js(app, NOTE_TAP_AND_CHECK)
        phone.setServerGone(false)
        phone.tap(app, RETRY, "Retry")
        phone.waitLibraryLoadedAnew(phone.screen(app), "startScreenOfTest")
        val waited = phone.js(app, "Number(sessionStorage.getItem('retryAsked')) - Number(sessionStorage.getItem('retryTapped'))") as Number
        assertTrue("the server was asked ${waited.toLong()} ms after the tap", waited.toLong() in 0..1_000)
        phone.waitShowing(app, "the start screen gone") { phone.js(app, "document.querySelector('[data-startup-progress]').hidden") == true }
    }

    private fun shown(app: ActivityScenario<ShellActivity>, id: Int): Boolean {
        var shown = false
        app.onActivity { shown = it.findViewById<View>(id).isShown }
        return shown
    }

    /** Whether the phone keeps the page the app opens with; the caches answer later, so the page notes it for the next look. */
    private fun pageSaved(app: ActivityScenario<ShellActivity>) = phone.js(
        app,
        "caches.match(location.origin + '/').then((page) => { window.pageSaved = Boolean(page); }); window.pageSaved === true",
    ) == true

    private fun showFailedStart(app: ActivityScenario<ShellActivity>) {
        phone.js(
            app,
            """(() => {
              const start = window.AlbumHavenStartupProgress;
              start.reset();
              start.show(50);
              void start.fail({ serverUnreachable: true });
              return true;
            })()""",
        )
        phone.waitShowing(app, "the words and their Retry") {
            phone.visible(app, "[data-startup-error-title]", "Can't connect to the server") && phone.visible(app, RETRY, "Retry")
        }
        // The button's colours change over 150 ms.
        Thread.sleep(SETTLE_MS)
    }

    /** A picture taken wholly while the page has the button pressed, and the app's colour for it then. */
    private fun heldPicture(app: ActivityScenario<ShellActivity>, button: Rect): Pair<Bitmap, Int> {
        repeat(5) {
            phone.instrumentation.holdScreen(button.centerX(), button.centerY()) {
                val until = SystemClock.elapsedRealtime() + 2_000
                while (!pressed(app) && SystemClock.elapsedRealtime() < until) Thread.sleep(10)
                Thread.sleep(SETTLE_MS)
                val before = appColour(app)
                val picture = phone.picture("retry-held")
                if (pressed(app) && appColour(app) == before) picture to before else null
            }?.let { return it }
            Thread.sleep(SETTLE_MS)
        }
        throw AssertionError("The page never kept the button pressed for a whole picture")
    }

    private fun pressed(app: ActivityScenario<ShellActivity>) =
        phone.js(app, "document.querySelector('$RETRY').matches(':active')") == true

    /** The colour the app's own styles give the button now, over the start screen's. */
    private fun appColour(app: ActivityScenario<ShellActivity>): Int = Color.parseColor(
        phone.js(
            app,
            """(() => {
              const canvas = document.createElement('canvas');
              canvas.width = canvas.height = 1;
              const paint = canvas.getContext('2d');
              for (const selector of ['[data-startup-progress]', '$RETRY']) {
                paint.fillStyle = getComputedStyle(document.querySelector(selector)).backgroundColor;
                paint.fillRect(0, 0, 1, 1);
              }
              const hex = [...paint.getImageData(0, 0, 1, 1).data].slice(0, 3).map((part) => part.toString(16).padStart(2, '0'));
              return '#' + hex.join('');
            })()""",
        ) as String,
    )

    /** A pixel of the button's own ground, left of its icon. */
    private fun Bitmap.inside(button: Rect) = getPixel(button.left + button.width() / 12, button.centerY())

    private fun changedAround(button: Rect, resting: Bitmap, held: Bitmap): Int {
        val edge = Rect(button).apply { inset(-2, -2) }
        val area = Rect(button).apply { inset(-24, -24) }
        var changed = 0
        for (y in area.top until area.bottom) for (x in area.left until area.right) {
            if (!edge.contains(x, y) && !alike(resting.getPixel(x, y), held.getPixel(x, y))) changed += 1
        }
        return changed
    }

    private fun assertColour(what: String, app: Int, shown: Int) =
        assertTrue("$what shows ${hex(shown)}, the app's colour is ${hex(app)}", alike(app, shown))

    private fun alike(one: Int, other: Int) = abs(Color.red(one) - Color.red(other)) <= COLOUR_ROOM &&
        abs(Color.green(one) - Color.green(other)) <= COLOUR_ROOM && abs(Color.blue(one) - Color.blue(other)) <= COLOUR_ROOM

    private fun hex(colour: Int) = "#%06x".format(colour and 0xffffff)

    private companion object {
        const val RETRY = "[data-startup-retry]"
        const val LINE = "#app-copy-offline-notice"
        const val SETTLE_MS = 250L

        /** Time for the page left to be saved before the app is looked at again. */
        const val SAVE_MS = 3_000L

        /** The page asks again 2.5 s after each check; the rest is a slow emulator. */
        const val LINE_GOES_MS = 20_000L

        /** What the emulator's drawing may round a colour by. */
        const val COLOUR_ROOM = 4

        /** Kept over the page's reload: when Retry was tapped, and when the server was first asked after it. */
        val NOTE_TAP_AND_CHECK = """(() => {
          const note = (key) => { if (!sessionStorage.getItem(key)) sessionStorage.setItem(key, String(Date.now())); };
          document.addEventListener('click', (event) => {
            if (event.target.closest('$RETRY')) note('retryTapped');
          }, true);
          const send = window.fetch;
          window.fetch = (...request) => {
            if (request[0] === '/health' && sessionStorage.getItem('retryTapped')) note('retryAsked');
            return send.apply(window, request);
          };
          window.startScreenOfTest = true;
          return true;
        })()"""
    }
}
