package org.albumhaven.playback.engine

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.Executor

/**
 * A stream's encoded bytes from its first, kept on the device as they arrive and read back a chunk
 * at a time, so the heap never holds a copy of them. Used on the playback thread only.
 */
interface KeptBytes {
    val size: Long

    /** Adds the next received bytes. */
    @Throws(IOException::class)
    fun append(bytes: ByteArray, offset: Int, length: Int)

    /** Reads up to [length] bytes from [position], which lies below [size]; returns how many. */
    @Throws(IOException::class)
    fun read(position: Long, into: ByteArray, offset: Int, length: Int): Int

    /** Done with: bytes no cache kept are deleted. */
    fun close()
}

/** Where streams keep their bytes as they arrive. */
fun interface KeptBytesStore {
    /** Room for one stream's bytes, or null when the device cannot keep them. */
    fun receive(): KeptBytes?
}

/**
 * A whole track as the server streamed it encoded from its first frame: the file's own bytes and
 * the server's sample map, so it decodes exactly as the stream did.
 */
class CachedTrack(
    val codec: String,
    val sampleRate: Int,
    val skipFrames: Long,
    val totalFrames: Long,
    val bytes: KeptBytes,
    /** The server's seek table of the stream, so seeks inside a kept track decode on the device. */
    val table: SeekTable? = null,
)

/** Recently played tracks kept on the device; every call runs on the playback thread. */
interface TrackCache : KeptBytesStore {
    /** The track kept as [key]; its [CachedTrack.bytes] are the caller's to close. */
    fun load(key: String): CachedTrack?

    /** Keeps [track], whose bytes came from [receive], as [key]; they stay readable until closed. */
    fun store(key: String, track: CachedTrack)
}

/**
 * Tracks as files in [directory], named by a digest of their opaque key so nothing of the library
 * is stored, and bounded by [quotaBytes]: the oldest-used go first. A stream writes its bytes to a
 * `.partial` file there as they arrive, and keeping the track appends its sample map and renames
 * the file, so no copy is made. Android may also reclaim the directory when storage runs low, which
 * only costs a refetch. Eviction runs on [io].
 */
class DiskTrackCache(
    private val directory: File,
    private val quotaBytes: () -> Long,
    private val io: Executor,
) : TrackCache {
    /** Names this cache's `.partial` files, so those a stopped process left can go. */
    private val owner = UUID.randomUUID().toString()
    private var nextPartial = 0L

    init {
        io.execute {
            directory.listFiles { file -> file.name.endsWith(PARTIAL) && !file.name.startsWith(owner) }?.forEach(File::delete)
        }
    }

    override fun receive(): KeptBytes? = try {
        directory.mkdirs()
        DiskKeptBytes(File(directory, "$owner-${nextPartial++}$PARTIAL"), size = 0, kept = false)
    } catch (_: IOException) {
        null
    }

    override fun load(key: String): CachedTrack? {
        val file = fileFor(key)
        if (!file.isFile) return null
        return try {
            val access = RandomAccessFile(file, "r")
            try {
                val length = access.length()
                if (length < TAIL_BYTES) throw IOException("no trailer")
                access.seek(length - TAIL_BYTES)
                val trailerBytes = access.readInt()
                if (access.readInt() != FORMAT || trailerBytes !in 0..MAX_TRAILER_BYTES) throw IOException("not this format")
                val size = length - TAIL_BYTES - trailerBytes
                if (size < 0) throw IOException("truncated")
                val trailer = ByteArray(trailerBytes)
                access.seek(size)
                access.readFully(trailer)
                DataInputStream(ByteArrayInputStream(trailer)).use { input ->
                    val codec = input.readUTF()
                    val sampleRate = input.readInt()
                    val skipFrames = input.readLong()
                    val totalFrames = input.readLong()
                    val entries = input.readInt()
                    if (entries < 0) throw IOException("damaged seek table")
                    val table = if (entries == 0) null else {
                        val prefixBytes = input.readInt()
                        val prerollFrames = input.readLong()
                        val offsets = IntArray(entries) { input.readInt() }
                        val samples = LongArray(entries) { input.readLong() }
                        SeekTable(prefixBytes, prerollFrames, offsets, samples)
                    }
                    CachedTrack(codec, sampleRate, skipFrames, totalFrames, DiskKeptBytes(file, size, kept = true, access), table)
                }
            } catch (error: Exception) {
                access.close()
                throw error
            }.also { file.setLastModified(System.currentTimeMillis()) }
        } catch (_: IOException) {
            file.delete()
            null
        } catch (_: IllegalArgumentException) {
            file.delete()
            null
        }
    }

    override fun store(key: String, track: CachedTrack) {
        val bytes = track.bytes as? DiskKeptBytes ?: return
        val trailer = ByteArrayOutputStream()
        DataOutputStream(trailer).use { output ->
            output.writeUTF(track.codec)
            output.writeInt(track.sampleRate)
            output.writeLong(track.skipFrames)
            output.writeLong(track.totalFrames)
            val table = track.table
            output.writeInt(table?.offsets?.size ?: 0)
            if (table != null) {
                output.writeInt(table.prefixBytes)
                output.writeLong(table.prerollFrames)
                table.offsets.forEach(output::writeInt)
                table.samples.forEach(output::writeLong)
            }
        }
        try {
            bytes.keepAs(fileFor(key), trailer.toByteArray())
        } catch (_: IOException) {
            // A track that cannot be kept is streamed again next time.
            return
        }
        io.execute(::evictOverQuota)
    }

    /**
     * Bytes in [file]: the first [size] are the stream's, and a kept file has its trailer after
     * them. Reads and writes go straight to the file through one handle.
     */
    private class DiskKeptBytes(
        private var file: File,
        override var size: Long,
        private var kept: Boolean,
        private var access: RandomAccessFile = RandomAccessFile(file, "rw"),
    ) : KeptBytes {
        override fun append(bytes: ByteArray, offset: Int, length: Int) {
            check(!kept) { "a kept track takes no more bytes" }
            access.seek(size)
            access.write(bytes, offset, length)
            size += length
        }

        override fun read(position: Long, into: ByteArray, offset: Int, length: Int): Int {
            access.seek(position)
            return access.read(into, offset, minOf(length.toLong(), size - position).toInt())
        }

        /** Appends [trailer] and names the file [target]; the bytes stay readable from there. */
        fun keepAs(target: File, trailer: ByteArray) {
            check(!kept) { "the track is already kept" }
            access.seek(size)
            access.write(trailer)
            access.writeInt(trailer.size)
            access.writeInt(FORMAT)
            access.close()
            // An older copy of the track is replaced; Windows renames nothing over an existing file.
            if (file.renameTo(target) || (target.delete() && file.renameTo(target))) {
                file = target
                kept = true
            }
            access = RandomAccessFile(file, "r")
        }

        override fun close() {
            try {
                access.close()
            } catch (_: IOException) {
                // Nothing more is read either way.
            }
            if (!kept) file.delete()
        }
    }

    private fun evictOverQuota() {
        val files = directory.listFiles { file -> file.isFile && file.name.endsWith(SUFFIX) }?.sortedBy { it.lastModified() }
            ?: return
        var total = files.sumOf { it.length() }
        val quota = quotaBytes()
        for (file in files) {
            if (total <= quota) return
            total -= file.length()
            file.delete()
        }
    }

    private fun fileFor(key: String): File {
        val digest = MessageDigest.getInstance("SHA-256").digest(key.toByteArray(Charsets.UTF_8))
        return File(directory, digest.joinToString("") { "%02x".format(it) } + SUFFIX)
    }

    private companion object {
        /**
         * 3 put the sample map after the bytes, so a stream's own file becomes the kept track; a
         * file of an older format is dropped and streamed again.
         */
        const val FORMAT = 3
        const val SUFFIX = ".track"
        const val PARTIAL = ".partial"

        /** The trailer's length and the format, the file's last eight bytes. */
        const val TAIL_BYTES = 8L

        /** A seek table of hours at its finest stride stays far below this. */
        const val MAX_TRAILER_BYTES = 16 * 1024 * 1024
    }
}
