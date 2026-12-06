package org.albumhaven.shell.playback

import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import okio.Buffer
import org.albumhaven.shell.net.ShellSession
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.IOException
import java.util.concurrent.CancellationException
import java.util.concurrent.ExecutionException
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

class SessionArtworkLoaderTest {
    private val server = MockWebServer()
    private lateinit var origin: String
    private lateinit var loader: SessionArtworkLoader
    private val scheduler = Executors.newSingleThreadScheduledExecutor()

    @Before
    fun start() {
        server.start()
        origin = server.url("/").toString().removeSuffix("/")
        loader = SessionArtworkLoader(ShellSession.client()) {
            ShellSession({ origin }) { url -> "__Host-album_haven_session=session-value".takeIf { url == origin } }
        }
    }

    @After
    fun stop() {
        scheduler.shutdownNow()
        loader.release()
        server.close()
    }

    /** The playing song's cover as the session's bitmap loader keeps it, without decoding. */
    private fun covers(retryLimitMs: Long = 60_000) =
        LatestArtwork(scheduler, loader::read, delayMs = { 20L }, retryLimitMs = retryLimitMs)

    private fun cover(vararg bytes: Int) = MockResponse.Builder().code(200).body(Buffer().write(ByteArray(bytes.size) { bytes[it].toByte() })).build()

    @Test
    fun aCoverTheNetworkLostIsFetchedAgainAndEveryLaterCardUpdateGetsIt() {
        // Media3's CacheBitmapLoader kept the first failure as the answer for its address, so the
        // card showed no art for the rest of the song.
        val covers = covers()
        server.enqueue(MockResponse.Builder().code(503).build())
        server.enqueue(cover(0xFF, 0xD8, 7))
        val url = "$origin/playback/artwork/rt1.b"

        val first = covers.get(url)
        assertArrayEquals(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 7), first.get(5, TimeUnit.SECONDS))
        assertArrayEquals(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 7), covers.get(url).get(5, TimeUnit.SECONDS))
        assertEquals(2, server.requestCount)
    }

    @Test
    fun oneCallerCancellingTheCoverLeavesItForTheOtherCaller() {
        // Owner, Dec 5: after Next the card showed no art. Media3's notification provider and its
        // platform session (the lock screen's and One UI's card) both ask for the new song's cover;
        // one of them dropping its request cancelled the shared load for the other.
        val covers = covers()
        val reachable = outage()
        val url = "$origin/playback/artwork/rt2.b"
        val notification = covers.get(url)
        val session = covers.get(url)

        assertTrue(notification.cancel(false))
        reachable.set(true)
        assertArrayEquals(byteArrayOf('b'.code.toByte()), session.get(5, TimeUnit.SECONDS))
        assertArrayEquals(byteArrayOf('b'.code.toByte()), covers.get(url).get(5, TimeUnit.SECONDS))
    }

    @Test
    fun aCoverTheServerRefusesFailsAtOnceAndTheNextAskLoadsItAgain() {
        val covers = covers()
        server.enqueue(MockResponse.Builder().code(404).build())
        server.enqueue(cover(1))
        val url = "$origin/playback/artwork/rt1.b"

        try {
            covers.get(url).get(5, TimeUnit.SECONDS)
            throw AssertionError("Expected the refused cover to fail")
        } catch (failure: ExecutionException) {
            assertTrue(failure.cause is ArtworkGone)
        }
        assertEquals(1, server.requestCount)
        assertArrayEquals(byteArrayOf(1), covers.get(url).get(5, TimeUnit.SECONDS))
        assertEquals(2, server.requestCount)
    }

    /** Answers 503 until [reachable], then each path's own cover byte. */
    private fun outage(): AtomicBoolean {
        val reachable = AtomicBoolean(false)
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse =
                if (!reachable.get()) MockResponse.Builder().code(503).build() else cover(request.url.encodedPath.last().code)
        }
        return reachable
    }

    @Test
    fun aCoverThatKeepsFailingStopsWakingTheRadioUntilPlaybackChanges() {
        val covers = covers(retryLimitMs = 100)
        val reachable = outage()
        val url = "$origin/playback/artwork/rt1.a"

        val pending = covers.get(url)
        var parkedAfter = -1
        repeat(20) {
            if (parkedAfter == server.requestCount) return@repeat
            parkedAfter = server.requestCount
            Thread.sleep(300)
        }
        assertEquals("still retrying", parkedAfter, server.requestCount)
        assertTrue("retried $parkedAfter times", parkedAfter in 2..20)
        assertFalse(pending.isDone)

        reachable.set(true)
        covers.retry()
        assertArrayEquals(byteArrayOf('a'.code.toByte()), pending.get(5, TimeUnit.SECONDS))
        assertEquals(parkedAfter + 1, server.requestCount)
        covers.retry()
        assertArrayEquals(byteArrayOf('a'.code.toByte()), covers.get(url).get(5, TimeUnit.SECONDS))
        assertEquals(parkedAfter + 1, server.requestCount)
    }

    @Test
    fun theNextSongsCoverStopsTheOlderOnesRetries() {
        val covers = covers()
        val reachable = outage()
        val older = covers.get("$origin/playback/artwork/rt1.a")
        Thread.sleep(100)

        val newer = covers.get("$origin/playback/artwork/rt2.b")
        try {
            older.get(5, TimeUnit.SECONDS)
            throw AssertionError("Expected the older cover to be cancelled")
        } catch (_: CancellationException) {
        }
        reachable.set(true)
        assertArrayEquals(byteArrayOf('b'.code.toByte()), newer.get(5, TimeUnit.SECONDS))
        val settled = server.requestCount
        Thread.sleep(200)
        assertEquals(settled, server.requestCount)
        val paths = List(settled) { server.takeRequest().url.encodedPath }
        assertEquals(listOf("/playback/artwork/rt2.b"), paths.dropWhile { it.endsWith(".a") }.distinct())
    }

    @Test
    fun fetchesTheResumptionCoverWithTheSessionFromTheSelectedOriginOnly() {
        val cover = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 1, 2)
        server.enqueue(MockResponse.Builder().code(200).body(Buffer().write(cover)).build())
        assertArrayEquals(cover, loader.fetch("$origin/playback/artwork/rt1.b").get())
        val request = server.takeRequest()
        assertEquals("/playback/artwork/rt1.b", request.url.encodedPath)
        assertEquals("__Host-album_haven_session=session-value", request.headers["Cookie"])

        server.enqueue(MockResponse.Builder().code(401).build())
        assertFailsWithIo { loader.fetch("$origin/playback/artwork/rt1.b").get() }
        assertFailsWithIo { loader.fetch("https://elsewhere.example/playback/artwork/rt1.b").get() }
        assertEquals(2, server.requestCount)
    }

    @Test
    fun aRedirectToAnotherHostNeverReceivesTheSession() {
        MockWebServer().use { elsewhere ->
            elsewhere.start()
            elsewhere.enqueue(MockResponse.Builder().code(200).body(Buffer().write(byteArrayOf(1))).build())
            server.enqueue(MockResponse.Builder().code(302).addHeader("Location", elsewhere.url("/cover").toString()).build())

            assertFailsWithIo { loader.fetch("$origin/playback/artwork/rt1.b").get() }
            assertEquals(0, elsewhere.requestCount)
        }
    }

    private fun assertFailsWithIo(block: () -> Unit) {
        try {
            block()
        } catch (failure: ExecutionException) {
            assertTrue(failure.cause is IOException)
            return
        }
        throw AssertionError("Expected an IOException")
    }
}
