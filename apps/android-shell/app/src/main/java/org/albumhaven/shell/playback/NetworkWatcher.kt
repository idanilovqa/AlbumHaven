package org.albumhaven.shell.playback

import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Handler

/** Android's default network as it changes: [register] reports each network and whether it reaches the internet. */
fun interface DefaultNetworkSource {
    /** [onChange] hears the default network (null once it is lost) and whether it is validated, until closed. */
    fun register(onChange: (network: Any?, validated: Boolean) -> Unit): AutoCloseable
}

/**
 * Tells playback the moment a validated network comes up, so a wait for the server retries at once
 * rather than at its next timer (owner answers, 2026-11-30). It listens only while play is wanted
 * or listens kept on the device wait to be sent: otherwise a paused, stopped, ended or failed player,
 * or one that gave up waiting, hears nothing and keeps no callback. Every call runs on one thread,
 * the main one.
 */
class NetworkWatcher(private val source: DefaultNetworkSource, private val onUsable: () -> Unit) {
    private var registration: AutoCloseable? = null
    private var usable: Any? = null
    private var playWanted = false
    private var listensWaiting = false

    /** Follows playback's state: registered while play is wanted, or while kept listens wait. */
    fun follow(state: NativePlaybackState) {
        playWanted = state.wanted
        update()
    }

    /** Kept listens start or stop waiting for the server, which the network's return sends at once. */
    fun followListens(waiting: Boolean) {
        listensWaiting = waiting
        update()
    }

    /** Lets go, as for a player that neither plays nor keeps listens waiting. */
    fun stop() {
        playWanted = false
        listensWaiting = false
        update()
    }

    private fun update() = if (playWanted || listensWaiting) start() else release()

    private fun release() {
        registration?.close()
        registration = null
        usable = null
    }

    private fun start() {
        if (registration != null) return
        registration = source.register { network, validated ->
            val now = network.takeIf { validated }
            // Capability changes repeat for one network, as its signal varies; only a newly usable one counts.
            if (now != null && now != usable) onUsable()
            usable = now
        }
    }
}

/** [DefaultNetworkSource] over [ConnectivityManager], answering on [handler]'s thread. */
class ConnectivityNetworkSource(private val manager: ConnectivityManager, private val handler: Handler) : DefaultNetworkSource {
    override fun register(onChange: (network: Any?, validated: Boolean) -> Unit): AutoCloseable {
        val callback = object : ConnectivityManager.NetworkCallback() {
            override fun onCapabilitiesChanged(network: Network, capabilities: NetworkCapabilities) =
                onChange(network, capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED))

            override fun onLost(network: Network) = onChange(null, false)
        }
        manager.registerDefaultNetworkCallback(callback, handler)
        return AutoCloseable { manager.unregisterNetworkCallback(callback) }
    }
}
