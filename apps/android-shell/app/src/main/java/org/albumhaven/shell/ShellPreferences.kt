package org.albumhaven.shell

import android.content.Context
import androidx.core.content.edit

/** Non-secret shell selection; survives app updates and process death. */
class ShellPreferences(context: Context) : SandboxSlots, AppCopyStore, BatteryPromptStore, NotificationPromptStore {
    private val preferences = context.getSharedPreferences("shell", Context.MODE_PRIVATE)

    override val selectedSandboxSlot: Int?
        get() = preferences.getInt(KEY_SLOT, 0).takeIf { it in OriginPolicy.SANDBOX_SLOTS }

    override fun chooseSandbox(slot: Int) = preferences.edit { putInt(KEY_SLOT, slot) }

    /** Settings' switch, once its probe connected; the next handshake reports it once. */
    fun switchSandbox(slot: Int) = preferences.edit { putInt(KEY_SLOT, slot).putInt(KEY_CONNECTED, slot) }

    /** The origin this build opens: its development origin, albumhaven.org, or the chosen sandbox; null before that choice. */
    val selectedOrigin: String? get() = OriginPolicy.forBuild.initialOrigin(selectedSandboxSlot)

    /** One-shot: reports the switch to the first page that handshakes after it. */
    fun takeConnectedSandboxSlot(): Int? {
        val slot = preferences.getInt(KEY_CONNECTED, 0).takeIf { it != 0 }
        if (slot != null) preferences.edit { remove(KEY_CONNECTED) }
        return slot
    }

    /** The page Update was pressed on, kept across the package replacement. */
    fun keepUpdatePage(url: String) = preferences.edit(commit = true) { putString(KEY_UPDATE_PAGE, url).remove(KEY_UPDATE_PAGE_SHOWN) }

    /** The page the updated app opens at [nowMs], within [UpdatePageWindow]; null when there is none. */
    fun updatePage(nowMs: Long): String? {
        val url = preferences.getString(KEY_UPDATE_PAGE, null) ?: return null
        val shownAt = preferences.getLong(KEY_UPDATE_PAGE_SHOWN, 0L).takeIf { it > 0 }
        if (UpdatePageWindow.open(shownAt, nowMs)) return url
        preferences.edit { remove(KEY_UPDATE_PAGE).remove(KEY_UPDATE_PAGE_SHOWN) }
        return null
    }

    /** The updated app showed the page: its window starts. */
    fun updatePageShown(nowMs: Long) {
        if (!preferences.contains(KEY_UPDATE_PAGE_SHOWN)) preferences.edit { putLong(KEY_UPDATE_PAGE_SHOWN, nowMs) }
    }

    /** Within its window the kept page follows the page shown, so a relaunch returns to where the user is. */
    fun followUpdatePage(url: String, nowMs: Long) {
        if (updatePage(nowMs) != null) preferences.edit { putString(KEY_UPDATE_PAGE, url) }
    }

    /**
     * A build Update chose on another sandbox: the app switched there, and installs it from that
     * sandbox's own manifest once its page connects (after any sign-in). Null when none waits.
     */
    var pendingBuild: PendingBuild?
        get() {
            val slot = preferences.getInt(KEY_PENDING_SLOT, 0).takeIf { it in OriginPolicy.SANDBOX_SLOTS } ?: return null
            val versionCode = preferences.getLong(KEY_PENDING_CODE, 0L).takeIf { it > 0 } ?: return null
            return PendingBuild(slot, versionCode)
        }
        set(value) = preferences.edit {
            if (value == null) {
                remove(KEY_PENDING_SLOT).remove(KEY_PENDING_CODE)
            } else {
                putInt(KEY_PENDING_SLOT, value.sandbox).putLong(KEY_PENDING_CODE, value.versionCode)
            }
        }

    /** True the first time [key] is asked, so each permission is requested once. */
    fun takeFirstAsk(key: String): Boolean {
        if (preferences.getBoolean(key, false)) return false
        preferences.edit { putBoolean(key, true) }
        return true
    }

    override val askedForNotifications: Boolean get() = preferences.getBoolean(ASK_NOTIFICATIONS, false)

    override fun recordNotificationAsk() = preferences.edit { putBoolean(ASK_NOTIFICATIONS, true) }

    override val notificationSettingsOffered: Boolean get() = preferences.getBoolean(KEY_NOTIFICATION_SETTINGS_OFFERED, false)

    override fun recordNotificationSettingsOffer() = preferences.edit { putBoolean(KEY_NOTIFICATION_SETTINGS_OFFERED, true) }

    override val batteryPromptAnswered: Boolean get() = preferences.getBoolean(KEY_BATTERY_ANSWERED, false)

    override fun answerBatteryPrompt() = preferences.edit(commit = true) { putBoolean(KEY_BATTERY_ANSWERED, true) }

    override fun copySavedAt(origin: String): Long? =
        preferences.getLong(KEY_COPY_SAVED_AT + origin, 0L).takeIf { it > 0L }

    override fun keepCopy(origin: String, savedAt: Long) = preferences.edit { putLong(KEY_COPY_SAVED_AT + origin, savedAt) }

    override fun dropCopy(origin: String) = preferences.edit { remove(KEY_COPY_SAVED_AT + origin) }

    override fun forgetPending(origin: String): Boolean = origin in preferences.getStringSet(KEY_COPY_FORGET, emptySet()).orEmpty()

    override fun setForgetPending(origin: String, pending: Boolean) {
        val origins = preferences.getStringSet(KEY_COPY_FORGET, emptySet()).orEmpty()
        if ((origin in origins) == pending) return
        preferences.edit { putStringSet(KEY_COPY_FORGET, if (pending) origins + origin else origins - origin) }
    }

    companion object {
        const val ASK_OVERLAY = "asked_overlay"
        private const val ASK_NOTIFICATIONS = "asked_notifications"
        private const val KEY_UPDATE_PAGE = "update_page"
        private const val KEY_UPDATE_PAGE_SHOWN = "update_page_shown_at"
        private const val KEY_SLOT = "selected_sandbox_slot"
        private const val KEY_CONNECTED = "connected_sandbox_slot"
        private const val KEY_COPY_SAVED_AT = "app_copy_saved_at:"
        private const val KEY_COPY_FORGET = "app_copy_forget"
        private const val KEY_NOTIFICATION_SETTINGS_OFFERED = "notification_settings_offered"
        private const val KEY_BATTERY_ANSWERED = "battery_prompt_answered"
        private const val KEY_PENDING_SLOT = "pending_build_sandbox"
        private const val KEY_PENDING_CODE = "pending_build_version_code"
    }
}

/** The build waiting to install once the app is on [sandbox]. */
data class PendingBuild(val sandbox: Int, val versionCode: Long)
