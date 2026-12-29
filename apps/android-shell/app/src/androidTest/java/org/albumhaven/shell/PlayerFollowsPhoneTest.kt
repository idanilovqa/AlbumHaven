package org.albumhaven.shell

import android.content.Context
import android.net.Uri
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
import org.junit.Assert.assertNotNull
import org.junit.Test
import org.junit.runner.RunWith

/**
 * The page follows the song the phone plays, as the user sees it: the player bar's title, artist and
 * moving time, and the album's track row with its Pause button and moving time. The phone alone
 * against the real server (see [RealServerPhone]); the fixture's short song ends into the long one,
 * so Android advances by itself.
 */
@RealServerJob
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
        // The page an update kept, and when the updated app showed it.
        phone.context.getSharedPreferences("shell", Context.MODE_PRIVATE).edit()
            .remove("update_page").remove("update_page_shown_at").commit()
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

        val relaunched = phone.relaunchClearingTask()
        phone.playTrack(relaunched, SHORT_TRACK)
        waitFollowing(relaunched, SHORT_TRACK, timeoutMs = AT_ONCE_MS)

        waitAdvanced()
        waitFollowing(relaunched, LONG_TRACK)
    }

    /**
     * FTC-SHELL-027: after an in-app update (owner reports, 2026-12-04, phone log 02:17:20 to 02:17:22),
     * the updated app reopens itself on the page Update was pressed on, and 1.6 s later One UI starts
     * it again from its launcher entry, clearing the task. That second screen, the one that stays, shows
     * the same Album Details, not Home, and a song pressed in it shows in the bar and its row with their
     * time moving. The package itself is not replaced here (scripts/ci/android-update-e2e.py does that):
     * the shell keeps the page as Update does, and the old screen ends as Android ends the old app.
     */
    @Test
    fun ftcShell027AfterAnUpdateAndOneUisRelaunchTheKeptAlbumDetailsStaysAndTheBarAndRowFollow() {
        val before = phone.launchFromLauncher()
        phone.openAlbum(before, SHORT_TRACK)
        val kept = checkNotNull(phone.address(before))
        assertNotNull("Album Details at phone width keeps its album in the address: $kept", albumIn(kept))
        // What Update keeps before Android replaces the package (ShellActivity.prepareForPackageReplacement).
        ShellPreferences(phone.context).keepUpdatePage(kept)
        phone.finishShownScreen()

        val reopened = phone.startAsUpdateFollowUp()
        waitShowingAlbum(reopened, kept, "the app its update follow-up reopened")
        Thread.sleep(ONE_UI_RELAUNCH_MS)
        val relaunched = phone.relaunchClearingTask()
        waitShowingAlbum(relaunched, kept, "the screen One UI's relaunch left")
        // Still that page once the replaced screen is gone and the new one has settled.
        Thread.sleep(SETTLE_MS)
        waitShowingAlbum(relaunched, kept, "the settled screen", timeoutMs = 1_000)

        phone.tap(relaunched, phone.playButton(SHORT_TRACK))
        waitFollowing(relaunched, SHORT_TRACK)
    }

    /** [screen] shows the album [kept] names: its address and its open details with the fixture's rows. */
    private fun waitShowingAlbum(screen: Screen, kept: String, what: String, timeoutMs: Long = FOLLOW_WAIT_MS) {
        val album = albumIn(kept)
        phone.waitShowing(screen, "$what shows Album Details $album", timeoutMs) {
            phone.address(screen)?.let(::albumIn) == album &&
                phone.visible(screen, phone.playButton(SHORT_TRACK)) && phone.visible(screen, phone.playButton(LONG_TRACK))
        }
    }

    private fun albumIn(url: String): String? = Uri.parse(url).let { uri ->
        uri.getQueryParameter("mobile_album")?.takeIf { uri.getQueryParameter("mobile_page") == "album" }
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
        val length: Int,
        val playingRows: List<String>,
        val rowTime: String,
    ) {
        val barSeconds get() = RealServerPhone.heardSeconds(barTime, length)
        val rowSeconds get() = RealServerPhone.heardSeconds(rowTime, length)

        fun follows(title: String) =
            barTitles.isNotEmpty() && barTitles.all { title in it } &&
                barArtists.isNotEmpty() && barArtists.all { ARTIST in it } &&
                playingRows == listOf(title) && barSeconds != null && rowSeconds != null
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
                length: Math.round(Number(document.querySelector('#player-timeline')?.max) || 0),
                playingRows: rows.map((row) => row.querySelector('.album-track-table__play').getAttribute('data-track-title')),
                rowTime: String(rows[0]?.querySelector('[data-track-duration-path]')?.textContent || '').trim(),
              };
            })()""",
        ) as JSONObject
        fun list(name: String) = shown.getJSONArray(name).let { array: JSONArray -> List(array.length()) { array.getString(it) } }
        return Shown(list("barTitles"), list("barArtists"), shown.getString("barTime"), shown.getInt("length"), list("playingRows"), shown.getString("rowTime"))
    }

    private companion object {
        const val MOVED_SECONDS = 2

        /** One UI's relaunch came 1.6 s after the updated app's own start (02:17:20.762 to 02:17:22.364). */
        const val ONE_UI_RELAUNCH_MS = 1_600L
        const val SETTLE_MS = 3_000L
        const val FOLLOW_WAIT_MS = 30_000L

        /** A press shows in the bar as soon as the phone sounds it. */
        const val AT_ONCE_MS = 15_000L

        /** The short song is 40 s long. */
        const val ADVANCE_WAIT_MS = 90_000L
    }
}
