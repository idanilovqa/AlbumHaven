package org.albumhaven.shell.updates

import android.app.ActivityManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.util.Log
import androidx.core.app.NotificationCompat
import org.albumhaven.shell.R
import org.albumhaven.shell.ShellActivity
import org.albumhaven.shell.ShellPreferences

/** Android ends the app to replace it; the updated app hears it here and follows up. */
class UpdatedReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        val pending = goAsync()
        UpdatedFollowUp.run(context, pending::finish)
    }
}

/** True when another app's screen ("package/class") tops one of the app's windows. */
internal fun heldByAnotherApp(windowTops: List<String>, ownPackage: String) =
    windowTops.any { it.substringBefore('/') != ownPackage }

/**
 * After an in-app update (one that kept the page Update was pressed on), the new version opens
 * itself on that page when it may appear on top; otherwise a notification offers to open it.
 * Android's replacement broadcast normally starts it; the installer's success report
 * ([UpdateInstallReceiver]) and [UpdateFollowUpJob] start it when Android lost that broadcast.
 * Whichever comes first follows up, once.
 */
object UpdatedFollowUp {
    /**
     * Some systems (One UI) keep the app's window through the update, under a screen of their own,
     * and reopen the app there once it is replaced, clearing whatever is in that window. Opening the
     * app as well would load it twice, so while another app's screen holds our window the follow-up
     * waits [SYSTEM_REOPEN_WAIT_MS] and opens the app only if nothing has. [done] runs when it ends.
     */
    fun run(context: Context, done: () -> Unit = {}) {
        UpdateFollowUpJob.stopWatching(context)
        if (ShellPreferences(context).updatePage(System.currentTimeMillis()) == null || !FollowUpStore(context).takeFollowUp()) return done()
        if (!heldByAnotherApp(windowTops(context), context.packageName)) {
            open(context)
            return done()
        }
        Log.i(LOG_TAG, "update follow-up: the system holds the app's window; waiting for it to reopen the app")
        Handler(Looper.getMainLooper()).postDelayed({
            val reopened = "${context.packageName}/${ShellActivity::class.java.name}" in windowTops(context)
            Log.i(LOG_TAG, "update follow-up: reopened by the system=$reopened")
            if (!reopened) open(context)
            done()
        }, SYSTEM_REOPEN_WAIT_MS)
    }

    /** The screen at the top of each of the app's windows (tasks), as "package/class". */
    private fun windowTops(context: Context): List<String> =
        context.getSystemService(ActivityManager::class.java).appTasks.mapNotNull { task ->
            runCatching { task.taskInfo.topActivity?.flattenToString() }.getOrNull()
        }

    private fun open(context: Context) {
        val activity = Intent(context, ShellActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        // "Appear on top" exempts the app from Android's block on starting from the background.
        if (Settings.canDrawOverlays(context)) {
            context.startActivity(activity)
            return
        }
        val notifications = context.getSystemService(NotificationManager::class.java)
        if (!notifications.areNotificationsEnabled()) return
        notifications.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, context.getString(R.string.update_channel_name), NotificationManager.IMPORTANCE_HIGH),
        )
        val open = PendingIntent.getActivity(
            context,
            0,
            activity,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val notification = NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(androidx.media3.session.R.drawable.media3_notification_small_icon)
            .setContentTitle(context.getString(R.string.update_done_title))
            .setContentText(context.getString(R.string.update_done_message))
            .setContentIntent(open)
            .setAutoCancel(true)
            .setTimeoutAfter(TIMEOUT_MS)
            .build()
        notifications.notify(NOTIFICATION_ID, notification)
    }

    /** One UI reopened the app 2.2 s after the replacement broadcast on the owner's phone. */
    const val SYSTEM_REOPEN_WAIT_MS = 6_000L
    private const val LOG_TAG = "AlbumHavenShell"
    private const val CHANNEL_ID = "app_updates"
    private const val NOTIFICATION_ID = 7301
    private const val TIMEOUT_MS = 10L * 60 * 1000
}
