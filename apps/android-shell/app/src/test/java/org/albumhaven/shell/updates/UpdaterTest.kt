package org.albumhaven.shell.updates

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class UpdaterTest {
    @get:Rule
    val temporary = TemporaryFolder()

    private class MemoryStore : UpdateStore {
        override var lastCheckedAtMs: Long? = null
        override var stagedManifest: String? = null
    }

    /** Holds each asynchronous request until the test answers it. */
    private class FakePorts : UpdatePorts {
        var now = 1_000_000L
        val fetched = mutableListOf<String>()
        var fetch: ((FetchResult) -> Unit)? = null
        var downloadDone: ((DownloadResult) -> Unit)? = null
        var progress: ((Long) -> Unit)? = null
        var inspectDone: ((DownloadInspection) -> Unit)? = null
        var stageDone: ((StageResult) -> Unit)? = null
        var verifiedApk = false
        var installsAllowed = true
        var settingsOpened = 0
        var discarded = 0
        var cancelled = 0
        val committed = mutableListOf<Int>()
        val abandoned = mutableListOf<Int>()
        var commitSucceeds = true
        var origin = ARTIFACT_ORIGIN

        /** Sessions Android still holds: committed and neither installed, refused nor dropped. */
        val liveSessions = mutableSetOf<Int>()

        override fun nowMs() = now
        override fun fetchManifest(url: String, done: (FetchResult) -> Unit) {
            fetched += url
            fetch = done
        }
        override fun download(manifest: UpdateManifest, onProgress: (Long) -> Unit, done: (DownloadResult) -> Unit) {
            progress = onProgress
            downloadDone = done
        }
        override fun cancelDownload() {
            cancelled++
        }
        override fun inspect(manifest: UpdateManifest, done: (DownloadInspection) -> Unit) {
            inspectDone = done
        }
        override fun hasVerifiedApk() = verifiedApk
        override fun discardFiles() {
            discarded++
            verifiedApk = false
        }
        override fun canRequestInstalls() = installsAllowed
        override fun openInstallSettings() {
            settingsOpened++
        }
        override fun stage(manifest: UpdateManifest, done: (StageResult) -> Unit) {
            stageDone = done
        }
        override fun commit(sessionId: Int): Boolean {
            committed += sessionId
            if (commitSucceeds) liveSessions += sessionId
            return commitSucceeds
        }
        override fun abandon(sessionId: Int) {
            abandoned += sessionId
            liveSessions -= sessionId
        }
        override fun sessionExists(sessionId: Int) = sessionId in liveSessions

        /** Pending timers by due time; [advance] runs the ones it reaches. */
        val timers = mutableListOf<Pair<Long, () -> Unit>>()
        override fun after(delayMs: Long, task: () -> Unit): () -> Unit {
            val timer = now + delayMs to task
            timers += timer
            return { timers.remove(timer) }
        }
        fun advance(ms: Long) {
            now += ms
            timers.filter { it.first <= now }.forEach { timer -> if (timers.remove(timer)) timer.second() }
        }
    }

    private val ports = FakePorts()
    private val store = MemoryStore()
    private val states = mutableListOf<UpdateState>()

    private fun updater(policy: UpdatePolicy = policy()) =
        Updater({ policy.copy(artifactOrigin = ports.origin) }, ports, store).also { it.addListener { state -> states += state } }

    private fun available(): Updater = updater().also {
        assertTrue(it.check(1..1))
        ports.fetch!!(FetchResult.Body(manifestJson()))
    }

    private fun ready(): Updater = available().also {
        assertTrue(it.download())
        ports.downloadDone!!(DownloadResult.Completed)
        ports.verifiedApk = true
        ports.inspectDone!!(inspection())
    }

    @Test
    fun `a manual check finds a newer update and records the check`() {
        val updater = updater()
        assertTrue(updater.check(1..1))
        assertEquals(UpdateState.Checking(null), updater.state)
        assertEquals(listOf("https://albumhaven.org/artifacts/android/sandbox/manifest.json"), ports.fetched)
        ports.fetch!!(FetchResult.Body(manifestJson()))
        assertEquals(UpdateState.Available(manifest()), updater.state)
        assertEquals(1_000_000L, store.lastCheckedAtMs)
    }

    @Test
    fun `the same version is up to date`() {
        val updater = updater()
        updater.check(1..1)
        ports.fetch!!(FetchResult.Body(manifestJson("versionCode" to 1)))
        assertEquals(UpdateState.UpToDate(1_000_000L), updater.state)
    }

    @Test
    fun `a rejected manifest and a failed fetch are readable failures that keep the last check`() {
        store.lastCheckedAtMs = 5L
        val updater = updater()
        updater.check(1..1)
        ports.fetch!!(FetchResult.Body(manifestJson("signingCertificateSha256" to OTHER_CERT)))
        assertEquals(UpdateState.Failed(UpdateError.MANIFEST_REJECTED, "wrong_certificate", null, 5L), updater.state)
        assertEquals(5L, store.lastCheckedAtMs)

        updater.check(1..1)
        ports.fetch!!(FetchResult.Refused(Rejection.REDIRECT))
        assertEquals(UpdateState.Failed(UpdateError.MANIFEST_REJECTED, "cross_host_redirect", null, 5L), updater.state)

        updater.check(1..1)
        ports.fetch!!(FetchResult.Failed)
        assertEquals(UpdateState.Failed(UpdateError.CHECK_FAILED, null, null, 5L), updater.state)
    }

    @Test
    fun `signed out, refused and unsupported devices are readable check failures`() {
        val updater = updater()
        for (reason in AccessFailure.entries) {
            updater.check(1..1)
            ports.fetch!!(FetchResult.Denied(reason))
            assertEquals(UpdateState.Failed(UpdateError.CHECK_FAILED, reason.wireName, null, null), updater.state)
        }
    }

    @Test
    fun `a passive check that is denied stays silent`() {
        val updater = updater()
        updater.passiveCheckIfDue()
        ports.fetch!!(FetchResult.Denied(AccessFailure.SIGNED_OUT))
        assertEquals(UpdateState.Idle(null), updater.state)
    }

    @Test
    fun `a download that is denied can be retried`() {
        val updater = available()
        updater.download()
        ports.downloadDone!!(DownloadResult.Denied(AccessFailure.SIGNED_OUT))
        assertEquals(UpdateState.Failed(UpdateError.DOWNLOAD_FAILED, "signed_out", manifest(), 1_000_000L), updater.state)
        assertTrue(updater.download())
    }

    @Test
    fun `artifacts come from the origin currently signed in to`() {
        ports.origin = "https://sandbox5.albumhaven.org"
        val updater = updater()
        updater.check(1..1)
        assertEquals(listOf("https://sandbox5.albumhaven.org/artifacts/android/sandbox/manifest.json"), ports.fetched)
        // An APK URL on another origin than the signed-in one is refused.
        ports.fetch!!(FetchResult.Body(manifestJson()))
        assertEquals(UpdateState.Failed(UpdateError.MANIFEST_REJECTED, "untrusted_host", null, null), updater.state)
    }

    @Test
    fun `the current site's bridge range decides compatibility`() {
        val updater = updater()
        updater.check(2..2)
        ports.fetch!!(FetchResult.Body(manifestJson()))
        assertEquals("incompatible_bridge", (updater.state as UpdateState.Failed).reason)
    }

    @Test
    fun `a check is refused while another step runs`() {
        val updater = updater()
        updater.check(1..1)
        assertFalse(updater.check(1..1))
        assertEquals(1, ports.fetched.size)
    }

    @Test
    fun `the passive check runs on a cold launch only when six hours passed`() {
        store.lastCheckedAtMs = ports.now - UpdateSchedule.PASSIVE_INTERVAL_MS + 1
        updater().passiveCheckIfDue()
        assertTrue(ports.fetched.isEmpty())

        store.lastCheckedAtMs = ports.now - UpdateSchedule.PASSIVE_INTERVAL_MS
        val due = updater()
        due.passiveCheckIfDue()
        due.passiveCheckIfDue()
        assertEquals(1, ports.fetched.size)
    }

    @Test
    fun `a passive check that finds nothing or fails stays quiet`() {
        val updater = updater()
        updater.passiveCheckIfDue()
        ports.fetch!!(FetchResult.Body(manifestJson("versionCode" to 1)))
        assertEquals(UpdateState.Idle(1_000_000L), updater.state)

        val failing = updater()
        store.lastCheckedAtMs = null
        failing.passiveCheckIfDue()
        ports.fetch!!(FetchResult.Failed)
        assertEquals(UpdateState.Idle(null), failing.state)
        assertNull(store.lastCheckedAtMs)
    }

    @Test
    fun `a passive check that finds an update shows it without downloading`() {
        val updater = updater()
        updater.passiveCheckIfDue()
        ports.fetch!!(FetchResult.Body(manifestJson()))
        assertEquals(UpdateState.Available(manifest()), updater.state)
        assertNull(ports.downloadDone)
    }

    @Test
    fun `the schedule is due without a check, after six hours, and when the clock moved back`() {
        assertTrue(UpdateSchedule.passiveCheckDue(10, null))
        assertFalse(UpdateSchedule.passiveCheckDue(10 + UpdateSchedule.PASSIVE_INTERVAL_MS - 1, 10))
        assertTrue(UpdateSchedule.passiveCheckDue(10 + UpdateSchedule.PASSIVE_INTERVAL_MS, 10))
        assertTrue(UpdateSchedule.passiveCheckDue(5, 10))
    }

    @Test
    fun `downloading happens only on request and reports progress`() {
        assertFalse(updater().download())

        val shown = available()
        assertTrue(shown.download())
        assertEquals(UpdateState.Downloading(manifest(), 0), shown.state)
        ports.progress!!(1024)
        assertEquals(25, shown.state.toJson().getInt("progress"))
        ports.downloadDone!!(DownloadResult.Completed)
        assertEquals(UpdateState.Verifying(manifest()), shown.state)
        ports.verifiedApk = true
        ports.inspectDone!!(inspection())
        assertEquals(UpdateState.Ready(manifest()), shown.state)
        assertEquals(manifestJson(), store.stagedManifest)
    }

    @Test
    fun `a failed verification discards the file and offers the download again`() {
        val updater = available()
        updater.download()
        ports.downloadDone!!(DownloadResult.Completed)
        ports.inspectDone!!(inspection(sha256 = APK_SHA.replace('4', '5')))
        assertEquals(UpdateState.Failed(UpdateError.VERIFICATION_FAILED, "hash_mismatch", manifest(), 1_000_000L), updater.state)
        assertNull(store.stagedManifest)
        assertTrue(ports.discarded > 0)
        assertTrue(updater.download())
        assertTrue(updater.state is UpdateState.Downloading)
    }

    @Test
    fun `a wrong certificate, refused redirect, and failed download are readable`() {
        val updater = available()
        updater.download()
        ports.downloadDone!!(DownloadResult.Completed)
        ports.inspectDone!!(inspection(archive = inspection().archive!!.copy(signerSha256 = listOf(OTHER_CERT))))
        assertEquals("wrong_certificate", (updater.state as UpdateState.Failed).reason)

        updater.download()
        ports.downloadDone!!(DownloadResult.Refused(Rejection.REDIRECT))
        assertEquals(UpdateState.Failed(UpdateError.VERIFICATION_FAILED, "cross_host_redirect", manifest(), 1_000_000L), updater.state)

        updater.download()
        ports.downloadDone!!(DownloadResult.Failed)
        assertEquals(UpdateError.DOWNLOAD_FAILED, (updater.state as UpdateState.Failed).error)

        updater.download()
        ports.downloadDone!!(DownloadResult.NoSpace)
        assertEquals(UpdateState.Failed(UpdateError.DOWNLOAD_FAILED, INSUFFICIENT_STORAGE, manifest(), 1_000_000L), updater.state)
    }

    @Test
    fun `a full phone while staging is reported as insufficient storage`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.NoSpace)
        assertEquals(UpdateState.Failed(UpdateError.INSTALL_FAILED, INSUFFICIENT_STORAGE, manifest(), store.lastCheckedAtMs), updater.state)
    }

    @Test
    fun `a full phone while installing is reported as insufficient storage`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(4))
        updater.onInstallStatus(4, InstallStatus.NoSpace)
        assertEquals(UpdateState.Failed(UpdateError.INSTALL_FAILED, INSUFFICIENT_STORAGE, manifest(), store.lastCheckedAtMs), updater.state)
    }

    @Test
    fun `a check failure keeps no update to download`() {
        val updater = updater()
        updater.check(1..1)
        ports.fetch!!(FetchResult.Failed)
        assertFalse(updater.download())
    }

    @Test
    fun `install-source authorization is explained, then opened, then recognised on return`() {
        val updater = ready()
        ports.installsAllowed = false
        assertTrue(updater.install { error("not reached") })
        assertEquals(UpdateState.Authorization(manifest()), updater.state)
        assertEquals(0, ports.settingsOpened)

        assertTrue(updater.install { error("not reached") })
        assertEquals(1, ports.settingsOpened)

        updater.onForeground()
        assertEquals(UpdateState.Authorization(manifest()), updater.state)
        ports.installsAllowed = true
        updater.onForeground()
        assertEquals(UpdateState.Ready(manifest()), updater.state)
        assertNull(ports.stageDone)
    }

    @Test
    fun `one press downloads, verifies and installs the update`() {
        val updater = available()
        var prepared: (() -> Unit)? = null
        assertTrue(updater.download { done -> prepared = done })
        ports.downloadDone!!(DownloadResult.Completed)
        ports.verifiedApk = true
        ports.inspectDone!!(inspection())
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        ports.stageDone!!(StageResult.Staged(9))
        prepared!!()
        assertEquals(listOf(9), ports.committed)
    }

    /** One press of Update whose download left [files] in the app's folder, read as the app reads them. */
    private fun updaterAfterDownloading(apk: ByteArray, vararg files: Pair<String, ByteArray>): Updater {
        val updater = updater()
        updater.check(1..1)
        ports.fetch!!(FetchResult.Body(manifestJson("sha256" to sha256Hex(apk))))
        updater.download { }
        val folder = temporary.newFolder("updates")
        files.forEach { (name, bytes) -> File(folder, name).writeBytes(bytes) }
        ports.downloadDone!!(DownloadResult.Completed)
        val manifest = (updater.state as UpdateState.Verifying).manifest
        val (size, sha256) = takeDownloadedApk(folder, "update.apk", manifest, File(temporary.root, "taken.apk"), 1L shl 20)
        ports.inspectDone!!(inspection(size, sha256))
        return updater
    }

    @Test
    fun `an incomplete file beside the complete download goes on to the install`() {
        val apk = ByteArray(4096) { it.toByte() }
        val updater = updaterAfterDownloading(apk, "update.apk" to apk.copyOf(1024).copyOf(4096), "update-1.apk" to apk)
        assertEquals("installing", updater.state.wireName)
    }

    @Test
    fun `a download that left only wrong files fails as one wrong file does`() {
        val apk = ByteArray(4096) { it.toByte() }
        val updater = updaterAfterDownloading(apk, "update.apk" to ByteArray(4096), "update-1.apk" to apk.reversedArray())
        val failed = updater.state as UpdateState.Failed
        assertEquals(UpdateError.VERIFICATION_FAILED to "hash_mismatch", failed.error to failed.reason)
    }

    @Test
    fun `a failed one-press update does not install the next download by itself`() {
        val updater = available()
        var prepares = 0
        updater.download { prepares++ }
        ports.downloadDone!!(DownloadResult.Failed)
        assertTrue(updater.download())
        ports.downloadDone!!(DownloadResult.Completed)
        ports.verifiedApk = true
        ports.inspectDone!!(inspection())
        assertEquals(UpdateState.Ready(manifest()), updater.state)
        assertEquals(0, prepares)
    }

    @Test
    fun `playback is shut down before the session is committed`() {
        val updater = ready()
        val order = mutableListOf<String>()
        var prepared: (() -> Unit)? = null
        assertTrue(updater.install { done -> order += "prepare"; prepared = done })
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        assertTrue(order.isEmpty())
        ports.stageDone!!(StageResult.Staged(7))
        assertEquals(listOf("prepare"), order)
        assertTrue(ports.committed.isEmpty())
        prepared!!()
        assertEquals(listOf(7), ports.committed)
    }

    @Test
    fun `Android's confirmation is shown and a cancel keeps the update ready`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(3))
        var confirmed = 0
        updater.onInstallStatus(3, InstallStatus.PendingUserAction { confirmed++ })
        assertEquals(1, confirmed)
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        updater.onInstallStatus(3, InstallStatus.Cancelled)
        assertEquals(UpdateState.Ready(manifest()), updater.state)
        assertEquals(manifestJson(), store.stagedManifest)
    }

    @Test
    fun `an approved installation stays installing when the app comes back`() {
        val updater = ready()
        updater.install { it() }
        // Returning while staging, stopping playback or committing changes nothing.
        updater.onForeground()
        ports.stageDone!!(StageResult.Staged(3))
        updater.onForeground()
        assertEquals(UpdateState.Installing(manifest()), updater.state)

        // Nothing can be shown again before Android asks for the confirmation.
        assertFalse(updater.install { error("not reached") })

        // The user approved; Android is still installing when its confirmation closes.
        updater.onInstallStatus(3, InstallStatus.PendingUserAction {})
        updater.onForeground()
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        assertTrue(ports.abandoned.isEmpty())
        assertEquals(listOf(3), ports.committed)
    }

    @Test
    fun `a confirmation left with Home is shown again by Update`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(3))
        var confirmed = 0
        updater.onInstallStatus(3, InstallStatus.PendingUserAction { confirmed++ })
        // Android keeps the session waiting for the answer while the user is away.
        updater.onForeground()
        assertEquals(UpdateState.Installing(manifest()), updater.state)

        assertTrue(updater.install { error("not reached") })
        assertEquals(2, confirmed)
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        assertTrue(ports.abandoned.isEmpty())
        assertEquals(listOf(3), ports.committed)

        // Any later status for the session ends the confirmation it kept.
        updater.onInstallStatus(3, InstallStatus.Succeeded)
        assertFalse(updater.install { error("not reached") })
        assertEquals(2, confirmed)
    }

    @Test
    fun `an installation with no status for two minutes becomes ready again, abandoning only an uncommitted session`() {
        val updater = ready()
        var prepared: (() -> Unit)? = null
        updater.install { done -> prepared = done }
        ports.stageDone!!(StageResult.Staged(3))
        ports.liveSessions += 3
        ports.advance(UpdateSchedule.INSTALL_TIMEOUT_MS - 1)
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        ports.advance(1)
        assertEquals(UpdateState.Ready(manifest()), updater.state)
        assertEquals(listOf(3), ports.abandoned)
        // Playback stopping late commits nothing for the abandoned session.
        prepared!!()
        assertTrue(ports.committed.isEmpty())
        assertEquals(UpdateState.Ready(manifest()), updater.state)
    }

    @Test
    fun `a committed installation that times out is left to Android and its later status still counts`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(3))
        ports.advance(UpdateSchedule.INSTALL_TIMEOUT_MS)
        assertEquals(UpdateState.Ready(manifest()), updater.state)
        assertTrue(ports.abandoned.isEmpty())
        assertTrue(ports.timers.isEmpty())

        updater.onInstallStatus(3, InstallStatus.Failed)
        assertEquals(UpdateState.Failed(UpdateError.INSTALL_FAILED, null, manifest(), store.lastCheckedAtMs), updater.state)
    }

    @Test
    fun `a stage that times out is abandoned when it finishes and never answers a retry`() {
        val updater = ready()
        updater.install { it() }
        val stale = ports.stageDone!!
        ports.advance(UpdateSchedule.INSTALL_TIMEOUT_MS)
        assertEquals(UpdateState.Ready(manifest()), updater.state)

        // The retry restarts the timer; the old stage finishing now is not taken for it.
        ports.advance(60_000)
        assertTrue(updater.install { it() })
        stale(StageResult.Staged(3))
        assertEquals(listOf(3), ports.abandoned)
        assertTrue(ports.committed.isEmpty())
        ports.advance(UpdateSchedule.INSTALL_TIMEOUT_MS - 1)
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        ports.stageDone!!(StageResult.Staged(4))
        assertEquals(listOf(4), ports.committed)
    }

    @Test
    fun `an install with no result two minutes after its confirmation becomes ready again`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(3))
        // A status for another session changes nothing.
        updater.onInstallStatus(9, InstallStatus.Failed)
        var confirmed = 0
        updater.onInstallStatus(3, InstallStatus.PendingUserAction { confirmed++ })
        // Showing the confirmation again neither restarts nor stops the timer.
        ports.advance(UpdateSchedule.INSTALL_TIMEOUT_MS - 1)
        assertTrue(updater.install { error("not reached") })
        assertEquals(2, confirmed)
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        ports.advance(1)
        assertEquals(UpdateState.Ready(manifest()), updater.state)
        // The committed session may be installing, so it is left to Android.
        assertTrue(ports.abandoned.isEmpty())
        assertTrue(ports.timers.isEmpty())
    }

    @Test
    fun `only a result for the session stops the installation timeout`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(3))
        updater.onInstallStatus(3, InstallStatus.PendingUserAction {})
        updater.onInstallStatus(3, InstallStatus.Succeeded)
        assertTrue(ports.timers.isEmpty())
        ports.advance(UpdateSchedule.INSTALL_TIMEOUT_MS)
        assertEquals(UpdateState.Installing(manifest()), updater.state)
    }

    @Test
    fun `a confirmation Android dropped makes the update ready again on return`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(3))
        updater.onInstallStatus(3, InstallStatus.PendingUserAction {})
        ports.liveSessions -= 3
        updater.onForeground()
        assertEquals(UpdateState.Ready(manifest()), updater.state)

        // Update asks Android again with a fresh session in place of the dropped one.
        assertTrue(updater.install { it() })
        assertEquals(listOf(3), ports.abandoned)
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        ports.stageDone!!(StageResult.Staged(4))
        assertEquals(listOf(3, 4), ports.committed)
    }

    @Test
    fun `the abandoned session's abort never cancels the retry that replaced it`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(3))
        updater.onInstallStatus(3, InstallStatus.PendingUserAction {})
        ports.liveSessions -= 3
        updater.onForeground()
        updater.install { it() }

        // Android answers the abandoned session only now, while the retry is being staged.
        updater.onInstallStatus(3, InstallStatus.Cancelled)
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        ports.stageDone!!(StageResult.Staged(4))
        assertEquals(listOf(3), ports.abandoned)
        assertEquals(listOf(3, 4), ports.committed)

        // Once the retry runs, statuses of the old session still change nothing.
        updater.onInstallStatus(3, InstallStatus.Failed)
        assertEquals(UpdateState.Installing(manifest()), updater.state)
        updater.onInstallStatus(4, InstallStatus.Cancelled)
        assertEquals(UpdateState.Ready(manifest()), updater.state)
    }

    @Test
    fun `a late answer for a dropped confirmation still applies`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(3))
        updater.onInstallStatus(3, InstallStatus.PendingUserAction {})
        ports.liveSessions -= 3
        updater.onForeground()
        updater.onInstallStatus(3, InstallStatus.Cancelled)
        assertEquals(UpdateState.Ready(manifest()), updater.state)

        // The cancelled session is gone, so the next install has nothing to abandon.
        updater.install { it() }
        assertTrue(ports.abandoned.isEmpty())
        ports.stageDone!!(StageResult.Staged(5))
        updater.onInstallStatus(5, InstallStatus.PendingUserAction {})
        ports.liveSessions -= 5
        updater.onForeground()
        updater.onInstallStatus(5, InstallStatus.Failed)
        assertEquals(UpdateState.Failed(UpdateError.INSTALL_FAILED, null, manifest(), 1_000_000L), updater.state)
    }

    @Test
    fun `an install failure is readable and offers the download again`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Staged(3))
        updater.onInstallStatus(3, InstallStatus.Failed)
        assertEquals(UpdateState.Failed(UpdateError.INSTALL_FAILED, null, manifest(), 1_000_000L), updater.state)
        assertNull(store.stagedManifest)
        assertTrue(updater.download())
    }

    @Test
    fun `a session whose bytes changed or that cannot commit fails`() {
        val updater = ready()
        updater.install { it() }
        ports.stageDone!!(StageResult.Refused(Rejection.HASH_MISMATCH))
        assertEquals(UpdateState.Failed(UpdateError.VERIFICATION_FAILED, "hash_mismatch", manifest(), 1_000_000L), updater.state)

        val again = ready()
        ports.commitSucceeds = false
        again.install { it() }
        ports.stageDone!!(StageResult.Staged(4))
        assertEquals(UpdateError.INSTALL_FAILED, (again.state as UpdateState.Failed).error)
    }

    @Test
    fun `status for no running install is ignored`() {
        val updater = ready()
        updater.onInstallStatus(3, InstallStatus.Failed)
        assertEquals(UpdateState.Ready(manifest()), updater.state)
        assertTrue(ports.committed.isEmpty())
    }

    @Test
    fun `a verified update survives process death and anything else is discarded`() {
        store.stagedManifest = manifestJson()
        ports.verifiedApk = true
        assertEquals(UpdateState.Ready(manifest()), updater().state)

        // After the update installed, the staged manifest is no longer newer.
        val discardedBefore = ports.discarded
        val updated = updater(policy(installedVersionCode = 2))
        assertEquals(UpdateState.Idle(null), updated.state)
        assertNull(store.stagedManifest)
        assertTrue(ports.discarded > discardedBefore)

        store.stagedManifest = manifestJson()
        ports.verifiedApk = false
        assertEquals(UpdateState.Idle(null), updater().state)
    }

    @Test
    fun `state payloads are path-free and complete`() {
        val updater = ready()
        val json = updater.state.toJson()
        assertEquals(setOf("state", "versionName", "versionCode", "progress", "checkedAt", "error", "reason"), json.keys().asSequence().toSet())
        assertEquals("ready", json.getString("state"))
        assertEquals("0.10.0-sandbox.763af93", json.getString("versionName"))
        assertTrue(json.isNull("progress"))
        assertFalse(json.toString().contains("artifacts"))
        assertEquals("idle", UpdateState.Idle(null).toJson().getString("state"))
        assertTrue(states.any { it is UpdateState.Checking })
    }
}
