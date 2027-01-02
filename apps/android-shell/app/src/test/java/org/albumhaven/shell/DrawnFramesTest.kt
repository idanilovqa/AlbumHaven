package org.albumhaven.shell

import org.albumhaven.playback.engine.DrawnFrame
import org.albumhaven.playback.engine.drawnInTimeMs
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** The judgement of FTC-SHELL-028: the drawing counts, never the moment the check read it. */
class DrawnFramesTest {
    private val asLeft = DrawnFrame(-900, showsSong = false)

    private fun judge(answeredMs: Long, vararg frames: DrawnFrame) = drawnInTimeMs(listOf(asLeft, *frames), answeredMs, 4_000) { "state" }

    private fun failure(answeredMs: Long, vararg frames: DrawnFrame) =
        assertThrows(AssertionError::class.java) { judge(answeredMs, *frames) }.message!!

    @Test
    fun aSongDrawnInTimePassesHoweverLateTheCheckReadsIt() {
        assertEquals(1_200L, judge(1_300, DrawnFrame(1_200, true))!!)
        assertEquals(3_999L, judge(9_000, DrawnFrame(3_999, true), DrawnFrame(5_000, true))!!)
    }

    @Test
    fun aSongDrawnTooLateFails() {
        assertTrue("drawn 4000 ms" in failure(4_010, DrawnFrame(4_000, true)))
        assertTrue("drawn 6000 ms" in failure(6_100, DrawnFrame(6_000, true)))
    }

    @Test
    fun noFrameWithATimeSinceThePressIsNoProof() {
        for (frame in listOf(DrawnFrame(null, true), DrawnFrame(-1, true), DrawnFrame(1_200, false))) {
            assertNull(judge(3_999, frame))
            assertTrue("No frame since the press" in failure(4_000, frame))
        }
    }
}
