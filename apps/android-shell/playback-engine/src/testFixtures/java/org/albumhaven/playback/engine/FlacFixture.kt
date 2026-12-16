package org.albumhaven.playback.engine

import java.io.ByteArrayOutputStream
import kotlin.math.roundToInt

const val FLAC_BLOCK_FRAMES = 4_096

/** The length of `fLaC` and its one STREAMINFO block, which every frame offset counts from the start. */
const val FLAC_HEADER_BYTES = 42

/**
 * A real FLAC stream and where each of its frames starts: its byte offset and its first sample. Its frames are
 * written when read, so a long track never sits in memory whole (the API 29 emulator's app heap can be 16 MB).
 */
class FlacFixture internal constructor(
    private val track: SyntheticTrack,
    private val start: Long,
    private val header: ByteArray,
    val frameOffsets: List<Long>,
    val frameSamples: List<Long>,
    val size: Long,
) {
    /** The whole stream; only for short tracks. */
    val bytes: ByteArray get() = read(0, size.toInt())

    /** [length] bytes from [from], writing only the frames they overlap. */
    fun read(from: Int, length: Int): ByteArray {
        val out = ByteArray(length)
        val until = from + length
        if (from < header.size) header.copyInto(out, 0, from, minOf(header.size, until))
        var index = frameOffsets.binarySearch(from.toLong()).let { if (it >= 0) it else maxOf(0, -it - 2) }
        while (index < frameOffsets.size && frameOffsets[index] < until) {
            val offset = frameOffsets[index].toInt()
            val count = (frameSamples.getOrNull(index + 1) ?: (track.frames - start)) - frameSamples[index]
            val frame = flacFrame(track, start + frameSamples[index], count.toInt(), number = frameSamples[index] / FLAC_BLOCK_FRAMES)
            val first = maxOf(from, offset)
            frame.copyInto(out, first - from, first - offset, minOf(until, offset + frame.size) - offset)
            index += 1
        }
        return out
    }
}

/**
 * [track] from [start] to its end as real FLAC, the bytes a device's own decoder plays: stereo
 * 16-bit verbatim frames of [FLAC_BLOCK_FRAMES], each sample clamped to full scale.
 */
fun flacFixture(track: SyntheticTrack, start: Long): FlacFixture {
    val total = track.frames - start
    val out = ByteArrayOutputStream()
    out.write("fLaC".toByteArray(Charsets.US_ASCII))
    out.write(byteArrayOf(0x80.toByte(), 0, 0, 34))
    out.writeBits(FLAC_BLOCK_FRAMES.toLong(), 2)
    out.writeBits(FLAC_BLOCK_FRAMES.toLong(), 2)
    out.writeBits(0, 6) // Frame sizes unknown.
    out.writeBits((track.sampleRate.toLong() shl 44) or (1L shl 41) or (15L shl 36) or total, 8)
    out.write(ByteArray(16)) // No MD5.
    val offsets = mutableListOf<Long>()
    val samples = mutableListOf<Long>()
    var size = out.size().toLong()
    var first = 0L
    while (first < total) {
        val count = minOf(FLAC_BLOCK_FRAMES.toLong(), total - first).toInt()
        offsets += size
        samples += first
        size += flacFrameBytes(count, number = first / FLAC_BLOCK_FRAMES)
        first += count
    }
    return FlacFixture(track, start, out.toByteArray(), offsets, samples, size)
}

/** The length [flacFrame] writes: its header, two verbatim subframes and its CRC-16. */
private fun flacFrameBytes(count: Int, number: Long): Int =
    4 + utf8Number(number).size + (if (count == FLAC_BLOCK_FRAMES) 0 else 2) + 1 + 2 * (1 + 2 * count) + 2

private fun flacFrame(track: SyntheticTrack, from: Long, count: Int, number: Long): ByteArray {
    val frame = ByteArrayOutputStream()
    val sizeCode = if (count == FLAC_BLOCK_FRAMES) 12 else 7
    val rateCode = when (track.sampleRate) {
        44_100 -> 9
        48_000 -> 10
        else -> 0 // From STREAMINFO.
    }
    // Fixed block size; independent stereo, 16 bits a sample.
    frame.write(byteArrayOf(0xFF.toByte(), 0xF8.toByte(), ((sizeCode shl 4) or rateCode).toByte(), 0x18))
    frame.write(utf8Number(number))
    if (sizeCode == 7) frame.writeBits((count - 1).toLong(), 2)
    frame.write(crc8(frame.toByteArray()))
    for (channel in 0..1) {
        frame.write(0x02) // A verbatim subframe.
        for (index in 0 until count) {
            val level = (track.sample(from + index, channel).coerceIn(-1f, 1f) * 32_767).roundToInt()
            frame.writeBits(level.toLong() and 0xFFFF, 2)
        }
    }
    frame.writeBits(crc16(frame.toByteArray()).toLong(), 2)
    return frame.toByteArray()
}

private fun ByteArrayOutputStream.writeBits(value: Long, bytes: Int) {
    for (shift in (bytes - 1) * 8 downTo 0 step 8) write((value ushr shift).toInt() and 0xFF)
}

/** FLAC's frame number: UTF-8's encoding, extended to 36 bits. */
private fun utf8Number(number: Long): ByteArray {
    if (number < 0x80) return byteArrayOf(number.toByte())
    val length = listOf(0x800L, 0x10000L, 0x200000L, 0x4000000L, 0x80000000L, 1L shl 36).indexOfFirst { number < it } + 2
    val out = ByteArray(length)
    var rest = number
    for (index in length - 1 downTo 1) {
        out[index] = (0x80 or (rest and 0x3F).toInt()).toByte()
        rest = rest ushr 6
    }
    out[0] = ((0xFF shl (8 - length)) and 0xFF or rest.toInt()).toByte()
    return out
}

private fun crc8(bytes: ByteArray): Int = bytes.fold(0) { crc, byte ->
    var value = crc xor (byte.toInt() and 0xFF)
    repeat(8) { value = if (value and 0x80 != 0) (value shl 1 xor 0x07) and 0xFF else (value shl 1) and 0xFF }
    value
}

private fun crc16(bytes: ByteArray): Int = bytes.fold(0) { crc, byte ->
    var value = crc xor ((byte.toInt() and 0xFF) shl 8)
    repeat(8) { value = if (value and 0x8000 != 0) (value shl 1 xor 0x8005) and 0xFFFF else (value shl 1) and 0xFFFF }
    value
}
