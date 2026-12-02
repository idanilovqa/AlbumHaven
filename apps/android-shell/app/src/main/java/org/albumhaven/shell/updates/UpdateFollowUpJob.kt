package org.albumhaven.shell.updates

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import org.albumhaven.shell.BuildConfig
import org.albumhaven.shell.ShellPreferences

/**
 * The follow-up's second path. Android can lose its replacement broadcast: when the app's screen
 * comes back as the old version is stopped, Android may start it from the removed package, and that
 * process fails with the broadcast. A scheduled job outlives the replacement, so the old version
 * schedules one as it commits the install; it checks again until the new version runs it.
 */
class UpdateFollowUpJob : JobService() {
    override fun onStartJob(params: JobParameters): Boolean {
        val preferences = ShellPreferences(this)
        val watch = preferences.updateWatch ?: return false
        when (val next = watch.next(BuildConfig.VERSION_CODE.toLong(), System.currentTimeMillis())) {
            UpdateWatch.Next.FollowUp -> UpdatedFollowUp.run(this)
            UpdateWatch.Next.GiveUp -> stopWatching(this)
            is UpdateWatch.Next.CheckAfter -> schedule(this, next.delayMs)
        }
        return false
    }

    override fun onStopJob(params: JobParameters) = false

    companion object {
        private const val JOB_ID = 7302

        /** Called as the old version commits [sessionId]. */
        fun watch(context: Context, sessionId: Int) {
            ShellPreferences(context).startUpdateWatch(UpdateWatch(BuildConfig.VERSION_CODE.toLong(), sessionId, System.currentTimeMillis()))
            schedule(context, UpdateWatch.FAST_CHECK_MS)
        }

        /** Ends the watch: the follow-up ran, or [sessionId], when given and still watched, will not install. */
        fun stopWatching(context: Context, sessionId: Int? = null) {
            val preferences = ShellPreferences(context)
            val watch = preferences.updateWatch ?: return
            if (sessionId != null && watch.sessionId != sessionId) return
            preferences.updateWatch = null
            context.getSystemService(JobScheduler::class.java).cancel(JOB_ID)
        }

        private fun schedule(context: Context, delayMs: Long) {
            val job = JobInfo.Builder(JOB_ID, ComponentName(context, UpdateFollowUpJob::class.java))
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
