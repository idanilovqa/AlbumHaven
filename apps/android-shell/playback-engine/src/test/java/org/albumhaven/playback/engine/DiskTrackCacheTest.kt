package org.albumhaven.playback.engine

import java.io.File
import java.nio.file.Files
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DiskTrackCacheTest {
    private val directory: File = Files.createTempDirectory("tracks").toFile()
    private var quota = Long.MAX_VALUE
    private val cache = DiskTrackCache(directory, quotaBytes = { quota }, io = { it.run() })

    private fun content(size: Int) = ByteArray(size) { it.toByte() }

    /** A stream's bytes as they arrive, in network-sized pieces. */
    private fun received(size: Int): KeptBytes = checkNotNull(cache.receive()).apply {
        val bytes = content(size)
        for (offset in 0 until size step 1000) append(bytes, offset, minOf(1000, size - offset))
    }

    /** Keeps a stream of [size] bytes as [key]; the stream then ends. */
    private fun keep(key: String, size: Int, table: SeekTable? = null) {
        val bytes = received(size)
        cache.store(key, CachedTrack("flac", 96_000, 0, 1234, bytes, table))
        bytes.close()
    }

    private fun loadedSize(key: String): Long? = cache.load(key)?.bytes?.let { bytes -> bytes.size.also { bytes.close() } }

    private fun KeptBytes.readAll(): ByteArray {
        val all = ByteArray(size.toInt())
        var position = 0
        while (position < all.size) position += read(position.toLong(), all, position, minOf(777, all.size - position))
        return all
    }

    @Test
    fun aKeptTrackComesBackExactlyUnderAnOpaqueName() {
        keep("lk1-0123abcd:241000", 5000)
        val loaded = cache.load("lk1-0123abcd:241000")!!

        assertEquals("flac", loaded.codec)
        assertEquals(96_000, loaded.sampleRate)
        assertEquals(1234L, loaded.totalFrames)
        assertArrayEquals(content(5000), loaded.bytes.readAll())
        loaded.bytes.close()
        // Nothing of the key, let alone the library, names the file.
        assertTrue(directory.list()!!.none { it.contains("lk1") })
        assertNull(cache.load("lk1-other:1"))
    }

    @Test
    fun aKeptTrackKeepsItsSeekTable() {
        val table = SeekTable(42, 0, intArrayOf(42, 900, 5042), longArrayOf(0, 4096, 1234))
        keep("t", 5000, table)
        val loaded = cache.load("t")!!.table!!

        assertEquals(42, loaded.prefixBytes)
        assertArrayEquals(table.offsets, loaded.offsets)
        assertArrayEquals(table.samples, loaded.samples)
        keep("u", 10)
        assertNull(cache.load("u")!!.table)
    }

    @Test
    fun theStreamsOwnFileBecomesTheKeptTrackAndStaysReadable() {
        val bytes = received(5000)
        assertEquals("the bytes went to the device as they arrived", 1, directory.list()!!.count { it.endsWith(".partial") })

        cache.store("a", CachedTrack("flac", 96_000, 0, 1234, bytes))

        assertEquals(listOf(".track"), directory.list()!!.map { it.substring(it.lastIndexOf('.')) })
        // The playing stream still seeks inside its bytes once they are kept.
        assertArrayEquals(content(5000), bytes.readAll())
        bytes.close()
        assertArrayEquals(content(5000), cache.load("a")!!.bytes.readAll())
    }

    @Test
    fun bytesNoCacheKeptGoWithTheirStream() {
        val bytes = received(5000)
        bytes.close()

        assertTrue(directory.list()!!.isEmpty())
    }

    @Test
    fun partialFilesALaterProcessFindsAreDeleted() {
        val leftover = File(directory, "an-earlier-process-0.partial").apply { writeBytes(ByteArray(10)) }
        val live = received(10)
        DiskTrackCache(directory, quotaBytes = { quota }, io = { it.run() })

        assertTrue(!leftover.exists())
        assertArrayEquals("a live stream's own file stays", content(10), live.readAll())
        live.close()
    }

    @Test
    fun theOldestUsedTracksGoOnceTheQuotaIsExceeded() {
        quota = 25_000
        keep("a", 10_000)
        File(directory, directory.list()!!.single()).setLastModified(1_000)
        keep("b", 10_000)
        keep("c", 10_000)

        assertNull(cache.load("a"))
        assertEquals(10_000L, loadedSize("b"))
        assertEquals(10_000L, loadedSize("c"))
    }

    @Test
    fun aDamagedFileIsDroppedAndStreamedAgain() {
        keep("a", 100)
        val file = File(directory, directory.list()!!.single())
        file.writeBytes(file.readBytes().copyOf(20))

        assertNull(cache.load("a"))
        assertTrue(directory.list()!!.isEmpty())
    }

    @Test
    fun aDamagedSampleMapIsDroppedAndStreamedAgain() {
        keep("a", 100)
        val file = File(directory, directory.list()!!.single())
        val bytes = file.readBytes()
        // The entry count sits right before the tail; a negative one must not reach an allocation.
        java.nio.ByteBuffer.wrap(bytes).putInt(bytes.size - 12, -5)
        file.writeBytes(bytes)

        assertNull(cache.load("a"))
        assertTrue(directory.list()!!.isEmpty())
    }

    @Test
    fun aFileOfTheEarlierFormatIsDroppedAndStreamedAgain() {
        keep("a", 100)
        val file = File(directory, directory.list()!!.single())
        // Format 2 led with its version and kept the sample map after a length-prefixed body.
        file.writeBytes(byteArrayOf(0, 0, 0, 2) + ByteArray(200))

        assertNull(cache.load("a"))
        assertTrue(directory.list()!!.isEmpty())
    }
}
