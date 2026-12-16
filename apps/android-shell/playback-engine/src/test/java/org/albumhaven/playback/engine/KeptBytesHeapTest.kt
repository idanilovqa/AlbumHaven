package org.albumhaven.playback.engine

import java.lang.management.ManagementFactory
import java.nio.file.Files
import org.albumhaven.playback.decode.AudioCodec
import org.albumhaven.playback.decode.EncodedDecodeListener
import org.albumhaven.playback.decode.EncodedDecoders
import org.albumhaven.playback.decode.EncodedDecoding
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A stream's bytes go to the device as they arrive and come back a chunk at a time, so the heap
 * holds no growing copy of a track (owner-approved fix, 2026-12-14: a long hi-res track held up
 * to 64 MB, doubled while it grew, and was copied again to be cached and to be replayed).
 */
class KeptBytesHeapTest {
    /** Takes bytes as a native decoder does, off the heap, and decodes nothing. */
    private class NativeDecoders : EncodedDecoders {
        var written = 0L

        override fun open(codec: AudioCodec, listener: EncodedDecodeListener) = object : EncodedDecoding {
            override fun write(bytes: ByteArray, offset: Int, length: Int) {
                written += length
            }

            override fun end() = Unit

            override fun request(frames: Int) = Unit

            override val bufferedBytes: Int get() = 0

            override fun close() = Unit
        }
    }

    private val threads = ManagementFactory.getThreadMXBean() as com.sun.management.ThreadMXBean

    /** Bytes the engine allocated on this thread; the fake server's own work runs outside it. */
    private var engineAllocated = 0L

    private fun <T> engineCall(call: () -> T): T {
        val before = threads.getThreadAllocatedBytes(Thread.currentThread().id)
        return call().also { engineAllocated += threads.getThreadAllocatedBytes(Thread.currentThread().id) - before }
    }

    // 40 MB of the fake codec: a long hi-res FLAC's size, below the 64 MB a stream keeps.
    private val track = SyntheticTrack(tag = 5, frames = 5_000_000)
    private val trackBytes = track.frames * FAKE_CODEC_FRAME_BYTES
    private val server = FakeAhpcServer(listOf(track)).apply {
        decoding = false
        encodedChunkBytes = 64 * 1024
        // The fake codec's table has an entry every 64 frames; parsing its JSON, not the audio, would be measured.
        sendsSeekTable = false
    }
    private val decoders = NativeDecoders()
    private val directory = Files.createTempDirectory("tracks").toFile()
    private val cache = DiskTrackCache(directory, quotaBytes = { Long.MAX_VALUE }, io = { it.run() })
    private val events = mutableListOf<PcmEngineEvent>()
    private val engine = NativePcmEngine(
        PcmEngineConfig(RATE), RecordingSink(), server,
        decoders = decoders, codecs = { setOf(AudioCodec.MP3) }, cache = cache,
    ) { events += it }

    /** Hands the engine everything the server sends until the server has nothing more to send. */
    private fun deliverAll() {
        while (true) {
            server.decodeAll()
            if (server.outbox.isEmpty()) return
            while (server.outbox.isNotEmpty()) {
                when (val message = server.outbox.removeFirst()) {
                    is String -> engineCall { engine.onServerText(message) }
                    is ByteArray -> engineCall { engine.onBinary(message) }
                }
            }
        }
    }

    @Test
    fun aStreamedTrackGoesToTheDeviceAndTheHeapHoldsNoCopyOfIt() {
        engine.start(track.pcm)
        deliverAll()

        assertEquals(emptyList<PcmEngineEvent.Failed>(), events.filterIsInstance<PcmEngineEvent.Failed>())
        assertTrue("every byte arrived and went to the decoder", decoders.written >= trackBytes)
        val kept = directory.listFiles()!!.single()
        assertTrue("the whole track is kept on the device", kept.name.endsWith(".track") && kept.length() > trackBytes)
        // Holding the track, as the doubling store did, allocates more than the track itself; a
        // chunk at a time allocates only per-message bookkeeping.
        assertTrue("the engine allocated $engineAllocated bytes for a $trackBytes-byte track", engineAllocated < trackBytes / 8)
    }

    @Test
    fun aKeptTrackReplaysFromItsFileWithoutLoadingIt() {
        engine.start(track.pcm)
        deliverAll()
        engine.stop("replay")
        decoders.written = 0
        engineAllocated = 0
        val opens = server.controls.count { it is PcmClientControl.Open }

        engineCall { engine.start(track.pcm) }

        assertEquals("the replay asked nothing of the server", opens, server.controls.count { it is PcmClientControl.Open })
        assertTrue("the decoder reads the file a little ahead, not whole", decoders.written in 1..2L * 1024 * 1024)
        assertTrue("the engine allocated $engineAllocated bytes to replay a $trackBytes-byte track", engineAllocated < 2L * 1024 * 1024)
    }
}
