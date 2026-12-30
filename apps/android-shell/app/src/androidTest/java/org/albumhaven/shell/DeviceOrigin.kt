package org.albumhaven.shell

import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.albumhaven.playback.engine.FakeAhpcServer
import org.json.JSONObject
import java.io.IOException
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.Collections
import java.util.concurrent.ConcurrentHashMap
import kotlin.concurrent.thread

/**
 * A local Album Haven origin on the device, owned by one test: `PUT`/`DELETE /playback/state`
 * grants the claim, listen writes succeed, `/playback/pcm` upgrades to a real WebSocket that
 * [ahpc] answers, and [pages] serves everything else. Clients reach it through a TCP relay, so
 * [cutPcmSocket] drops the connections the way a network change does: reset, with no close frame,
 * and whatever was in flight lost.
 */
class DeviceOrigin(private val ahpc: FakeAhpcServer? = null, private val pages: (RecordedRequest) -> MockResponse? = { null }) :
    AutoCloseable {
    private val server = MockWebServer()
    private val relay = TcpRelay()
    private val lock = Any()
    private var socket: WebSocket? = null

    /** `/playback/pcm` upgrades accepted so far. */
    @Volatile var pcmConnections = 0
        private set

    /** Streams whose last byte and end of stream the server has sent. */
    @Volatile var streamsSentWhole = 0
        private set

    val origin: String get() = "http://127.0.0.1:${relay.port}"

    /** [port] 0 picks a free one; the debug build's own origin is [DEV_PORT]. */
    fun start(port: Int = 0): DeviceOrigin {
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.url.encodedPath
                return when {
                    path == "/playback/state" -> json("""{"protocol":1,"claimToken":"device-claim"}""")
                    path.startsWith("/playback/session/") -> json("""{"ok":true}""")
                    path == "/playback/pcm" && ahpc != null -> MockResponse.Builder().webSocketUpgrade(PcmSocket()).build()
                    else -> pages(request) ?: MockResponse.Builder().code(404).body("{}").build()
                }
            }
        }
        server.start(InetAddress.getByName("127.0.0.1"), 0)
        try {
            relay.start(port, "127.0.0.1", server.port)
        } catch (failure: Throwable) {
            // Started halfway, no test owns it to close: nothing of it outlives this call.
            server.close()
            throw failure
        }
        return this
    }

    /** Reads [ahpc] while no socket message is changing it. */
    fun <T> inspect(read: (FakeAhpcServer) -> T): T = synchronized(lock) { read(checkNotNull(ahpc)) }

    /** The phone moves from Wi-Fi to mobile data: the open socket is gone and the next one starts with no streams. */
    fun cutPcmSocket() = synchronized(lock) {
        val fake = checkNotNull(ahpc)
        fake.disconnect()
        socket = null
        relay.cut()
        fake.reconnect()
    }

    /** Returns once [DEV_PORT] or its own port is free again ([TcpRelay.close]). */
    override fun close() {
        try {
            relay.close()
        } finally {
            server.close()
        }
    }

    /** Relays one socket's controls to [ahpc] and sends back what it answers; a superseded socket is ignored. */
    private inner class PcmSocket : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) = synchronized(lock) {
            socket = webSocket
            pcmConnections += 1
        }

        override fun onMessage(webSocket: WebSocket, text: String) = synchronized(lock) {
            if (webSocket !== socket) return@synchronized
            val fake = checkNotNull(ahpc)
            fake.receive(text)
            while (fake.outbox.isNotEmpty()) {
                when (val message = fake.outbox.removeFirst()) {
                    is String -> {
                        webSocket.send(message)
                        if (JSONObject(message).getString("type") == "eos") streamsSentWhole += 1
                    }
                    is ByteArray -> webSocket.send(message.toByteString())
                }
            }
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, null)
        }
    }

    companion object {
        /** `-PalbumHavenDevOrigin=http://127.0.0.1:18765`, the debug build's origin in CI. */
        const val DEV_PORT = 18765

        /** A library page that handshakes over the bridge and titles itself `replied` once answered, or `tapped`. */
        const val LIBRARY_PAGE = """<!doctype html><title>Library</title><body style="background:#2a6;min-height:100vh">Library
<script>
AlbumHavenBridge.onmessage = () => { document.title = 'replied'; };
addEventListener('click', () => { document.title = 'tapped'; });
AlbumHavenBridge.postMessage(JSON.stringify({
  protocol: 1, id: '6f0e2a5c-4c1f-4a3e-9f17-2b8f4f1f7a11', type: 'command',
  name: 'bridge.handshake', payload: { protocolMin: 1, protocolMax: 1 },
}));
</script>"""

        fun json(body: String): MockResponse =
            MockResponse.Builder().code(200).addHeader("Content-Type", "application/json").body(body).build()

        fun html(body: String): MockResponse =
            MockResponse.Builder().code(200).addHeader("Content-Type", "text/html").addHeader("Cache-Control", "no-store").body(body).build()
    }
}

/**
 * A device port owned from [start] until [close] returns. Android frees a closed listener's port only
 * once its accept thread has left accept(), so close stops accepting, closes the clients [onClose]
 * names, waits for that thread and checks the port is free: the next test binds it at once, with no
 * retry. A bind that fails names the listener holding the port (CI, run 50980247423: EADDRINUSE on
 * 18765 between ReturnToAppTest cases).
 */
class PortListener(private val name: String) : AutoCloseable {
    private val listener = ServerSocket()
    private var acceptor: Thread? = null
    private var boundPort = -1
    private val startedBy = Thread.currentThread().stackTrace.drop(3).take(6)
        .joinToString(" < ") { "${it.className.substringAfterLast('.')}.${it.methodName}:${it.lineNumber}" }
    val port: Int get() = listener.localPort
    val isClosed: Boolean get() = listener.isClosed

    /** Binds [port] (0 picks a free one) and hands each client to [onClient] on the accept thread. */
    fun start(port: Int, onClient: (Socket) -> Unit) {
        listener.reuseAddress = true
        try {
            listener.bind(InetSocketAddress("127.0.0.1", port))
        } catch (failure: IOException) {
            listener.close()
            throw IOException("Port $port is not free for $name: ${live[port]?.describe() ?: "no listener of this run holds it"}", failure)
        }
        boundPort = listener.localPort
        live[boundPort] = this
        acceptor = thread(isDaemon = true, name = "$name:$boundPort") {
            while (!listener.isClosed) {
                val client = try {
                    listener.accept()
                } catch (_: IOException) {
                    break
                }
                onClient(client)
            }
        }
    }

    fun describe() = "$name started by $startedBy, listener ${if (listener.isClosed) "closed" else "open"}, " +
        "accept thread ${acceptor?.state ?: "never started"}"

    /** Returns once the port is free; fails, naming what still holds it, when it is not. */
    override fun close() = close {}

    fun close(onClose: () -> Unit) {
        listener.close()
        onClose()
        val thread = acceptor
        thread?.join(CLOSE_TIMEOUT_MS)
        check(thread?.isAlive != true) { "$name on $boundPort did not stop: ${describe()}" }
        if (boundPort < 0) return
        live.remove(boundPort, this)
        ServerSocket().use { probe ->
            probe.reuseAddress = true
            try {
                probe.bind(InetSocketAddress("127.0.0.1", boundPort))
            } catch (failure: IOException) {
                throw IllegalStateException("Port $boundPort is still held after $name closed: ${describe()}", failure)
            }
        }
    }

    private companion object {
        const val CLOSE_TIMEOUT_MS = 5_000L

        /** Each port's listener from its bind until its close, to name the holder when a bind fails. */
        val live = ConcurrentHashMap<Int, PortListener>()
    }
}

/**
 * Copies bytes both ways between each client on a device port and a server until [cut]. A client
 * whose server cannot be reached is reset, as a request is when the network is gone. It owns its port
 * as [PortListener] does: [close] returns once the port is free.
 */
class TcpRelay : AutoCloseable {
    private val listener = PortListener("TcpRelay")
    private val open = Collections.synchronizedSet(mutableSetOf<Socket>())
    val port: Int get() = listener.port

    /** While set, every connection is reset, open ones at once, as when the server is gone but the network is not. */
    @Volatile
    var refusing = false
        set(value) {
            field = value
            if (value) cut()
        }

    fun start(port: Int, targetHost: String, targetPort: Int) = listener.start(port) { client ->
        open += client
        if (refusing) reset(client) else thread(isDaemon = true, name = "TcpRelayConnect") { connect(client, targetHost, targetPort) }
    }

    private fun connect(client: Socket, targetHost: String, targetPort: Int) {
        // Its descriptor is made here, before cut can see it: a Socket makes one on first use, and
        // two threads making it at once leave a closed descriptor that the next close aborts on
        // (fdsan; CI, run 51042636434: the process ended in DeviceOriginTest in both flavors).
        val upstream = Socket().apply { setSoLinger(true, 0) }
        open += upstream
        // Accepted as close or refusing's cut ran: it may have missed both.
        if (listener.isClosed || refusing) {
            reset(client)
            reset(upstream)
            return
        }
        try {
            upstream.connect(InetSocketAddress(targetHost, targetPort), CONNECT_TIMEOUT_MS)
        } catch (_: IOException) {
            reset(client)
            reset(upstream)
            return
        }
        pipe(client, upstream)
        pipe(upstream, client)
    }

    private fun pipe(from: Socket, to: Socket) = thread(isDaemon = true, name = "TcpRelayPipe") {
        try {
            from.getInputStream().copyTo(to.getOutputStream(), 64 * 1024)
            to.shutdownOutput()
        } catch (_: IOException) {
            // Cut, or the other side went.
        }
    }

    /**
     * Resets every connection open now; new ones still connect. The snapshot is taken under the set's
     * lock: the accept and connect threads add to it meanwhile, and an unlocked iteration threw
     * ConcurrentModificationException in close (CI, run 51282626774). A socket added after it sees
     * the closed listener when close runs and resets itself (connect).
     */
    fun cut() = synchronized(open) { open.toList().also { open.clear() } }.forEach(::reset)

    private fun reset(socket: Socket) = runCatching {
        socket.setSoLinger(true, 0)
        socket.close()
    }

    override fun close() = listener.close(::cut)

    private companion object {
        const val CONNECT_TIMEOUT_MS = 10_000
    }
}
