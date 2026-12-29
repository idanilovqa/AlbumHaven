package org.albumhaven.shell

import android.os.SystemClock
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.albumhaven.shell.RealServerPhone.Companion.LONG_TRACK
import org.albumhaven.shell.RealServerPhone.Companion.PLAYING_ELSEWHERE
import org.albumhaven.shell.playback.NativePlaybackState
import org.json.JSONArray
import org.junit.AfterClass
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.FixMethodOrder
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.runners.MethodSorters

/**
 * The phone and a web browser on one account against the real server (see [RealServerPhone]). The
 * web side is `tests/e2e/android-handover/phoneWebHandover.spec.js`, which the CI job runs on the
 * host at the same time: it plays [LONG_TRACK] from five minutes in before this class starts, and
 * answers each step here through what its own page shows. The cases run in order, as one handover
 * follows the other.
 */
@RealServerJob
@RunWith(AndroidJUnit4::class)
@FixMethodOrder(MethodSorters.NAME_ASCENDING)
class PhoneWebHandoverTest {
    /**
     * FTC-SHELL-016: the web plays; the phone's player shows its song under "Playing in another tab".
     * Play there continues the song on the phone from where the web was, and the web goes silent
     * (the web side asserts that).
     */
    @Test
    fun ftcShell016PlayHereOnThePhoneContinuesTheWebsSongFromItsPlace() = withApp { app ->
        phone.waitShowing(app, "the web's song shown as playing elsewhere", WEB_WAIT_MS) {
            phone.player(app).let { it.elsewhere == PLAYING_ELSEWHERE && LONG_TRACK in it.title }
        }
        val before = phone.player(app)
        assertEquals("Play here", before.playLabel)
        assertTrue("the phone shows no time of its own under the overlay", !before.timeShown)
        assertTrue("the phone sounds before Play", phone.playback().state != NativePlaybackState.PLAYING)

        phone.tap(app, "#player-play")
        waitUntil("the phone playing the song") {
            phone.playback().state == NativePlaybackState.PLAYING &&
                phone.player(app).let { it.playLabel == "Pause" && it.elsewhere == "" && LONG_TRACK in it.title }
        }
        val started = phone.playback()
        assertEquals(LONG_TRACK, started.items[started.currentIndex!!].title)
        // The web played on from 5:00, so its place is at least that: not the song's start.
        assertTrue("the phone started at ${started.positionMs} ms", started.positionMs >= WEB_PLACE_MS - 3_000)
        val shownAt = checkNotNull(phone.player(app).shownSeconds)
        assertTrue("the phone shows ${phone.player(app).time}", shownAt * 1_000L >= WEB_PLACE_MS - 3_000)

        // The output advances in real time from there, and the page follows it.
        val heard = started.positionMs
        val since = SystemClock.elapsedRealtime()
        Thread.sleep(8_000)
        val after = phone.playback()
        assertEquals(NativePlaybackState.PLAYING, after.state)
        assertTrue(
            "heard ${after.positionMs - heard} ms in ${SystemClock.elapsedRealtime() - since} ms",
            after.positionMs - heard >= 7_000,
        )
        assertTrue(checkNotNull(phone.player(app).shownSeconds) >= shownAt + 6)
    }

    /**
     * FTC-SHELL-017: the phone pauses, which gives its claim back once its listen writes finish (there
     * is no pause hold); a press on the web then plays there at once (the web side asserts it sounds).
     * The phone stays silent throughout and then shows the web's song under "Playing in another tab".
     */
    @Test
    fun ftcShell017APauseOnThePhoneThenAPressOnTheWebPlaysThereAtOnce() = withApp { app ->
        waitUntil("the phone playing") {
            phone.playback().state == NativePlaybackState.PLAYING && phone.player(app).playLabel == "Pause"
        }
        // The web may take over within half a second of the pause, so the page itself keeps each label it shows.
        phone.js(app, RECORD_PLAY_LABELS)
        phone.tap(app, "#player-play")
        waitUntil("the phone paused", 5_000) { phone.playback().state == NativePlaybackState.PAUSED }
        // The pause fades out over a few milliseconds of output first.
        Thread.sleep(500)
        val pausedAt = SystemClock.elapsedRealtime()
        val heldAt = phone.playback().positionMs
        val labels = { phone.js(app, "window.playLabelsShown") as JSONArray }
        waitUntil({ "the phone's Play after the pause: ${labels()}" }, 5_000) { labels().length() > 1 }
        assertEquals("the labels shown: ${labels()}", "Play", labels().getString(1))

        // Silent from the pause on: through the claim given back and the web's press. A real output's
        // playback head may settle once, a few milliseconds into the fade's silent tail, and a yielded
        // player that let its output go reports 0; output that sounds moves the place on at every reading.
        val places = mutableListOf(heldAt)
        var advances = 0
        var takenOverAt = 0L
        while (takenOverAt == 0L || SystemClock.elapsedRealtime() - takenOverAt < AFTER_TAKEOVER_MS) {
            val snapshot = phone.playback()
            assertTrue("the phone played again: ${snapshot.state}", snapshot.state != NativePlaybackState.PLAYING)
            val heard = places.lastOrNull { it > 0L } ?: 0L
            if (snapshot.positionMs != places.last()) places += snapshot.positionMs
            if (snapshot.positionMs > heard && heard > 0L) advances += 1
            assertTrue("the phone's output moved on from the pause: $places (${snapshot.state})", advances <= 1)
            if (takenOverAt == 0L && phone.player(app).elsewhere == PLAYING_ELSEWHERE) takenOverAt = SystemClock.elapsedRealtime()
            assertTrue("the web did not take over", takenOverAt != 0L || SystemClock.elapsedRealtime() - pausedAt < TAKEOVER_WAIT_MS)
            Thread.sleep(100)
        }
        val shown = phone.player(app)
        assertTrue(LONG_TRACK in shown.title)
        assertEquals("Play here", shown.playLabel)
    }

    private fun withApp(body: (ActivityScenario<ShellActivity>) -> Unit) = phone.launch().use(body)

    companion object {
        private val phone = RealServerPhone().start()

        /** The web's place when this class starts: `WEB_START_SECONDS` in the web side. */
        private const val WEB_PLACE_MS = 300_000L

        /** The web waits for this class to start, which installs and opens the app first. */
        private const val WEB_WAIT_MS = 300_000L
        private const val TAKEOVER_WAIT_MS = 30_000L
        private const val AFTER_TAKEOVER_MS = 3_000L

        /** Keeps every label Play has shown from now on, the present one first, also two set in one go. */
        private const val RECORD_PLAY_LABELS = """(() => {
          const play = document.querySelector('#player-play');
          const label = () => play.getAttribute('aria-label');
          const shown = window.playLabelsShown = [label()];
          new MutationObserver((changes) => changes.forEach((_, index) => {
            const next = index + 1 < changes.length ? changes[index + 1].oldValue : label();
            if (next !== shown[shown.length - 1]) shown.push(next);
          })).observe(play, { attributeFilter: ['aria-label'], attributeOldValue: true });
          return true;
        })()"""

        @JvmStatic
        @AfterClass
        fun tearDown() {
            phone.stopPlayback()
            phone.close()
        }
    }
}
