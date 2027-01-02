package org.albumhaven.shell

import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Rect
import android.net.Uri
import android.os.SystemClock
import android.view.View
import android.widget.Button
import android.widget.TextView
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import kotlin.math.abs

/**
 * What the app shows when it is opened and the server is gone or slow, against the real server (see
 * [RealServerPhone]): the saved library, with its line only when the server is gone, or, with no saved
 * page to show, the app's own screen with Retry. Each case leaves its pictures in the job's reports.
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
        waitStarted(before)
        savePage(before, "/")
        before.close()

        phone.setServerGone(true)
        val app = phone.launch().also { scenario = it }
        assertFromPhone(app)
        waitStarted(app)
        phone.waitShowing(app, "the line in the header") { phone.visible(app, LINE, "Server unavailable") }
        phone.picture("opening-saved-page")
        assertFalse("a Retry button", phone.visible(app, "button", "Retry"))
        assertFalse("the app's own screen", shown(app, R.id.recovery_root))

        phone.setServerGone(false)
        phone.waitShowing(app, "the line gone by itself", LINE_GOES_MS) { !phone.visible(app, LINE) }
        // The page has already changed; the phone's screen draws it a moment later.
        Thread.sleep(SETTLE_MS)
        phone.picture("opening-saved-page-server-back")
    }

    /**
     * FTC-SHELL-033: a slow server is not a gone one. The usual opening, from the saved page, while the server is
     * only slow: /health is answered, the check of who is signed in gets no answer for longer than its
     * two tries of 10 s. The library shows, an album opens, and "Server unavailable" shows at no moment;
     * once the server is quick again, changes are allowed again.
     */
    @Test
    fun ftcShell033ASlowServerIsNeverCalledUnavailable() {
        val before = phone.launch().also { scenario = it }
        waitStarted(before)
        savePage(before, "/")
        // The album and its artist's page, seen once, are kept too.
        phone.openAlbum(phone.screen(before), RealServerPhone.SHORT_TRACK)
        savePage(before, "/?artist=${Uri.encode(RealServerPhone.ARTIST)}")
        waitKept(before, "/album-details?")
        before.close()

        phone.setSessionsHeld(true)
        try {
            val app = phone.launch().also { scenario = it }
            assertFromPhone(app)
            noteLine(app)
            waitStarted(app)
            phone.js(app, ASK_BOTH)
            Thread.sleep(SLOW_WATCH_MS)
            assertEquals("the server's answers while it is slow", "health 200, account none", phone.js(app, "window.askedBoth"))
            phone.picture("opening-slow-server")
            assertNoLine("on the library", app)

            // Its own details come from the phone after 3 s; a second tap would land on the open album.
            phone.openAlbum(phone.screen(app), RealServerPhone.SHORT_TRACK, retapMs = 30_000)
            assertFromPhone(app)
            noteLine(app)
            Thread.sleep(SLOW_WATCH_MS)
            assertTrue("the album still open", phone.visible(app, phone.playButton(RealServerPhone.SHORT_TRACK)))
            phone.picture("opening-slow-server-album")
            assertNoLine("on the album", app)

            phone.setSessionsHeld(false)
            phone.waitShowing(app, "changes allowed again", LINE_GOES_MS) { phone.js(app, "AlbumHavenAppCopy.isReadOnly()") == false }
            assertNoLine("until the server is quick again", app)
        } finally {
            phone.setSessionsHeld(false)
        }
    }

    /**
     * FTC-SHELL-032: the first opening, with nothing of the page on the phone, its worker included. The app's
     * own screen says "Can't connect to the server" with Retry, a press changes nothing around the
     * button, and once the server is back a tap opens the library.
     */
    @Test
    fun ftcShell032WithoutASavedPageTheAppsOwnRetryOpensTheLibrary() {
        val before = phone.launch().also { scenario = it }
        waitStarted(before)
        // Gone first: the page saves itself anew whenever the server lets it.
        phone.setServerGone(true)
        phone.js(before, FORGET_PAGE)
        phone.waitShowing(before, "the page and its worker gone from the phone") { phone.js(before, "window.pageForgotten") == true }
        before.close()

        val app = ActivityScenario.launch(ShellActivity::class.java).also { scenario = it }
        val button = waitOwnRetry(app, "opening-no-saved-page")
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

    /** FTC-SHELL-034: the page kept on the phone is too old to show. The app's own screen, then the library by itself. */
    @Test
    fun ftcShell034ATooOldSavedPageLeavesTheAppsOwnRetryAndOpensByItself() {
        val before = phone.launch().also { scenario = it }
        waitStarted(before)
        savePage(before, "/")
        phone.setServerGone(true)
        phone.js(before, AGE_PAGES)
        phone.waitShowing(before, "the kept pages aged") { phone.js(before, "window.pagesAged") == true }
        ShellPreferences(phone.context).keepCopy(phone.origin, System.currentTimeMillis() - EIGHT_DAYS_MS)
        before.close()

        val app = ActivityScenario.launch(ShellActivity::class.java).also { scenario = it }
        waitOwnRetry(app, "opening-too-old-page")
        phone.setServerGone(false)
        waitPage(app, "the library by itself", PLAYER)
        waitStarted(app)
        Thread.sleep(SETTLE_MS)
        phone.picture("opening-too-old-page-server-back")
    }

    /** FTC-SHELL-035: signed out. Nothing of the library shows, only the app's own screen, then the sign-in form by itself. */
    @Test
    fun ftcShell035AfterSigningOutTheAppsOwnRetryThenTheSignInFormByItself() {
        val before = phone.launch().also { scenario = it }
        waitStarted(before)
        phone.js(before, "document.querySelector('form[action=\"/logout\"]').requestSubmit(); true")
        phone.waitShowing(before, "the sign-in form") { phone.visible(before, SIGN_IN) }
        phone.setServerGone(true)
        before.close()

        val app = ActivityScenario.launch(ShellActivity::class.java).also { scenario = it }
        waitOwnRetry(app, "opening-signed-out")
        phone.setServerGone(false)
        waitPage(app, "the sign-in form by itself", SIGN_IN)
        assertFalse("the library", phone.visible(app, PLAYER))
        phone.picture("opening-signed-out-server-back")
    }

    /**
     * FTC-SHELL-036: Android ended the app at an address never kept and opens it there again. The app's own
     * screen, and Retry loads that address, unchanged.
     */
    @Test
    fun ftcShell036AnAddressNeverKeptLeavesTheAppsOwnRetryWhichOpensThatAddress() {
        val app = phone.launch().also { scenario = it }
        waitStarted(app)
        phone.setServerGone(true)
        phone.js(app, "history.pushState({}, '', '$NEVER_KEPT'); true")
        // The app hears of the new address a moment later.
        Thread.sleep(1_000)
        app.recreate()

        val button = waitOwnRetry(app, "opening-never-kept")
        phone.setServerGone(false)
        assertTrue("tap on Retry", phone.instrumentation.pressScreen(button.centerX(), button.centerY()))
        waitPage(app, "the library", PLAYER)
        assertEquals("the address loaded", phone.origin + NEVER_KEPT, phone.js(app, "performance.getEntriesByType('navigation')[0].name"))
        waitStarted(app)
        Thread.sleep(SETTLE_MS)
        phone.picture("opening-never-kept-server-back")
    }

    /**
     * FTC-SHELL-030: with the server gone, "Can't connect to the server" shows with Retry. Held down,
     * only the button's record changes, by its arrow's turn: no fill, no border, no highlight of the
     * browser's. Once the server is back, a tap asks it at once and the library opens.
     *
     * The page is the real one, with the library already open; the test puts its start screen up as a
     * failed first load does. What the press does from there is the app's own.
     */
    @Test
    fun ftcShell030APressOnRetryShowsOnlyOnItsRecordAndATapReconnects() {
        val app = phone.launch().also { scenario = it }
        // The page's own start would take the start screen away again.
        waitStarted(app)
        phone.setServerGone(true)
        showFailedStart(app)
        val button = phone.placeOnScreen(phone.screen(app), RETRY)
        val record = phone.placeOnScreen(phone.screen(app), "$RETRY .ui-icon")
        // The arrow's tip leaves its picture's corner a little while it turns.
        val turning = Rect(record).apply { inset(-record.width() / 16, -record.width() / 16) }
        val ground = appColour(app)
        val resting = phone.picture("retry-resting")
        assertColour("the button's ground at rest", ground, resting.inside(button))

        val (held, heldGround) = heldPicture(app, button)
        assertEquals("the button's ground while held down", hex(ground), hex(heldGround))
        val turned = changedPixels(record, resting, held)
        assertTrue("a press shows on the record: $turned pixels changed", turned > record.width())
        assertEquals("pixels around the record changed by the press", 0, changedAround(button, resting, held, turning))
        assertTrue("the press taken back asked nothing", phone.visible(app, RETRY, "Retry"))

        // Shown anew, its own next check of the server is 10 s away: what asks it now is the tap.
        showFailedStart(app)
        phone.js(app, NOTE_TAP_AND_CHECK)
        phone.setServerGone(false)
        phone.tap(app, RETRY, "Retry")
        phone.waitLibraryLoadedAnew(phone.screen(app), "startScreenOfTest")
        val waited = phone.js(app, "Number(sessionStorage.getItem('retryAsked')) - Number(sessionStorage.getItem('retryTapped'))") as Number
        assertTrue("the server was asked ${waited.toLong()} ms after the tap", waited.toLong() in 0..1_000)
        waitStarted(app)
    }

    /** Waits for the app's own screen, with nothing of a page or a kept picture over it, leaves its [picture], and gives Retry's place. */
    private fun waitOwnRetry(app: ActivityScenario<ShellActivity>, picture: String): Rect {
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
        phone.picture(picture)
        assertEquals("Can\u2019t connect to the server / Retry", words)
        assertFalse("a kept picture of the library", shown(app, R.id.last_screen))
        return button
    }

    /** Waits for [selector] on the page with the app's own screen gone from above it. */
    private fun waitPage(app: ActivityScenario<ShellActivity>, what: String, selector: String) =
        phone.waitShowing(app, what, OPENS_ITSELF_MS) { phone.visible(app, selector) && !shown(app, R.id.recovery_root) }

    /** The library itself shows: the page's start screen is gone from above it. */
    private fun waitStarted(app: ActivityScenario<ShellActivity>) = phone.waitShowing(app, "the start screen gone") {
        phone.js(app, "document.querySelector('[data-startup-progress]').hidden") == true
    }

    private fun shown(app: ActivityScenario<ShellActivity>, id: Int): Boolean {
        var shown = false
        app.onActivity { shown = it.findViewById<View>(id).isShown }
        return shown
    }

    /** Leaves the app's screen, which saves the page it shows, and comes back once [address] is kept. */
    private fun savePage(app: ActivityScenario<ShellActivity>, address: String) {
        // The first page after installing starts the worker itself; left before that, nothing would save it.
        phone.waitShowing(app, "the page's worker running") {
            phone.js(app, "void navigator.serviceWorker.ready.then(() => { window.workerRuns = true; }); window.workerRuns === true") == true
        }
        app.moveToState(Lifecycle.State.CREATED)
        Thread.sleep(SAVE_MS)
        app.moveToState(Lifecycle.State.RESUMED)
        waitKept(app, address, exactly = true)
    }

    /** Waits until the phone keeps [address], or one that begins with it; the caches answer later, so the page notes it for the next look. */
    private fun waitKept(app: ActivityScenario<ShellActivity>, address: String, exactly: Boolean = false) {
        val wanted = JSONObject.quote(address)
        val matches = if (exactly) "kept === location.origin + $wanted" else "kept.startsWith(location.origin + $wanted)"
        phone.waitShowing(app, "$address kept on the phone") {
            phone.js(
                app,
                """(() => {
                  void (async () => {
                    for (const name of await caches.keys()) {
                      const kept = (await (await caches.open(name)).keys()).map((request) => request.url);
                      if (kept.some((kept) => $matches)) window.keptOnPhone = $wanted;
                    }
                  })();
                  return window.keptOnPhone === $wanted;
                })()""",
            ) == true
        }
    }

    private fun assertFromPhone(app: ActivityScenario<ShellActivity>) =
        assertEquals("the page comes from the phone", "cache", phone.js(app, "document.querySelector('meta[name=\"album-haven-app-copy\"]')?.content"))

    /** From here on the page notes every showing of the line, however short. */
    private fun noteLine(app: ActivityScenario<ShellActivity>) {
        phone.js(
            app,
            """(() => {
              const line = document.querySelector('$LINE');
              window.lineShown = line.hidden ? '' : line.textContent.trim();
              new MutationObserver(() => { if (!line.hidden) window.lineShown ||= line.textContent.trim(); })
                .observe(line, { attributes: true, attributeFilter: ['hidden'] });
              return true;
            })()""",
        )
    }

    private fun assertNoLine(where: String, app: ActivityScenario<ShellActivity>) =
        assertEquals("the line $where", "", phone.js(app, "window.lineShown"))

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

    /** Pixels in and near the button that the press changed, outside the [part] that may. */
    private fun changedAround(button: Rect, resting: Bitmap, held: Bitmap, part: Rect = Rect(button).apply { inset(-2, -2) }) =
        changedPixels(Rect(button).apply { inset(-24, -24) }, resting, held, except = part)

    private fun changedPixels(area: Rect, resting: Bitmap, held: Bitmap, except: Rect = Rect()): Int {
        var changed = 0
        for (y in area.top until area.bottom) for (x in area.left until area.right) {
            if (!except.contains(x, y) && !alike(resting.getPixel(x, y), held.getPixel(x, y))) changed += 1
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
        const val PLAYER = "#player-play"
        const val SIGN_IN = ".login-submit"
        const val NEVER_KEPT = "/?artist=Never%20Opened"
        const val EIGHT_DAYS_MS = 8L * 24 * 60 * 60 * 1000

        /** The app's own pauses between two attempts reach 30 s. */
        const val OPENS_ITSELF_MS = 70_000L

        /** The worker's own record of its pages (app-copy-worker.js), eight days older. */
        const val AGE_PAGES = """(() => {
          void (async () => {
            const record = location.origin + '/__app-copy__/meta';
            for (const name of await caches.keys()) {
              const cache = await caches.open(name);
              const meta = await (await cache.match(record))?.json();
              if (!meta) continue;
              for (const page of Object.values(meta.pages)) page.savedAt -= $EIGHT_DAYS_MS;
              await cache.put(record, new Response(JSON.stringify(meta), { headers: { 'Content-Type': 'application/json' } }));
              window.pagesAged = true;
            }
          })();
          return true;
        })()"""

        /** The kept page, the shell's note of it, and the worker that keeps it. */
        const val FORGET_PAGE = """(() => {
          void AlbumHavenAppCopy.forget()
            .then(() => navigator.serviceWorker.getRegistration('/'))
            .then((worker) => worker?.unregister())
            .then(() => { window.pageForgotten = true; });
          return true;
        })()"""

        /** What the slow server answers within 8 s, asked as the page's own checks ask. */
        const val ASK_BOTH = """(() => {
          const ask = (path) => fetch(path, { cache: 'no-store', signal: AbortSignal.timeout(8000) })
            .then((response) => response.status, () => 'none');
          void Promise.all([ask('/health'), ask('/app-copy/account')])
            .then(([health, account]) => { window.askedBoth = 'health ' + health + ', account ' + account; });
          return true;
        })()"""

        /** Two checks of 10 s and the 2.5 s between them, then room for a slow emulator. */
        const val SLOW_WATCH_MS = 30_000L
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
