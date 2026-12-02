package org.albumhaven.shell

import android.content.Context
import androidx.core.content.edit
import org.albumhaven.shell.updates.UpdateWatch

/** Non-secret shell selection; survives app updates and process death. */
class ShellPreferences(context: Context) : SandboxSlots, AppCopyStore, BatteryPromptStore {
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
    fun keepUpdatePage(url: String) = preferences.edit(commit = true) { putString(KEY_UPDATE_PAGE, url) }

    val hasUpdatePage: Boolean get() = preferences.contains(KEY_UPDATE_PAGE)

    /** One-shot: the updated app's first launch opens it. */
    fun takeUpdatePage(): String? {
        val url = preferences.getString(KEY_UPDATE_PAGE, null) ?: return null
        preferences.edit { remove(KEY_UPDATE_PAGE) }
        return url
    }

    /** The committed install the follow-up job watches; null when none. */
    var updateWatch: UpdateWatch?
        get() {
            val from = preferences.getLong(KEY_WATCH_FROM, 0L).takeIf { it > 0 } ?: return null
            return UpdateWatch(from, preferences.getInt(KEY_WATCH_SESSION, -1), preferences.getLong(KEY_WATCH_STARTED, 0L))
        }
        set(value) = preferences.edit(commit = true) {
            if (value == null) {
                remove(KEY_WATCH_FROM).remove(KEY_WATCH_SESSION).remove(KEY_WATCH_STARTED)
            } else {
                putLong(KEY_WATCH_FROM, value.fromVersionCode).putInt(KEY_WATCH_SESSION, value.sessionId).putLong(KEY_WATCH_STARTED, value.startedAtMs)
            }
        }

    /** A new install to watch, whose update has not been followed up yet. */
    fun startUpdateWatch(watch: UpdateWatch) {
        preferences.edit(commit = true) { remove(KEY_UPDATE_FOLLOWED_UP) }
        updateWatch = watch
    }

    /** True once per watched install: the first of the replacement broadcast and the job follows up. */
    fun takeUpdateFollowUp(): Boolean {
        if (preferences.getBoolean(KEY_UPDATE_FOLLOWED_UP, false)) return false
        preferences.edit(commit = true) { putBoolean(KEY_UPDATE_FOLLOWED_UP, true) }
        return true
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
        const val ASK_NOTIFICATIONS = "asked_notifications"
        private const val KEY_UPDATE_PAGE = "update_page"
        private const val KEY_UPDATE_FOLLOWED_UP = "update_followed_up"
        private const val KEY_WATCH_FROM = "update_watch_from_version_code"
        private const val KEY_WATCH_SESSION = "update_watch_session"
        private const val KEY_WATCH_STARTED = "update_watch_started_at"
        private const val KEY_SLOT = "selected_sandbox_slot"
        private const val KEY_CONNECTED = "connected_sandbox_slot"
        private const val KEY_COPY_SAVED_AT = "app_copy_saved_at:"
        private const val KEY_COPY_FORGET = "app_copy_forget"
        private const val KEY_BATTERY_ANSWERED = "battery_prompt_answered"
        private const val KEY_PENDING_SLOT = "pending_build_sandbox"
        private const val KEY_PENDING_CODE = "pending_build_version_code"
    }
}

/** The build waiting to install once the app is on [sandbox]. */
data class PendingBuild(val sandbox: Int, val versionCode: Long)
