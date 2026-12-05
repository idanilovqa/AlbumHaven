package org.albumhaven.shell.playback

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.content.Context
import android.os.Bundle
import androidx.annotation.OptIn
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import androidx.core.graphics.drawable.IconCompat
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.CommandButton
import androidx.media3.session.MediaNotification
import androidx.media3.session.MediaSession
import com.google.common.collect.ImmutableList
import org.albumhaven.shell.R

/**
 * Media3's own media notification, and while [card] is [PausedCard.PLAIN] an ordinary notification
 * for the same ID with no media style and no session, so One UI lists it like any other (owner,
 * 2026-12-04). Media3 stamps its session onto every notification it posts, so the service posts the
 * [plain] one itself, in its foreground notification's place. It says Paused and shows the song, the
 * artist line and the cover of the media notification; its Play and Next are Media3's own media
 * button actions, so Play resumes and Media3's next update brings the media player back.
 *
 * It ranks as high as Android allows without alerting: a foreground service's ongoing,
 * colorized notification in a channel of default importance with no sound or vibration, alerting
 * at most once, of the transport category and maximum priority. Default importance never pops up;
 * a higher one would.
 *
 * Android shows a media notification without the notification permission but blocks an ordinary
 * one, so with notifications off [plain] answers null and the media notification stays.
 */
@OptIn(UnstableApi::class)
class PausedNotificationProvider(
    private val context: Context,
    private val media: MediaNotification.Provider,
    private val card: () -> PausedCard,
    private val update: () -> Unit,
) : MediaNotification.Provider by media {

    /** Media3's media button actions, from its latest request; they do not change. */
    private var actions: MediaNotification.ActionFactory? = null

    override fun createNotification(
        mediaSession: MediaSession,
        mediaButtonPreferences: ImmutableList<CommandButton>,
        actionFactory: MediaNotification.ActionFactory,
        onNotificationChangedCallback: MediaNotification.Provider.Callback,
    ): MediaNotification {
        actions = actionFactory
        // A cover that arrives once the plain notification shows goes to it, not to a media one.
        return media.createNotification(mediaSession, mediaButtonPreferences, actionFactory) { changed ->
            if (card() == PausedCard.PLAIN) update() else onNotificationChangedCallback.onNotificationChanged(changed)
        }
    }

    /** The plain notification for [session]'s current item, or null where it cannot show. */
    fun plain(session: MediaSession): MediaNotification? {
        val actions = actions ?: return null
        if (card() != PausedCard.PLAIN || !NotificationManagerCompat.from(context).areNotificationsEnabled()) return null
        val player = media.createNotification(session, session.mediaButtonPreferences, actions) { update() }
        return MediaNotification(player.notificationId, plain(player.notification, session, actions))
    }

    private fun plain(player: Notification, session: MediaSession, actions: MediaNotification.ActionFactory): Notification {
        ensureChannel()
        val extras: Bundle = player.extras
        return NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(player.smallIcon?.let(IconCompat::createFromIcon) ?: IconCompat.createWithResource(context, SMALL_ICON))
            .setContentTitle(extras.getCharSequence(Notification.EXTRA_TITLE))
            .setContentText(extras.getCharSequence(Notification.EXTRA_TEXT))
            .setSubText(context.getString(R.string.playback_paused))
            .setLargeIcon(player.getLargeIcon())
            .setContentIntent(session.sessionActivity)
            .setDeleteIntent(actions.createNotificationDismissalIntent(session))
            .addAction(actions.createMediaAction(session, icon(androidx.media3.session.R.drawable.media3_icon_play), context.getString(R.string.playback_play), Player.COMMAND_PLAY_PAUSE))
            .apply {
                if (session.player.isCommandAvailable(Player.COMMAND_SEEK_TO_NEXT)) {
                    addAction(actions.createMediaAction(session, icon(androidx.media3.session.R.drawable.media3_icon_next), context.getString(R.string.playback_next), Player.COMMAND_SEEK_TO_NEXT))
                }
            }
            .setOngoing(true)
            .setCategory(NotificationCompat.CATEGORY_TRANSPORT)
            .setPriority(NotificationCompat.PRIORITY_MAX)
            .setColor(ContextCompat.getColor(context, R.color.control))
            .setColorized(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .build()
    }

    private fun icon(drawable: Int) = IconCompat.createWithResource(context, drawable)

    private fun ensureChannel() {
        val notifications = context.getSystemService(NotificationManager::class.java)
        if (notifications.getNotificationChannel(CHANNEL_ID) != null) return
        notifications.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, context.getString(R.string.playback_paused_channel), NotificationManager.IMPORTANCE_DEFAULT).apply {
                setSound(null, null)
                enableVibration(false)
                enableLights(false)
                setShowBadge(false)
            },
        )
    }

    companion object {
        const val CHANNEL_ID = "paused_song"
        private val SMALL_ICON = androidx.media3.session.R.drawable.media3_notification_small_icon
    }
}
