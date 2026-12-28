package org.albumhaven.shell.updates

import android.app.DownloadManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.content.pm.Signature
import android.content.pm.SigningInfo
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.storage.StorageManager
import android.provider.Settings
import androidx.core.content.IntentCompat
import androidx.core.content.edit
import androidx.core.net.toUri
import org.albumhaven.shell.BuildConfig
import org.albumhaven.shell.OriginPolicy
import org.albumhaven.shell.R
import org.albumhaven.shell.ShellApplication
import org.albumhaven.shell.ShellChannel
import org.albumhaven.shell.ShellPreferences
import org.albumhaven.shell.downloadManagerOrNull
import org.albumhaven.shell.enqueueDownload
import org.albumhaven.shell.net.ShellSession
import java.io.File
import java.io.IOException
import java.util.concurrent.Executors

/** The process's one [Updater], or null when this build has no compiled update certificate. */
object Updates {
    private var instance: Updater? = null

    /**
     * One artifact client for the updater and the build picker, so their signed requests run one at
     * a time and never attest two device keys for the same origin at once.
     */
    private var ports: AndroidUpdatePorts? = null

    private fun ports(app: Context, policy: UpdatePolicy) = ports ?: AndroidUpdatePorts(app, policy).also { ports = it }

    /** Read for every check, so artifacts come from the origin the app is signed in to: albumhaven.org, or the selected sandbox. */
    fun policy(context: Context) = UpdatePolicy(
        channel = OriginPolicy.forBuild.channel,
        applicationId = context.packageName,
        // Empty only before a sandbox is chosen, when no page can ask for an update.
        artifactOrigin = ShellPreferences(context).selectedOrigin.orEmpty(),
        expectedCertificateSha256 = BuildConfig.UPDATE_CERTIFICATE_SHA256,
        installedVersionCode = BuildConfig.VERSION_CODE.toLong(),
        deviceApi = Build.VERSION.SDK_INT,
    )

    /** Main thread only. */
    fun get(context: Context): Updater? {
        instance?.let { return it }
        val app = context.applicationContext
        val policy = policy(app)
        if (!policy.enabled) return null
        return Updater({ policy(app) }, ports(app, policy), PreferencesUpdateStore(app)).also { instance = it }
    }

    /** For the install receiver, which must never create an updater of its own. */
    fun current(): Updater? = instance

    private var picker: BuildPicker? = null

    /** The sandbox app's build picker; null on stable, or without a compiled update certificate. Main thread only. */
    fun picker(context: Context): BuildPicker? {
        picker?.let { return it }
        val app = context.applicationContext
        val policy = policy(app)
        if (!policy.enabled || policy.channel != ShellChannel.SANDBOX) return null
        val preferences = ShellPreferences(app)
        return BuildPicker({ policy(app) }, { preferences.selectedSandboxSlot }, ports(app, policy), PreferencesUpdateStore(app))
            .also { picker = it }
    }
}

private class PreferencesUpdateStore(context: Context) : UpdateStore, RebuildStore, DownloadIdStore {
    private val preferences = context.getSharedPreferences("updates", Context.MODE_PRIVATE)

    // Written synchronously: the package replacement that follows ends this process.
    override var lastCheckedAtMs: Long?
        get() = preferences.getLong(KEY_CHECKED, 0).takeIf { it > 0 }
        set(value) = preferences.edit(commit = true) { if (value == null) remove(KEY_CHECKED) else putLong(KEY_CHECKED, value) }

    override var stagedManifest: String?
        get() = preferences.getString(KEY_STAGED, null)
        set(value) = preferences.edit(commit = true) { if (value == null) remove(KEY_STAGED) else putString(KEY_STAGED, value) }

    override var pendingRebuilds: String?
        get() = preferences.getString(KEY_REBUILDS, null)
        set(value) = preferences.edit { if (value == null) remove(KEY_REBUILDS) else putString(KEY_REBUILDS, value) }

    // Written synchronously: Android can end the process while the download runs.
    override var downloadId: Long?
        get() = preferences.getLong(KEY_DOWNLOAD, -1).takeIf { it >= 0 }
        set(value) = preferences.edit(commit = true) { if (value == null) remove(KEY_DOWNLOAD) else putLong(KEY_DOWNLOAD, value) }

    private companion object {
        const val KEY_CHECKED = "last_checked_at_ms"
        const val KEY_STAGED = "staged_manifest"
        const val KEY_REBUILDS = "pending_rebuilds"
        const val KEY_DOWNLOAD = "download_id"
    }
}

/**
 * Android side of the updater. `DownloadManager` writes into this app's own external files
 * directory; the file is then moved into no-backup internal storage while it is hashed, and only
 * that private copy is inspected and installed.
 */
private class AndroidUpdatePorts(private val context: Context, private val policy: UpdatePolicy) : UpdatePorts, BuildPickerPorts {
    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    private val app = context.applicationContext as ShellApplication

    // The WebView session is read per request and never stored here.
    private val http = ArtifactHttp(
        app.client,
        ShellSession({ ShellPreferences(context).selectedOrigin.orEmpty() }, app::cookies),
        policy.channel,
        KeystoreDeviceKeys(context),
        PreferencesDeviceKeyIds(context),
    )
    private val downloads = context.getSystemService(DownloadManager::class.java)
    private val installer = context.packageManager.packageInstaller
    private val storage = context.getSystemService(StorageManager::class.java)
    private var downloadId: Long? = null

    /** Used on [io] only. */
    private val ownDownload = OwnDownload(PreferencesUpdateStore(context), ::isUpdate) { id ->
        downloadManagerOrNull { downloads.remove(id) }
    }
    private var poll: Runnable? = null

    private val downloadDir get() = File(context.getExternalFilesDir(null), UPDATES_DIR)
    private val verifiedApk get() = File(File(context.noBackupFilesDir, UPDATES_DIR), APK_NAME)

    override fun nowMs() = System.currentTimeMillis()

    override fun after(delayMs: Long, task: () -> Unit): () -> Unit {
        val runnable = Runnable(task)
        main.postDelayed(runnable, delayMs)
        return { main.removeCallbacks(runnable) }
    }

    override fun fetchManifest(url: String, done: (FetchResult) -> Unit) {
        io.execute {
            val result = http.fetchManifest(url)
            main.post { done(result) }
        }
    }

    override fun fetchIndex(url: String, done: (FetchResult) -> Unit) {
        io.execute {
            val result = http.fetchManifest(url, SandboxIndex.MAX_INDEX_BYTES)
            main.post { done(result) }
        }
    }

    override fun requestRebuild(origin: String, sandbox: Int, done: (RebuildResult) -> Unit) {
        io.execute {
            val result = http.requestRebuild(origin, sandbox)
            main.post { done(result) }
        }
    }

    override fun download(manifest: UpdateManifest, onProgress: (Long) -> Unit, done: (DownloadResult) -> Unit) {
        io.execute {
            val resolution = http.resolveApk(manifest, policy.maxApkBytes)
            main.post {
                when (resolution) {
                    is ArtifactHttp.Resolution.Url -> enqueue(resolution.url, manifest, onProgress, done)
                    is ArtifactHttp.Resolution.Refused -> done(DownloadResult.Refused(resolution.reason))
                    is ArtifactHttp.Resolution.Denied -> done(DownloadResult.Denied(resolution.reason))
                    ArtifactHttp.Resolution.Failed -> done(DownloadResult.Failed)
                }
            }
        }
    }

    /** Building the request already asks for external storage, so it is built and enqueued on [io]. */
    private fun enqueue(url: String, manifest: UpdateManifest, onProgress: (Long) -> Unit, done: (DownloadResult) -> Unit) =
        enqueueDownload(io, main::post, {
            downloadDir.mkdirs()
            val request = DownloadManager.Request(url.toUri())
                .setTitle(context.getString(R.string.app_name))
                .setMimeType(APK_MIME)
                .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE)
                .setDestinationInExternalFilesDir(context, null, "$UPDATES_DIR/$APK_NAME")
            downloads.enqueue(request).also(ownDownload::enqueued)
        }) { id -> if (id == null) done(DownloadResult.Failed) else watch(id, manifest, onProgress, done) }

    private fun watch(id: Long, manifest: UpdateManifest, onProgress: (Long) -> Unit, done: (DownloadResult) -> Unit) {
        downloadId = id
        // Each progress read is a ContentResolver query, so it runs on [io] and answers on the main thread.
        val tick = object : Runnable {
            override fun run() {
                if (downloadId != id) return
                io.execute {
                    val progress = query(id)
                    main.post { if (downloadId == id) progressed(progress) }
                }
            }

            private fun progressed(progress: Triple<Int, Long, Int>?) {
                val (status, bytes, reason) = progress ?: return finish(id, DownloadResult.Failed, done)
                when {
                    bytes > manifest.apkSize -> finish(id, DownloadResult.Refused(Rejection.SIZE_MISMATCH), done)
                    status == DownloadManager.STATUS_SUCCESSFUL -> {
                        onProgress(bytes)
                        downloadId = null
                        done(DownloadResult.Completed)
                    }
                    status == DownloadManager.STATUS_FAILED -> finish(id, downloadFailure(reason), done)
                    else -> {
                        onProgress(bytes)
                        main.postDelayed(this, POLL_MS)
                    }
                }
            }
        }
        poll = tick
        main.post(tick)
    }

    private fun finish(id: Long, result: DownloadResult, done: (DownloadResult) -> Unit) {
        downloadId = null
        remove(id)
        done(result)
    }

    /** Status, bytes so far, and the failure reason. */
    private fun query(id: Long): Triple<Int, Long, Int>? = downloadManagerOrNull {
        downloads.query(DownloadManager.Query().setFilterById(id))?.use { cursor ->
            if (!cursor.moveToFirst()) return@use null
            val status = cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
            val bytes = cursor.getLong(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
            val reason = cursor.getInt(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_REASON))
            Triple(status, bytes, reason)
        }
    }

    private fun isUpdate(id: Long): Boolean = downloadManagerOrNull {
        downloads.query(DownloadManager.Query().setFilterById(id))?.use { cursor ->
            cursor.moveToFirst() && cursor.getString(cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_MEDIA_TYPE)) == APK_MIME
        }
    } ?: false

    private fun remove(id: Long) = io.execute { downloadManagerOrNull { downloads.remove(id) } }

    override fun cancelDownload() {
        val id = downloadId ?: return
        downloadId = null
        poll?.let(main::removeCallbacks)
        remove(id)
    }

    override fun inspect(manifest: UpdateManifest, done: (DownloadInspection) -> Unit) {
        io.execute {
            val target = verifiedApk
            val (size, sha256) = try {
                takeDownloadedApk(downloadDir, APK_NAME, manifest, target, policy.maxApkBytes)
            } finally {
                downloadDir.deleteRecursively()
                ownDownload.removeLeftover()
            }
            val inspection = DownloadInspection(
                size = size,
                sha256 = sha256,
                archive = if (size > 0) archiveFacts(target) else null,
                installedSignerSha256 = installedSigners(),
            )
            main.post { done(inspection) }
        }
    }

    @Suppress("DEPRECATION")
    private fun archiveFacts(apk: File): ArchiveFacts? {
        val info = context.packageManager.getPackageArchiveInfo(apk.path, PackageManager.GET_SIGNING_CERTIFICATES)
            ?: return null
        val signing = info.signingInfo ?: return null
        return ArchiveFacts(
            packageName = info.packageName,
            versionCode = info.longVersionCode,
            versionName = info.versionName,
            signerSha256 = signers(signing),
            multipleSigners = signing.hasMultipleSigners(),
        )
    }

    private fun installedSigners(): List<String> = try {
        context.packageManager.getPackageInfo(context.packageName, PackageManager.GET_SIGNING_CERTIFICATES)
            .signingInfo?.let(::signers).orEmpty()
    } catch (_: PackageManager.NameNotFoundException) {
        emptyList()
    }

    private fun signers(signing: SigningInfo): List<String> {
        val certificates: Array<Signature> = if (signing.hasMultipleSigners()) {
            signing.apkContentsSigners
        } else {
            signing.signingCertificateHistory
        } ?: emptyArray()
        return certificates.map { sha256Hex(it.toByteArray()) }
    }

    override fun hasVerifiedApk() = verifiedApk.isFile

    override fun discardFiles() {
        io.execute {
            ownDownload.removeLeftover()
            downloadDir.deleteRecursively()
            verifiedApk.parentFile?.deleteRecursively()
        }
    }

    override fun canRequestInstalls() = context.packageManager.canRequestPackageInstalls()

    override fun openInstallSettings() {
        context.startActivity(
            Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, "package:${context.packageName}".toUri())
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
        )
    }

    override fun stage(manifest: UpdateManifest, done: (StageResult) -> Unit) {
        io.execute {
            val result = stageNow(manifest)
            main.post { done(result) }
        }
    }

    private fun stageNow(manifest: UpdateManifest): StageResult {
        val apk = verifiedApk
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL).apply {
            setAppPackageName(context.packageName)
            setSize(manifest.apkSize)
            setInstallReason(PackageManager.INSTALL_REASON_USER)
            // Installation stays user-confirmed even once this app is the installer of record.
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_REQUIRED)
            }
        }
        val id = try {
            installer.createSession(params)
        } catch (_: IOException) {
            return stagingFailed(manifest)
        }
        return try {
            // The private copy is hashed again as it is written, so the session holds exactly the verified bytes.
            val (size, sha256) = installer.openSession(id).use { session ->
                apk.inputStream().use { input ->
                    session.openWrite(APK_NAME, 0, manifest.apkSize).use { output ->
                        copyHashing(input, output, manifest.apkSize + 1).also { session.fsync(output) }
                    }
                }
            }
            when {
                size != manifest.apkSize -> abandoned(id, StageResult.Refused(Rejection.SIZE_MISMATCH))
                sha256 != manifest.sha256 -> abandoned(id, StageResult.Refused(Rejection.HASH_MISMATCH))
                else -> StageResult.Staged(id)
            }
        } catch (_: IOException) {
            abandoned(id, stagingFailed(manifest))
        } catch (_: SecurityException) {
            abandoned(id, StageResult.Failed)
        }
    }

    /**
     * Android reports a full phone during staging only as an [IOException], so a failure counts as
     * [StageResult.NoSpace] when Android cannot make room for the staged and the installed copy.
     */
    private fun stagingFailed(manifest: UpdateManifest): StageResult {
        val allocatable = try {
            storage.getAllocatableBytes(StorageManager.UUID_DEFAULT)
        } catch (_: IOException) {
            return StageResult.Failed
        }
        return if (allocatable < 2 * manifest.apkSize) StageResult.NoSpace else StageResult.Failed
    }

    private fun abandoned(id: Int, result: StageResult): StageResult {
        abandon(id)
        return result
    }

    override fun commit(sessionId: Int): Boolean = try {
        // Mutable: PackageInstaller adds the status and confirmation intent to it.
        val status = PendingIntent.getBroadcast(
            context,
            sessionId,
            Intent(context, UpdateInstallReceiver::class.java).setPackage(context.packageName),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE,
        )
        UpdateFollowUpJob.watch(context, sessionId)
        installer.openSession(sessionId).use { it.commit(status.intentSender) }
        true
    } catch (_: IOException) {
        UpdateFollowUpJob.stopWatching(context, sessionId)
        false
    } catch (_: SecurityException) {
        UpdateFollowUpJob.stopWatching(context, sessionId)
        false
    }

    override fun abandon(sessionId: Int) {
        try {
            installer.abandonSession(sessionId)
        } catch (_: SecurityException) {
            // Already gone.
        }
    }

    override fun sessionExists(sessionId: Int) = installer.getSessionInfo(sessionId) != null

    private companion object {
        const val UPDATES_DIR = "updates"
        const val APK_NAME = "update.apk"
        const val APK_MIME = "application/vnd.android.package-archive"
        const val POLL_MS = 500L
    }
}

/**
 * A failed download as `DownloadManager` reports it: a full phone, a connection that failed or broke
 * off mid-transfer (`ERROR_HTTP_DATA_ERROR`), or anything else, such as a file it could not write or
 * an error the server answered with.
 */
internal fun downloadFailure(reason: Int): DownloadResult = when (reason) {
    DownloadManager.ERROR_INSUFFICIENT_SPACE -> DownloadResult.NoSpace
    DownloadManager.ERROR_HTTP_DATA_ERROR -> DownloadResult.Denied(AccessFailure.SERVER_UNREACHABLE)
    else -> DownloadResult.Failed
}

/** `PackageInstaller` reports the committed session here. */
class UpdateInstallReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val sessionId = intent.getIntExtra(PackageInstaller.EXTRA_SESSION_ID, -1)
        val result = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)
        // This install will not replace the app, so nothing follows it up.
        if (result != PackageInstaller.STATUS_PENDING_USER_ACTION && result != PackageInstaller.STATUS_SUCCESS) {
            UpdateFollowUpJob.stopWatching(context, sessionId)
        }
        // The installer's report reaches the updated app as it starts, so it follows up too: Android can
        // lose its replacement broadcast, and the install's force stop can end the follow-up jobs for good.
        if (result == PackageInstaller.STATUS_SUCCESS) {
            val pending = goAsync()
            UpdatedFollowUp.run(context, pending::finish)
        }
        val updater = Updates.current() ?: return
        val status = when (result) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                val confirm = IntentCompat.getParcelableExtra(intent, Intent.EXTRA_INTENT, Intent::class.java)
                    ?: return updater.onInstallStatus(sessionId, InstallStatus.Failed)
                InstallStatus.PendingUserAction {
                    context.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                }
            }
            PackageInstaller.STATUS_SUCCESS -> InstallStatus.Succeeded
            PackageInstaller.STATUS_FAILURE_ABORTED -> InstallStatus.Cancelled
            PackageInstaller.STATUS_FAILURE_STORAGE -> InstallStatus.NoSpace
            else -> InstallStatus.Failed
        }
        updater.onInstallStatus(sessionId, status)
    }
}
