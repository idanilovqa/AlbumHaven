package org.albumhaven.shell.playback

import org.albumhaven.playback.engine.PcmCloseCodes
import org.albumhaven.playback.engine.PcmTransport
import org.albumhaven.playback.engine.PcmTransportFactory
import org.albumhaven.playback.engine.PcmTransportListener

import okhttp3.Call
import okhttp3.Callback
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.albumhaven.shell.net.ShellSession
import org.json.JSONException
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

/** `PUT`/`DELETE /playback/state` as the `mobile` client surface. */
class HttpPlaybackClaimApi(private val client: OkHttpClient, private val session: ShellSession) : PlaybackClaimApi {
    override fun acquire(
        clientId: String,
        claimToken: String?,
        track: ClaimTrack,
        takeover: Boolean,
        position: ClaimPosition?,
    ): ClaimResponse {
        val body = JSONObject()
            .put("protocol", 1)
            .put("clientId", clientId)
            .put("clientSurface", "mobile")
            .put("claimToken", claimToken ?: JSONObject.NULL)
            .put("state", "playing")
            .put(
                "track",
                JSONObject()
                    .put("playbackRef", track.playbackRef)
                    .put("title", track.title)
                    .put("artist", track.artist)
                    .put("album", track.album)
                    .put("artworkUrl", track.artworkUrl ?: JSONObject.NULL),
            )
        if (takeover) body.put("takeover", true)
        position?.let { body.put("position", JSONObject().put("ms", it.ms).put("durationMs", it.durationMs)) }
        return try {
            execute("PUT", body).use { response ->
                when {
                    response.code == 409 -> ClaimResponse.Conflict
                    // An overloaded or restarting server says nothing about the claim, which its lease still holds.
                    response.code == 429 || response.code >= 500 -> ClaimResponse.Unreachable
                    !response.isSuccessful -> ClaimResponse.Rejected(response.code)
                    else -> {
                        val answer = JSONObject(response.body.string())
                        val token = answer.optString("claimToken")
                        val available = answer.optJSONObject("scrobbling")?.opt("available") as? Boolean
                        if (token.isEmpty()) ClaimResponse.Rejected(response.code) else ClaimResponse.Granted(token, available)
                    }
                }
            }
        } catch (_: IOException) {
            ClaimResponse.Unreachable
        } catch (_: JSONException) {
            ClaimResponse.Unreachable
        }
    }

    override fun release(clientId: String, claimToken: String): Boolean {
        val body = JSONObject().put("protocol", 1).put("clientId", clientId).put("claimToken", claimToken)
        return try {
            execute("DELETE", body).use { response -> response.code < 500 && response.code != 429 }
        } catch (_: IOException) {
            // The server lease expires on its own.
            false
        }
    }

    private fun execute(method: String, body: JSONObject): Response {
        val request = session.authorize(Request.Builder(), withCsrf = true)
            .url("${session.origin()}/playback/state")
            .header("Cache-Control", "no-store")
            .method(method, body.toString().toRequestBody(JSON))
            .build()
        return client.newCall(request).execute()
    }

    private companion object {
        val JSON = "application/json".toMediaType()
    }
}

/**
 * Listen writes ([ListenSessions]) as the active native owner, which alone adds the claim
 * credentials, so the token never reaches the WebView; and replays of kept listens
 * ([ListenReplay]), which carry their `listenOwner` instead of any claim.
 */
class HttpListenEffectApi(client: OkHttpClient, private val session: ShellSession) : ListenEffectApi, ListenReplayApi {
    // The browser listen session aborts these writes after ten seconds.
    private val client = client.newBuilder().callTimeout(LISTEN_TIMEOUT_SECONDS, TimeUnit.SECONDS).build()

    override fun post(effect: ListenEffect, clientId: String, claimToken: String, body: JSONObject): ListenEffectResult =
        send(effect, JSONObject(body.toString()).put("clientId", clientId).put("claimToken", claimToken))

    override fun replay(body: JSONObject): ListenEffectResult = send(ListenEffect.COMPLETE, body)

    private fun send(effect: ListenEffect, payload: JSONObject): ListenEffectResult {
        val request = session.authorize(Request.Builder(), withCsrf = true)
            .url("${session.origin()}/playback/session/${effect.wire}")
            .header("Cache-Control", "no-store")
            .post(payload.toString().toRequestBody(JSON))
            .build()
        return try {
            client.newCall(request).execute().use { response ->
                val text = response.body.source().let { source ->
                    if (!source.request(MAX_RESPONSE_BYTES + 1)) source.buffer.readUtf8() else null
                } ?: return ListenEffectResult.Unreachable
                // An answer without a JSON body, such as a proxy's 502 page, still names its status.
                val data = try { scalars(JSONObject(text)) } catch (_: JSONException) { JSONObject() }
                val retryAfter = ListenWriteOutcome.retryAfterMs(response.header("Retry-After"), System.currentTimeMillis())
                ListenEffectResult.Answered(response.code, data, retryAfter)
            }
        } catch (_: IOException) {
            ListenEffectResult.Unreachable
        }
    }

    /** The owner reads only `ok`; nested listen entries are not kept. */
    private fun scalars(json: JSONObject): JSONObject = JSONObject().also { copy ->
        json.keys().forEach { key ->
            val value = json.opt(key)
            if (value is String || value is Number || value is Boolean || value == JSONObject.NULL) copy.put(key, value)
        }
    }

    private companion object {
        val JSON = "application/json".toMediaType()
        const val LISTEN_TIMEOUT_SECONDS = 10L
        const val MAX_RESPONSE_BYTES = 64L * 1024
    }
}

/**
 * Warms one HTTP/2 connection for claim and listen calls and, while no socket is open, one
 * HTTP/1.1 connection the `/playback/pcm` upgrade can reuse from the shared pool.
 */
class OkHttpConnectionWarmer(
    private val client: OkHttpClient,
    private val session: ShellSession,
    private val clientId: String,
    /** Hears the answer's `listenOwner`, which stamps and selects the listens kept on the device. */
    private val listenOwner: (String) -> Unit = {},
) : ConnectionWarmer {
    private val socketClient = client.newBuilder().protocols(listOf(Protocol.HTTP_1_1)).build()

    override fun warm(socketConnection: Boolean) {
        get(client)
        if (socketConnection) get(socketClient)
    }

    // The same ownership read the web polls, sent on OkHttp's own threads; only its listen owner is read.
    private fun get(target: OkHttpClient) {
        val request = session.authorize(Request.Builder(), withCsrf = false)
            .url("${session.origin()}/playback/state?client_id=$clientId")
            .header("Cache-Control", "no-store")
            .build()
        target.newCall(request).enqueue(object : Callback {
            override fun onResponse(call: Call, response: Response) {
                // Reading the body to its end returns the connection to the pool.
                val text = response.use { if (it.isSuccessful) it.body.string() else it.body.bytes().let { null } }
                listenOwnerOf(text)?.let(listenOwner)
            }

            override fun onFailure(call: Call, e: IOException) {
                // A cold connection is only slower.
            }
        })
    }

    companion object {
        private val LISTEN_OWNER = Regex("^[A-Za-z0-9_.=-]{1,1024}$")

        /** The opaque `listenOwner` of a `GET /playback/state` answer; null when absent or malformed. */
        fun listenOwnerOf(answer: String?): String? {
            if (answer == null) return null
            return try {
                (JSONObject(answer).opt("listenOwner") as? String)?.takeIf(LISTEN_OWNER::matches)
            } catch (_: JSONException) {
                null
            }
        }
    }
}

private const val PING_SECONDS = 25L

/** `/playback/pcm` over OkHttp, authenticated like the page that selected the origin. */
class OkHttpPcmTransportFactory(
    client: OkHttpClient,
    private val session: ShellSession,
    /** Whom the socket plays for, so Play here on another device can ask it; empty asks nobody. */
    private val clientId: String = "",
) : PcmTransportFactory {
    // A paused socket carries no audio; proxies such as Cloudflare close a WebSocket idle for about
    // 100 seconds, which would cost a resume a reconnect and a refetch. Pings keep it open.
    private val client = client.newBuilder().pingInterval(PING_SECONDS, TimeUnit.SECONDS).build()

    override fun connect(listener: PcmTransportListener): PcmTransport {
        // OkHttp upgrades an http(s) URL itself. `yields=1`: paused, it answers whether nothing of it sounds.
        val request = session.authorize(Request.Builder(), withCsrf = false)
            .url("${session.origin()}/playback/pcm" + if (clientId.isEmpty()) "" else "?client_id=$clientId&yields=1")
            .build()
        val socket = client.newWebSocket(request, Adapter(listener))
        return object : PcmTransport {
            override fun send(text: String): Boolean = socket.send(text)
            override fun close() {
                if (!socket.close(NORMAL_CLOSURE, null)) socket.cancel()
            }
        }
    }

    private class Adapter(private val listener: PcmTransportListener) : WebSocketListener() {
        private var closed = false

        override fun onOpen(webSocket: WebSocket, response: Response) = listener.onOpen()

        override fun onMessage(webSocket: WebSocket, text: String) = listener.onText(text)

        override fun onMessage(webSocket: WebSocket, bytes: ByteString) = listener.onBinary(bytes.toByteArray())

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(NORMAL_CLOSURE, null)
            closeOnce(code)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = closeOnce(code)

        // The server refuses an unauthenticated or cross-origin upgrade before accepting it.
        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) = closeOnce(
            when (response?.code) {
                401 -> PcmCloseCodes.UNAUTHENTICATED
                403 -> PcmCloseCodes.FORBIDDEN
                else -> PcmTransportListener.ABNORMAL_CLOSURE
            },
        )

        @Synchronized
        private fun closeOnce(code: Int) {
            if (closed) return
            closed = true
            listener.onClosed(code)
        }
    }

    private companion object {
        const val NORMAL_CLOSURE = 1000
    }
}
