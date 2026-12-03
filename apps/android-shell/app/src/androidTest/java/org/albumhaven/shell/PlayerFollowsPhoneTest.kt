package org.albumhaven.shell

import android.content.Context
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.albumhaven.shell.RealServerPhone.Companion.ARTIST
import org.albumhaven.shell.RealServerPhone.Companion.LONG_TRACK
import org.albumhaven.shell.RealServerPhone.Companion.SHORT_TRACK
import org.albumhaven.shell.RealServerPhone.Screen
import org.albumhaven.shell.playback.NativePlaybackState
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Test
import org.junit.runner.RunWith

/**
 * The page follows the song the phone plays, as the user sees it: the player bar's title, artist and
 * moving time, and the album's track row with its Pause button and moving time. The phone alone
 * against the real server (see [RealServerPhone]); the fixture's short song ends into the long one,
 * so Android advances by itself.
 */
@RunWith(AndroidJUnit4::class)
class PlayerFollowsPhoneTest {
    private val phone = RealServerPhone().start()
    private var scenario: ActivityScenario<ShellActivity>? = null

    @After
    fun tearDown() {
        phone.wake()
        phone.playback()
        phone.stopPlayback()
        waitUntil("the phone stopped") { phone.playback().state != NativePlaybackState.PLAYING }
        scenario?.close()
        phone.finishShownScreen()
        phone.context.getSharedPreferences("playback_restore", Context.MODE_PRIVATE).edit().clear().commit()
        phone.close()
    }

    /**
     * FTC-SHELL-025: a song pressed in the album plays on the phone, and the bar and its row show it
     * with their time moving; when it ends and Android plays the next one, both move to that song.
     */
    @Test
    fun ftcShell025TheBarAndTheRowFollowAPressedSongAndTheNextOne() {
        val app = phone.launch().also { scenario = it }
        val screen = phone.screen(app)
        phone.playTrack(screen, SHORT_TRACK)
        waitFollowing(screen, SHORT_TRACK)

        waitAdvanced()
        waitFollowing(screen, LONG_TRACK)
    }

    /**
     * FTC-SHELL-026: after One UI's relaunch (owner report, 2026-12-02, stable 14), which creates the
     * new screen before it destroys the playing one, a song pressed on the new page shows in the bar
     * at once, with no Pause press, and the bar and its row follow Android's advance.
     */
    @Test
    fun ftcShell026AfterARelaunchThatClearsTheTaskTheBarAndTheRowFollowThePhone() {
        val first = phone.launchFromLauncher()
        phone.playTrack(first, LONG_TRACK)
        waitFollowing(first, LONG_TRACK)

        phone.relaunchClearingTask()
        val relaunched = phone.shownScreen()
        phone.playTrack(relaunched, SHORT_TRACK)
        waitFollowing(relaunched, SHORT_TRACK, timeoutMs = AT_ONCE_MS)

        waitAdvanced()
        waitFollowing(relaunched, LONG_TRACK)
    }

    private fun waitAdvanced() =
        waitUntil("Android advanced to $LONG_TRACK", ADVANCE_WAIT_MS) {
            phone.playback().let { it.state == NativePlaybackState.PLAYING && it.currentTitle == LONG_TRACK }
        }

    /**
     * The bar names [title] and the fixture artist, the row of [title] offers Pause, and both times
     * then move on by [MOVED_SECONDS].
     */
    private fun waitFollowing(screen: Screen, title: String, timeoutMs: Long = FOLLOW_WAIT_MS) {
        var start: Shown? = null
        phone.waitShowing(screen, "the bar and the row show $title playing", timeoutMs) {
            shown(screen).takeIf { it.follows(title) }?.also { start = it } != null
        }
        val first = checkNotNull(start)
        phone.waitShowing(screen, "the bar's and the row's time move on from ${first.barTime} and ${first.rowTime}") {
            val now = shown(screen)
            now.follows(title) && now.barSeconds!! >= first.barSeconds!! + MOVED_SECONDS &&
                now.rowSeconds!! >= first.rowSeconds!! + MOVED_SECONDS
        }
    }

    private data class Shown(
        val barTitles: List<String>,
        val barArtists: List<String>,
        val barTime: String,
        val playingRows: List<String>,
        val rowTime: String,
    ) {
        val barSeconds get() = seconds(barTime)
        val rowSeconds get() = seconds(rowTime)

        fun follows(title: String) =
            barTitles.isNotEmpty() && barTitles.all { title in it } &&
                barArtists.isNotEmpty() && barArtists.all { ARTIST in it } &&
                playingRows == listOf(title) && barSeconds != null && rowSeconds != null

        private fun seconds(time: String) =
            Regex("""^(\d+):(\d{2})""").find(time)?.destructured?.let { (m, s) -> m.toInt() * 60 + s.toInt() }
    }

    /** What the page shows: every shown bar's title and artist, its time, and the rows offering Pause. */
    private fun shown(screen: Screen): Shown {
        val shown = phone.js(
            screen,
            """(() => {
              const visible = (element) => !!element && !element.hidden && element.getClientRects().length > 0;
              const texts = (selectors) => selectors.map((selector) => document.querySelector(selector))
                .filter(visible).map((element) => String(element.textContent || '').trim());
              const rows = [...document.querySelectorAll('#track-modal [data-track-row-path]')].filter(visible)
                .filter((row) => row.querySelector('.album-track-table__play')?.getAttribute('aria-label') === 'Pause track');
              return {
                barTitles: texts(['#player-title', '[data-compact-player-title-text]']),
                barArtists: texts(['#player-artist', '[data-compact-player-artist-text]']),
                barTime: texts(['#player-time'])[0] || '',
                playingRows: rows.map((row) => row.querySelector('.album-track-table__play').getAttribute('data-track-title')),
                rowTime: String(rows[0]?.querySelector('[data-track-duration-path]')?.textContent || '').trim(),
              };
            })()""",
        ) as JSONObject
        fun list(name: String) = shown.getJSONArray(name).let { array: JSONArray -> List(array.length()) { array.getString(it) } }
        return Shown(list("barTitles"), list("barArtists"), shown.getString("barTime"), list("playingRows"), shown.getString("rowTime"))
    }

    private companion object {
        const val MOVED_SECONDS = 2
        const val FOLLOW_WAIT_MS = 30_000L

        /** A press shows in the bar as soon as the phone sounds it. */
        const val AT_ONCE_MS = 15_000L

        /** The short song is 40 s long. */
        const val ADVANCE_WAIT_MS = 90_000L
    }
}
