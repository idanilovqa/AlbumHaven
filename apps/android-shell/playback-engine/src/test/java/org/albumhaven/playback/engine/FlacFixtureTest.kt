package org.albumhaven.playback.engine

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.security.MessageDigest
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * The real FLAC a [FakeAhpcServer] streams to a device's own decoder (PlaybackNotificationTest),
 * since the fake codec only plays through the fake decoders.
 */
class FlacFixtureTest {
    // An independent Python writer's bytes for these samples; FFmpeg 7.1 decodes them, with its
    // CRC checks on (-err_detect crccheck+explode), to exactly 16384, -8192 and 0 on both channels.
    private val threeFrames =
        "664c614380000022100010000000000000000bb802f00000000300000000000000000000000000000000" +
            "fff87a18000002ae024000e0000000024000e0000000ede1"

    @Test
    fun aTrackIsWrittenAsTheVerbatimFlacFfmpegDecodes() {
        val levels = floatArrayOf(0.5f, -0.25f, 0f)
        val track = SyntheticTrack(tag = 1, frames = 3) { frame -> levels[frame.toInt()] }

        assertEquals(threeFrames, flacFixture(track, 0).bytes.joinToString("") { "%02x".format(it) })
    }

    /** Past frame 127 a frame number takes two bytes; the same writer's 131 frames decode exactly in FFmpeg too. */
    @Test
    fun aLongTrackIsTheSameFlacAsTheReferenceWriter() {
        val track = SyntheticTrack(tag = 1, frames = 130L * FLAC_BLOCK_FRAMES + 808) { frame -> ((frame % 50) - 25) / 64f }

        val bytes = flacFixture(track, 0).bytes

        assertEquals(2_134_509, bytes.size)
        val digest = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
        assertEquals("10f0db28af7c3a6f7c2fc8df4abe411ca400705bfc76a890bf98662cf75517b2", digest)
    }

    /**
     * PlaybackNotificationTest streams a two-minute track inside the app's own process, whose heap on the API 29
     * emulator can be 16 MB (CI run 49034258992: OutOfMemoryError in flacFixture). The fake server writes only the
     * frames its credit sends, never the whole 23 MB track up front.
     */
    @Test
    fun theFakeServerWritesOnlyTheFlacFramesItsCreditSends() {
        var samplesRead = 0L
        val track = SyntheticTrack(tag = 3, frames = 120L * RATE) { frame -> samplesRead += 1; ((frame % 50) - 25) / 64f }
        val server = FakeAhpcServer(listOf(track)).also { it.realFlac = true }

        server.send(PcmClientControl.Open(1, 1, PcmRole.CURRENT, track.pcm, 0, RATE, listOf("flac"), seekTable = true))

        val sent = server.outbox.filterIsInstance<ByteArray>().sumOf { AhpcFrameCodec.decode(it).payloadLength }
        assertEquals(INITIAL_CREDIT_BYTES, sent)
        // Each frame holds 4 bytes a sample pair; the frames overlapping the credit, not the 23 MB track.
        val framesWritten = samplesRead / (2L * FLAC_BLOCK_FRAMES)
        assertTrue("wrote $framesWritten frames for $sent bytes", framesWritten <= 2L * (INITIAL_CREDIT_BYTES / (4 * FLAC_BLOCK_FRAMES) + 2))
        val table = server.outbox.filterIsInstance<String>().map(::JSONObject).single { it.getString("type") == "seek-table" }
        val offsets = table.getJSONArray("offsets")
        assertEquals(flacFixture(SyntheticTrack(tag = 3, frames = 3L * FLAC_BLOCK_FRAMES) { 0f }, 0).frameOffsets[1], offsets.getLong(1))
        assertEquals((track.frames + FLAC_BLOCK_FRAMES - 1) / FLAC_BLOCK_FRAMES + 1, offsets.length().toLong())
    }

    @Test
    fun theFakeServerStreamsRealFlacFromTheStartFrameWithItsSeekTableWhenAsked() {
        val track = SyntheticTrack(tag = 2, frames = 10_000) { frame -> (sin(frame / 7.0) * 0.8).toFloat() }
        val server = FakeAhpcServer(listOf(track)).also { it.realFlac = true }
        val start = 1_000L

        server.send(PcmClientControl.Open(1, 1, PcmRole.CURRENT, track.pcm, start, RATE, listOf("mp3", "flac"), seekTable = true))

        val texts = server.outbox.filterIsInstance<String>().map(::JSONObject)
        val metadata = texts.single { it.getString("type") == "metadata" }
        assertEquals("flac", metadata.getString("codec"))
        assertEquals(0, metadata.getInt("skipFrames"))
        assertEquals(track.frames - start, metadata.getLong("totalFrames"))
        val payload = ByteArrayOutputStream()
        server.outbox.filterIsInstance<ByteArray>().forEach { bytes ->
            val frame = AhpcFrameCodec.decode(bytes)
            payload.write(frame.bytes, frame.payloadOffset, frame.payloadLength)
        }
        val bytes = payload.toByteArray()
        assertArrayEquals(flacFixture(track, start).bytes, bytes)
        assertEquals("fLaC", String(bytes, 0, 4, Charsets.US_ASCII))
        assertTrue("the whole stream was sent", texts.any { it.getString("type") == "eos" })
        assertEquals(emptyList<String>(), server.violations)

        // Every entry of the table names a frame's sync code and its first sample, as the server's FLAC table does.
        val table = texts.single { it.getString("type") == "seek-table" }
        assertEquals(42, table.getInt("prefixBytes"))
        assertEquals(0, table.getInt("prerollFrames"))
        val offsets = table.getJSONArray("offsets").let { array -> List(array.length()) { array.getLong(it) } }
        val samples = table.getJSONArray("samples").let { array -> List(array.length()) { array.getLong(it) } }
        assertEquals(listOf(0L, 4_096L, 8_192L, 9_000L), samples)
        assertEquals(bytes.size.toLong(), offsets.last())
        // Each frame holds its samples verbatim, left then right, as 16-bit big-endian.
        offsets.zipWithNext().zip(samples.zipWithNext()).forEach { (range, frames) ->
            val frame = ByteBuffer.wrap(bytes, range.first.toInt(), (range.second - range.first).toInt())
            assertEquals(0xFF, frame.get().toInt() and 0xFF)
            assertEquals(0xF8, frame.get().toInt() and 0xFF)
            val count = (frames.second - frames.first).toInt()
            val subframes = range.second.toInt() - 2 - 2 * (1 + 2 * count)
            frame.position(subframes)
            for (channel in 0..1) {
                assertEquals("a verbatim subframe", 0x02, frame.get().toInt())
                val decoded = IntArray(count) { frame.short.toInt() }
                val expected = IntArray(count) { index ->
                    (track.sample(start + frames.first + index, channel).coerceIn(-1f, 1f) * 32_767).roundToInt()
                }
                assertArrayEquals(expected, decoded)
            }
        }
    }
}
