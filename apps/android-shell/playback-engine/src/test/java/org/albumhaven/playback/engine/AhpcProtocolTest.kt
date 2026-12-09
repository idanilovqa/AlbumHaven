package org.albumhaven.playback.engine

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class AhpcProtocolTest {
    // Bytes from music_app.services.playback_pcm.pack_encoded_frame(generation=7, stream_id=3,
    // role="continuity", sequence=2, payload=struct.pack("<4f", 0.5, -0.25, 1.0, -1.0)).
    private val pythonFrame =
        hex("4148504302010000000000070000000300000002000000100000003f000080be0000803f000080bf")

    // pack_encoded_frame(generation=0x80000001, stream_id=0xFFFFFFFF, role="current", sequence=0,
    // payload=struct.pack("<2f", 0.0, 0.125)): header integers are unsigned.
    private val pythonUnsignedFrame =
        hex("414850430200000080000001ffffffff0000000000000008000000000000003e")

    @Test
    fun decodesTheServerFrameLayout() {
        val frame = AhpcFrameCodec.decode(pythonFrame)

        assertEquals(PcmRole.CONTINUITY, frame.role)
        assertEquals(7L, frame.generation)
        assertEquals(3L, frame.streamId)
        assertEquals(2L, frame.sequence)
        assertEquals(16, frame.payloadLength)
        // The payload is the fake codec's f32le frames, which decode into the ring as they were packed.
        val payload = ByteBuffer.wrap(frame.bytes, frame.payloadOffset, frame.payloadLength).order(ByteOrder.LITTLE_ENDIAN)
        val samples = FloatArray(frame.payloadLength / 4) { payload.float }
        val ring = PcmRing(4)
        ring.appendFloats(samples, 0, frame.payloadLength / FAKE_CODEC_FRAME_BYTES)
        assertArrayEquals(floatArrayOf(0.5f, -0.25f, 1f, -1f, 0f, 0f, 0f, 0f), ring.samples, 0f)
        assertArrayEquals(
            pythonFrame,
            encodedFrame(PcmRole.CONTINUITY, 7, 3, 2, fakeCodecBytes(floatArrayOf(0.5f, -0.25f, 1f, -1f))),
        )
    }

    @Test
    fun decodesTheServerEncodedFrameLayout() {
        // pack_encoded_frame(generation=7, stream_id=3, role="continuity", sequence=2, payload=b"abc").
        val frame = AhpcFrameCodec.decode(hex("41485043020100000000000700000003000000020000000361626" + "3"))

        assertEquals(PcmRole.CONTINUITY, frame.role)
        assertEquals(7L, frame.generation)
        assertEquals(3L, frame.streamId)
        assertEquals(2L, frame.sequence)
        assertEquals(3, frame.payloadLength)
        assertEquals("abc", String(frame.bytes, frame.payloadOffset, frame.payloadLength))
    }

    @Test
    fun readsHeaderIntegersAsUnsigned() {
        val frame = AhpcFrameCodec.decode(pythonUnsignedFrame)

        assertEquals(PcmRole.CURRENT, frame.role)
        assertEquals(0x80000001L, frame.generation)
        assertEquals(0xFFFFFFFFL, frame.streamId)
    }

    // Version 1 carried raw audio, which is never sent (owner decision, 2026-12-08).
    @Test
    fun refusesAVersionOneFrame() {
        // The version-1 layout pack_pcm_frame sent: frame count 2 and the same eight-byte frames.
        val versionOne = hex("4148504301010000000000070000000300000002000000020000003f000080be0000803f000080bf")

        val refusal = assertThrows(AhpcProtocolException::class.java) { AhpcFrameCodec.decode(versionOne) }

        assertEquals("unsupported AHPC version", refusal.message)
    }

    @Test
    fun rejectsMalformedFramesWithTheWebEngineReasons() {
        fun reason(bytes: ByteArray) = assertThrows(AhpcProtocolException::class.java) {
            AhpcFrameCodec.decode(bytes)
        }.message

        assertEquals("frame is shorter than the AHPC header", reason(pythonFrame.copyOf(23)))
        assertEquals("bad AHPC magic", reason(pythonFrame.copyOf().also { it[0] = 'X'.code.toByte() }))
        assertEquals("unsupported AHPC version", reason(pythonFrame.copyOf().also { it[4] = 3 }))
        assertEquals("unsupported AHPC version", reason(pythonFrame.copyOf().also { it[4] = 1 }))
        assertEquals("invalid stream role", reason(pythonFrame.copyOf().also { it[5] = 2 }))
        assertEquals("nonzero reserved flags", reason(pythonFrame.copyOf().also { it[7] = 1 }))
        assertEquals("declared frame length does not match payload", reason(pythonFrame.copyOf(36)))
        assertEquals(
            "declared frame length does not match payload",
            reason(encodedFrame(PcmRole.CURRENT, 1, 1, 0, ByteArray(0))),
        )
    }

    @Test
    fun encodesControlsAsTheServerReadsThem() {
        val track = PcmTrack("signed.ref", 12.5)
        fun json(control: PcmClientControl) = JSONObject(AhpcControlCodec.encode(control))

        val open = json(PcmClientControl.Open(4, 9, PcmRole.CONTINUITY, track, 480, RATE))
        assertEquals(
            setOf("type", "generation", "streamId", "role", "playbackRef", "startFrame", "sampleRate", "durationSeconds"),
            open.keys().asSequence().toSet(),
        )
        assertEquals("open", open.getString("type"))
        assertEquals("continuity", open.getString("role"))
        assertEquals("signed.ref", open.getString("playbackRef"))
        assertEquals(480, open.getInt("startFrame"))
        assertEquals(RATE, open.getInt("sampleRate"))
        assertEquals(12.5, open.getDouble("durationSeconds"), 0.0)

        // An encoded open names the codecs this client decodes and, on a weak connection, 320 kbps.
        val encoded = json(PcmClientControl.Open(4, 9, PcmRole.CURRENT, track, 0, RATE, listOf("mp3", "flac"), "320"))
        assertEquals(listOf("mp3", "flac"), encoded.getJSONArray("codecs").let { array -> (0 until array.length()).map(array::getString) })
        assertEquals("320", encoded.getString("quality"))

        val credit = json(PcmClientControl.Credit(4, 9, 48_000))
        assertEquals(setOf("type", "generation", "streamId", "frames"), credit.keys().asSequence().toSet())
        assertEquals(listOf("credit", 4, 9, 48_000), listOf("type", "generation", "streamId", "frames").map(credit::get))
        val promote = json(PcmClientControl.Promote(4, 9))
        assertEquals("continuity", promote.getString("fromRole"))
        assertEquals("current", promote.getString("toRole"))
        assertEquals("seek-replaced", json(PcmClientControl.Close(4, 9, "seek-replaced")).getString("reason"))
    }

    @Test
    fun decodesServerEvents() {
        val metadata = AhpcControlCodec.decode(
            """{"type":"metadata","generation":1,"streamId":2,"role":"current","sampleRate":48000,""" +
                """"channels":2,"provisionalTotalFrames":96000,"requestedStartFrame":0,"timelineStartFrame":0}""",
        )
        assertEquals(
            PcmServerEvent.Metadata(1, 2, "current", 48_000, 2, 96_000, 0, 0, null),
            metadata,
        )
        assertEquals(
            PcmServerEvent.Metadata(1, 2, "current", 44_100, 2, 96_000, 0, 0, "mp3", 1105, 94_895, 65_536),
            AhpcControlCodec.decode(
                """{"codec":"mp3","skipFrames":1105,"totalFrames":94895,"initialCreditBytes":65536,"type":"metadata",""" +
                    """"generation":1,"streamId":2,"role":"current","sampleRate":44100,"channels":2,""" +
                    """"provisionalTotalFrames":96000,"requestedStartFrame":0,"timelineStartFrame":0}""",
            ),
        )
        assertEquals(
            PcmServerEvent.Eos(1, 2, "continuity", 10, 10),
            AhpcControlCodec.decode(
                """{"type":"eos","generation":1,"streamId":2,"role":"continuity","emittedFrames":10,"authoritativeTotalFrames":10}""",
            ),
        )
        assertEquals(
            PcmServerEvent.Promoted(1, 2, "current"),
            AhpcControlCodec.decode("""{"type":"promoted","generation":1,"streamId":2,"role":"current"}"""),
        )
        assertEquals(
            PcmServerEvent.Error(1, 2, "decoder_failed", "Audio decoder failed."),
            AhpcControlCodec.decode(
                """{"type":"error","generation":1,"streamId":2,"role":"current","code":"decoder_failed",""" +
                    """"message":"Audio decoder failed.","recoverable":false}""",
            ),
        )
        assertEquals(
            PcmServerEvent.RateMismatch(1, 2, 44_100),
            AhpcControlCodec.decode(
                """{"type":"rate-mismatch","generation":1,"streamId":2,"sampleRate":44100,"fallbackSampleRate":48000}""",
            ),
        )
        val fractional = AhpcControlCodec.decode("""{"type":"eos","generation":1.5,"streamId":2}""")
        assertNull(fractional.generation)
        assertThrows(AhpcProtocolException::class.java) { AhpcControlCodec.decode("[]") }
    }

    @Test
    fun ringWrapsWithoutLosingOrReorderingFrames() {
        val ring = PcmRing(4)
        // Decoded audio reaches the ring as interleaved floats.
        fun append(vararg values: Float) = ring.appendFloats(values, 0, values.size / 2)
        append(1f, 1f, 2f, 2f, 3f, 3f)
        ring.consume(2)
        append(4f, 4f, 5f, 5f, 6f, 6f)

        assertEquals(4, ring.bufferedFrames)
        assertEquals(2, ring.contiguousFrames())
        assertEquals(3f, ring.samples[ring.readFrame * 2], 0f)
        ring.consume(2)
        assertEquals(0, ring.readFrame)
        assertEquals(floatArrayOf(5f, 5f, 6f, 6f).toList(), ring.samples.copyOfRange(0, 4).toList())
        assertThrows(IllegalArgumentException::class.java) { ring.consume(3) }
        assertThrows(IllegalArgumentException::class.java) {
            ring.appendFloats(FloatArray(6), 0, 3)
        }
    }

    private fun hex(value: String) = ByteArray(value.length / 2) { value.substring(it * 2, it * 2 + 2).toInt(16).toByte() }
}
