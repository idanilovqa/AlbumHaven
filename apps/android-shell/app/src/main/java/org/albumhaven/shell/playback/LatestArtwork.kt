package org.albumhaven.shell.playback

import com.google.common.util.concurrent.Futures
import com.google.common.util.concurrent.ListenableFuture
import com.google.common.util.concurrent.SettableFuture
import java.io.IOException
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

/**
 * The playing song's cover, loaded once and kept while it is the newest one asked for, so every
 * metadata update of the card gets the same picture without another request.
 *
 * A load the network lost stays pending and retries on the offline schedule, so the card shows
 * the cover as soon as the server answers. After [retryLimitMs] of failures it waits for [retry]
 * instead of waking the radio. Any other failure, such as [ArtworkGone], fails at once and is
 * not kept, so the next ask loads again. Asking for another cover cancels the older one's retries.
 */
internal class LatestArtwork<T>(
    private val scheduler: ScheduledExecutorService,
    private val fetch: (url: String) -> T,
    private val delayMs: (failures: Int) -> Long = { OfflineRetry.socketDelayMs(it, Math::random) },
    private val retryLimitMs: Long = OfflineRetry.WAIT_LIMIT_MS,
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    private val log: (String) -> Unit = {},
) {
    private inner class Load(val url: String) {
        val result: SettableFuture<T> = SettableFuture.create()
        var failures = 0
        var failingSinceMs = 0L
        var parked = false
    }

    private val lock = Any()
    private var current: Load? = null

    /**
     * Each caller gets its own view of the shared load: Media3's notification provider and its
     * platform session (which the lock screen and One UI's card draw from) both ask, and one
     * cancelling its future must not cancel the other's. A newer cover still cancels them all.
     */
    fun get(url: String): ListenableFuture<T> {
        synchronized(lock) {
            current?.takeIf { it.url == url && !it.result.isCancelled }?.let { return Futures.nonCancellationPropagating(it.result) }
            current?.result?.cancel(false)
            val next = Load(url)
            current = next
            scheduler.execute { attempt(next) }
            return Futures.nonCancellationPropagating(next.result)
        }
    }

    fun retry() {
        synchronized(lock) {
            val parked = current?.takeIf { it.parked } ?: return
            parked.parked = false
            parked.failures = 0
            scheduler.execute { attempt(parked) }
        }
    }

    private fun attempt(load: Load) {
        if (synchronized(lock) { current !== load }) return
        val loaded = try {
            fetch(load.url)
        } catch (failure: Exception) {
            if (failure is IOException && failure !is ArtworkGone) {
                retryLater(load, failure)
                return
            }
            log("Cover not shown: ${failure.javaClass.simpleName} ${failure.message.orEmpty()}")
            synchronized(lock) { if (current === load) current = null }
            load.result.setException(failure)
            return
        }
        load.result.set(loaded)
    }

    private fun retryLater(load: Load, failure: IOException) {
        synchronized(lock) {
            if (current !== load) return
            val now = clock()
            if (load.failures == 0) load.failingSinceMs = now
            load.failures += 1
            if (now - load.failingSinceMs >= retryLimitMs) {
                load.parked = true
                log("Cover load waits for playback to change after ${load.failures} failures: ${failure.javaClass.simpleName}")
                return
            }
            if (load.failures == 1) log("Cover load failed, retrying: ${failure.javaClass.simpleName} ${failure.message.orEmpty()}")
            scheduler.schedule({ attempt(load) }, delayMs(load.failures), TimeUnit.MILLISECONDS)
        }
    }
}
