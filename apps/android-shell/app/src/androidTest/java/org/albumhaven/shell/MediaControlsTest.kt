package org.albumhaven.shell

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.media.session.PlaybackState
import android.os.SystemClock
import android.view.KeyEvent
import android.view.accessibility.AccessibilityNodeInfo
import androidx.lifecycle.Lifecycle
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.uiautomator.By
import org.albumhaven.shell.RealServerPhone.Companion.LONG_TRACK
import org.albumhaven.shell.RealServerPhone.Companion.SHORT_TRACK
import org.albumhaven.shell.RealServerPhone.MediaCard
import org.albumhaven.shell.playback.NativePlaybackState
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.time.Instant
import java.time.OffsetDateTime

/**
 * The phone alone against the real server (see [RealServerPhone]), driven from outside the page the
 * way Android's own controls drive it: media keys, a Bluetooth device's commands, headphones coming
 * out, swiping the app away from Recents, and a media key with no app open.
 */
@RealServerJob
@RunWith(AndroidJUnit4::class)
class MediaControlsTest {
    private val phone = RealServerPhone().start()
    private var scenario: ActivityScenario<ShellActivity>? = null

    @After
    fun tearDown() {
        phone.wake()
        // Binds first: a test may have let the service go and a media key started it again.
        phone.playback()
        phone.stopPlayback()
        waitUntil("the phone stopped") { phone.playback().state != NativePlaybackState.PLAYING }
        scenario?.close()
        phone.context.getSharedPreferences("playback_restore", Context.MODE_PRIVATE).edit().clear().commit()
        phone.close()
    }

    /**
     * FTC-SHELL-020: a media key's Pause pauses the song and its Play resumes it, as the same keys
     * from a wired headset do with the screen off: the page's button and time, the media card and
     * the output all follow, and nothing is heard while paused.
     */
    @Test
    fun ftcShell020MediaKeysPauseAndResumeTheSong() {
        val app = phone.launch().also { scenario = it }
        phone.playTrack(app, LONG_TRACK)
        waitPlaying(LONG_TRACK, heardMs = 5_000)
        waitShownPlaying(app, LONG_TRACK)

        phone.mediaKey(KeyEvent.KEYCODE_MEDIA_PAUSE)
        waitPaused(app, LONG_TRACK)
        val shownAtPause = phone.player(app).shownSeconds
        assertHeld(app, "paused by the media key")

        val heldAt = phone.playback().positionMs
        phone.mediaKey(KeyEvent.KEYCODE_MEDIA_PLAY)
        waitUntil("playing again from the media key", KEY_WAIT_MS) { phone.playback().state == NativePlaybackState.PLAYING }
        waitUntil("output past where the media key paused it") { phone.playback().positionMs >= heldAt + 2_000 }
        waitShownPlaying(app, LONG_TRACK)
        phone.waitShowing(app, "the page's time past where the media key paused it") {
            (phone.player(app).shownSeconds ?: 0) >= (shownAtPause ?: 0) + 2
        }

        // A wired headset's play/pause button with the screen off. With the screen off Android's window
        // policy hands a hardware media key straight to the media session service, which `cmd
        // media_session dispatch` does from the shell. (An injected `input keyevent` instead waits
        // for a focused window, and with the screen off there is none.)
        phone.screenOff()
        phone.shell("cmd media_session dispatch play-pause")
        waitUntil("paused by the headset key", KEY_WAIT_MS) { phone.playback().state == NativePlaybackState.PAUSED }
        waitUntil("the media card shows the song paused") { phone.mediaCard() == MediaCard(LONG_TRACK, PlaybackState.STATE_PAUSED) }
        assertHeld(app = null, "paused by the headset key")
        val heldByHeadset = phone.playback().positionMs
        phone.shell("cmd media_session dispatch play-pause")
        waitUntil("playing again from the headset key", KEY_WAIT_MS) { phone.playback().state == NativePlaybackState.PLAYING }
        waitUntil("output past where the headset key paused it") { phone.playback().positionMs >= heldByHeadset + 2_000 }
        waitUntil("the media card shows the song playing") { phone.mediaCard() == MediaCard(LONG_TRACK, PlaybackState.STATE_PLAYING) }
        phone.wake()
        waitShownPlaying(app, LONG_TRACK)
    }

    /**
     * FTC-SHELL-021: a Bluetooth device's Next and Previous move to the next and the previous song
     * of the queue, as a media key's Next does, and the page and the media card show each song.
     */
    @Test
    fun ftcShell021BluetoothAndMediaKeyNextAndPreviousMoveThroughTheQueue() {
        val app = phone.launch().also { scenario = it }
        phone.playTrack(app, SHORT_TRACK)
        waitPlaying(SHORT_TRACK, heardMs = 2_000)
        waitShownPlaying(app, SHORT_TRACK)
        waitUntil("the media card shows $SHORT_TRACK's cover") { phone.mediaCardHasArt(SHORT_TRACK) }

        bluetooth(KeyEvent.KEYCODE_MEDIA_NEXT)
        waitPlaying(LONG_TRACK, heardMs = 1_000)
        waitShownPlaying(app, LONG_TRACK)
        // Owner, Dec 5: after Next from the card, the card showed no art.
        waitUntil("the media card shows $LONG_TRACK's cover after Next") { phone.mediaCardHasArt(LONG_TRACK) }

        bluetooth(KeyEvent.KEYCODE_MEDIA_PREVIOUS)
        waitPlaying(SHORT_TRACK, heardMs = 1_000)
        waitShownPlaying(app, SHORT_TRACK)

        phone.mediaKey(KeyEvent.KEYCODE_MEDIA_NEXT)
        waitPlaying(LONG_TRACK, heardMs = 1_000)
        waitShownPlaying(app, LONG_TRACK)
    }

    /**
     * FTC-SHELL-022: headphones coming out pause the song at once, and it stays paused: the page
     * offers Play, the media card shows it paused and nothing more is heard until the user plays.
     *
     * Android's becoming-noisy broadcast is protected: only the system (or root) may send it, the
     * shell may not, and the emulator has no headset to unplug. The test sends the platform's own
     * broadcast from the emulator image's root shell, so it reaches the app's real receiver as
     * Android's audio service would deliver it; the audio route itself does not change.
     */
    @Test
    fun ftcShell022HeadphonesComingOutPauseTheSongAndItStaysPaused() {
        val root = phone.shell("su 0 id -u").trim()
        assertEquals("a root shell to send Android's protected becoming-noisy broadcast (google_apis images have one): $root", "0", root)
        val app = phone.launch().also { scenario = it }
        phone.playTrack(app, LONG_TRACK)
        waitPlaying(LONG_TRACK, heardMs = 5_000)
        waitShownPlaying(app, LONG_TRACK)

        val sent = phone.shell("su 0 am broadcast -a ${AudioManager.ACTION_AUDIO_BECOMING_NOISY} -p ${phone.context.packageName}")
        assertFalse("the becoming-noisy broadcast: $sent", "exception" in sent.lowercase())
        waitUntil("paused by the headphones coming out", KEY_WAIT_MS) { phone.playback().state == NativePlaybackState.PAUSED }
        waitShownPaused(app, LONG_TRACK)
        assertHeld(app, "after the headphones came out", holdMs = NOISY_HOLD_MS)
        assertEquals(MediaCard(LONG_TRACK, PlaybackState.STATE_PAUSED), phone.mediaCard())
        assertEquals("Play", phone.player(app).playLabel)
    }

    /**
     * FTC-SHELL-023: swiping the app away from Recents while a song plays leaves the song playing:
     * the media card stays with the song playing, the output keeps time and the server still has
     * the phone playing. (Media3's rule, which [PlaybackService] keeps: a paused or stopped player
     * would stop with the task instead.)
     *
     * Driven as the user does it, through Recents and the app's card, rather than
     * `AppTask.finishAndRemoveTask`, which removes the task without asking to end the process. The
     * card is closed with its own Close action, the one TalkBack offers: the launcher dismisses the
     * task exactly as it does for a fling up. An injected fling is not used. On the API 36 emulator
     * it reaches the launcher about 5 s late (Overview keeps the app as a live tile), and the launcher
     * then dismisses the card in some runs and not in others.
     */
    @Test
    fun ftcShell023SwipingTheAppAwayWhileASongPlaysKeepsItPlayingWithItsMediaCard() {
        val app = phone.launch().also { scenario = it }
        phone.playTrack(app, LONG_TRACK)
        waitPlaying(LONG_TRACK, heardMs = 5_000)
        waitShownPlaying(app, LONG_TRACK)
        val clientId = phone.playback().clientId

        val device = phone.device
        val label = phone.context.getString(R.string.app_name)
        assertTrue(device.pressRecentApps())
        waitUntil("Recents shows the app's card", RECENTS_WAIT_MS) {
            device.currentPackageName != phone.context.packageName &&
                (device.hasObject(By.descContains(label)) || device.hasObject(By.textContains(label)))
        }
        device.waitForIdle()
        var card: Pair<AccessibilityNodeInfo, AccessibilityNodeInfo.AccessibilityAction>? = null
        waitUntil({ "the app's card in Recents with a Close action; Recents offers ${recentsActions()}" }, RECENTS_WAIT_MS) {
            card = closableCard(label)
            card != null
        }
        val (node, close) = checkNotNull(card)
        assertTrue("the card's ${close.label} action", node.performAction(close.id))
        // ActivityScenario starts the app's screen from a bootstrap activity of the test, so the task
        // is told by the screen it shows, not by being the app's only one.
        val tasks = phone.context.getSystemService(ActivityManager::class.java)
        val shownTasks = { tasks.appTasks.mapNotNull { it.taskInfo.topActivity?.className } }
        waitUntil({ "the app's task gone from Recents; tasks show ${shownTasks()}" }, RECENTS_WAIT_MS) {
            ShellActivity::class.java.name !in shownTasks()
        }
        waitUntil("the app's screen closed") { app.state == Lifecycle.State.DESTROYED }
        val removed = Instant.now()
        device.pressHome()

        val removedAt = SystemClock.elapsedRealtime()
        val heardAtRemoval = phone.playback().positionMs
        var last = heardAtRemoval
        while (SystemClock.elapsedRealtime() - removedAt < AFTER_REMOVAL_MS) {
            val snapshot = phone.playback()
            assertEquals("the native player after the swipe", NativePlaybackState.PLAYING, snapshot.state)
            assertEquals(LONG_TRACK, snapshot.currentTitle)
            assertTrue("output went back from $last to ${snapshot.positionMs}", snapshot.positionMs >= last)
            last = snapshot.positionMs
            assertEquals("the media card after the swipe", MediaCard(LONG_TRACK, PlaybackState.STATE_PLAYING), phone.mediaCard())
            assertTrue("the playback service ended", phone.playbackServiceRunning())
            Thread.sleep(250)
        }
        val heard = phone.playback().positionMs - heardAtRemoval
        assertTrue("heard $heard ms in the $AFTER_REMOVAL_MS ms after the swipe", heard >= AFTER_REMOVAL_MS - 1_000)
        waitUntil("the claim renewed after the swipe", 40_000) {
            val claim = phone.serverClaim(clientId)
            claim.getBoolean("is_playing_here") &&
                OffsetDateTime.parse(claim.getString("expiresAt")).toInstant().isAfter(removed.plusSeconds(5))
        }
    }

    /**
     * FTC-SHELL-024: with the app closed and its playback service gone, a media key's Play resumes
     * the saved song where it was paused, without opening the app: the media card shows it
     * playing, the server has the phone playing it, and opening the app shows it playing.
     *
     * The test runs inside the app's process, so the process itself cannot die; the service is
     * stopped and destroyed instead, and the one the key starts restores the saved queue from
     * storage exactly as a new process's would.
     */
    @Test
    fun ftcShell024AMediaKeyWithTheAppClosedResumesTheSavedSongWhereItPaused() {
        val app = phone.launch().also { scenario = it }
        phone.playTrack(app, LONG_TRACK)
        waitPlaying(LONG_TRACK, heardMs = 12_000)
        phone.mediaKey(KeyEvent.KEYCODE_MEDIA_PAUSE)
        waitPaused(app, LONG_TRACK)
        val pausedAt = phone.playback().positionMs

        app.close()
        scenario = null
        phone.unbindPlayback()
        phone.context.stopService(Intent(phone.context, PlaybackService::class.java))
        waitUntil("the playback service gone", SERVICE_WAIT_MS) { !phone.playbackServiceRunning() }
        // The service leaves the running list before its onDestroy releases the session; a key sent
        // in between reaches the closing session and is lost.
        waitUntil({ "Android has no media session of the app left; ${mediaButtonRouting()}" }, SERVICE_WAIT_MS) {
            "media button session is null" in mediaButtonRouting().lowercase()
        }

        // Injected as a key reaches Android from a keyboard or headset, so the system routes it to the
        // last media session's button receiver; the app's own process has no session left to send it.
        val keyAt = SystemClock.elapsedRealtime()
        phone.shell("input keyevent KEYCODE_MEDIA_PLAY")
        waitUntil({ "the media key started the playback service; ${mediaButtonRouting()}" }, SERVICE_WAIT_MS) {
            phone.playbackServiceRunning()
        }
        waitUntil("the media card shows the saved song playing", SERVICE_WAIT_MS) {
            phone.mediaCard() == MediaCard(LONG_TRACK, PlaybackState.STATE_PLAYING)
        }
        val resumed = phone.playback()
        assertEquals(NativePlaybackState.PLAYING, resumed.state)
        assertEquals(LONG_TRACK, resumed.currentTitle)
        val sinceKey = SystemClock.elapsedRealtime() - keyAt
        assertTrue(
            "resumed at ${resumed.positionMs} ms, paused at $pausedAt ms, $sinceKey ms ago",
            resumed.positionMs >= pausedAt - 1_000 && resumed.positionMs <= pausedAt + sinceKey + 1_000,
        )
        waitUntil("output past where it was paused") { phone.playback().positionMs >= pausedAt + 2_000 }
        waitUntil("the server's claim has the phone playing the saved song", 30_000) {
            val claim = phone.serverClaim(resumed.clientId)
            claim.getBoolean("is_playing_here") && claim.optJSONObject("track")?.optString("title") == LONG_TRACK
        }

        val reopened = phone.launch().also { scenario = it }
        waitShownPlaying(reopened, LONG_TRACK)
    }

    private fun waitPlaying(title: String, heardMs: Long) = waitUntil("$title playing, ${heardMs / 1000} s heard") {
        phone.playback().let { it.state == NativePlaybackState.PLAYING && it.currentTitle == title && it.positionMs >= heardMs }
    }

    private fun waitShownPlaying(app: ActivityScenario<ShellActivity>, title: String) {
        phone.waitShowing(app, "the page shows $title playing") { phone.player(app).let { title in it.title && it.playLabel == "Pause" } }
        waitUntil("the media card shows $title playing") { phone.mediaCard() == MediaCard(title, PlaybackState.STATE_PLAYING) }
    }

    private fun waitShownPaused(app: ActivityScenario<ShellActivity>, title: String) {
        phone.waitShowing(app, "the page shows $title paused") { phone.player(app).let { title in it.title && it.playLabel == "Play" } }
        waitUntil("the media card shows $title paused") { phone.mediaCard() == MediaCard(title, PlaybackState.STATE_PAUSED) }
    }

    /** Paused by Android's controls: the native player, then the page and the media card. */
    private fun waitPaused(app: ActivityScenario<ShellActivity>, title: String) {
        waitUntil("$title paused", KEY_WAIT_MS) { phone.playback().state == NativePlaybackState.PAUSED }
        waitShownPaused(app, title)
    }

    /**
     * Nothing is heard for [holdMs]: the player stays paused where it is, and the page's time (when
     * [app] is given) stays put. The hold starts once the pause's fade-out, a few dozen milliseconds
     * of output played after the player reports paused, has settled.
     */
    private fun assertHeld(app: ActivityScenario<ShellActivity>?, what: String, holdMs: Long = HOLD_MS) {
        Thread.sleep(FADE_MS)
        val heldAt = phone.playback().positionMs
        val shownAt = app?.let { phone.player(it).shownSeconds }
        val since = SystemClock.elapsedRealtime()
        while (SystemClock.elapsedRealtime() - since < holdMs) {
            val snapshot = phone.playback()
            assertEquals("the native player $what", NativePlaybackState.PAUSED, snapshot.state)
            assertEquals("output moved $what", heldAt, snapshot.positionMs)
            Thread.sleep(250)
        }
        if (app != null) assertEquals("the page's time moved $what", shownAt, phone.player(app).shownSeconds)
    }

    /** [waitUntil], with a timeout message read only when it times out. */
    private fun waitUntil(what: () -> String, timeoutMs: Long, condition: () -> Boolean) {
        try {
            waitUntil("", timeoutMs, condition)
        } catch (timedOut: AssertionError) {
            throw AssertionError("Timed out waiting for ${what()}", timedOut)
        }
    }

    /**
     * The app's card on the Recents screen and the card's Close action, or null until the card has
     * one. A card is a node labelled with the app, or one whose descendants are, that offers Close.
     */
    private fun closableCard(label: String): Pair<AccessibilityNodeInfo, AccessibilityNodeInfo.AccessibilityAction>? {
        val cards = recentsNodes().mapNotNull { node -> node.closeAction()?.let { node to it } }
            .filter { (node, _) -> node.mentions(label) }
        check(cards.size <= 1) { "more than one card of the app in Recents: ${cards.map { it.first.contentDescription }}" }
        return cards.singleOrNull()
    }

    /** What each node on the screen offers, for a timeout message. */
    private fun recentsActions(): String =
        recentsNodes().filter { it.actionList.any { action -> action.label != null } }
            .joinToString(" | ") { node -> "${node.contentDescription ?: node.text}: ${node.actionList.mapNotNull { it.label }}" }

    private fun recentsNodes(): List<AccessibilityNodeInfo> {
        val nodes = mutableListOf<AccessibilityNodeInfo>()
        val pending = ArrayDeque(listOfNotNull(phone.instrumentation.uiAutomation.rootInActiveWindow))
        while (pending.isNotEmpty()) {
            val node = pending.removeFirst()
            nodes += node
            for (index in 0 until node.childCount) node.getChild(index)?.let(pending::addLast)
        }
        return nodes
    }

    private fun AccessibilityNodeInfo.closeAction(): AccessibilityNodeInfo.AccessibilityAction? =
        actionList.firstOrNull { it.label?.toString().equals("Close", ignoreCase = true) }

    private fun AccessibilityNodeInfo.mentions(label: String): Boolean =
        listOfNotNull(contentDescription, text).any { label in it } ||
            (0 until childCount).any { index -> getChild(index)?.mentions(label) == true }

    /** Where Android sends media keys now, from its media session service's own report. */
    private fun mediaButtonRouting(): String =
        phone.shell("dumpsys media_session").lines()
            .filter { "media button" in it.lowercase() || "mediabuttonreceiver" in it.lowercase() }
            .joinToString(" | ") { it.trim() }

    /** A paired Bluetooth device's button: its AVRCP commands reach the playing session's controller as media button events. */
    private fun bluetooth(keyCode: Int) {
        val session = checkNotNull(phone.mediaCardSession()) { "no media card to send the Bluetooth button to" }
        assertTrue(session.dispatchMediaButtonEvent(KeyEvent(KeyEvent.ACTION_DOWN, keyCode)))
        assertTrue(session.dispatchMediaButtonEvent(KeyEvent(KeyEvent.ACTION_UP, keyCode)))
    }

    private companion object {
        const val KEY_WAIT_MS = 5_000L
        const val FADE_MS = 500L
        const val HOLD_MS = 4_000L
        const val NOISY_HOLD_MS = 10_000L
        const val AFTER_REMOVAL_MS = 15_000L
        const val RECENTS_WAIT_MS = 10_000L
        const val SERVICE_WAIT_MS = 30_000L
    }
}
