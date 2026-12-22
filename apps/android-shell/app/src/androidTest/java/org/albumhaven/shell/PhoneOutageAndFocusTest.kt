package org.albumhaven.shell

import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.PowerManager
import android.os.SystemClock
import androidx.test.core.app.ActivityScenario
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.albumhaven.shell.RealServerPhone.Companion.LONG_TRACK
import org.albumhaven.shell.RealServerPhone.Companion.PLAYBACK_UNAVAILABLE
import org.albumhaven.shell.RealServerPhone.Companion.SHORT_TRACK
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
 * The phone alone against the real server (see [RealServerPhone]): the emulator's own network goes
 * away mid-song, and a call takes audio focus before the song ends into the next with the screen off.
 */
@RealServerJob
@RunWith(AndroidJUnit4::class)
class PhoneOutageAndFocusTest {
    private val phone = RealServerPhone().start()
    private var scenario: ActivityScenario<ShellActivity>? = null

    @After
    fun tearDown() {
        phone.wake()
        phone.stopPlayback()
        waitUntil("the phone stopped") { phone.playback().state != NativePlaybackState.PLAYING }
        scenario?.close()
        phone.close()
    }

    /**
     * FTC-SHELL-018: airplane mode for 45 s mid-song. What had arrived keeps playing through it, with
     * no "Playback unavailable" anywhere, and the phone renews its claim once the network is back.
     */
    @Test
    fun ftcShell018AirplaneModeMidSongPlaysOnFromReceivedAudioAndRenewsTheClaimOnReturn() {
        val app = phone.launch().also { scenario = it }
        phone.playTrack(app, LONG_TRACK)
        // Long enough for the engine to hold minutes of the song ahead.
        waitUntil("fifteen seconds heard") {
            phone.playback().let { it.state == NativePlaybackState.PLAYING && it.positionMs >= 15_000 }
        }
        val clientId = phone.playback().clientId
        assertTrue(phone.serverClaim(clientId).getBoolean("is_playing_here"))

        phone.setNetwork(on = false)
        val cutAt = SystemClock.elapsedRealtime()
        val heardAtCut = phone.playback().positionMs
        var last = heardAtCut
        while (SystemClock.elapsedRealtime() - cutAt < OUTAGE_MS) {
            val snapshot = phone.playback()
            assertEquals("the native player during the outage", NativePlaybackState.PLAYING, snapshot.state)
            assertTrue("output went back from $last to ${snapshot.positionMs}", snapshot.positionMs >= last)
            last = snapshot.positionMs
            val shown = phone.player(app)
            assertTrue("the title during the outage: ${shown.title}", LONG_TRACK in shown.title)
            assertEquals("the play button during the outage", "Pause", shown.playLabel)
            assertEquals("the playing-elsewhere overlay during the outage", "", shown.elsewhere)
            assertFalse("the page says $PLAYBACK_UNAVAILABLE", PLAYBACK_UNAVAILABLE in shown.pageText)
            Thread.sleep(250)
        }
        assertFalse("the server became reachable during the outage", phone.serverReachable())
        val heardDuringOutage = phone.playback().positionMs - heardAtCut
        // Real time, less a quarter-second sampling step: the output never ran dry or paused.
        assertTrue("heard $heardDuringOutage ms of a ${OUTAGE_MS} ms outage", heardDuringOutage >= OUTAGE_MS - 1_000)

        phone.setNetwork(on = true)
        val back = Instant.now()
        // Before the outage the last renewal ran out by its start plus the 30 s lease, 15 s before now.
        waitUntil("the claim renewed after the network came back", 30_000) {
            val claim = phone.serverClaim(clientId)
            claim.getBoolean("is_playing_here") &&
                OffsetDateTime.parse(claim.getString("expiresAt")).toInstant().isAfter(back.plusSeconds(5))
        }
        val shown = phone.player(app)
        assertTrue(LONG_TRACK in shown.title)
        assertEquals("Pause", shown.playLabel)
        assertEquals("", shown.elsewhere)
        assertFalse(PLAYBACK_UNAVAILABLE in shown.pageText)
        assertEquals(NativePlaybackState.PLAYING, phone.playback().state)
    }

    /**
     * FTC-SHELL-019: a call takes audio focus and the song pauses until the call gives it back; then,
     * with the screen off, the song ends into the next one, which the phone publishes to its media
     * card and to the server's claim.
     */
    @Test
    fun ftcShell019ACallPausesUntilFocusReturnsAndTheNextSongPlaysAndIsPublishedWithTheScreenOff() {
        val app = phone.launch().also { scenario = it }
        phone.playTrack(app, SHORT_TRACK)
        waitUntil("three seconds heard") {
            phone.playback().let { it.state == NativePlaybackState.PLAYING && it.positionMs >= 3_000 }
        }

        val audio = phone.context.getSystemService(AudioManager::class.java)
        val call = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build(),
            )
            .setOnAudioFocusChangeListener { }
            .build()
        assertEquals(AudioManager.AUDIOFOCUS_REQUEST_GRANTED, audio.requestAudioFocus(call))
        waitUntil("the song paused for the call", 5_000) { phone.playback().state != NativePlaybackState.PLAYING }
        // The pause fades out over a few milliseconds of output first.
        Thread.sleep(500)
        val heldAt = phone.playback().positionMs
        val callStarted = SystemClock.elapsedRealtime()
        while (SystemClock.elapsedRealtime() - callStarted < CALL_MS) {
            val snapshot = phone.playback()
            assertTrue("heard during the call: ${snapshot.state} at ${snapshot.positionMs}", snapshot.state != NativePlaybackState.PLAYING)
            assertEquals("output moved during the call", heldAt, snapshot.positionMs)
            Thread.sleep(250)
        }
        waitUntil("the page shows the song paused") { phone.player(app).playLabel == "Play" }

        audio.abandonAudioFocusRequest(call)
        waitUntil("the song resumed once the call gave focus back", 5_000) { phone.playback().state == NativePlaybackState.PLAYING }
        waitUntil("output past where the call held it") { phone.playback().positionMs >= heldAt + 2_000 }
        waitUntil("the page shows the song playing") { phone.player(app).playLabel == "Pause" }
        assertTrue(phone.playback().positionMs < SHORT_SONG_MS - 10_000)

        phone.screenOff()
        waitUntil("the next song with the screen off", SHORT_SONG_MS + 30_000) {
            phone.playback().let {
                it.items.getOrNull(it.currentIndex ?: -1)?.title == LONG_TRACK &&
                    it.state == NativePlaybackState.PLAYING && it.positionMs >= 2_000
            }
        }
        assertFalse("the screen came on", phone.context.getSystemService(PowerManager::class.java).isInteractive)
        val snapshot = phone.playback()
        waitUntil("the media card shows the next song") { phone.mediaCardTitle() == LONG_TRACK }
        waitUntil("the server's claim carries the next song", 30_000) {
            val claim = phone.serverClaim(snapshot.clientId)
            claim.getBoolean("is_playing_here") && claim.optJSONObject("track")?.optString("title") == LONG_TRACK
        }

        phone.wake()
        waitUntil("the page shows the next song playing") {
            phone.player(app).let { LONG_TRACK in it.title && it.playLabel == "Pause" }
        }
    }

    private companion object {
        const val OUTAGE_MS = 45_000L
        const val CALL_MS = 5_000L
        const val SHORT_SONG_MS = 40_000L
    }
}
