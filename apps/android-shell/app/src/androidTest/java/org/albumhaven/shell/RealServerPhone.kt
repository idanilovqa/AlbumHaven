package org.albumhaven.shell

import android.app.ActivityManager
import android.app.Notification
import android.app.NotificationManager
import android.content.ComponentName
import android.content.Context
import android.content.ServiceConnection
import android.graphics.Rect
import android.media.AudioManager
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.net.Uri
import android.os.IBinder
import android.os.ParcelFileDescriptor
import android.os.PowerManager
import android.view.KeyEvent
import android.view.View
import android.webkit.CookieManager
import android.webkit.WebView
import androidx.test.core.app.ActivityScenario
import androidx.test.platform.app.InstrumentationRegistry
import androidx.test.uiautomator.UiDevice
import org.albumhaven.shell.playback.NativePlaybackSnapshot
import org.albumhaven.shell.playback.PlaybackServiceBinder
import org.albumhaven.shell.playback.PlaybackServiceHandle
import org.json.JSONObject
import org.json.JSONTokener
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import java.io.IOException
import java.net.HttpURLConnection
import java.net.InetSocketAddress
import java.net.Socket
import java.net.URL
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * The debug app on the emulator against the real Album Haven server that the CI job runs on the
 * host with a synthetic library (`tests/e2e/support/phase7AuthApp.py --android-handover-media`).
 * The app's own origin, 127.0.0.1:[DeviceOrigin.DEV_PORT] on the device, is relayed over the
 * emulator's network to the host's loopback (10.0.2.2), so turning the emulator's network off cuts
 * the app off from the server as it would a phone; the page, its sign-in and its player are the
 * server's own, used through real taps on the WebView. The server is HTTPS, as the WebView keeps its
 * Secure cookies only from a secure origin: this build is made with
 * `-PalbumHavenDevOrigin=https://127.0.0.1:18765` and `-PalbumHavenTestServerCa=<the job's throwaway CA>`,
 * which only this debug build trusts.
 */
class RealServerPhone : AutoCloseable {
    val instrumentation = InstrumentationRegistry.getInstrumentation()
    val device: UiDevice = UiDevice.getInstance(instrumentation)
    val context: Context = instrumentation.targetContext
    private val serverPort = checkNotNull(InstrumentationRegistry.getArguments().getString(SERVER_PORT_ARGUMENT)?.toInt()) {
        "Pass -e $SERVER_PORT_ARGUMENT <port> with the real server listening on the host"
    }
    private val relay = TcpRelay()
    private var connection: ServiceConnection? = null
    private var bound: PlaybackServiceHandle? = null

    val origin: String get() = BuildConfig.DEV_ORIGIN

    fun start(): RealServerPhone {
        relay.start(DeviceOrigin.DEV_PORT, HOST_LOOPBACK, serverPort)
        // Battery saving's own offer would cover the library; the CI emulator never closes the app.
        shell("dumpsys deviceidle whitelist +${context.packageName}")
        shell("svc power stayon true")
        wake()
        return this
    }

    override fun close() {
        connection?.let(context::unbindService)
        connection = null
        relay.close()
        setNetwork(on = true)
        wake()
        shell("svc power stayon false")
        shell("dumpsys deviceidle whitelist -${context.packageName}")
    }

    /** Opens the app and signs in on the server's own sign-in page when the session has none yet. */
    fun launch(): ActivityScenario<ShellActivity> {
        val scenario = ActivityScenario.launch(ShellActivity::class.java)
        // What the page shows decides, not its address: the first load redirects to sign-in.
        waitShowing(scenario, "the sign-in form or the library") { signInShown(scenario) || libraryShown(scenario) }
        if (signInShown(scenario)) {
            js(
                scenario,
                """(() => {
                  // The autofocused field's keyboard would otherwise write its own text back over it.
                  document.activeElement?.blur();
                  const set = (input, value) => { input.value = value; input.dispatchEvent(new Event('input', { bubbles: true })); };
                  set(document.querySelector('input[name="username"]'), ${JSONObject.quote(USERNAME)});
                  set(document.querySelector('input[name="password"]'), ${JSONObject.quote(PASSWORD)});
                  return true;
                })()""",
            )
            Thread.sleep(500)
            val typed = js(
                scenario,
                "[document.querySelector('input[name=\"username\"]').value, " +
                    "document.querySelector('input[name=\"password\"]').value.length].join('/')",
            )
            assertEquals("the sign-in form's username and password length", "$USERNAME/${PASSWORD.length}", typed)
            tap(scenario, ".login-submit")
        }
        waitShowing(scenario, "the signed-in library with its player") { libraryShown(scenario) }
        return scenario
    }

    private fun signInShown(scenario: ActivityScenario<ShellActivity>) =
        pagePath(scenario) == SIGN_IN_PATH && visible(scenario, ".login-submit")

    private fun libraryShown(scenario: ActivityScenario<ShellActivity>) =
        pagePath(scenario).let { it != null && it != SIGN_IN_PATH } &&
            js(scenario, "!!document.querySelector('#player-play') && typeof state !== 'undefined'") == true

    /** Waits for [condition]; a timeout names the page's address and what it shows. */
    fun waitShowing(
        scenario: ActivityScenario<ShellActivity>,
        what: String,
        timeoutMs: Long = PAGE_WAIT_MS,
        condition: () -> Boolean,
    ) {
        try {
            waitUntil(what, timeoutMs, condition)
        } catch (timeout: AssertionError) {
            var url: String? = null
            scenario.onActivity { url = webView(it).url }
            val text = runCatching { js(scenario, "String(document.body?.innerText || '').slice(0, 600)") }.getOrNull()
            throw AssertionError("${timeout.message}; page $url shows: $text", timeout)
        }
    }

    /** Opens the fixture album through the library and taps the Play button of [title]'s row. */
    fun playTrack(scenario: ActivityScenario<ShellActivity>, title: String) {
        scenario.onActivity { webView(it).loadUrl("$origin/?artist=${Uri.encode(ARTIST)}") }
        // The fixture artist has this one album.
        val album = "[data-open-tracklist]"
        waitShowing(scenario, "the fixture album in the library") { visible(scenario, album) }
        tap(scenario, album)
        val play = "#track-modal .album-track-table__play[data-track-title=${JSONObject.quote(title)}]"
        waitShowing(scenario, "$title in the album") { visible(scenario, play) }
        tap(scenario, play)
    }

    /** The phone's own player, as the page shows it. */
    fun player(scenario: ActivityScenario<ShellActivity>): ShownPlayer {
        val shown = js(
            scenario,
            """(() => {
              const overlay = document.querySelector('[data-player-elsewhere]');
              const shown = (element) => !!element && !element.hidden && element.getClientRects().length > 0;
              const text = (selector) => String(document.querySelector(selector)?.textContent || '').trim();
              return {
                title: text('#player-title'),
                time: text('#player-time'),
                timeShown: shown(document.querySelector('#player-time')),
                play: document.querySelector('#player-play')?.getAttribute('aria-label') || '',
                elsewhere: shown(overlay) ? text('[data-player-elsewhere]') : '',
                body: document.body.innerText,
              };
            })()""",
        ) as JSONObject
        return ShownPlayer(
            title = shown.getString("title"),
            time = shown.getString("time"),
            timeShown = shown.getBoolean("timeShown"),
            playLabel = shown.getString("play"),
            elsewhere = shown.getString("elsewhere"),
            pageText = shown.getString("body"),
        )
    }

    /** The native player's own state; [NativePlaybackSnapshot.positionMs] is what its output has played. */
    fun playback(): NativePlaybackSnapshot {
        bound?.let { return it.port.snapshot }
        val latch = CountDownLatch(1)
        val serviceConnection = object : ServiceConnection {
            override fun onServiceConnected(name: ComponentName, binder: IBinder) {
                bound = (binder as PlaybackServiceBinder).handle
                latch.countDown()
            }

            override fun onServiceDisconnected(name: ComponentName) {
                bound = null
            }
        }
        assertTrue(context.bindService(PlaybackService.shellBindIntent(context), serviceConnection, Context.BIND_AUTO_CREATE))
        connection = serviceConnection
        assertTrue(latch.await(10, TimeUnit.SECONDS))
        return checkNotNull(bound).port.snapshot
    }

    /** Stops the phone's playback, which gives its claim back, as the app's own Stop does. */
    fun stopPlayback() {
        bound?.let { handle -> instrumentation.runOnMainSync { handle.port.stop() } }
    }

    /** The title Android's media card and lock screen show, from the playback service's session. */
    fun mediaCardTitle(): String? = mediaCard()?.title

    /** Android's media card and lock screen controls: the playback service's notification and its session. */
    fun mediaCard(): MediaCard? {
        val session = mediaCardSession() ?: return null
        return MediaCard(
            title = session.metadata?.getString(MediaMetadata.METADATA_KEY_TITLE),
            state = session.playbackState?.state ?: PlaybackState.STATE_NONE,
        )
    }

    /** The session behind the media card, as System UI and a paired Bluetooth device's AVRCP reach it. */
    fun mediaCardSession(): MediaController? {
        val card = context.getSystemService(NotificationManager::class.java).activeNotifications
            .map { it.notification }
            .firstOrNull { it.extras.containsKey(Notification.EXTRA_MEDIA_SESSION) } ?: return null
        val token = card.extras.getParcelable<MediaSession.Token>(Notification.EXTRA_MEDIA_SESSION) ?: return null
        return MediaController(context, token)
    }

    /**
     * A media key pressed and released, which Android's media session service routes to the
     * session playing (or, with none, to the last one's media button receiver), as it routes a
     * wired headset's or a keyboard's media key.
     */
    fun mediaKey(keyCode: Int) {
        val audio = context.getSystemService(AudioManager::class.java)
        audio.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, keyCode))
        audio.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_UP, keyCode))
    }

    /** Lets the playback service go: nothing of the test keeps it bound, or creates it again, until [playback]. */
    fun unbindPlayback() {
        connection?.let(context::unbindService)
        connection = null
        bound = null
    }

    /** Whether the playback service runs, read without binding, which would create it. */
    @Suppress("DEPRECATION") // Still lists the caller's own services, which is all this needs.
    fun playbackServiceRunning(): Boolean =
        context.getSystemService(ActivityManager::class.java).getRunningServices(Int.MAX_VALUE)
            .any { it.service.className == PlaybackService::class.java.name && it.service.packageName == context.packageName }

    /** The server's own view of the claim, as [clientId] reads it with the app's session. */
    fun serverClaim(clientId: String): JSONObject {
        val request = URL("$origin/playback/state?client_id=${Uri.encode(clientId)}").openConnection() as HttpURLConnection
        request.setRequestProperty("Cookie", CookieManager.getInstance().getCookie(origin))
        request.connectTimeout = 5_000
        request.readTimeout = 5_000
        try {
            check(request.responseCode == 200) { "GET /playback/state answered ${request.responseCode}" }
            return JSONObject(request.inputStream.bufferedReader().readText())
        } finally {
            request.disconnect()
        }
    }

    /** Airplane mode: the emulator's Wi-Fi and mobile data both go, and with them every route to the server. */
    fun setNetwork(on: Boolean) {
        shell("cmd connectivity airplane-mode ${if (on) "disable" else "enable"}")
        waitUntil("the server ${if (on) "reachable" else "unreachable"} over the emulator's network", NETWORK_WAIT_MS) {
            serverReachable() == on
        }
    }

    /** Whether a new connection to the server gets through the emulator's network, past the relay. */
    fun serverReachable(): Boolean = try {
        Socket().use { it.connect(InetSocketAddress(HOST_LOOPBACK, serverPort), 2_000) }
        true
    } catch (_: IOException) {
        false
    }

    fun screenOff() {
        shell("input keyevent KEYCODE_SLEEP")
        waitUntil("the screen off") { !context.getSystemService(PowerManager::class.java).isInteractive }
    }

    fun wake() {
        shell("input keyevent KEYCODE_WAKEUP")
        shell("wm dismiss-keyguard")
        waitUntil("the screen on") { context.getSystemService(PowerManager::class.java).isInteractive }
    }

    /** A real tap at the centre of the first shown element [selector] matches (containing [text]), scrolled into view first. */
    fun tap(scenario: ActivityScenario<ShellActivity>, selector: String, text: String = "") {
        js(scenario, "${find(selector, text)}.scrollIntoView({ block: 'center' }); true")
        Thread.sleep(300)
        val box = js(
            scenario,
            """(() => {
              const box = ${find(selector, text)}.getBoundingClientRect();
              return { x: box.left + box.width / 2, y: box.top + box.height / 2, ratio: window.devicePixelRatio };
            })()""",
        ) as JSONObject
        var onScreen = Rect()
        scenario.onActivity {
            val location = IntArray(2)
            webView(it).getLocationOnScreen(location)
            onScreen = Rect(location[0], location[1], 0, 0)
        }
        val ratio = box.getDouble("ratio")
        assertTrue(
            "tap on $selector",
            device.click(onScreen.left + (box.getDouble("x") * ratio).toInt(), onScreen.top + (box.getDouble("y") * ratio).toInt()),
        )
    }

    fun visible(scenario: ActivityScenario<ShellActivity>, selector: String, text: String = ""): Boolean =
        js(scenario, "!!${find(selector, text)}") == true

    /** A page expression for the first element [selector] matches that is shown and contains [text], or null. */
    private fun find(selector: String, text: String) =
        "[...document.querySelectorAll(${JSONObject.quote(selector)})].find((e) => !e.hidden && " +
            "e.getClientRects().length > 0 && String(e.textContent || '').includes(${JSONObject.quote(text)}))"

    /** Evaluates [script] in the page and returns its JSON value. */
    fun js(scenario: ActivityScenario<ShellActivity>, script: String): Any? {
        val latch = CountDownLatch(1)
        var result = "null"
        scenario.onActivity {
            webView(it).evaluateJavascript(script) { value ->
                result = value ?: "null"
                latch.countDown()
            }
        }
        assertTrue("the page answered", latch.await(10, TimeUnit.SECONDS))
        return JSONTokener(result).nextValue().takeIf { it != JSONObject.NULL }
    }

    fun shell(command: String): String =
        ParcelFileDescriptor.AutoCloseInputStream(instrumentation.uiAutomation.executeShellCommand(command)).use {
            it.readBytes().decodeToString()
        }

    /** The page's path once it is the server's own page with nothing of the shell's over it; null before. */
    private fun pagePath(scenario: ActivityScenario<ShellActivity>): String? {
        var path: String? = null
        scenario.onActivity { activity ->
            val web = webView(activity)
            val url = web.url.orEmpty()
            if (url.startsWith(origin) && web.progress == 100 &&
                activity.findViewById<View>(R.id.recovery_root).visibility != View.VISIBLE
            ) {
                path = Uri.parse(url).path.orEmpty().ifEmpty { "/" }
            }
        }
        return path
    }

    private fun webView(activity: ShellActivity): WebView = activity.findViewById(R.id.shell_web_view)

    /** What the media card shows: its title and its session's [PlaybackState] state. */
    data class MediaCard(val title: String?, val state: Int)

    data class ShownPlayer(
        val title: String,
        val time: String,
        val timeShown: Boolean,
        val playLabel: String,
        val elsewhere: String,
        val pageText: String,
    ) {
        /** The seconds the time label shows heard, as `m:ss / m:ss`. */
        val shownSeconds: Int?
            get() = Regex("""^(\d+):(\d{2})""").find(time)?.destructured?.let { (minutes, seconds) ->
                minutes.toInt() * 60 + seconds.toInt()
            }
    }

    companion object {
        const val SERVER_PORT_ARGUMENT = "albumHavenRealServerPort"

        /** The emulator's alias for the host's loopback. */
        const val HOST_LOOPBACK = "10.0.2.2"

        /** The owner `phase7AuthApp.py` provisions (tests/e2e/phase7/actions/authActions.js). */
        const val USERNAME = "rendref"
        const val PASSWORD = "Phase Seven Owner Passphrase 2026!"

        /** `tests/e2e/support/phase7PlaybackFixture.py`, `ANDROID_HANDOVER_*`. */
        const val ARTIST = "Android Handover Fixture"
        const val SHORT_TRACK = "Short Phone Signal"
        const val LONG_TRACK = "Long Phone Signal"

        const val PLAYING_ELSEWHERE = "Playing in another tab"
        const val PLAYBACK_UNAVAILABLE = "Playback unavailable"

        private const val SIGN_IN_PATH = "/login"
        private const val PAGE_WAIT_MS = 90_000L
        private const val NETWORK_WAIT_MS = 30_000L
    }
}
