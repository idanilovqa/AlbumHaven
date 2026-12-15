package org.albumhaven.playback.engine

/** Server-side decoder role; codes match `_ROLE_CODES` in music_app/services/playback_pcm.py. */
enum class PcmRole(val code: Int, val wire: String) {
    CURRENT(0, "current"),
    CONTINUITY(1, "continuity");

    companion object {
        fun fromCode(code: Int): PcmRole? = entries.firstOrNull { it.code == code }
    }
}

class AhpcProtocolException(message: String) : Exception(message)

/**
 * One validated `AHPC` frame: [payloadLength] encoded audio bytes in [bytes], whose server credit
 * counted bytes. Raw audio is never sent (owner decision, 2026-12-08).
 */
class AhpcFrame(
    val role: PcmRole,
    val generation: Long,
    val streamId: Long,
    val sequence: Long,
    val payloadLength: Int,
    val bytes: ByteArray,
) {
    val payloadOffset: Int get() = AhpcFrameCodec.HEADER_BYTES
}

/**
 * The `AHPC` binary frame from `pack_encoded_frame`: a 24-byte big-endian header (`AHPC`, version 2,
 * role, reserved u16, generation, stream id, sequence, byte count as u32) followed by that many
 * encoded bytes.
 */
object AhpcFrameCodec {
    const val HEADER_BYTES = 24
    private const val ENCODED_VERSION = 2
    private val MAGIC = "AHPC".toByteArray(Charsets.US_ASCII)

    fun decode(bytes: ByteArray): AhpcFrame {
        if (bytes.size < HEADER_BYTES) throw AhpcProtocolException("frame is shorter than the AHPC header")
        if ((0 until 4).any { bytes[it] != MAGIC[it] }) throw AhpcProtocolException("bad AHPC magic")
        if (u8(bytes, 4) != ENCODED_VERSION) throw AhpcProtocolException("unsupported AHPC version")
        val role = PcmRole.fromCode(u8(bytes, 5)) ?: throw AhpcProtocolException("invalid stream role")
        if (u8(bytes, 6) != 0 || u8(bytes, 7) != 0) throw AhpcProtocolException("nonzero reserved flags")
        val count = u32(bytes, 20)
        if (count <= 0 || bytes.size.toLong() != HEADER_BYTES + count) {
            throw AhpcProtocolException("declared frame length does not match payload")
        }
        val generation = u32(bytes, 8)
        val streamId = u32(bytes, 12)
        val sequence = u32(bytes, 16)
        return AhpcFrame(role, generation, streamId, sequence, count.toInt(), bytes)
    }

    private fun u8(bytes: ByteArray, offset: Int): Int = bytes[offset].toInt() and 0xFF

    private fun u32(bytes: ByteArray, offset: Int): Long =
        (0 until 4).fold(0L) { value, index -> (value shl 8) or u8(bytes, offset + index).toLong() }
}
