package org.albumhaven.shell

import android.Manifest
import android.app.ActivityManager
import android.app.Notification
import android.app.NotificationManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.ServiceConnection
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSession
import android.media.session.PlaybackState
import android.os.Build
import android.os.IBinder
import android.service.notification.StatusBarNotification
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.albumhaven.playback.engine.FakeAhpcServer
import org.albumhaven.playback.engine.RATE
import org.albumhaven.playback.engine.SyntheticTrack
import org.albumhaven.shell.playback.NativePlaybackPort
import org.albumhaven.shell.playback.NativePlaybackState
import org.albumhaven.shell.playback.PLAIN_PAUSED_AFTER_MS
import org.albumhaven.shell.playback.PausedNotificationProvider
import org.albumhaven.shell.playback.PausedPlayerPolicy
import org.albumhaven.shell.playback.PlaybackServiceBinder
import org.albumhaven.shell.playback.PlaybackServiceHandle
import org.albumhaven.shell.playback.QueueItem
import org.albumhaven.shell.playback.QueueLoad
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Owner reports (2026-11-09) on the real playback service, its Media3 session and notification,
 * playing from a local origin at the debug build's address: the paused media card disappeared
 * after about a minute, and the notification's artist line lacked the album's year.
 */
@RunWith(AndroidJUnit4::class)
class PlaybackNotificationTest {
    private val context: Context = InstrumentationRegistry.getInstrumentation().targetContext
    private val track = SyntheticTrack(tag = 5, frames = 120L * RATE)
    private val short = SyntheticTrack(tag = 6, frames = 3L * RATE)
    // The real service decodes with the device's own decoders, which play real FLAC, not the fake codec.
    private val origin = DeviceOrigin(FakeAhpcServer(listOf(track, short)).also { it.realFlac = true }).start(DeviceOrigin.DEV_PORT)
    private var connection: ServiceConnection? = null
    private lateinit var handle: PlaybackServiceHandle
    private val item = item(track)

    private fun item(of: SyntheticTrack) = QueueItem(
        playbackRef = of.pcm.playbackRef,
        title = "Signal ${of.tag}",
        artist = "Device Artist",
        album = "Device Album",
        artworkUrl = null,
        durationMs = of.frames * 1000 / RATE,
        listenKey = "lk-${of.tag}",
        year = "1999",
    )

    @After
    fun tearDown() {
        // First: the service reads the policy in onCreate, and one restarted during this teardown (a stale start
        // intent after the stop) outlives it into the next test, which then got this test's plain card at 55 s.
        PausedPlayerPolicy.hidesPausedPlayer = false
        connection?.let { bound ->
            onMain { handle.port.stop() }
            context.unbindService(bound)
        }
        context.stopService(Intent(context, PlaybackService::class.java))
        waitUntil("service stopped") { playbackService() == null }
        origin.close()
        context.getSharedPreferences("playback_restore", Context.MODE_PRIVATE).edit().clear().commit()
    }

    @Test
    @PlaybackJob
    fun theNotificationShowsArtistAlbumAndYearAndNoRating() {
        play()
        val card = mediaNotification()!!
        assertEquals("Signal 5", card.extras.getCharSequence(Notification.EXTRA_TITLE).toString())
        assertEquals("Device Artist · Device Album · 1999", card.extras.getCharSequence(Notification.EXTRA_TEXT).toString())
        // Android 13 and later build the card from the session's metadata.
        val metadata = sessionMetadata(card)
        assertEquals("Device Artist · Device Album · 1999", metadata.getString(MediaMetadata.METADATA_KEY_ARTIST))
        assertNull(metadata.getRating(MediaMetadata.METADATA_KEY_RATING))
        assertNull(metadata.getRating(MediaMetadata.METADATA_KEY_USER_RATING))
        val shown = listOf(Notification.EXTRA_TITLE, Notification.EXTRA_TEXT, Notification.EXTRA_SUB_TEXT, Notification.EXTRA_INFO_TEXT)
            .mapNotNull { card.extras.getCharSequence(it)?.toString() }
        assertTrue("a rating shows on the card: $shown", shown.none { text -> text.any { it in "★☆⭐" } })
    }

    @Test
    @PlaybackJob
    fun thePausedMediaCardStaysWithTheServiceInTheForeground() {
        play()
        onMain { handle.port.pause() }
        waitUntil("paused") { handle.port.snapshot.state == NativePlaybackState.PAUSED }

        // The card disappeared about a minute after a pause; it must outlast that, still paused.
        val pausedAt = System.currentTimeMillis()
        while (System.currentTimeMillis() - pausedAt < PAUSED_WATCH_MS) {
            assertTrue("the paused card is gone", mediaNotification() != null)
            assertEquals("the service left the foreground", true, playbackService()?.foreground)
            Thread.sleep(1_000)
        }
        assertEquals(NativePlaybackState.PAUSED, handle.port.snapshot.state)
        val card = mediaNotification()!!
        assertEquals("Signal 5", card.extras.getCharSequence(Notification.EXTRA_TITLE).toString())
    }

    /**
     * Owner report on build 14 (0.11.65): after a pause the card disappeared about a minute later,
     * once the app was left. Leaving it ends the activity, which unbinds the shell; only Media3 and
     * System UI hold the service then. The paused card and its session stay past that minute, and
     * the card's own Play resumes.
     */
    @Test
    @NetworkDownloadsJob
    fun thePausedCardOutlivesTheAppBeingLeftAndItsPlayResumes() {
        play()
        onMain { handle.port.pause() }
        waitUntil("paused") { handle.port.snapshot.state == NativePlaybackState.PAUSED }
        val port = handle.port
        connection?.let { context.unbindService(it) }
        connection = null

        watchThePausedCardThenPlayFromIt(port)
    }

    /** Past the minute after which the owner's card went: the paused card, its service and session stay; its Play resumes. */
    private fun watchThePausedCardThenPlayFromIt(port: NativePlaybackPort) {
        val pausedAt = System.currentTimeMillis()
        while (System.currentTimeMillis() - pausedAt < PAUSED_WATCH_MS) {
            assertTrue("the paused card is gone", mediaNotification() != null)
            assertTrue("the playback service ended", playbackService() != null)
            Thread.sleep(1_000)
        }
        val card = mediaNotification()!!
        val session = MediaController(context, card.extras.getParcelable(Notification.EXTRA_MEDIA_SESSION)!!)
        assertEquals(PlaybackState.STATE_PAUSED, session.playbackState?.state)

        onMain { session.transportControls.play() }
        waitUntil("playing again from the card") { port.snapshot.state == NativePlaybackState.PLAYING }
        onMain { session.transportControls.stop() }
    }

    /**
     * The app swiped away from Recents while paused: Media3's default stopped the service with the
     * task, and the card went with it. The paused card stays past a minute and its Play resumes.
     */
    @Test
    @NetworkDownloadsJob
    fun thePausedCardOutlivesTheAppBeingSwipedAwayAndItsPlayResumes() {
        play()
        onMain { handle.port.pause() }
        waitUntil("paused") { handle.port.snapshot.state == NativePlaybackState.PAUSED }
        val port = handle.port
        connection?.let { context.unbindService(it) }
        connection = null
        onMain { playbackServiceInstance().onTaskRemoved(Intent()) }

        watchThePausedCardThenPlayFromIt(port)
    }

    /**
     * Owner, 2026-12-04: One UI hides a paused media player about a minute after the pause, from the
     * shade too, and re-posting it changes nothing. Where it does, the paused queue keeps its media
     * player until just before then and shows an ordinary "Paused" notification in its place: the
     * same ID with no media session, the song, artist line, Play and Next, ongoing in the foreground
     * and silent. Its Play resumes, and the media player comes back in its place.
     */
    @Test
    @PlaybackJob
    fun whereThePausedPlayerIsHiddenThePlainPausedNotificationTakesItsPlaceAndItsPlayBringsThePlayerBack() {
        PausedPlayerPolicy.hidesPausedPlayer = true
        // Android 13+ blocks an ordinary notification without the permission; the app asks for it once.
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            InstrumentationRegistry.getInstrumentation().uiAutomation.grantRuntimePermission(context.packageName, Manifest.permission.POST_NOTIFICATIONS)
        }
        play(item, item(short))
        val mediaId = checkNotNull(mediaPost()).id
        onMain { handle.port.pause() }
        waitUntil("paused") { handle.port.snapshot.state == NativePlaybackState.PAUSED }
        val pausedAt = System.currentTimeMillis()

        while (System.currentTimeMillis() - pausedAt < PLAIN_PAUSED_AFTER_MS - 5_000) {
            assertTrue("the media player went before One UI would hide it", mediaNotification() != null && plainPost() == null)
            Thread.sleep(1_000)
        }
        waitUntil("the plain Paused notification", 20_000) { plainPost() != null }
        val plain = checkNotNull(plainPost())
        assertEquals("the plain notification takes the player's ID", mediaId, plain.id)
        assertNull("a media player is still posted: ${posted()}", mediaNotification())
        val card = plain.notification
        assertEquals("Signal 5", card.extras.getCharSequence(Notification.EXTRA_TITLE).toString())
        assertEquals("Device Artist · Device Album · 1999", card.extras.getCharSequence(Notification.EXTRA_TEXT).toString())
        assertEquals("Paused", card.extras.getCharSequence(Notification.EXTRA_SUB_TEXT).toString())
        assertEquals(listOf("Play", "Next"), card.actions.map { it.title.toString() })
        assertEquals(Notification.CATEGORY_TRANSPORT, card.category)
        for (flag in listOf(Notification.FLAG_ONGOING_EVENT, Notification.FLAG_FOREGROUND_SERVICE, Notification.FLAG_ONLY_ALERT_ONCE)) {
            assertTrue("flag $flag missing: ${card.flags}", card.flags and flag != 0)
        }
        assertEquals("the service left the foreground", true, playbackService()?.foreground)
        val channel = context.getSystemService(NotificationManager::class.java).getNotificationChannel(card.channelId)
        assertEquals(NotificationManager.IMPORTANCE_DEFAULT, channel.importance)
        assertNull("the channel makes a sound", channel.sound)
        assertTrue("the channel vibrates", !channel.shouldVibrate())
        assertEquals(NativePlaybackState.PAUSED, handle.port.snapshot.state)

        card.actions.first().actionIntent.send()
        waitUntil("playing again from the plain notification") { handle.port.snapshot.state == NativePlaybackState.PLAYING }
        waitUntil("the media player back in its place") { mediaPost()?.id == mediaId && plainPost() == null }
    }

    /** Media3 leaves the foreground at most ten minutes after a pause; here its timeout is two seconds. */
    @Test
    @PlaybackJob
    fun thePausedCardOutlastsMedia3sForegroundTimeoutAndAStopStillLeavesTheForeground() {
        play()
        onMain { playbackServiceInstance().setForegroundServiceTimeoutMs(SHORT_TIMEOUT_MS) }
        onMain { handle.port.pause() }
        waitUntil("paused") { handle.port.snapshot.state == NativePlaybackState.PAUSED }

        val pausedAt = System.currentTimeMillis()
        while (System.currentTimeMillis() - pausedAt < SHORT_TIMEOUT_MS * 5) {
            assertTrue("the paused card is gone", mediaNotification() != null)
            assertEquals("the service left the foreground", true, playbackService()?.foreground)
            Thread.sleep(500)
        }
        onMain { handle.port.stop() }
        waitUntil("the stopped service out of the foreground") { playbackService()?.foreground != true }
    }

    @Test
    @PlaybackJob
    fun anEndedQueueLeavesTheForeground() {
        play(item(short))
        onMain { playbackServiceInstance().setForegroundServiceTimeoutMs(SHORT_TIMEOUT_MS) }
        waitUntil("the queue ended") { handle.port.snapshot.state == NativePlaybackState.ENDED }
        waitUntil("the ended service out of the foreground") { playbackService()?.foreground != true }
    }

    // Signing out leaves nothing of the account's playback: no sound, no queue, no card, no saved copy.
    @Test
    @PlaybackJob
    fun signingOutStopsPlaybackAndForgetsItsQueueCardAndSavedCopy() {
        play()
        onMain { handle.signedOut() }

        waitUntil("an empty, silent player") {
            handle.port.snapshot.items.isEmpty() && handle.port.snapshot.state != NativePlaybackState.PLAYING
        }
        waitUntil("the media card gone") { mediaNotification() == null || playbackService()?.foreground != true }
        val saved = context.getSharedPreferences("playback_restore", Context.MODE_PRIVATE).all
        assertTrue("the saved queue outlived signing out: $saved", saved.values.none { "Signal 5" in it.toString() })
    }

    private fun play(vararg queued: QueueItem = arrayOf(item)) {
        bindService()
        // Media3's own start of the last test's service, delivered after the teardown stopped it, can create the
        // service again before this test sets its policy; the instance ends itself once nothing binds it. A bind
        // in that moment got it, read the policy in onCreate as false, and posted no plain notification (API 29).
        if (showsPlainWhilePaused() != PausedPlayerPolicy.hidesPausedPlayer) {
            context.unbindService(checkNotNull(connection))
            connection = null
            context.stopService(Intent(context, PlaybackService::class.java))
            waitUntil("the previous test's service ended") { playbackService() == null }
            bindService()
            assertEquals("the service's paused-player policy", PausedPlayerPolicy.hidesPausedPlayer, showsPlainWhilePaused())
        }
        onMain { handle.port.loadQueue(QueueLoad(1, queued.toList(), 0, 0, null, autoplay = true)) }
        waitUntil("playing") { handle.port.snapshot.state == NativePlaybackState.PLAYING }
        // A pause before the first sound leaves Media3 buffering, which keeps no paused card (CI, API 29).
        waitUntil("audible") { handle.port.snapshot.positionMs > 0 }
        waitUntil("the media notification") { mediaNotification() != null && playbackService()?.foreground == true }
    }

    private fun bindService() {
        val bound = CountDownLatch(1)
        val serviceConnection = object : ServiceConnection {
            override fun onServiceConnected(name: ComponentName, binder: IBinder) {
                handle = (binder as PlaybackServiceBinder).handle
                bound.countDown()
            }

            override fun onServiceDisconnected(name: ComponentName) = Unit
        }
        assertTrue(context.bindService(PlaybackService.shellBindIntent(context), serviceConnection, Context.BIND_AUTO_CREATE))
        connection = serviceConnection
        assertTrue(bound.await(10, TimeUnit.SECONDS))
    }

    private fun mediaNotification(): Notification? = mediaPost()?.notification

    private fun posted() = context.getSystemService(NotificationManager::class.java).activeNotifications
        .map { "${it.id}/${it.notification.channelId}/${it.notification.extras.keySet().sorted()}" }

    private fun plainPost(): StatusBarNotification? =
        context.getSystemService(NotificationManager::class.java).activeNotifications
            .firstOrNull { it.notification.channelId == PausedNotificationProvider.CHANNEL_ID }

    private fun mediaPost(): StatusBarNotification? =
        context.getSystemService(NotificationManager::class.java).activeNotifications
            .firstOrNull { it.notification.extras.containsKey(Notification.EXTRA_MEDIA_SESSION) }

    private fun sessionMetadata(card: Notification): MediaMetadata {
        val token = card.extras.getParcelable<MediaSession.Token>(Notification.EXTRA_MEDIA_SESSION)!!
        return MediaController(context, token).metadata!!
    }

    @Suppress("DEPRECATION") // Still lists the caller's own services, which is all this needs.
    private fun playbackService(): ActivityManager.RunningServiceInfo? =
        context.getSystemService(ActivityManager::class.java).getRunningServices(Int.MAX_VALUE)
            .firstOrNull { it.service.className == PlaybackService::class.java.name && it.service.packageName == context.packageName }

    /** The service this test bound, to shorten Media3's timeout through its public setter. */
    private fun playbackServiceInstance(): PlaybackService {
        val owner = handle.javaClass.declaredFields.first { it.type == PlaybackService::class.java }
        return owner.apply { isAccessible = true }.get(handle) as PlaybackService
    }

    /** Whether the bound service read [PausedPlayerPolicy.hidesPausedPlayer] as true in onCreate: it then has a paused-card schedule. */
    private fun showsPlainWhilePaused(): Boolean {
        val field = PlaybackService::class.java.declaredFields.firstOrNull { it.name == "pausedCard" }
            ?: throw AssertionError("PlaybackService has no field pausedCard; this test reads it to see which paused-player policy the bound service took")
        return field.apply { isAccessible = true }.get(playbackServiceInstance()) != null
    }

    private fun onMain(block: () -> Unit) = InstrumentationRegistry.getInstrumentation().runOnMainSync(block)

    private companion object {
        /** Longer than the "about a minute" after which the owner's paused card disappeared. */
        const val PAUSED_WATCH_MS = 75_000L
        const val SHORT_TIMEOUT_MS = 2_000L
    }
}
