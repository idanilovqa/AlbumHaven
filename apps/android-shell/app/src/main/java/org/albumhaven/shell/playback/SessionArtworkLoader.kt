package org.albumhaven.shell.playback

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.util.BitmapLoader
import androidx.media3.common.util.UnstableApi
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.ListeningScheduledExecutorService
import com.google.common.util.concurrent.MoreExecutors
import okhttp3.OkHttpClient
import okhttp3.Request
import org.albumhaven.shell.net.ShellSession
import java.io.IOException
import java.util.concurrent.Executors
import kotlin.math.roundToInt

/**
 * Loads notification and lock-screen artwork with the WebView session, from the selected origin
 * only: the queue carries same-origin artwork paths, never another host.
 *
 * It is the session's own cache, in place of Media3's `CacheBitmapLoader`, which keeps a failed
 * load as the answer for its address: Media3 asks again only when the song's metadata changes, so
 * one cover fetch lost to the network left the card without art for the rest of the song.
 */
@OptIn(UnstableApi::class)
class SessionArtworkLoader(private val client: OkHttpClient, private val session: () -> ShellSession) : BitmapLoader {
    private val executor: ListeningScheduledExecutorService =
        MoreExecutors.listeningDecorator(Executors.newSingleThreadScheduledExecutor())
    private val covers = LatestArtwork(executor, { url -> decode(read(url)) }, log = { Log.i(StartTiming.LOG_TAG, it) })

    /** The last browse cover decoded, kept apart from [covers] so a browse never displaces the playing song's. */
    @Volatile private var decoded: Pair<ByteArray, ListenableFuture<Bitmap>>? = null

    override fun supportsMimeType(mimeType: String): Boolean = mimeType.startsWith("image/")

    /**
     * Artwork bytes come only from the resumption items System UI browses, whose bitmap crosses
     * a binder transaction inside the item's description, so they decode at most card-sized.
     */
    override fun decodeBitmap(data: ByteArray): ListenableFuture<Bitmap> {
        // Media3's browse cancels a decode its caller gave up on; that one is not kept.
        decoded?.takeIf { it.first.contentEquals(data) && !it.second.isCancelled }?.let { return it.second }
        return executor.submit<Bitmap> { browseSized(decode(data)) }.also { decoded = data to it }
    }

    override fun loadBitmap(uri: Uri): ListenableFuture<Bitmap> = covers.get(uri.toString())

    /** Tries a cover that stopped retrying once more: playback changed or the page came back. */
    fun retry() = covers.retry()

    /** The artwork at [url], undecoded. */
    fun fetch(url: String): ListenableFuture<ByteArray> = executor.submit<ByteArray> { read(url) }

    fun release() = executor.shutdownNow()

    /** The artwork at [url]; [ArtworkGone] when asking again cannot help, another [IOException] when it may. */
    internal fun read(url: String): ByteArray {
        val current = session()
        if (!url.startsWith(current.origin() + "/")) throw ArtworkGone("Artwork must be same-origin")
        val request = current.authorize(Request.Builder(), withCsrf = false).url(url).build()
        return client.newCall(request).execute().use { response ->
            if (!response.isSuccessful) {
                val message = "Artwork unavailable (${response.code})"
                throw if (response.code >= 500 || response.code == 408 || response.code == 429) IOException(message) else ArtworkGone(message)
            }
            response.body.source().let { source ->
                if (source.request(MAX_ARTWORK_BYTES + 1)) throw ArtworkGone("Artwork too large")
                source.buffer.readByteArray()
            }
        }
    }

    private fun decode(data: ByteArray): Bitmap =
        BitmapFactory.decodeByteArray(data, 0, data.size) ?: throw ArtworkGone("Artwork could not be decoded")

    private fun browseSized(bitmap: Bitmap): Bitmap {
        val scale = MAX_BROWSE_ARTWORK_PX.toFloat() / maxOf(bitmap.width, bitmap.height)
        if (scale >= 1f) return bitmap
        return Bitmap.createScaledBitmap(
            bitmap,
            (bitmap.width * scale).roundToInt().coerceAtLeast(1),
            (bitmap.height * scale).roundToInt().coerceAtLeast(1),
            true,
        )
    }

    private companion object {
        const val MAX_ARTWORK_BYTES = 8L * 1024 * 1024
        const val MAX_BROWSE_ARTWORK_PX = 320
    }
}

/** A cover that asking again will not bring: refused, too large, not an image, or from another host. */
class ArtworkGone(message: String) : IOException(message)
