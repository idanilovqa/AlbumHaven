package org.albumhaven.shell.updates

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import androidx.core.content.edit
import org.albumhaven.shell.BuildConfig

/**
 * The follow-up's second path. Android can lose its replacement broadcast: when the app's screen
 * comes back as the old version is stopped, Android may start it from the removed package, and that
 * process fails with the broadcast. A scheduled job outlives the replacement, so the old version
 * schedules one as it commits the install; it checks again until the new version runs it. A run
 * Android ends mid-way with the old version is lost with it, so two jobs take turns, half a check
 * apart: while one runs, the other waits.
 */
class UpdateFollowUpJob : JobService() {
    override fun onStartJob(params: JobParameters): Boolean {
        val watch = FollowUpStore(this).watch ?: return false
        when (val next = watch.next(BuildConfig.VERSION_CODE.toLong(), System.currentTimeMillis())) {
            UpdateWatch.Next.FollowUp -> {
                UpdatedFollowUp.run(this) { jobFinished(params, false) }
                return true
            }
            UpdateWatch.Next.GiveUp -> stopWatching(this)
            is UpdateWatch.Next.CheckAfter -> schedule(this, params.jobId, next.delayMs)
        }
        return false
    }

    override fun onStopJob(params: JobParameters) = false

    companion object {
        private val JOB_IDS = intArrayOf(7302, 7303)

        /** Called as the old version commits [sessionId]. */
        fun watch(context: Context, sessionId: Int) {
            FollowUpStore(context).start(UpdateWatch(BuildConfig.VERSION_CODE.toLong(), sessionId, System.currentTimeMillis()))
            JOB_IDS.forEachIndexed { turn, id -> schedule(context, id, UpdateWatch.FAST_CHECK_MS * (2 + turn) / 2) }
        }

        /** Ends the watch: the follow-up ran, or [sessionId], when given and still watched, will not install. */
        fun stopWatching(context: Context, sessionId: Int? = null) {
            val store = FollowUpStore(context)
            val watch = store.watch ?: return
            if (sessionId != null && watch.sessionId != sessionId) return
            store.endWatch()
            val scheduler = context.getSystemService(JobScheduler::class.java)
            JOB_IDS.forEach(scheduler::cancel)
        }

        private fun schedule(context: Context, id: Int, delayMs: Long) {
            val job = JobInfo.Builder(id, ComponentName(context, UpdateFollowUpJob::class.java))
                .setMinimumLatency(delayMs)
                .build()
            context.getSystemService(JobScheduler::class.java).schedule(job)
        }
    }
}

/** An install the old version committed, which the follow-up job watches until the new version runs. */
data class UpdateWatch(val fromVersionCode: Long, val sessionId: Int, val startedAtMs: Long) {
    sealed interface Next {
        data object FollowUp : Next
        data object GiveUp : Next
        data class CheckAfter(val delayMs: Long) : Next
    }

    /**
     * Another version runs: it follows up. The old version checks again, briskly while the user
     * is likely confirming, then slowly, and gives up after [WATCH_MS] or on a clock that moved back.
     */
    fun next(versionCode: Long, nowMs: Long): Next {
        if (versionCode != fromVersionCode) return Next.FollowUp
        val elapsed = nowMs - startedAtMs
        return when {
            elapsed < 0 || elapsed >= WATCH_MS -> Next.GiveUp
            elapsed < FAST_WINDOW_MS -> Next.CheckAfter(FAST_CHECK_MS)
            else -> Next.CheckAfter(SLOW_CHECK_MS)
        }
    }

    companion object {
        const val FAST_CHECK_MS = 3_000L
        const val SLOW_CHECK_MS = 30_000L
        const val FAST_WINDOW_MS = 2L * 60 * 1000
        const val WATCH_MS = 30L * 60 * 1000
    }
}

/** The watched install and whether its update was followed up; survives the replacement. */
internal class FollowUpStore(context: Context) {
    private val preferences = context.getSharedPreferences("update_follow_up", Context.MODE_PRIVATE)

    val watch: UpdateWatch?
        get() {
            val from = preferences.getLong(KEY_FROM, 0L).takeIf { it > 0 } ?: return null
            return UpdateWatch(from, preferences.getInt(KEY_SESSION, -1), preferences.getLong(KEY_STARTED, 0L))
        }

    /** A new install to watch, whose update has not been followed up yet. */
    fun start(watch: UpdateWatch) = preferences.edit(commit = true) {
        putLong(KEY_FROM, watch.fromVersionCode).putInt(KEY_SESSION, watch.sessionId).putLong(KEY_STARTED, watch.startedAtMs)
        remove(KEY_FOLLOWED_UP)
    }

    fun endWatch() = preferences.edit(commit = true) { remove(KEY_FROM).remove(KEY_SESSION).remove(KEY_STARTED) }

    /** True once per watched install: the first of the replacement broadcast and the job follows up. */
    fun takeFollowUp(): Boolean {
        if (preferences.getBoolean(KEY_FOLLOWED_UP, false)) return false
        preferences.edit(commit = true) { putBoolean(KEY_FOLLOWED_UP, true) }
        return true
    }

    private companion object {
        const val KEY_FROM = "from_version_code"
        const val KEY_SESSION = "session_id"
        const val KEY_STARTED = "started_at_ms"
        const val KEY_FOLLOWED_UP = "followed_up"
    }
}
