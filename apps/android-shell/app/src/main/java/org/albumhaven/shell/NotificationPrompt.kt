package org.albumhaven.shell

/** What was already asked about notifications; survives app updates and process death. */
interface NotificationPromptStore {
    /** Android's own question was shown, by the first song or by a one-press update. */
    val askedForNotifications: Boolean
    val notificationSettingsOffered: Boolean
    fun recordNotificationAsk()
    fun recordNotificationSettingsOffer()
}

/**
 * Notifications as Android reports them: [required] from Android 13, and [androidWouldAsk]
 * (shouldShowRequestPermissionRationale) once a first answer was No but Android still asks.
 */
data class NotificationPermission(val required: Boolean, val granted: Boolean, val androidWouldAsk: Boolean)

enum class NotificationAsk { ASK, OPEN_SETTINGS, NOTHING }

/**
 * The paused-song notification needs notifications (owner, 2026-12-04): the first song asks
 * Android's question once; once Android will no longer ask, one message offers the app's
 * notification settings. Either happens once ever, and at most one of them per app run.
 */
internal class NotificationPrompt(private val store: NotificationPromptStore) {
    private var decided = false

    /** A song plays; [offerFree] is false while another offer holds the message card. */
    fun onPlaying(permission: NotificationPermission, offerFree: Boolean): NotificationAsk {
        if (decided) return NotificationAsk.NOTHING
        val ask = when {
            !permission.required || permission.granted -> NotificationAsk.NOTHING
            !store.askedForNotifications -> NotificationAsk.ASK
            permission.androidWouldAsk || store.notificationSettingsOffered -> NotificationAsk.NOTHING
            !offerFree -> return NotificationAsk.NOTHING
            else -> NotificationAsk.OPEN_SETTINGS
        }
        decided = true
        when (ask) {
            NotificationAsk.ASK -> store.recordNotificationAsk()
            NotificationAsk.OPEN_SETTINGS -> store.recordNotificationSettingsOffer()
            NotificationAsk.NOTHING -> Unit
        }
        return ask
    }
}
