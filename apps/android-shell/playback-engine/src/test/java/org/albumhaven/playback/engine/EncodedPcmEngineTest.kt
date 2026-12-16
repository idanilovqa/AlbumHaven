package org.albumhaven.playback.engine

import org.albumhaven.playback.decode.AudioCodec
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Encoded streams: the server sends compressed bytes and the client decodes them, as the web player does. */
class EncodedPcmEngineTest {
    private val first = SyntheticTrack(tag = 1, frames = 30_000)
    private val second = SyntheticTrack(tag = 2, frames = 20_000)

    @Test
    fun anEncodedStreamPlaysEveryKeptFrameOnceWithoutThePrimingOrPadding() {
        val harness = PcmHarness(first)
        harness.engine.start(first.pcm)
        harness.playToEnd()

        assertEquals(null, harness.failure())
        assertEquals(listOf(Run(1, 0, first.frames)), harness.sink.runs())
        assertEquals(listOf("mp3"), harness.sent<PcmClientControl.Open>().single().codecs)
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aPreparedEncodedSuccessorFollowsWithoutAGap() {
        val harness = PcmHarness(first, second)
        harness.engine.start(first.pcm)
        harness.engine.setQueuedNext(second.pcm)
        harness.playToEnd()

        assertEquals(null, harness.failure())
        assertEquals(listOf(Run(1, 0, first.frames), Run(2, 0, second.frames)), harness.sink.runs())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aSeekReopensTheEncodedStreamAtTheExactFrame() {
        val harness = PcmHarness(first)
        harness.engine.start(first.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 4_096 }
        val heard = harness.sink.writtenFrames.toLong()
        harness.engine.seek(20_000)
        harness.playToEnd()

        assertEquals(null, harness.failure())
        val runs = harness.sink.runs()
        assertEquals(Run(1, 20_000, first.frames - 20_000), runs.last())
        assertTrue("the old place played on until the cutover", runs.first().start == 0L && runs.first().length >= heard)
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun encodedAudioKeepsBufferingWhilePausedWithoutDecodingIt() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 60)
        val harness = PcmHarness(long)
        harness.server.decoding = false
        harness.engine.start(long.pcm)
        harness.deliver()
        harness.engine.pause(immediate = true)
        harness.server.decoding = true
        harness.server.decodeAll()
        repeat(20) { harness.step() }

        assertEquals(0, harness.sink.writtenFrames)
        assertTrue("byte credit continued while paused", harness.server.bytesCredited.sum() >= PcmEngineConfig.ENCODED_BUFFER_MIN_BYTES)
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aFailedDecoderNamesItsCodecAndStopsTheEngine() {
        val harness = PcmHarness(first)
        harness.decoding = false
        harness.engine.start(first.pcm)
        harness.deliver()
        harness.decoders.opened.single().failNext = true
        harness.decoding = true
        harness.step()

        assertEquals(listOf(PcmEngineEvent.DecoderFailed(AudioCodec.MP3)), harness.emitted<PcmEngineEvent.DecoderFailed>())
        assertEquals("decoder-failed", harness.failure()?.code)
        assertEquals(0, harness.sink.writtenFrames)
    }

    @Test
    fun theReplacedStreamsDecoderIsClosed() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 60)
        val harness = PcmHarness(long)
        harness.engine.start(long.pcm)
        harness.deliver()
        harness.engine.start(long.pcm, startFrame = 10_000)
        harness.deliver()

        assertEquals(listOf(true, false), harness.decoders.opened.map { it.closed })
    }

    @Test
    fun metadataNamingACodecThatWasNotOfferedFails() {
        // The harness offers only MP3, so FLAC metadata is a protocol error.
        val harness = PcmHarness(first)
        harness.engine.start(first.pcm)
        assertEquals(listOf("mp3"), harness.sent<PcmClientControl.Open>().single().codecs)
        harness.server.outbox.clear()
        harness.engine.onServerText(
            """{"type":"metadata","generation":1,"streamId":1,"role":"current","sampleRate":48000,"channels":2,""" +
                """"provisionalTotalFrames":30000,"requestedStartFrame":0,"timelineStartFrame":0,"codec":"flac",""" +
                """"skipFrames":0,"totalFrames":30000,"initialCreditBytes":65536}""",
        )

        assertEquals("metadata-protocol-error", harness.failure()?.code)
    }

    @Test
    fun aTrackHeardWholeIsKeptAndItsReplayAsksNothingOfTheServer() {
        val cache = MemoryTrackCache()
        val harness = PcmHarness(first, cache = cache)
        harness.engine.start(first.pcm)
        harness.playToEnd()
        assertEquals(setOf("key-1"), cache.tracks.keys)

        val opens = harness.sent<PcmClientControl.Open>().size
        val written = harness.sink.writtenFrames
        harness.engine.start(first.pcm)
        harness.playUntil { harness.emitted<PcmEngineEvent.Ended>().size == 2 }

        assertEquals("the replay opened no server stream", opens, harness.sent<PcmClientControl.Open>().size)
        assertEquals(listOf(Run(1, 0, first.frames), Run(1, 0, first.frames)), harness.sink.runs())
        assertEquals(first.frames.toInt() * 2, harness.sink.writtenFrames.also { assertTrue(it > written) })
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aSuccessorFetchedAheadIsKeptOnlyOnceItIsHeard() {
        val cache = MemoryTrackCache()
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 30)
        val skipped = PcmHarness(long, second, cache = cache)
        skipped.engine.start(long.pcm)
        skipped.engine.setQueuedNext(second.pcm)
        skipped.playUntil { skipped.sent<PcmClientControl.Open>().size == 2 && skipped.server.outbox.isEmpty() && skipped.sink.writtenFrames > 48_000 }
        // The successor arrived whole but was never heard.
        assertEquals(false, "key-2" in cache.tracks.keys)

        val heard = PcmHarness(first, second, cache = cache)
        heard.engine.start(first.pcm)
        heard.engine.setQueuedNext(second.pcm)
        heard.playToEnd()
        assertTrue("key-2" in cache.tracks.keys)
    }

    @Test
    fun aCachedSuccessorFollowsWithoutAGapOrAServerPromote() {
        val cache = MemoryTrackCache()
        PcmHarness(second, cache = cache).apply {
            engine.start(second.pcm)
            playToEnd()
        }
        val harness = PcmHarness(first, second, cache = cache)
        harness.engine.start(first.pcm)
        harness.engine.setQueuedNext(second.pcm)
        harness.playToEnd()

        assertEquals(listOf(Run(1, 0, first.frames), Run(2, 0, second.frames)), harness.sink.runs())
        assertEquals(listOf("ref-1"), harness.sent<PcmClientControl.Open>().map { it.track.playbackRef })
        assertEquals(emptyList<PcmClientControl.Promote>(), harness.sent<PcmClientControl.Promote>())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    /**
     * Owner report 2026-12-04: the first song played to its last second and held there, and the
     * kept next song never started. A successor kept on the device is opened while the playing
     * stream delivers decoded audio; its own decoding must still be asked for, or the boundary
     * waits for audio that never comes.
     */
    @Test
    fun aCachedSuccessorOpenedWhileTheCurrentTrackDeliversAudioFollowsIt() {
        val cache = MemoryTrackCache()
        PcmHarness(second, cache = cache).apply {
            engine.start(second.pcm)
            playToEnd()
        }
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 30)
        val harness = PcmHarness(long, second, cache = cache)
        // Whole FLAC blocks: the playing stream holds decoded audio past its credit, so the credit its first
        // heard frames free delivers audio at once, and the successor is opened inside that delivery.
        harness.decoders.blockFrames = 4_096
        harness.engine.start(long.pcm)
        harness.engine.setQueuedNext(second.pcm)
        playAtMostThrough(harness, long, second)

        assertEquals(null, harness.failure())
        assertEquals("the queue ended after the kept successor", 1, harness.emitted<PcmEngineEvent.Ended>().size)
        assertEquals(listOf(Run(3, 0, long.frames), Run(2, 0, second.frames)), harness.sink.runs())
        assertEquals("the kept successor asked nothing of the server", listOf("ref-3"), harness.sent<PcmClientControl.Open>().map { it.track.playbackRef })
        assertEquals(emptyList<PcmEngineEvent.Underrun>(), harness.emitted<PcmEngineEvent.Underrun>())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    /**
     * The same wait with a successor the server prepares: its first credit is held back while the
     * playing stream has under a second buffered, and granted once that stream delivers audio again.
     */
    @Test
    fun aSuccessorWhoseFirstCreditWaitedForTheCurrentTrackFollowsIt() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 30)
        val harness = PcmHarness(long, second)
        harness.decoders.blockFrames = 4_096
        harness.engine.start(long.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 48_000 * 2 }
        harness.engine.setQueuedNext(second.pcm)
        // The successor's answer is late, and the playing stream's decoder stalls meanwhile.
        val successorAnswer = harness.server.outbox.toList().also { harness.server.outbox.clear() }
        assertTrue(successorAnswer.isNotEmpty())
        harness.decoding = false
        harness.playUntil { harness.engine.bufferedFrames(PcmRole.CURRENT) < 24_000 }
        harness.server.outbox.addAll(successorAnswer)
        harness.deliver()
        harness.decoding = true
        playAtMostThrough(harness, long, second)

        assertEquals(null, harness.failure())
        assertEquals("the queue ended after the successor", 1, harness.emitted<PcmEngineEvent.Ended>().size)
        assertEquals(listOf(Run(3, 0, long.frames), Run(2, 0, second.frames)), harness.sink.runs())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    /** Enough passes to play [tracks] through; a held boundary stops writing after the first, so the queue never ends. */
    private fun playAtMostThrough(harness: PcmHarness, vararg tracks: SyntheticTrack) {
        repeat((tracks.sumOf { it.frames } / 1_024 + 50).toInt()) {
            if (harness.emitted<PcmEngineEvent.Ended>().isEmpty() && harness.failure() == null) harness.step()
        }
    }

    @Test
    fun aStartPartWayThroughAKeptTrackIsStreamed() {
        val cache = MemoryTrackCache()
        val harness = PcmHarness(first, cache = cache)
        harness.engine.start(first.pcm)
        harness.playToEnd()
        harness.engine.start(first.pcm, startFrame = 10_000)
        harness.playUntil { harness.emitted<PcmEngineEvent.Ended>().size == 2 }

        assertEquals(listOf(0L, 10_000L), harness.sent<PcmClientControl.Open>().map { it.startFrame })
        assertEquals(Run(1, 10_000, first.frames - 10_000), harness.sink.runs().last())
    }

    @Test
    fun anEarlySkipToACachedSuccessorClosesTheServerStreamItLeaves() {
        val cache = MemoryTrackCache()
        PcmHarness(second, cache = cache).apply {
            engine.start(second.pcm)
            playToEnd()
        }
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 60)
        val harness = PcmHarness(long, second, cache = cache)
        harness.engine.start(long.pcm)
        harness.engine.setQueuedNext(second.pcm)
        harness.playUntil { harness.sink.writtenFrames > 48_000 }

        assertTrue(harness.engine.skipToPrepared())
        harness.playToEnd()

        val close = harness.sent<PcmClientControl.Close>().single()
        assertEquals("replaced-by-cache", close.reason)
        assertEquals(harness.sent<PcmClientControl.Open>().single().streamId, close.streamId)
        assertEquals(Run(2, 0, second.frames), harness.sink.runs().last())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aSeekIntoReceivedAudioPlaysTheExactFrameWithoutTheServer() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 30)
        val harness = PcmHarness(long)
        harness.engine.start(long.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 48_000 }
        val heard = harness.sink.writtenFrames.toLong()
        harness.engine.seek(600_000)
        harness.step()
        harness.engine.seek(200_000)
        harness.playToEnd()

        assertEquals(null, harness.failure())
        assertEquals("both seeks stayed on the device", 1, harness.sent<PcmClientControl.Open>().size)
        val runs = harness.sink.runs()
        assertEquals(Run(3, 200_000, long.frames - 200_000), runs.last())
        assertTrue("the old place played on until the first cutover", runs.first().start == 0L && runs.first().length >= heard)
        assertEquals(listOf(600_000L, 200_000L), harness.emitted<PcmEngineEvent.Boundary>().map { it.timelineFrame })
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aDeviceThatStopsKeepingTheBytesHandsTheSeekTheRestAndPlaysOnExactly() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 60)
        val kept = mutableListOf<MemoryKeptBytes>()
        val harness = PcmHarness(long, keptBytes = { MemoryKeptBytes().also(kept::add) })
        harness.engine.start(long.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 48_000 }
        harness.engine.seek(200_000)
        harness.playUntil { harness.emitted<PcmEngineEvent.Boundary>().isNotEmpty() }
        val bytes = kept.single()
        assertTrue("the track was still arriving", bytes.size < long.frames * FAKE_CODEC_FRAME_BYTES)

        // The device fills up: the seek's decoder takes what was kept, then the arriving bytes.
        bytes.full = true
        harness.playToEnd()

        assertEquals(null, harness.failure())
        assertTrue("the stream let its kept bytes go", bytes.closed)
        assertEquals("the seek stayed on the device", 1, harness.sent<PcmClientControl.Open>().size)
        assertEquals(Run(3, 200_000, long.frames - 200_000), harness.sink.runs().last())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aLostSocketPlaysOnFromTheReceivedAudioAndTheNextSocketTakesOverWithoutAGap() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 60)
        val harness = PcmHarness(long, second)
        harness.engine.start(long.pcm)
        harness.engine.setQueuedNext(second.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 48_000 }

        harness.server.disconnect()
        val splice = checkNotNull(harness.engine.detach())
        // Offline, the received audio keeps playing up to the splice frame and no control is sent.
        val controls = harness.server.controls.size
        repeat(40) { harness.step() }
        assertEquals(null, harness.failure())
        assertEquals(controls, harness.server.controls.size)
        assertTrue("it played on while offline", harness.sink.writtenFrames > 48_000 + 30_000)

        harness.server.reconnect()
        assertTrue(harness.engine.resume())
        harness.playToEnd()

        assertEquals(null, harness.failure())
        assertEquals(listOf(Run(3, 0, long.frames), Run(2, 0, second.frames)), harness.sink.runs())
        assertEquals(splice, harness.sent<PcmClientControl.Open>().single { it.track == long.pcm && it.startFrame > 0 }.startFrame)
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aLostSocketAfterTheWholeSongArrivedPlaysItToTheEndAndTheNextSocketPreparesWhatFollows() {
        // Two seconds of the fake codec is far less than the minutes the engine keeps ahead.
        val whole = SyntheticTrack(tag = 4, frames = 96_000)
        val harness = PcmHarness(whole, second)
        harness.engine.start(whole.pcm)
        harness.engine.setQueuedNext(second.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 24_000 }

        harness.server.disconnect()
        assertEquals(whole.frames, harness.engine.detach())
        playsOnAloneToItsEnd(harness, whole)

        harness.server.reconnect()
        assertTrue(harness.engine.resume())
        harness.playToEnd()

        assertEquals(null, harness.failure())
        assertEquals(listOf(Run(4, 0, whole.frames), Run(2, 0, second.frames)), harness.sink.runs())
        // A successor prepared on the lost socket is prepared again on the next; the song itself is not.
        assertEquals("ref-4", opened(harness).single { it != "ref-2" })
        assertEquals("ref-2", opened(harness).last())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aLostSocketWhileACachedSongPlaysPlaysItToTheEndAndTheNextSocketPreparesWhatFollows() {
        val whole = SyntheticTrack(tag = 4, frames = 96_000)
        val cache = MemoryTrackCache()
        PcmHarness(whole, cache = cache).apply {
            engine.start(whole.pcm)
            playToEnd()
        }
        val harness = PcmHarness(whole, second, cache = cache)
        harness.engine.start(whole.pcm)
        harness.engine.setQueuedNext(second.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 24_000 }

        harness.server.disconnect()
        assertEquals(whole.frames, harness.engine.detach())
        playsOnAloneToItsEnd(harness, whole)

        harness.server.reconnect()
        assertTrue(harness.engine.resume())
        harness.playToEnd()

        assertEquals(null, harness.failure())
        assertEquals(listOf(Run(4, 0, whole.frames), Run(2, 0, second.frames)), harness.sink.runs())
        // The successor prepared on the lost socket was never heard, so it was not kept; the next
        // socket prepares it again. The cached song itself never asked the server for anything.
        assertEquals("only the successor came from the server", listOf("ref-2", "ref-2"), opened(harness))
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    @Test
    fun aSeekPastWhatIsOnTheDeviceWhileOfflineRunsOnTheNextSocket() {
        val whole = SyntheticTrack(tag = 4, frames = 96_000)
        val harness = PcmHarness(whole)
        harness.engine.start(whole.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 24_000 }
        harness.server.disconnect()
        assertEquals(whole.frames, harness.engine.detach())

        val controls = harness.server.controls.size
        harness.engine.seek(70_000)
        val written = harness.sink.writtenFrames
        repeat(5) { harness.step() }
        assertEquals("nothing was sent on the lost socket", controls, harness.server.controls.size)
        assertEquals("the head waits there silently", written, harness.sink.writtenFrames)
        assertTrue(harness.engine.seekPending)
        harness.server.reconnect()
        assertTrue(harness.engine.resume())
        harness.playToEnd()

        assertEquals(null, harness.failure())
        assertEquals(70_000L, harness.sent<PcmClientControl.Open>().last().startFrame)
        assertEquals(Run(4, 70_000, whole.frames - 70_000), harness.sink.runs().last())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    /** Owner retest B-D4 (2026-11-17): offline, a seek into the received audio did not move the head. */
    @Test
    fun aSeekBackIntoReceivedAudioWhileOfflinePlaysThereAndTheNextSocketTakesOverAtTheSplice() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 60)
        val harness = PcmHarness(long)
        harness.engine.start(long.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 48_000 }
        harness.server.disconnect()
        val splice = checkNotNull(harness.engine.detach())

        val controls = harness.server.controls.size
        harness.engine.seek(24_000)
        val written = harness.sink.writtenFrames
        repeat(20) { harness.step() }
        assertEquals(null, harness.failure())
        assertEquals("nothing was sent on the lost socket", controls, harness.server.controls.size)
        assertTrue("it plays from the new place offline", harness.sink.writtenFrames > written)
        assertEquals(24_000L, harness.sink.runs().last().start)

        harness.server.reconnect()
        assertTrue(harness.engine.resume())
        harness.playToEnd()
        assertEquals(null, harness.failure())
        assertEquals(Run(3, 24_000, long.frames - 24_000), harness.sink.runs().last())
        assertEquals(splice, harness.sent<PcmClientControl.Open>().last().startFrame)
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    /**
     * Owner retest B-D4 (2026-11-17): offline, a seek past the received audio should put the head
     * there and make no sound, then play from there once the network is back.
     */
    @Test
    fun aSeekPastTheReceivedAudioWhileOfflineWaitsSilentlyThereUntilTheNextSocket() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 300)
        val harness = PcmHarness(long)
        harness.engine.start(long.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 48_000 }
        harness.server.disconnect()
        checkNotNull(harness.engine.detach())

        val target = long.frames - 48_000
        harness.engine.seek(target)
        val written = harness.sink.writtenFrames
        val timeline = harness.engine.timelineFrame
        repeat(20) { harness.step() }
        assertEquals(null, harness.failure())
        assertEquals("no sound", written, harness.sink.writtenFrames)
        assertEquals("the place does not move", timeline, harness.engine.timelineFrame)
        assertTrue("the seek still names the new place", harness.engine.seekPending)
        assertTrue(harness.engine.detached)
        assertEquals("it says once that it awaits the next socket", 1, harness.emitted<PcmEngineEvent.AwaitingSocket>().size)

        harness.server.reconnect()
        assertTrue(harness.engine.resume())
        harness.playToEnd()
        assertEquals(null, harness.failure())
        assertEquals(listOf(0L, target), harness.sent<PcmClientControl.Open>().map { it.startFrame })
        assertEquals(Run(3, target, 48_000), harness.sink.runs().last())
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    /**
     * With no socket, [track] plays to its last frame and then waits for its successor; no control is
     * sent, and it says once that it awaits the next socket instead of an underrun every render pass.
     */
    private fun playsOnAloneToItsEnd(harness: PcmHarness, track: SyntheticTrack) {
        val controls = harness.server.controls.size
        val underruns = harness.emitted<PcmEngineEvent.Underrun>().size
        harness.playUntil { harness.emitted<PcmEngineEvent.AwaitingSocket>().isNotEmpty() }
        repeat(50) { harness.step() }
        assertEquals(null, harness.failure())
        assertEquals(controls, harness.server.controls.size)
        assertEquals(listOf(Run(track.tag, 0, track.frames)), harness.sink.runs())
        assertEquals(emptyList<PcmEngineEvent.Ended>(), harness.emitted<PcmEngineEvent.Ended>())
        assertEquals(listOf(track.frames), harness.emitted<PcmEngineEvent.AwaitingSocket>().map { it.timelineFrame })
        assertEquals(underruns, harness.emitted<PcmEngineEvent.Underrun>().size)
    }

    /**
     * Android 3 (owner 2026-11-30): offline, the received audio ran out and the engine reported an
     * underrun on every render pass. It now says once that it awaits the next socket, again only
     * after it is played again, and the next socket still joins the rest at the splice with no gap.
     */
    @Test
    fun aDetachedStreamOutOfReceivedAudioSaysOnceThatItAwaitsTheNextSocket() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 60)
        val harness = PcmHarness(long)
        harness.engine.start(long.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 48_000 }
        harness.server.disconnect()
        val splice = checkNotNull(harness.engine.detach())
        val underruns = harness.emitted<PcmEngineEvent.Underrun>().size

        harness.playUntil { harness.emitted<PcmEngineEvent.AwaitingSocket>().isNotEmpty() }
        repeat(200) { harness.step() }
        assertEquals(null, harness.failure())
        assertEquals(splice, harness.sink.writtenFrames.toLong())
        assertEquals(listOf(splice), harness.emitted<PcmEngineEvent.AwaitingSocket>().map { it.timelineFrame })
        assertEquals("no underrun per pass", underruns, harness.emitted<PcmEngineEvent.Underrun>().size)

        harness.engine.pause(immediate = true)
        harness.engine.play()
        repeat(20) { harness.step() }
        assertEquals("played again, it says so once more", 2, harness.emitted<PcmEngineEvent.AwaitingSocket>().size)

        harness.server.reconnect()
        assertTrue(harness.engine.resume())
        harness.playToEnd()
        assertEquals(null, harness.failure())
        assertEquals(listOf(Run(3, 0, long.frames)), harness.sink.runs())
        assertEquals(2, harness.emitted<PcmEngineEvent.AwaitingSocket>().size)
        assertEquals(emptyList<String>(), harness.server.violations)
    }

    private fun opened(harness: PcmHarness) = harness.sent<PcmClientControl.Open>().map { it.track.playbackRef }

    @Test
    fun aSocketLostBeforeAnyWholeSeekPointStopsAsBefore() {
        val harness = PcmHarness(first)
        harness.server.decoding = false
        harness.engine.start(first.pcm)
        harness.deliver()
        harness.server.disconnect()

        assertEquals(null, harness.engine.detach())
    }

    @Test
    fun aSeekPastTheReceivedAudioAsksTheServer() {
        val long = SyntheticTrack(tag = 3, frames = 48_000L * 300)
        val harness = PcmHarness(long)
        harness.engine.start(long.pcm)
        harness.playUntil { harness.sink.writtenFrames >= 48_000 }
        // Five minutes of float audio is far more than the bytes credited so far.
        harness.engine.seek(long.frames - 48_000)
        harness.playToEnd()

        assertEquals(listOf(0L, long.frames - 48_000), harness.sent<PcmClientControl.Open>().map { it.startFrame })
        assertEquals(Run(3, long.frames - 48_000, 48_000), harness.sink.runs().last())
    }
}
