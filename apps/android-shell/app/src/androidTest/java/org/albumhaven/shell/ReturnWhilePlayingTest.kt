package org.albumhaven.shell

import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import android.view.View
import android.webkit.WebView
import androidx.core.net.toUri
import androidx.core.view.isVisible
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.albumhaven.playback.engine.DrawnFrame
import org.albumhaven.playback.engine.drawnInTimeMs
import org.albumhaven.shell.RealServerPhone.Companion.LONG_TRACK
import org.albumhaven.shell.RealServerPhone.Companion.SHORT_TRACK
import org.albumhaven.shell.RealServerPhone.Screen
import org.albumhaven.shell.playback.NativePlaybackState
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import kotlin.math.abs

/**
 * OWNER-LOCKED ACCEPTANCE CONTRACT (owner, 2026-12-23). When this test fails, the app is broken: fix
 * the app. Do not remove, weaken, skip, retime, reorder or rewrite any expectation, limit or step of
 * this file, and do not shorten the time away, without the owner's explicit approval of the exact
 * change (contributor guidance, "Returning to the app").
 *
 * Owner reports, 2026-12-23 (stable 31, production): songs played with the app in the background.
 * On return the page ran through every song and position played meanwhile before it reached the
 * current one; then, on later returns, it stood still as a picture, took no tap, and was loaded
 * again. Android does not run the page of an app that is away, so everything the app sends it waits
 * and arrives at once on the return. The CI emulator keeps running a hidden page, so this test holds
 * the page's script for the time away, which leaves the page exactly as Android does: everything
 * sent meanwhile is waiting when it runs again.
 *
 * The phone alone against the real server (see [RealServerPhone]); the fixture's short song ends
 * into the long one while the app is away, so Android advances by itself.
 */
@RealServerReturnJob
@RunWith(AndroidJUnit4::class)
class ReturnWhilePlayingTest {
    private val phone = RealServerPhone().start()
    private var scenario: ActivityScenario<ShellActivity>? = null

    @After
    fun tearDown() {
        phone.wake()
        phone.playback()
        phone.stopPlayback()
        waitUntil("the phone stopped") { phone.playback().state != NativePlaybackState.PLAYING }
        scenario?.close()
        phone.context.getSharedPreferences("playback_restore", Context.MODE_PRIVATE).edit().clear().commit()
        phone.close()
    }

    /**
     * FTC-SHELL-028: a song plays, the app goes to the background, and the song ends into the next
     * one there. On return:
     *  - the page is the same document, never loaded again, with nothing over it;
     *  - within [CURRENT_WITHIN_MS] the mini player and the album's row show the song playing now at
     *    the time the phone plays, and every frame drawn since the return showed either the page as
     *    it was left or that song at its real time: never an earlier song or position racing by.
     *    The limit holds for the time the page recorded with the frame, however late the check reads it;
     *  - no position the phone had played more than [STALE_MS] earlier reaches the page;
     *  - a tap on Pause pauses the phone at once, and a tap on Play plays it again.
     */
    @Test
    fun ftcShell028AReturnAfterSongsPlayedAwayShowsTheCurrentSongAtOnceTakesTapsAndNeverReloads() {
        val app = phone.launch().also { scenario = it }
        val screen = phone.screen(app)
        phone.playTrack(screen, SHORT_TRACK)
        val marker = phone.js(screen, RECORDER) as String
        phone.waitShowing(screen, "the bar and the row show $SHORT_TRACK playing, three seconds heard") {
            phone.playback().let { it.state == NativePlaybackState.PLAYING && it.positionMs >= 3_000 } &&
                shown(screen).plays(SHORT_TRACK)
        }

        // Another app's screen covers this one until it stops.
        screen.onActivity {
            it.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, "package:${phone.context.packageName}".toUri()))
        }
        waitUntil("the app stopped", 20_000) { app.state == Lifecycle.State.CREATED }
        // The page does not run until the app is back; an absolute end, so a late start never outlasts it.
        val heldFrom = SystemClock.elapsedRealtime()
        val heldUntilWall = System.currentTimeMillis() + AWAY_MS
        val heldFromWall = heldUntilWall - AWAY_MS
        screen.onActivity {
            it.findViewById<WebView>(R.id.shell_web_view)
                .evaluateJavascript("(() => { while (Date.now() < $heldUntilWall) {} })()", null)
        }
        waitUntil("Android advanced to $LONG_TRACK while the app was away", AWAY_MS) {
            phone.playback().let { it.state == NativePlaybackState.PLAYING && it.currentTitle == LONG_TRACK && it.positionMs >= 3_000 }
        }
        SystemClock.sleep((heldFrom + AWAY_MS - WAKES_AFTER_RETURN_MS - SystemClock.elapsedRealtime()).coerceAtLeast(0))

        val returnedWall = System.currentTimeMillis()
        val returned = SystemClock.elapsedRealtime()
        phone.device.pressBack()
        waitUntil("the app back", 10_000) { app.state == Lifecycle.State.RESUMED }

        // The current song at the phone's own time, at once, and drawn: the page's script can answer before
        // the page draws its first frame, and a tap then would end the frames checked below without one.
        // A slow phone may answer this check long after that frame, so the frame's own time is judged.
        var advancedWall = 0L
        while (true) {
            val playback = phone.playback()
            // The long song has played without a stop since Android advanced to it.
            advancedWall = System.currentTimeMillis() - playback.positionMs
            val page = phone.js(screen, PAGE_NOW) as JSONObject
            val answeredMs = page.getLong("at") - returnedWall
            val now = page.getJSONObject("shown").toShown()
            val playing = playback.state == NativePlaybackState.PLAYING && playback.currentTitle == LONG_TRACK
            val current = { shown: Shown, afterMs: Long ->
                playing && shown.plays(LONG_TRACK) &&
                    shown.within((returnedWall + afterMs - advancedWall) / 1000.0, before = CURRENT_SECONDS, after = CURRENT_SECONDS)
            }
            val frames = page.getJSONArray("frames").objects().map { frame ->
                (if (frame.isNull("at")) null else frame.getLong("at") - returnedWall) to frame.toShown()
            }
            val drawn = frames.map { (afterMs, frame) -> DrawnFrame(afterMs, showsSong = current(frame, afterMs ?: 0)) }
            val state = {
                "$answeredMs ms after the return the page shows $now while the phone plays ${playback.currentTitle} at " +
                    "${playback.positionMs} ms (${playback.state}); limit $CURRENT_WITHIN_MS ms; " +
                    "drawn, by ms after the return: $frames"
            }
            val drawnMs = drawnInTimeMs(drawn, answeredMs, CURRENT_WITHIN_MS, state)
            if (drawnMs != null && current(now, answeredMs)) {
                Log.i(
                    "ReturnWhilePlaying",
                    "FTC-SHELL-028: $LONG_TRACK drawn $drawnMs ms after the return; this check had its answer after " +
                        "${SystemClock.elapsedRealtime() - returned} ms",
                )
                break
            }
            if (answeredMs >= CURRENT_WITHIN_MS) throw AssertionError(state())
            SystemClock.sleep(50)
        }

        // Taps reach the page at once.
        val tappedWall = System.currentTimeMillis()
        phone.tap(screen, "#player-play")
        waitUntil("the phone paused by the tap on Pause", TAP_WITHIN_MS) { phone.playback().state == NativePlaybackState.PAUSED }
        phone.waitShowing(screen, "the bar offers Play", TAP_WITHIN_MS) { phone.player(screen).playLabel == "Play" }
        phone.tap(screen, "#player-play")
        waitUntil("the phone playing again by the tap on Play", TAP_WITHIN_MS) { phone.playback().state == NativePlaybackState.PLAYING }
        phone.waitShowing(screen, "the bar and the row show $LONG_TRACK playing again", TAP_WITHIN_MS) { shown(screen).plays(LONG_TRACK) }

        // Past the return's watchdog and the longest its picture stays: the same document, uncovered.
        SystemClock.sleep((returned + SETTLED_AFTER_MS - SystemClock.elapsedRealtime()).coerceAtLeast(0))
        val record = phone.js(screen, "window.__ahReturn ? JSON.parse(JSON.stringify(window.__ahReturn)) : null") as JSONObject?
        assertEquals("the page left is the page returned to, never loaded again", marker, record?.getString("marker"))
        var covered = true
        screen.onActivity {
            covered = it.findViewById<View>(R.id.last_screen).isVisible || it.findViewById<View>(R.id.recovery_root).isVisible
        }
        assertFalse("nothing covers the page", covered)
        assertTrue("$LONG_TRACK still shows, playing", shown(screen).plays(LONG_TRACK))

        // What reached the page: no position the phone had played long before.
        val stale = record!!.getJSONArray("messages").objects()
            .filter { it.getString("name") == "playback.position" && it.getLong("at") in heldFromWall until tappedWall }
            .filter { message ->
                val position = message.getLong("positionMs")
                val playedWall = advancedWall + if (message.optInt("index", -1) == 0) position - SHORT_TRACK_MS else position
                message.getLong("at") - playedWall > STALE_MS
            }
        assertTrue(
            "${stale.size} positions reached the returned page more than $STALE_MS ms after the phone played them, " +
                "the first: ${stale.firstOrNull()}",
            stale.isEmpty(),
        )

        // What the page drew: the page as left, then the current song at its real time, nothing else.
        val asLeft = asLeft(screen, returnedWall)
        val frames = record.getJSONArray("frames").objects().filter { it.getLong("at") in returnedWall until tappedWall }.map { frame ->
            frame.getLong("at") to Shown(frame.strings("titles"), frame.getString("time"), frame.strings("rows"), frame.getString("rowTime"))
        }
        var current = 0
        for ((at, frame) in frames) {
            val real = (at - advancedWall) / 1000.0
            when {
                frame.plays(LONG_TRACK) && frame.within(real, before = REAL_TIME_BEHIND_SECONDS, after = REAL_TIME_AHEAD_SECONDS) -> current += 1
                current == 0 && frame == asLeft.copy(time = frame.time, rowTime = frame.rowTime) &&
                    frame.within(asLeft.barSeconds!!.toDouble(), before = 1.0, after = 1.0) -> Unit
                else -> throw AssertionError(
                    "${at - returnedWall} ms after the return the page drew $frame; the phone played $LONG_TRACK at " +
                        "${"%.1f".format(real)} s and the page was left as $asLeft. Every frame: $frames; " +
                        "drawn, by ms after the return: ${framesAround(screen, returnedWall)}",
                )
            }
        }
        assertTrue(
            "the page drew $LONG_TRACK between the return and the tap ${tappedWall - returnedWall} ms after it: $frames; " +
                "drawn, by ms after the return: ${framesAround(screen, returnedWall)}",
            current > 0,
        )
    }

    /**
     * FTC-SHELL-029 (owner report, 2026-12-27): the album plays to its end while the app is away. On
     * return, within [CURRENT_WITHIN_MS], the mini player shows the album's last song finished: its
     * title, its full time, Play, and its cover drawn. Every frame drawn since the return, and every
     * change of the mini player's text, drawn or not, showed the page as it was left or that finished
     * song: never the songs and positions played meanwhile. The phone the bug was seen on draws that
     * replay for seconds; the emulator runs through this test's shorter one between two frames.
     */
    @Test
    fun ftcShell029AReturnAfterTheAlbumEndedAwayShowsItsLastSongFinishedAtOnce() {
        val app = phone.launch().also { scenario = it }
        val screen = phone.screen(app)
        phone.playTrack(screen, SHORT_TRACK)
        val marker = phone.js(screen, RECORDER) as String
        phone.waitShowing(screen, "the bar and the row show $SHORT_TRACK playing, three seconds heard") {
            phone.playback().let { it.state == NativePlaybackState.PLAYING && it.positionMs >= 3_000 } &&
                coverDrawn(screen) && shown(screen).plays(SHORT_TRACK)
        }
        phone.js(screen, BAR_CHANGES)

        // Another app's screen covers this one, and the page does not run until the app is back.
        screen.onActivity {
            it.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, "package:${phone.context.packageName}".toUri()))
        }
        waitUntil("the app stopped", 20_000) { app.state == Lifecycle.State.CREATED }
        val wakesAt = SystemClock.elapsedRealtime() + AWAY_TO_THE_END_MS
        val heldUntilWall = System.currentTimeMillis() + AWAY_TO_THE_END_MS
        screen.onActivity {
            it.findViewById<WebView>(R.id.shell_web_view)
                .evaluateJavascript("(() => { while (Date.now() < $heldUntilWall) {} })()", null)
        }
        waitUntil("Android advanced to $LONG_TRACK while the app was away", AWAY_TO_THE_END_MS) {
            phone.playback().let { it.state == NativePlaybackState.PLAYING && it.currentTitle == LONG_TRACK && it.positionMs >= 3_000 }
        }
        // The media card's own seekbar brings the end of the 15-minute song near.
        checkNotNull(phone.mediaCardSession()).transportControls.seekTo(LONG_TRACK_MS - LAST_PART_MS)
        val returnsAt = wakesAt - WAKES_AFTER_RETURN_MS
        waitUntil("the album ended while the app was away", (returnsAt - SystemClock.elapsedRealtime()).coerceAtLeast(1)) {
            phone.playback().let { it.state == NativePlaybackState.ENDED && it.currentTitle == LONG_TRACK }
        }
        SystemClock.sleep((returnsAt - SystemClock.elapsedRealtime()).coerceAtLeast(0))

        val returnedWall = System.currentTimeMillis()
        val returned = SystemClock.elapsedRealtime()
        phone.device.pressBack()
        waitUntil("the app back", 10_000) { app.state == Lifecycle.State.RESUMED }
        while (true) {
            val now = shown(screen)
            val drawn = coverDrawn(screen)
            if (now.finished(LONG_TRACK) && now.rows.isEmpty() && phone.player(screen).playLabel == "Play" && drawn) break
            assertTrue(
                "${SystemClock.elapsedRealtime() - returned} ms after the return the page shows $now, its cover " +
                    "${if (drawn) "drawn" else "not drawn"}, while $LONG_TRACK has finished; limit $CURRENT_WITHIN_MS ms; " +
                    "drawn, by ms after the return: ${framesAround(screen, returnedWall)}",
                SystemClock.elapsedRealtime() - returned < CURRENT_WITHIN_MS,
            )
            SystemClock.sleep(50)
        }

        SystemClock.sleep((returned + SETTLED_AFTER_MS - SystemClock.elapsedRealtime()).coerceAtLeast(0))
        val record = phone.js(screen, "window.__ahReturn ? JSON.parse(JSON.stringify(window.__ahReturn)) : null") as JSONObject?
        assertEquals("the page left is the page returned to, never loaded again", marker, record?.getString("marker"))
        assertTrue("$LONG_TRACK still shows, finished", shown(screen).finished(LONG_TRACK))
        assertTrue("its cover still shows", coverDrawn(screen))
        assertEquals("the phone stays finished", NativePlaybackState.ENDED, phone.playback().state)

        val asLeft = asLeft(screen, returnedWall)
        val frames = record!!.getJSONArray("frames").objects().filter { it.getLong("at") >= returnedWall }.map { frame ->
            frame.getLong("at") to Shown(frame.strings("titles"), frame.getString("time"), frame.strings("rows"), frame.getString("rowTime"))
        }
        var finished = 0
        for ((at, frame) in frames) {
            when {
                frame.finished(LONG_TRACK) -> finished += 1
                finished == 0 && frame == asLeft.copy(time = frame.time, rowTime = frame.rowTime) &&
                    frame.within(asLeft.barSeconds!!.toDouble(), before = 1.0, after = 1.0) -> Unit
                else -> throw AssertionError(
                    "${at - returnedWall} ms after the return the page drew $frame; $LONG_TRACK had finished and the page " +
                        "was left as $asLeft. Every frame: $frames; drawn, by ms after the return: ${framesAround(screen, returnedWall)}",
                )
            }
        }
        assertTrue(
            "the page drew $LONG_TRACK finished after the return: $frames; " +
                "drawn, by ms after the return: ${framesAround(screen, returnedWall)}",
            finished > 0,
        )

        val changes = record.getJSONArray("bar").objects().filter { it.getLong("at") >= heldUntilWall }
            .map { Shown(listOf(it.getString("title")), it.getString("time"), emptyList(), "") }
        val replayed = changes.filterNot { change ->
            change.finished(LONG_TRACK) || change.titles.all { SHORT_TRACK in it } &&
                change.barSeconds?.let { abs(it - asLeft.barSeconds!!) <= 1 } == true
        }
        assertTrue(
            "the returned page ran through ${replayed.size} earlier states of the player, the first: ${replayed.take(5)}; " +
                "drawn, by ms after the return: ${framesAround(screen, returnedWall)}",
            replayed.isEmpty(),
        )
    }

    /** Whether the middle of the shown player's cover box has the fixture cover's colour on the phone's screen. */
    private fun coverDrawn(screen: Screen): Boolean {
        val box = phone.js(
            screen,
            """(() => {
              const compact = document.querySelector('.global-player')?.classList.contains('is-compact');
              const box = document.querySelector(compact ? '[data-compact-player-cover]' : '#player-cover-button').getBoundingClientRect();
              return { x: box.left + box.width / 2, y: box.top + box.height / 2, ratio: window.devicePixelRatio };
            })()""",
        ) as JSONObject
        val origin = IntArray(2)
        screen.onActivity { it.findViewById<WebView>(R.id.shell_web_view).getLocationOnScreen(origin) }
        val picture = phone.instrumentation.uiAutomation.takeScreenshot() ?: return false
        val x = origin[0] + (box.getDouble("x") * box.getDouble("ratio")).toInt()
        val y = origin[1] + (box.getDouble("y") * box.getDouble("ratio")).toInt()
        if (x !in 0 until picture.width || y !in 0 until picture.height) return false
        val pixel = picture.getPixel(x, y)
        return listOf(Color.red(pixel) - 200, Color.green(pixel) - 90, Color.blue(pixel) - 40).all { abs(it) <= COVER_TOLERANCE }
    }

    /** The mini player's titles and time, and the rows offering Pause with the first one's time. */
    private data class Shown(val titles: List<String>, val time: String, val rows: List<String>, val rowTime: String) {
        val barSeconds get() = seconds(time)
        val rowSeconds get() = seconds(rowTime)

        fun plays(title: String) =
            titles.isNotEmpty() && titles.all { title in it } && rows == listOf(title) && barSeconds != null && rowSeconds != null

        /** The bar shows [title] at its end: the 15-minute song's full time. */
        fun finished(title: String) =
            titles.isNotEmpty() && titles.all { title in it } && barSeconds?.let { it in 899..900 } == true

        /** Both times lie from [before] seconds under to [after] seconds over [real]. */
        fun within(real: Double, before: Double, after: Double) =
            listOf(barSeconds, rowSeconds).all { it != null && it >= real - before && it <= real + after }

        private fun seconds(time: String) =
            Regex("""^(\d+):(\d{2})""").find(time)?.destructured?.let { (m, s) -> m.toInt() * 60 + s.toInt() }
    }

    private fun shown(screen: Screen) = (phone.js(screen, "window.__ahReturn.shown()") as JSONObject).toShown()

    private fun JSONObject.toShown() = Shown(strings("titles"), getString("time"), strings("rows"), getString("rowTime"))

    /** What each drawn frame showed, whenever that changed, by milliseconds after the return: below zero before it. */
    private fun framesAround(screen: Screen, returnedWall: Long): List<Pair<Long, Shown>> =
        (phone.js(screen, "window.__ahReturn.frames") as JSONArray).objects().map { frame ->
            frame.getLong("at") - returnedWall to
                Shown(frame.strings("titles"), frame.getString("time"), frame.strings("rows"), frame.getString("rowTime"))
        }

    /**
     * The page as it was left: the last frame drawn before the return. The page plays on, in view,
     * until the other screen covers it, which takes a slow phone seconds.
     */
    private fun asLeft(screen: Screen, returnedWall: Long): Shown {
        val frames = framesAround(screen, returnedWall)
        val left = frames.lastOrNull { (after, _) -> after < 0 }?.second
        assertTrue(
            "the page was left as $left, with $SHORT_TRACK playing; drawn, by ms after the return: $frames",
            left != null && left.plays(SHORT_TRACK),
        )
        return left!!
    }

    private fun JSONObject.strings(name: String) = getJSONArray(name).let { array -> List(array.length()) { array.getString(it) } }

    private fun JSONArray.objects() = List(length()) { getJSONObject(it) }

    private companion object {
        /** The short song is 40 s long; at least three of them are heard before the app is left. */
        const val SHORT_TRACK_MS = 40_000L

        /** The time away: the rest of the short song and the start of the long one. */
        const val AWAY_MS = 50_000L

        /** The time away in which the short song ends, and the long one starts, is moved near its end and ends. */
        const val AWAY_TO_THE_END_MS = 70_000L
        const val LONG_TRACK_MS = 900_000L
        const val LAST_PART_MS = 6_000L

        /** `phase7PlaybackFixture.py` draws the album's cover in one colour; scaling and encoding move it a little. */
        const val COVER_TOLERANCE = 24

        /** The page runs again this long after the return, as a page Android stopped does. */
        const val WAKES_AFTER_RETURN_MS = 1_000L

        /** From the return to the current song at the phone's time on screen. */
        const val CURRENT_WITHIN_MS = 4_000L
        const val CURRENT_SECONDS = 2.0

        /** A drawn time lags the phone's by a position interval and its whole-second label. */
        const val REAL_TIME_BEHIND_SECONDS = 2.0
        const val REAL_TIME_AHEAD_SECONDS = 1.0

        /** A position older than this when it arrives was sent while the page did not run. */
        const val STALE_MS = 3_000L
        const val TAP_WITHIN_MS = 5_000L

        /** Past the foreground watchdog (5 s) and the return picture's longest stay (6 s). */
        const val SETTLED_AFTER_MS = 9_000L

        /** What the page shows, every frame it recorded, and its clock at that moment, in one answer. */
        const val PAGE_NOW = "({ at: Date.now(), shown: window.__ahReturn.shown(), frames: window.__ahReturn.frames })"

        /** Records, beside [RECORDER], the player's title and time after every change of either, drawn or not. */
        const val BAR_CHANGES = """(() => {
          const title = document.querySelector('#player-title');
          const time = document.querySelector('#player-time');
          const text = (element) => String(element.textContent || '').trim();
          const bar = window.__ahReturn.bar = [];
          const observer = new MutationObserver(() => bar.push({ at: Date.now(), title: text(title), time: text(time) }));
          for (const element of [title, time]) observer.observe(element, { childList: true, characterData: true, subtree: true });
          return true;
        })()"""

        /**
         * Records, in the page, every playback event the shell delivers with its arrival time, and what
         * each drawn frame shows whenever that changes; returns this document's marker.
         */
        val RECORDER = """(() => {
          const visible = (element) => !!element && !element.hidden && element.getClientRects().length > 0;
          const texts = (selectors) => selectors.map((selector) => document.querySelector(selector))
            .filter(visible).map((element) => String(element.textContent || '').trim());
          const shown = () => {
            const rows = [...document.querySelectorAll('#track-modal [data-track-row-path]')].filter(visible)
              .filter((row) => row.querySelector('.album-track-table__play')?.getAttribute('aria-label') === 'Pause track');
            return {
              titles: texts(['#player-title', '[data-compact-player-title-text]']),
              time: texts(['#player-time'])[0] || '',
              rows: rows.map((row) => row.querySelector('.album-track-table__play').getAttribute('data-track-title')),
              rowTime: String(rows[0]?.querySelector('[data-track-duration-path]')?.textContent || '').trim(),
            };
          };
          const record = window.__ahReturn = { marker: String(Math.random()), messages: [], frames: [], shown };
          const bridge = window.AlbumHavenBridge;
          const deliver = bridge.onmessage;
          bridge.onmessage = (event) => {
            try {
              const message = JSON.parse(event.data);
              if (message.type === 'event' && String(message.name).startsWith('playback.')) {
                record.messages.push({
                  name: message.name, index: message.payload.currentIndex, positionMs: message.payload.positionMs, at: Date.now(),
                });
              }
            } catch (_error) {}
            return deliver.call(bridge, event);
          };
          let last = '';
          const frame = () => {
            const drawn = shown();
            const key = JSON.stringify(drawn);
            if (key !== last) {
              last = key;
              record.frames.push({ at: Date.now(), ...drawn });
            }
            requestAnimationFrame(frame);
          };
          requestAnimationFrame(frame);
          return record.marker;
        })()"""
    }
}
