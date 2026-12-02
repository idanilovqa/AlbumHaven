package org.albumhaven.shell.playback

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Every completion a listen should persist is kept on the device before it is sent, with or without the claim. */
class ListenSessionsOutboxTest {
    private val rate = 44_100
    private val track = ListenTrack("lk1-a", "ref-a.sig", "Signal A", "Android Acceptance", "Playback Ownership", "1", resumeToken = "rt1.a")
    private val duration = 120.0

    private var owner = true
    private val log = mutableListOf<String>()
    private val kept = mutableListOf<Pair<JSONObject, String?>>()
    private val writes = mutableListOf<Pair<ListenEffect, JSONObject>>()
    private var ids = 0

    private val sessions = ListenSessions(
        deviceId = TEST_DEVICE_ID,
        originId = TEST_CLIENT_ID,
        writer = { effect, body, done ->
            log += "send:${effect.wire}"
            writes += effect to JSONObject(body.toString())
            done(ListenWriteOutcome.Accepted)
        },
        canEmit = { owner },
        playingDurationSeconds = { duration },
        wallClockMs = { 1_793_613_600_000L },
        newId = { "00000000-0000-4000-8000-%012d".format(++ids) },
        elapsedMs = { 0L },
        keeper = { body, resumeToken ->
            log += "keep:${body.getString("completion_reason")}"
            kept += JSONObject(body.toString()) to resumeToken
        },
    )

    private fun listen(seconds: Double) {
        sessions.select(track, 0.0, 0.0)
        sessions.begin(track, 0.0)
        sessions.heard((seconds * rate).toLong(), rate)
    }

    @Test
    fun aPausedCheckpointIsKeptBeforeItIsSent() {
        listen(20.0)
        sessions.pause(20.0)
        assertEquals(listOf("send:now-playing", "keep:paused", "send:complete"), log)
        val (body, token) = kept.single()
        assertEquals("rt1.a", token)
        assertEquals(writes.last().second.toString(), body.toString())
    }

    @Test
    fun aFinishedListenIsKeptBeforeItIsSent() {
        listen(20.0)
        sessions.ended(20.0, duration)
        assertEquals(listOf("send:now-playing", "keep:ended", "send:complete"), log)
        assertEquals(writes.last().second.toString(), kept.single().first.toString())
    }

    @Test
    fun anUnloadIsKeptBeforeItIsSent() {
        listen(20.0)
        sessions.unload(20.0, duration)
        assertEquals(listOf("send:now-playing", "keep:pagehide", "send:complete"), log)
    }

    @Test
    fun aListenHeardWithoutTheClaimIsKeptButNotSent() {
        listen(20.0)
        owner = false
        sessions.pause(20.0)
        sessions.ended(20.0, duration)
        assertEquals(listOf("send:now-playing", "keep:paused", "keep:ended"), log)
        val ended = kept.last().first
        assertEquals(true, ended.getBoolean("finalized"))
        assertEquals("ref-a.sig", ended.getString("playbackRef"))
        assertEquals(20.0, ended.getDouble("measured_listened_seconds"), 0.0)
        assertTrue(kept[1].first.getLong("sequence") > kept[0].first.getLong("sequence"))
    }

    @Test
    fun anUnloadWithoutTheClaimIsKeptButNotSent() {
        owner = false
        listen(20.0)
        sessions.unload(20.0, duration)
        assertEquals(listOf("keep:pagehide"), log)
    }

    @Test
    fun aListenTooShortToRecordIsNotKept() {
        listen(5.0)
        sessions.ended(5.0, duration)
        sessions.select(track.copy(listenKey = "lk1-b"), 5.0, duration)
        assertTrue(kept.isEmpty())
    }

    @Test
    fun nowPlayingAndScrobbleWritesAreNeverKept() {
        listen(70.0)
        sessions.position(70.0)
        assertEquals(listOf("send:now-playing", "send:scrobble"), log)
        assertTrue(kept.isEmpty())
    }
}
