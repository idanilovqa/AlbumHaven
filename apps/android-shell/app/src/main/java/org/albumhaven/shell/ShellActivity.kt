package org.albumhaven.shell

import android.annotation.SuppressLint
import android.app.ActivityManager
import android.app.DownloadManager
import android.content.ActivityNotFoundException
import android.content.ComponentName
import android.content.Intent
import android.content.ServiceConnection
import android.graphics.Bitmap
import android.net.ConnectivityManager
import android.net.Uri
import android.net.http.SslError
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.provider.Settings
import android.util.Log
import android.view.View
import android.view.ViewGroup
import android.webkit.ConsoleMessage
import android.webkit.CookieManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.SslErrorHandler
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.TextView
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.addCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.annotation.StringRes
import androidx.core.net.toUri
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.isVisible
import androidx.core.view.updateLayoutParams
import androidx.lifecycle.Lifecycle
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.albumhaven.shell.playback.ConnectivityNetworkSource
import org.albumhaven.shell.playback.NativePlaybackEvent
import org.albumhaven.shell.playback.NativePlaybackState
import org.albumhaven.shell.playback.PlaybackServiceBinder
import org.albumhaven.shell.playback.PlaybackServiceHandle
import org.albumhaven.shell.updates.BuildAction
import org.albumhaven.shell.updates.BuildChoice
import org.albumhaven.shell.updates.BuildChoices
import org.albumhaven.shell.updates.BuildPicker
import org.albumhaven.shell.updates.UpdateState
import org.albumhaven.shell.updates.Updater
import org.albumhaven.shell.updates.Updates
import java.net.HttpURLConnection
import java.net.URL
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import kotlin.math.roundToInt

class ShellActivity : ComponentActivity(), BridgeHost {

    private val originPolicy = OriginPolicy.forBuild
    /** Sandbox probes and download requests, which touch the network and storage. */
    private val ioExecutor: ExecutorService = Executors.newSingleThreadExecutor()
    private val mainHandler = Handler(Looper.getMainLooper())

    private lateinit var preferences: ShellPreferences
    private lateinit var sandboxes: SandboxChoice
    private lateinit var copies: AppCopies

    // Unset only while a sandbox build waits for its first sandbox; every page belongs to it.
    private lateinit var siteOrigin: String
    private lateinit var bridge: BridgeController

    // The bridge exists only once the playback service is bound, so it always has a player. The page
    // loads meanwhile; its messages wait in earlyBridgeMessages.
    private var playback: PlaybackServiceHandle? = null
    private var playbackBound = false

    /** This Activity's own listener, so destroying it never silences the Activity that replaced it. */
    private val playbackEvents: (NativePlaybackEvent) -> Unit = { event ->
        bridge.emit(event)
        if (event is NativePlaybackEvent.State && event.snapshot.state == NativePlaybackState.PLAYING) promptForNotifications()
    }
    private val page = ShellPage(originPolicy)
    private var updater: Updater? = null
    private val updateEvents: (UpdateState) -> Unit = { state ->
        // Settings and Update required show one failure message; the details are only logged.
        if (state is UpdateState.Failed) Log.w(TAG, "Update failed: ${state.error.wireName} (${state.reason ?: "no reason"})")
        val notSent = bridge.emit(state)
        traceUpdates("updates.state ${state.toJson().getString("state")}: ${notSent?.let { "not sent, $it" } ?: "sent"}")
        installingCode?.let { code -> continueChosenInstall(code, state) }
        updateRequired?.let { flow ->
            flow.onState(state)
            showUpdateRequired()
        }
    }

    /** The sandbox app's choice of every sandbox's build (`updates.choose.v1`); null on stable. */
    private var picker: BuildPicker? = null
    private var buildSheet: BuildSheet? = null

    /** A chosen build of this sandbox: its update check must find exactly this version code. */
    private var installingCode: Long? = null
    private val pickerEvents: () -> Unit = {
        if (::bridge.isInitialized) bridge.emitBuilds()
        buildSheet?.render()
        scheduleRebuildPoll()
    }

    /** While a rebuild the owner started runs, the index is read again until its build appears. */
    private val rebuildPoll = Runnable { picker?.refresh { scheduleRebuildPoll() } }

    /** Set while the native Update required screen covers a site this app cannot run. */
    private var updateRequired: UpdateRequiredFlow? = null
    private val playbackConnection = object : ServiceConnection {
        override fun onServiceConnected(name: ComponentName, binder: IBinder) {
            val service = (binder as PlaybackServiceBinder).handle
            playback = service
            if (::siteOrigin.isInitialized) service.selectOrigin(siteOrigin)
            bridge = BridgeController(
                ShellIdentity(packageName, originPolicy.channel, BuildConfig.VERSION_NAME, BuildConfig.VERSION_CODE.toLong()),
                this@ShellActivity,
                service.port,
                updater?.let(::ShellUpdatePort),
                FileSaves(MediaStoreDownloads(contentResolver), ioExecutor, mainHandler::post, ::onFileSaved),
                object : AppCopyPort {
                    override fun reported(stored: Boolean) = copies.reported(siteOrigin, stored)
                    override val forgetPending get() = copies.forgetPending(siteOrigin)
                },
                picker?.let { ShellBuildPort(it) },
            )
            bridge.pageShown = screenStarted
            traceUpdates(if (updater == null) "bridge without updates.manual.v1" else "bridge offers updates.manual.v1")
            service.attachEventListener(playbackEvents)
            updater?.addListener(updateEvents)
            picker?.addListener(pickerEvents)
            earlyBridgeMessages.forEach { it() }
            earlyBridgeMessages.clear()
        }

        override fun onServiceDisconnected(name: ComponentName) {
            playback = null
        }
    }
    private lateinit var webView: WebView
    private lateinit var recovery: RecoveryPanel
    private lateinit var lastScreen: LastScreen
    private lateinit var lastScreenView: ImageView
    private lateinit var sandboxWarning: View
    private lateinit var batteryPrompt: BatteryPrompt
    private lateinit var notificationPrompt: NotificationPrompt
    /** One offer at a time: battery or notification settings. */
    private lateinit var offerCard: View

    /** The battery offer's Settings screen while it is open; on return it may lead on to App info. */
    private var batterySettingsOpen: BatterySettings? = null
    private val batteryOffer = Runnable(::offerBattery)
    private lateinit var pendingBuildStrip: View
    private val handshakes = HandshakeWatch(originPolicy.channel)
    private val foregrounds = ForegroundWatch()
    private var foregroundProbeStarted = 0L
    private var returnedFromBackground = false
    private val reconnect = Reconnect()
    private val reconnectWake = Runnable { applyReconnect(reconnect.wake(SystemClock.uptimeMillis())) }
    private var networkRegistration: AutoCloseable? = null

    /** Which return's cover is up; a frame reported for an earlier one never takes a later one down. */
    private var returnCover = 0L

    /** How much of the page the keyboard covers, in CSS pixels; the page lays itself out above it. */
    private var keyboardInsetCss = 0
    private val handshakeTimeout = Runnable {
        if (!handshakes.timedOut() || recovery.choosingSandbox) return@Runnable
        Log.w(TAG, "bridge_handshake_timeout")
        sandboxWarning.isVisible = true
    }

    private var mainFrameFailed = false
    /** The page an in-app update kept is loading; its window (UpdatePageWindow) starts once it shows. */
    private var showingUpdatePage = false
    private var incompatibleWeb = false
    private var sandboxProbePending = false
    private var clearHistoryOnNextPage = false

    /** The loading document's bridge messages from before the playback service bound, answered once it has. */
    private val earlyBridgeMessages = mutableListOf<() -> Unit>()
    private var fileChooserCallback: ValueCallback<Array<Uri>>? = null

    /** A one-press update waits while Android asks for what lets the updated app come back by itself. */
    private var downloadAfterAsking: (() -> Unit)? = null

    /** Without "Appear on top", the updated app's notification needs this permission. */
    private val notificationPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) {
        downloadAfterAsking?.also { downloadAfterAsking = null }?.invoke()
    }

    private val fileChooser = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        fileChooserCallback?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result.resultCode, result.data))
        fileChooserCallback = null
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.setDecorFitsSystemWindows(window, false)
        setContentView(R.layout.activity_shell)
        applySystemBarInsets(findViewById(R.id.shell_root))

        preferences = ShellPreferences(this)
        sandboxes = SandboxChoice(originPolicy, preferences)
        copies = AppCopies(preferences)
        val origin = sandboxes.origin
        updater = Updates.get(this)
        traceUpdates(
            if (updater == null) {
                "no updater: this build has no compiled update certificate, so pages get no updates.state"
            } else {
                "updater on: ${updater?.state?.toJson()}"
            },
        )
        picker = Updates.picker(this)
        // Once per process: a cold launch checks when the last successful check is six hours old.
        // Before a sandbox is chosen there is no origin to check.
        if (origin != null) updater?.passiveCheckIfDue()?.let(::traceUpdates)
        // The Update row names the sandbox builds waiting; reading the index installs nothing.
        if (origin != null) picker?.refresh()
        recovery = RecoveryPanel(findViewById(R.id.recovery_root))
        lastScreen = LastScreen(cacheDir, ioExecutor)
        lastScreenView = findViewById(R.id.last_screen)
        webView = findViewById(R.id.shell_web_view)
        sandboxWarning = findViewById(R.id.sandbox_warning)
        findViewById<View>(R.id.sandbox_warning_switch).setOnClickListener { showSandboxChoice() }
        findViewById<View>(R.id.sandbox_warning_dismiss).setOnClickListener { sandboxWarning.isVisible = false }
        batteryPrompt = BatteryPrompt(preferences)
        notificationPrompt = NotificationPrompt(preferences)
        offerCard = findViewById(R.id.offer_card)
        pendingBuildStrip = findViewById(R.id.pending_build)
        findViewById<View>(R.id.pending_build_cancel).setOnClickListener {
            preferences.pendingBuild = null
            pendingBuildStrip.isVisible = false
        }

        // The system WebView is too old for the bridge; updating this app cannot fix that.
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) {
            recovery.showUpdate(UpdateRequiredView(UpdateStep.REQUIRED), onAction = null)
            return
        }
        configureWebView()
        onBackPressedDispatcher.addCallback(this) {
            // The page under the chooser stays where it is.
            if (!recovery.choosingSandbox && webView.canGoBack()) webView.goBack() else moveTaskToBack(true)
        }
        if (origin != null) siteOrigin = origin
        // A saved page wins; after an in-app update, the page Update was pressed on.
        val updatePage = preferences.updatePage(System.currentTimeMillis())
        showingUpdatePage = updatePage != null
        val startUrl = origin?.let {
            if (savedInstanceState != null || updatePage == null) {
                page.restore(savedInstanceState?.getString(STATE_ORIGIN), savedInstanceState?.getString(STATE_URL), it)
            } else {
                page.restore(it, updatePage, it)
            }
        }
        Log.i(TAG, "create saved_state=${savedInstanceState != null} saved_page=${page.url != null} has_origin=${origin != null}")
        logProcessExitReasons()
        // The page loads while the playback service binds; the bridge answers it once bound.
        // Only a page Android ended in the background comes back as it was; a full restart opens Home.
        // After an update the last screen's picture shows the old version, so the page loads without it.
        if (startUrl != null) open(startUrl, asLeft = page.url != null && updatePage == null) else showSandboxChoice()
        if (updatePage != null) toast(getString(R.string.build_updated, BuildConfig.VERSION_CODE))
        playbackBound = bindService(
            PlaybackService.shellBindIntent(this),
            playbackConnection,
            BIND_AUTO_CREATE,
        )
    }

    /** Why this app's earlier processes ended, once per process, so a device session tells a crash from a kill. */
    private fun logProcessExitReasons() {
        if (exitReasonsLogged || Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return
        exitReasonsLogged = true
        val activityManager = getSystemService(ActivityManager::class.java)
        ioExecutor.execute {
            activityManager.getHistoricalProcessExitReasons(packageName, 0, EXIT_REASONS_LOGGED).forEach {
                Log.i(TAG, "process_exit reason=${it.reason} status=${it.status} importance=${it.importance} at=${it.timestamp} process=${it.processName}")
            }
        }
    }

    /** Only the origin and the page's URL: never the WebView's state, which outgrows the transaction limit. */
    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        if (!::siteOrigin.isInitialized) return
        outState.putString(STATE_ORIGIN, siteOrigin)
        outState.putString(STATE_URL, page.url)
    }

    override fun onStart() {
        super.onStart()
        showsPage(true)
        if (!::siteOrigin.isInitialized) return
        val reopen = page.onStart(siteOrigin)
        val front = reconnect.foreground(SystemClock.uptimeMillis())
        // A page reopened here is this return's one attempt; it reports itself to [reconnect].
        if (reopen != null) open(reopen, asLeft = true) else {
            if (returnedFromBackground) coverUntilFirstFrame()
            applyReconnect(front)
        }
        followNetwork()
    }

    /** Between onStart and onStop the page's screen is in front (BridgeController.pageShown). */
    private var screenStarted = false

    private fun showsPage(shown: Boolean) {
        screenStarted = shown
        if (::bridge.isInitialized) bridge.pageShown = shown
    }

    override fun onStop() {
        super.onStop()
        showsPage(false)
        reconnect.background()
        mainHandler.removeCallbacks(reconnectWake)
        networkRegistration?.close()
        networkRegistration = null
    }

    /**
     * While in front, a newly validated default network tries a page that did not load again at once.
     * Android reports the current network on registering; only a later, different one counts.
     */
    private fun followNetwork() {
        if (networkRegistration != null) return
        val manager = getSystemService(ConnectivityManager::class.java) ?: return
        var reported = false
        var usable: Any? = null
        networkRegistration = ConnectivityNetworkSource(manager, mainHandler).register { network, validated ->
            val now = network.takeIf { validated }
            if (reported && now != null && now != usable) applyReconnect(reconnect.networkUsable(SystemClock.uptimeMillis()))
            reported = true
            usable = now
        }
    }

    /** Carries out [step]: its one wake, a quiet load of the page, or the screen it names. */
    private fun applyReconnect(step: Step) {
        mainHandler.removeCallbacks(reconnectWake)
        // The sandbox chooser owns the screen, and the page it picks loads on its own.
        if (!::siteOrigin.isInitialized || recovery.choosingSandbox) return
        step.wakeAt?.let { mainHandler.postAtTime(reconnectWake, it) }
        if (step.load) {
            mainFrameFailed = false
            if (step.screen == Screen.CONNECTING) recovery.showLoading(originHost(), switchSandbox)
            // The page stays hidden until it commits without a failure (onPageCommitVisible).
            webView.loadUrl(page.retryUrl(siteOrigin))
        } else {
            step.screen?.let(::showReconnectScreen)
        }
    }

    private fun showReconnectScreen(screen: Screen) {
        if (screen == Screen.CONNECTING) return recovery.showLoading(originHost(), switchSandbox)
        hideLastScreen()
        recovery.showCannotConnect(screen, { applyReconnect(reconnect.retryTapped(SystemClock.uptimeMillis())) }, switchSandbox)
    }

    override fun onResume() {
        super.onResume()
        // Returning from Android's install-source setting.
        updater?.onForeground()
        // Returning from "Appear on top": without it, the updated app can only post a notification.
        downloadAfterAsking?.let { download ->
            if (Settings.canDrawOverlays(this) || !askForNotifications()) {
                downloadAfterAsking = null
                download()
            }
        }
        batterySettingsOpen?.let(::returnedFromBatterySettings)
        if (returnedFromBackground) probeForegroundDocument()
        returnedFromBackground = false
        scheduleRebuildPoll()
    }

    override fun onPause() {
        super.onPause()
        returnedFromBackground = true
        foregrounds.cancel()
        mainHandler.removeCallbacks(rebuildPoll)
        CookieManager.getInstance().flush()
        // Only a page the user actually sees is pictured; never a native screen or an older picture.
        // Also with a copy: a return shows it until the page draws again (coverUntilFirstFrame).
        val url = page.url
        if (url != null && ::siteOrigin.isInitialized && !recovery.showing && !lastScreenView.isVisible) {
            lastScreen.capture(this, webView, siteOrigin, url)
        }
    }

    override fun onDestroy() {
        // Playback belongs to the service and outlives the Activity; only its document and listeners go.
        playback?.detachEventListener(playbackEvents)
        if (::bridge.isInitialized) bridge.reset()
        updater?.removeListener(updateEvents)
        picker?.removeListener(pickerEvents)
        buildSheet?.dismiss()
        if (playbackBound) unbindService(playbackConnection)
        playback = null
        // A download already asked for is still handed to Android.
        ioExecutor.shutdown()
        mainHandler.removeCallbacksAndMessages(null)
        fileChooserCallback?.onReceiveValue(null)
        webView.destroy()
        super.onDestroy()
    }

    override fun selectedOrigin(): String = siteOrigin

    override fun selectedSandboxSlot(): Int? = preferences.selectedSandboxSlot

    override fun takeConnectedSandboxSlot(): Int? = preferences.takeConnectedSandboxSlot()

    override fun onBridgeConnected() {
        handshakes.answered()
        sandboxWarning.isVisible = false
        // Signed in to the sandbox a chosen build waits on: it installs from this sandbox now.
        val pending = preferences.pendingBuild
        if (pending != null && pending.sandbox == preferences.selectedSandboxSlot) {
            preferences.pendingBuild = null
            pendingBuildStrip.isVisible = false
            bridge.webProtocols?.let { installHere(pending.versionCode, it) }
        }
        // Signed out at launch, the index could not be read; the Update row needs it now.
        if (picker?.builds == null) picker?.refresh()
        mainHandler.postDelayed(batteryOffer, BATTERY_OFFER_DELAY_MS)
    }

    /** Once the library has drawn, with nothing of the shell's own over it or waiting on the user. */
    private fun offerBattery() {
        if (offerCard.isVisible || recovery.showing || sandboxWarning.isVisible || pendingBuildStrip.isVisible ||
            downloadAfterAsking != null || !lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED) ||
            webView.url?.toUri()?.path == SIGN_IN_PATH
        ) return
        if (!batteryPrompt.shouldOffer(batteryState())) return
        showOffer(R.string.battery_prompt_title, BatteryPrompt.reason(Build.MANUFACTURER), R.string.battery_prompt_allow, ::answerBattery) {
            answerBattery()
            openBatterySettings(BatterySettings.REQUEST)
        }
    }

    /** Shows the offer card; either button closes it after [onDecline] or [onAllow]. */
    private fun showOffer(@StringRes title: Int, @StringRes reason: Int, @StringRes allow: Int, onDecline: () -> Unit, onAllow: () -> Unit) {
        findViewById<TextView>(R.id.offer_title).setText(title)
        findViewById<TextView>(R.id.offer_reason).setText(reason)
        findViewById<Button>(R.id.offer_allow).apply {
            setText(allow)
            setOnClickListener {
                offerCard.isVisible = false
                onAllow()
            }
        }
        findViewById<View>(R.id.offer_decline).setOnClickListener {
            offerCard.isVisible = false
            onDecline()
        }
        offerCard.isVisible = true
    }

    /** A song plays: notifications let the paused song stay in the shade (PausedNotificationProvider). */
    private fun promptForNotifications() {
        if (!lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) return
        val tiramisu = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
        val permission = NotificationPermission(
            required = tiramisu,
            granted = !tiramisu || checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) == android.content.pm.PackageManager.PERMISSION_GRANTED,
            androidWouldAsk = tiramisu && shouldShowRequestPermissionRationale(android.Manifest.permission.POST_NOTIFICATIONS),
        )
        val offerFree = !offerCard.isVisible && !recovery.showing && downloadAfterAsking == null
        when (notificationPrompt.onPlaying(permission, offerFree)) {
            NotificationAsk.ASK -> notificationPermission.launch(android.Manifest.permission.POST_NOTIFICATIONS)
            NotificationAsk.OPEN_SETTINGS -> showOffer(
                R.string.notification_offer_title, R.string.notification_offer_reason, R.string.notification_offer_allow, onDecline = {},
            ) { openNotificationSettings() }
            NotificationAsk.NOTHING -> Unit
        }
    }

    private fun openNotificationSettings() {
        try {
            startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
        } catch (_: ActivityNotFoundException) {
            startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, "package:$packageName".toUri()))
        }
    }

    private fun batteryState() = BatteryState(
        ignoringOptimizations = getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(packageName),
        backgroundRestricted = getSystemService(ActivityManager::class.java).isBackgroundRestricted,
    )

    private fun openBatterySettings(settings: BatterySettings) {
        val action = when (settings) {
            BatterySettings.REQUEST -> Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS
            BatterySettings.APP_INFO -> Settings.ACTION_APPLICATION_DETAILS_SETTINGS
        }
        val opened = try {
            startActivity(Intent(action, "package:$packageName".toUri()))
            true
        } catch (_: ActivityNotFoundException) {
            false
        } catch (_: SecurityException) {
            // Some makers' Settings refuse to open this for another app.
            false
        }
        // Without Android's question, App info; without that either, nothing is left to offer.
        if (opened) batterySettingsOpen = settings else if (settings == BatterySettings.REQUEST) openBatterySettings(BatterySettings.APP_INFO)
    }

    private fun answerBattery() {
        batteryPrompt.answered()
    }

    private fun returnedFromBatterySettings(opened: BatterySettings) {
        batterySettingsOpen = null
        val state = batteryState()
        Log.i(TAG, "battery_prompt opened=$opened unrestricted=${state.unrestricted}")
        BatteryPrompt.followUp(opened, state)?.let(::openBatterySettings)
    }

    override fun onForegroundReady(token: Long) {
        if (foregrounds.answered(token)) Log.i(TAG, "foreground_ready ms=${SystemClock.uptimeMillis() - foregroundProbeStarted}")
    }

    override fun onIncompatibleWeb(webProtocols: IntRange) {
        handshakes.answered()
        incompatibleWeb = true
        updateRequired = updater?.let { UpdateRequiredFlow(ShellUpdatePort(it), webProtocols) }
        showUpdateRequired()
    }

    /** A build without an update certificate offers no update, so its screen has no action. */
    private fun showUpdateRequired() {
        if (!incompatibleWeb || recovery.choosingSandbox) return
        val flow = updateRequired
        recovery.showUpdate(flow?.view ?: UpdateRequiredView(UpdateStep.REQUIRED), flow?.let { { it.act() } })
    }

    override fun selectSandbox(slot: Int, onResult: (connected: Boolean) -> Unit) {
        val origin = OriginPolicy.sandboxOrigin(slot)
        if (sandboxProbePending) {
            onResult(false)
            return
        }
        sandboxProbePending = true
        ioExecutor.execute {
            val reachable = isReachable(origin)
            mainHandler.post {
                if (isDestroyed) return@post
                sandboxProbePending = false
                onResult(reachable)
                if (reachable) {
                    preferences.switchSandbox(slot)
                    switchTo(origin)
                }
            }
        }
    }

    /** Switch sandbox, on a sandbox build's native screens; null leaves it out. */
    private val switchSandbox: (() -> Unit)? get() = if (sandboxes.offered) ::showSandboxChoice else null

    /** Covers everything until a sandbox is chosen; the chosen one connects at once, and the user signs in there. */
    private fun showSandboxChoice() {
        sandboxWarning.isVisible = false
        val initialSlot = preferences.selectedSandboxSlot ?: SandboxChoice.SUGGESTED_SLOT
        recovery.showSandboxChoice(initialSlot) { slot -> sandboxes.choose(slot)?.let(::switchTo) }
    }

    /** The page of the sandbox being left deletes its copy first, if it still answers. */
    private fun switchTo(origin: String) {
        val leaving = if (::siteOrigin.isInitialized && siteOrigin != origin) siteOrigin else null
        if (leaving == null) return openSwitched(origin)
        copies.leaving(leaving)
        if (!::bridge.isInitialized) return openSwitched(origin)
        var switched = false
        val proceed = {
            if (!switched && !isDestroyed) {
                switched = true
                openSwitched(origin)
            }
        }
        bridge.requestCopyForget(proceed)?.let { id ->
            mainHandler.postDelayed({ bridge.abandonPageCommand(id) }, COPY_FORGET_TIMEOUT_MS)
        }
    }

    private fun openSwitched(origin: String) {
        siteOrigin = origin
        // Playback, its claim and its queue stay with the origin that started them.
        playback?.selectOrigin(origin)
        // Back must never return to the previous sandbox origin.
        clearHistoryOnNextPage = true
        page.switched()
        open(origin)
    }

    private inner class ShellUpdatePort(private val updater: Updater) : UpdatePort {
        override val state get() = updater.state
        override fun check(webProtocols: IntRange) = updater.check(webProtocols).also { if (it) picker?.refresh() }
        override fun download(): Boolean {
            val download = { updater.download(thenInstall = ::prepareForPackageReplacement) }
            if (updater.state !is UpdateState.Available && updater.state !is UpdateState.Failed) return download()
            // Asked once: "Appear on top" lets the updated app open itself (UpdatedReceiver).
            if (!Settings.canDrawOverlays(this@ShellActivity) && preferences.takeFirstAsk(ShellPreferences.ASK_OVERLAY)) {
                downloadAfterAsking = { download() }
                startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, "package:$packageName".toUri()))
                return true
            }
            if (!Settings.canDrawOverlays(this@ShellActivity) && askForNotifications()) {
                downloadAfterAsking = { download() }
                return true
            }
            return download()
        }
        override fun install() = updater.install(::prepareForPackageReplacement)
    }

    /**
     * Update in the cogwheel menu: one waiting build installs (switching sandbox when it is
     * another sandbox's); two or more, or only an older one, open the sheet. The index is read
     * first, so the choice reflects every sandbox now.
     */
    private inner class ShellBuildPort(private val picker: BuildPicker) : BuildChoicePort {
        override val summary get() = picker.summary

        override fun choose(webProtocols: IntRange): Boolean {
            val idle = when (updater?.state) {
                is UpdateState.Idle, is UpdateState.UpToDate, is UpdateState.Available, is UpdateState.Failed -> true
                else -> false
            }
            if (!idle || installingCode != null) return false
            picker.refresh { read ->
                if (isDestroyed) return@refresh
                if (!read) return@refresh toast(R.string.build_list_unavailable)
                when (val action = BuildChoices.action(picker.choices.orEmpty())) {
                    BuildAction.None -> toast(R.string.build_none)
                    is BuildAction.Install -> installChoice(action.choice, webProtocols)
                    BuildAction.Choose -> showBuildSheet(webProtocols)
                }
            }
            return true
        }
    }

    private fun showBuildSheet(webProtocols: IntRange) {
        val picker = picker ?: return
        buildSheet?.dismiss()
        buildSheet = BuildSheet(this, picker, BuildConfig.VERSION_CODE.toLong(), Build.VERSION.SDK_INT, { preferences.selectedSandboxSlot }) {
            installChoice(it, webProtocols)
        }.also { it.show() }
    }

    private fun installChoice(choice: BuildChoice, webProtocols: IntRange) {
        if (choice.thisSandbox) installHere(choice.build.versionCode, webProtocols) else switchToInstall(choice)
    }

    /** Installs this sandbox's build [versionCode] through the updater, checking its manifest first. */
    private fun installHere(versionCode: Long, webProtocols: IntRange) {
        val updater = updater ?: return
        val state = updater.state
        if (state is UpdateState.Available && state.manifest.versionCode == versionCode) {
            ShellUpdatePort(updater).download()
            return
        }
        installingCode = versionCode
        if (!updater.check(webProtocols)) {
            installingCode = null
            toast(getString(R.string.build_install_failed, versionCode))
        }
    }

    /** The check started for a chosen build ended: download it, or say why not. */
    private fun continueChosenInstall(versionCode: Long, state: UpdateState) {
        when (state) {
            is UpdateState.Checking -> return
            is UpdateState.Available -> {
                installingCode = null
                if (state.manifest.versionCode == versionCode) {
                    updater?.let { ShellUpdatePort(it).download() }
                } else {
                    toast(getString(R.string.build_changed, preferences.selectedSandboxSlot ?: 0))
                }
            }
            else -> {
                installingCode = null
                toast(getString(R.string.build_install_failed, versionCode))
            }
        }
    }

    /**
     * Another sandbox's build: switch there exactly as Switch sandbox does, then install it from
     * that sandbox once its page connects, after the owner signs in if there is no session yet.
     */
    private fun switchToInstall(choice: BuildChoice) {
        val build = choice.build
        preferences.pendingBuild = PendingBuild(build.sandbox, build.versionCode)
        recovery.showLoading(originHost(), null, getString(R.string.build_switching, build.sandbox, build.versionCode))
        selectSandbox(build.sandbox) { connected ->
            if (connected) return@selectSandbox
            preferences.pendingBuild = null
            recovery.hide()
            toast(getString(R.string.build_unreachable, build.sandbox))
        }
    }

    /** Re-reads the index each minute while the app is in front and a rebuild still runs. */
    private fun scheduleRebuildPoll() {
        mainHandler.removeCallbacks(rebuildPoll)
        if (picker?.watchingRebuilds == true && lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) {
            mainHandler.postDelayed(rebuildPoll, REBUILD_POLL_MS)
        }
    }

    /** Asks once for notifications, when they are off; returns whether Android is asking. */
    private fun askForNotifications(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return false
        if (checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) == android.content.pm.PackageManager.PERMISSION_GRANTED) return false
        if (preferences.askedForNotifications) return false
        preferences.recordNotificationAsk()
        notificationPermission.launch(android.Manifest.permission.POST_NOTIFICATIONS)
        return true
    }

    /** Sessions are flushed and playback is stopped, checkpointed and released before the package is replaced. */
    private fun prepareForPackageReplacement(done: () -> Unit) {
        CookieManager.getInstance().flush()
        // The updated app opens on this page.
        page.url?.let(preferences::keepUpdatePage)
        playback?.prepareForPackageReplacement(done) ?: done()
    }

    private fun isReachable(origin: String): Boolean = try {
        val connection = URL("$origin/login").openConnection() as HttpURLConnection
        connection.instanceFollowRedirects = false
        connection.connectTimeout = PROBE_TIMEOUT_MS
        connection.readTimeout = PROBE_TIMEOUT_MS
        try {
            connection.responseCode < 500
        } finally {
            connection.disconnect()
        }
    } catch (_: java.io.IOException) {
        false
    }

    /**
     * Covers the page until [url] first draws: with the picture of it [asLeft] by the user when there
     * is one, also when its origin has a copy, which draws soon but not at once (owner, 2026-12-19:
     * every reload of a frozen or ended page showed the black canvas until its copy drew); else, with
     * no copy, the Connecting screen, which also replaces a picture that waits too long.
     */
    private fun open(url: String, asLeft: Boolean = false) {
        mainFrameFailed = false
        // A build chosen on this sandbox waits for its page to connect, after any sign-in.
        val pending = pendingHere()
        val cached = copies.exists(siteOrigin)
        val picture = if (asLeft) lastScreen.load(siteOrigin, url, resources.configuration.orientation) else null
        hideLastScreen()
        if (picture != null) {
            recovery.hide()
            lastScreenView.setImageBitmap(picture)
            lastScreenView.isVisible = true
            mainHandler.postDelayed(lastScreenTimeout, LAST_SCREEN_MAX_MS)
        } else if (cached) {
            recovery.hide()
        } else {
            recovery.showLoading(originHost(), switchSandbox, pending?.let { getString(R.string.build_switching, it.sandbox, it.versionCode) })
        }
        pendingBuildStrip.isVisible = pending != null
        if (pending != null) {
            findViewById<TextView>(R.id.pending_build_message).text = getString(R.string.build_sign_in, pending.sandbox, pending.versionCode)
        }
        webView.visibility = View.VISIBLE
        webView.loadUrl(url)
        applyReconnect(reconnect.started(SystemClock.uptimeMillis(), connecting = !cached))
    }

    private fun pendingHere(): PendingBuild? = preferences.pendingBuild?.takeIf { it.sandbox == preferences.selectedSandboxSlot }

    // Connecting never shows while the page has a copy.
    private val lastScreenTimeout = Runnable {
        hideLastScreen()
        if (!recovery.showing && !copies.exists(siteOrigin)) recovery.showLoading(originHost(), switchSandbox)
    }

    private fun hideLastScreen() {
        mainHandler.removeCallbacks(lastScreenTimeout)
        mainHandler.removeCallbacks(returnCoverTimeout)
        lastScreenView.isVisible = false
        lastScreenView.isClickable = true
        lastScreenView.setImageDrawable(null)
    }

    /**
     * Android drops what the page drew while the app is away, so a return showed the black canvas
     * until the page drew again (owner, 2026-12-13). The picture of the page as left covers that
     * until the WebView's first new frame and never holds a tap: taps reach the live page beneath. A
     * page still waking up keeps it (owner, 2026-12-19); one that does not answer within
     * [FOREGROUND_TIMEOUT_MS] loads again under the same picture ([probeForegroundDocument]).
     */
    private fun coverUntilFirstFrame() {
        val url = page.url ?: return traceCover("skipped: no page")
        if (recovery.showing) return traceCover("skipped: recovery showing")
        if (lastScreenView.isVisible) return traceCover("skipped: already covered")
        if (webView.visibility != View.VISIBLE) return traceCover("skipped: page hidden")
        val picture = lastScreen.load(siteOrigin, url, resources.configuration.orientation)
            ?: return traceCover("skipped: no picture of this page")
        traceCover("shown")
        val cover = ++returnCover
        lastScreenView.setImageBitmap(picture)
        lastScreenView.isClickable = false
        lastScreenView.isVisible = true
        val view = webView
        view.postVisualStateCallback(cover, object : WebView.VisualStateCallback() {
            // Taken down in the frame that draws the page.
            override fun onComplete(requestId: Long) {
                view.postOnAnimation {
                    if (returnCover == cover && !lastScreenView.isClickable) {
                        traceCover("taken down: the page drew")
                        hideLastScreen()
                    }
                }
            }
        })
        mainHandler.postDelayed(returnCoverTimeout, RETURN_COVER_MAX_MS)
    }

    private val returnCoverTimeout = Runnable {
        if (!lastScreenView.isClickable) {
            traceCover("taken down: time limit")
            hideLastScreen()
        }
    }

    /** Debug builds say why a return was covered or not: CI's return cases read it from logcat. */
    private fun traceCover(decision: String) {
        if (BuildConfig.DEBUG) Log.i(COVER_TAG, "Return cover $decision")
    }

    /**
     * A WebView whose renderer is gone must not be used again. Only the WebView is replaced; the
     * playback service, its claim and the bridge stay, and the bridge waits for the next document.
     */
    private fun replaceWebView() {
        val gone = webView
        val parent = gone.parent as ViewGroup
        val index = parent.indexOfChild(gone)
        parent.removeView(gone)
        gone.destroy()
        webView = WebView(this).apply {
            id = R.id.shell_web_view
            setBackgroundColor(getColor(R.color.canvas))
        }
        parent.addView(webView, index, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        configureWebView()
        documentGone()
    }

    /** The document goes with its bridge, its unanswered messages and the wait for its handshake. */
    private fun documentGone() {
        foregrounds.cancel()
        earlyBridgeMessages.clear()
        if (::bridge.isInitialized) bridge.reset()
        handshakes.pageStarted()
        mainHandler.removeCallbacks(handshakeTimeout)
        mainHandler.removeCallbacks(batteryOffer)
        sandboxWarning.isVisible = false
    }

    /**
     * Asks the page to draw and report alive after a return. One that does not within 5 s is
     * replaced and loaded again like any other page: from its copy when it has one, which draws at
     * once with no Connecting screen.
     */
    private fun probeForegroundDocument() {
        if (!::siteOrigin.isInitialized || page.url == null || recovery.showing || webView.visibility != View.VISIBLE) return
        val token = foregrounds.start()
        val started = SystemClock.uptimeMillis()
        foregroundProbeStarted = started
        // When the page's script ran again tells a page Android left frozen from one that runs but cannot draw.
        var scriptRan = "none"
        webView.evaluateJavascript(
            "typeof window.AlbumHavenForegroundHealth === 'function' ? window.AlbumHavenForegroundHealth($token) : false",
        ) { result ->
            scriptRan = "${SystemClock.uptimeMillis() - started}ms"
            // Older compatible pages have no health hook; do not reload them merely for version skew.
            if (result == "false") foregrounds.answered(token)
        }
        mainHandler.postDelayed({
            if (!foregrounds.timedOut(token) || recovery.showing
                || !lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) return@postDelayed
            val url = page.url ?: return@postDelayed
            Log.w(TAG, "foreground_document_timeout script=$scriptRan copy=${copies.exists(siteOrigin)}")
            replaceWebView()
            open(url, asLeft = true)
        }, FOREGROUND_TIMEOUT_MS)
    }

    private fun originHost(): String = siteOrigin.toUri().host.orEmpty()

    private fun applySystemBarInsets(root: View) {
        ViewCompat.setOnApplyWindowInsetsListener(root) { view, insets ->
            // The keyboard covers the page, as in Chrome; it never pushes the app's own UI, such as the
            // bottom player, upward.
            val bars = insets.getInsets(
                WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout(),
            )
            view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            // The native screens end above it instead, so the chooser's field stays in view as it is typed in.
            val keyboard = (insets.getInsets(WindowInsetsCompat.Type.ime()).bottom - bars.bottom).coerceAtLeast(0)
            view.findViewById<View>(R.id.recovery_root).updateLayoutParams<FrameLayout.LayoutParams> {
                bottomMargin = keyboard
            }
            // The page is told instead, so a form such as sign-in can move its fields above it.
            val keyboardCss = (keyboard / resources.displayMetrics.density).roundToInt()
            if (keyboardCss != keyboardInsetCss) {
                keyboardInsetCss = keyboardCss
                if (::webView.isInitialized) publishKeyboardInset()
            }
            WindowInsetsCompat.CONSUMED
        }
    }

    /** `--album-haven-keyboard-inset` on the page's root; each new document starts without it. */
    private fun publishKeyboardInset() {
        webView.evaluateJavascript(
            "document.documentElement.style.setProperty('--album-haven-keyboard-inset', '${keyboardInsetCss}px')",
            null,
        )
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView() {
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG || ShellChannel.tracesPlayback)
        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            setSupportMultipleWindows(false)
            setGeolocationEnabled(false)
            // Chrome scales page text by the system font size; a WebView does not unless told to.
            textZoom = webTextZoom(resources.configuration.fontScale)
            mediaPlaybackRequiresUserGesture = true
        }
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, false)
        webView.webViewClient = ShellWebViewClient()
        webView.webChromeClient = ShellChromeClient()
        webView.setDownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            downloadThroughLink(url, userAgent, contentDisposition, mimeType)
        }
        WebViewCompat.addWebMessageListener(
            webView,
            BRIDGE_OBJECT,
            originPolicy.allowedOrigins,
        ) { _, message, sourceOrigin, isMainFrame, replyProxy ->
            val deliver = {
                bridge.handle(message.data.orEmpty(), sourceOrigin.toString().removeSuffix("/"), isMainFrame) {
                    replyProxy.postMessage(it)
                }
            }
            if (::bridge.isInitialized) deliver() else earlyBridgeMessages += deliver
        }
    }

    /**
     * The Download Manager keeps its requests in its own database, so it never gets the session:
     * the page exchanges the same-origin path for a five-minute cookie-less link, which alone is
     * enqueued. A path the page or server refuses only says "Download unavailable".
     */
    private fun downloadThroughLink(url: String, userAgent: String, contentDisposition: String?, mimeType: String?) {
        val origin = siteOrigin
        val path = sameOriginPath(url, origin) ?: return
        val fileName = URLUtil.guessFileName(url, contentDisposition, mimeType)
        if (!::bridge.isInitialized) return toast(R.string.download_unavailable)
        val pending = bridge.requestDownloadLink(path) { link ->
            if (isDestroyed) return@requestDownloadLink
            val download = LinkDownload.of(origin, link, userAgent, mimeType, fileName)
            if (download == null) {
                toast(R.string.download_unavailable)
                return@requestDownloadLink
            }
            // Without a working Download Manager the page simply stays where it is.
            enqueueDownload(ioExecutor) {
                val request = DownloadManager.Request(download.url.toUri())
                    .setMimeType(download.mimeType)
                    .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    .setDestinationInExternalFilesDir(this, Environment.DIRECTORY_DOWNLOADS, download.fileName)
                download.headers.forEach(request::addRequestHeader)
                getSystemService(DownloadManager::class.java).enqueue(request)
            }
        }
        pending?.let { mainHandler.postDelayed({ bridge.abandonPageCommand(it) }, BRIDGE_TIMEOUT_MS) }
    }

    private fun onFileSaved(saved: Boolean) {
        if (!isDestroyed) toast(if (saved) R.string.download_saved else R.string.download_unavailable)
    }

    private fun toast(@StringRes message: Int) = Toast.makeText(this, message, Toast.LENGTH_SHORT).show()

    private fun toast(message: String) = Toast.makeText(this, message, Toast.LENGTH_SHORT).show()

    private fun openExternally(url: String) {
        try {
            startActivity(
                Intent(Intent.ACTION_VIEW, url.toUri())
                    .addCategory(Intent.CATEGORY_BROWSABLE)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            )
        } catch (_: ActivityNotFoundException) {
            // Nothing can handle the link; the page stays where it is.
        }
    }

    /** [cause] is a fixed code, logged in every build; [url] is the page Retry loads again. */
    private fun showConnectionFailure(cause: String, url: String?) {
        Log.w(TAG, "main_frame_failed $cause")
        mainFrameFailed = true
        page.failed(url, siteOrigin)
        webView.visibility = View.INVISIBLE
        hideLastScreen()
        val failure = when {
            cause.startsWith("tls=") -> Failure.INSECURE
            cause.startsWith("http=") -> Failure.SERVER
            else -> Failure.NETWORK
        }
        applyReconnect(reconnect.failed(failure, SystemClock.uptimeMillis()))
    }

    private inner class ShellWebViewClient : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val url = request.url.toString()
            return when (originPolicy.classify(url, siteOrigin)) {
                NavigationDecision.LOAD -> false
                NavigationDecision.OPEN_EXTERNALLY -> {
                    if (request.isForMainFrame && request.hasGesture()) openExternally(url)
                    true
                }
                NavigationDecision.BLOCK -> true
            }
        }

        override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) {
            // The sign-in page means signed out: the page's copy went as it left (app-copy-worker.js).
            if (url.toUri().path == SIGN_IN_PATH && originPolicy.isSameOrigin(url, siteOrigin)) {
                copies.reported(siteOrigin, stored = false)
                // Nothing of the account stays on the phone but the songs kept for offline play.
                playback?.signedOut()
                lastScreen.clear()
                // An offer still unanswered waits for the library after signing in.
                offerCard.isVisible = false
            }
            // The same origin's next document re-attaches to the running queue from its handshake.
            documentGone()
            incompatibleWeb = false
            updateRequired = null
        }

        override fun onPageCommitVisible(view: WebView, url: String) {
            hideLastScreen()
            if (keyboardInsetCss > 0) publishKeyboardInset()
            if (showingUpdatePage && !mainFrameFailed) {
                showingUpdatePage = false
                preferences.updatePageShown(System.currentTimeMillis())
            }
            if (!mainFrameFailed && !incompatibleWeb && !recovery.choosingSandbox) recovery.hide()
            if (!mainFrameFailed) {
                webView.visibility = View.VISIBLE
                val signIn = url.toUri().path == SIGN_IN_PATH && originPolicy.isSameOrigin(url, siteOrigin)
                applyReconnect(reconnect.answered(SystemClock.uptimeMillis(), signIn))
            }
        }

        // Also follows the history the page pushes, which is where the web app keeps its view.
        override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) {
            page.visited(url, siteOrigin)
            page.url?.let { preferences.followUpdatePage(it, System.currentTimeMillis()) }
        }

        override fun onPageFinished(view: WebView, url: String) {
            // Back must never return to the previous sandbox origin, which bypasses URL checks.
            if (clearHistoryOnNextPage) view.clearHistory()
            clearHistoryOnNextPage = false
            if (!mainFrameFailed && handshakes.pageFinished(url)) mainHandler.postDelayed(handshakeTimeout, BRIDGE_TIMEOUT_MS)
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (request.isForMainFrame) showConnectionFailure("error=${error.errorCode}", request.url.toString())
        }

        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) {
            if (request.isForMainFrame && response.statusCode >= 500) showConnectionFailure("http=${response.statusCode}", request.url.toString())
        }

        @SuppressLint("WebViewClientOnReceivedSslError")
        override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
            handler.cancel()
            if (originPolicy.isSameOrigin(error.url, siteOrigin)) showConnectionFailure("tls=${error.primaryError}", error.url)
        }

        // The renderer, the app's largest process, is often killed in the background. Its page then
        // loads again only when the user returns.
        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            val started = lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)
            Log.w(TAG, "renderer_gone crashed=${detail.didCrash()} priority=${detail.rendererPriorityAtExit()} started=$started")
            replaceWebView()
            // A page lost under the chooser is not needed: the chosen sandbox loads its own.
            if (!recovery.choosingSandbox) page.rendererGone(started, siteOrigin)?.let { open(it, asLeft = true) }
            return true
        }
    }

    private inner class ShellChromeClient : WebChromeClient() {
        override fun onConsoleMessage(message: ConsoleMessage): Boolean {
            val text = message.message()
            if (!ShellChannel.tracesPlayback || !text.startsWith(PLAYBACK_TRACE)) return false
            Log.w(TAG, text)
            return true
        }

        override fun onShowFileChooser(
            webView: WebView,
            filePathCallback: ValueCallback<Array<Uri>>,
            fileChooserParams: FileChooserParams,
        ): Boolean {
            fileChooserCallback?.onReceiveValue(null)
            fileChooserCallback = filePathCallback
            try {
                fileChooser.launch(fileChooserParams.createIntent())
            } catch (_: ActivityNotFoundException) {
                fileChooserCallback?.onReceiveValue(null)
                fileChooserCallback = null
            }
            return true
        }
    }

    /** The updater's decisions to send updates.state or not, with their reasons; debug builds only. */
    private fun traceUpdates(decision: String) {
        if (BuildConfig.DEBUG) Log.i(UPDATES_TRACE, decision)
    }

    private companion object {
        const val TAG = "AlbumHavenShell"
        const val UPDATES_TRACE = "AlbumHavenUpdates"
        const val PLAYBACK_TRACE = "[playback-stop]"
        const val BRIDGE_OBJECT = "AlbumHavenBridge"
        const val STATE_ORIGIN = "shell_origin"
        const val STATE_URL = "shell_url"
        const val PROBE_TIMEOUT_MS = 5_000
        const val EXIT_REASONS_LOGGED = 5

        /** Exit reasons are logged once per process, not for every Activity it creates. */
        var exitReasonsLogged = false

        /** As long as the page's own bridge commands, its handshake among them, wait for the shell. */
        const val BRIDGE_TIMEOUT_MS = 15_000L
        const val FOREGROUND_TIMEOUT_MS = 5_000L

        /** The battery offer never lands on the library's first paint. */
        const val BATTERY_OFFER_DELAY_MS = 2_000L

        /** A page still not drawn after this long shows the Connecting screen, so a picture never looks frozen. */
        const val LAST_SCREEN_MAX_MS = 6_000L

        /**
         * A return's picture gives way to the page by then even if the page has not drawn: past the
         * foreground watchdog, which loads a page that never woke again under its own picture.
         */
        const val RETURN_COVER_MAX_MS = FOREGROUND_TIMEOUT_MS + 1_000L
        private const val COVER_TAG = "AlbumHavenReturnCover"

        /** How long a sandbox switch waits for the page it leaves to delete its copy. */
        const val COPY_FORGET_TIMEOUT_MS = 1_500L
        const val SIGN_IN_PATH = "/login"
        const val REBUILD_POLL_MS = 60_000L
    }
}
