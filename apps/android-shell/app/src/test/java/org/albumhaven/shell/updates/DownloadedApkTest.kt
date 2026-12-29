package org.albumhaven.shell.updates

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assume.assumeTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.nio.file.Files

/**
 * `DownloadManager` can start one download twice when it reschedules its own job. The second start finds
 * `update.apk` taken and finishes `update-1.apk`, leaving `update.apk` at its full size with most of it
 * unwritten (PR Gates run 51597668939).
 */
class DownloadedApkTest {
    @get:Rule
    val temporary = TemporaryFolder()

    private val apk = ByteArray(4096) { (it % 251).toByte() }
    private val incomplete = apk.copyOf(1024).copyOf(4096)
    private val manifest = manifest("apkSize" to apk.size, "sha256" to sha256Hex(apk))
    private lateinit var folder: File
    private lateinit var target: File

    @Before
    fun folders() {
        folder = temporary.newFolder("updates")
        target = File(temporary.newFolder("private"), "updates/update.apk")
    }

    private fun downloaded(name: String, bytes: ByteArray) = File(folder, name).writeBytes(bytes)

    private fun take(maxBytes: Long = 1L shl 20) = takeDownloadedApk(folder, "update.apk", manifest, target, maxBytes)

    private val whole = 4096L to sha256Hex(apk)

    @Test
    fun `the APK under its own name is taken`() {
        downloaded("update.apk", apk)
        assertEquals(whole, take())
        assertArrayEquals(apk, target.readBytes())
    }

    @Test
    fun `an incomplete file beside the complete one does not hide it`() {
        downloaded("update.apk", incomplete)
        downloaded("update-1.apk", apk)
        assertEquals(whole, take())
        assertArrayEquals(apk, target.readBytes())
    }

    /** PR Gates run 52026739266: `update.apk` was refused for its size while Android had finished `update-1.apk`. */
    @Test
    fun `a file shorter than the manifest beside the complete one does not hide it`() {
        downloaded("update.apk", apk.copyOf(1024))
        downloaded("update-1.apk", apk)
        assertEquals(whole, take())
        assertArrayEquals(apk, target.readBytes())
    }

    @Test
    fun `the complete file is taken when nothing has the expected name`() {
        downloaded("update-1.apk", apk)
        assertEquals(whole, take())
    }

    @Test
    fun `a folder with only wrong files reports the expected name's own size and hash`() {
        downloaded("update.apk", incomplete)
        downloaded("update-1.apk", apk.reversedArray())
        downloaded("update-2.apk", apk.copyOf(4095))
        assertEquals(4096L to sha256Hex(incomplete), take())
        assertFalse("a refused file stayed in private storage", target.exists())
    }

    @Test
    fun `an empty or missing folder reports no file`() {
        assertEquals(-1L to "", take())
        folder.delete()
        assertEquals(-1L to "", take())
    }

    @Test
    fun `a file over the size bound is read only up to it`() {
        downloaded("update.apk", apk)
        assertEquals(1001L, take(maxBytes = 1000).first)
    }

    @Test
    fun `a matching file in a folder below is not taken`() {
        downloaded("update.apk", incomplete)
        File(folder, "below").mkdirs()
        downloaded("below/update-1.apk", apk)
        assertEquals(sha256Hex(incomplete), take().second)
    }

    @Test
    fun `a link to a matching file elsewhere is not followed`() {
        val outside = temporary.newFile("outside.apk").apply { writeBytes(apk) }
        try {
            for (name in listOf("update.apk", "update-1.apk")) Files.createSymbolicLink(File(folder, name).toPath(), outside.toPath())
        } catch (_: IOException) {
            assumeTrue("this system lets no test make links", false)
        }
        assertEquals(-1L to "", take())
    }

    @Test
    fun `only a bounded number of files is read`() {
        downloaded("update.apk", incomplete)
        for (index in 1..MAX_OTHER_FILES) downloaded("update-%02d.apk".format(index), apk.reversedArray())
        downloaded("update-99.apk", apk)
        assertEquals(sha256Hex(incomplete), take().second)
    }
}
