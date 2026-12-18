package org.albumhaven.shell.playback

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SessionMappingTest {
    private val origin = "https://sandbox2.albumhaven.org"
    private val items = listOf(
        QueueItem("ref-a", "Signal A", "Android Acceptance", "Playback Ownership", "/static/cover-a.jpg", 180_000, listenKey = "lk-a"),
        QueueItem("ref-b", "Signal B", "Android Acceptance", "Playback Ownership", null, 120_000, listenKey = "lk-b"),
        QueueItem("ref-c", "Signal C", "Android Acceptance", "Playback Ownership", null, 0, listenKey = "lk-c"),
    )

    private fun snapshot(state: NativePlaybackState, index: Int? = 1, revision: Long = 4, positionMs: Long = 2_500) =
        NativePlaybackSnapshot(TEST_CLIENT_ID, state, revision, index, positionMs, 120_000, items = items)

    /**
     * The notification and the lock screen name the artist as the web's card does; the tag stays the
     * identity that claims and listens report.
     */
    @Test
    fun theCardLineNamesTheShownArtistWhileClaimsAndListensKeepTheTag() {
        val shown = items[1].copy(displayArtist = "Quillmere Duo")
        val view = SessionMapping.view(snapshot(NativePlaybackState.PLAYING).copy(items = listOf(items[0], shown, items[2])), origin)
        assertEquals("Quillmere Duo · Playback Ownership", view.items[1].artist)
        assertEquals("Android Acceptance · Playback Ownership", view.items[0].artist)
        assertEquals("Android Acceptance", shown.claimTrack().artist)
        assertEquals("Android Acceptance", shown.listenTrack().artist)

        val restored = RestorableItem("Signal B", "Android Acceptance", "Playback Ownership", null, 120_000, "2", "lk-b", 0, "rt1.b", displayArtist = "Quillmere Duo")
        val queue = RestorableQueue(origin, TEST_CLIENT_ID, 4, 0, 0, listOf(restored))
        assertEquals("Quillmere Duo · Playback Ownership", SessionMapping.restoredView(queue).items[0].artist)
    }

    @Test
    fun nativeStatesMapToMedia3StatesAndPlayWhenReady() {
        val expected = mapOf(
            NativePlaybackState.LOADING to (SessionPlaybackState.BUFFERING to true),
            NativePlaybackState.BUFFERING to (SessionPlaybackState.BUFFERING to true),
            NativePlaybackState.PLAYING to (SessionPlaybackState.READY to true),
            NativePlaybackState.PAUSED to (SessionPlaybackState.READY to false),
            NativePlaybackState.ENDED to (SessionPlaybackState.ENDED to false),
            NativePlaybackState.IDLE to (SessionPlaybackState.IDLE to false),
            NativePlaybackState.ERROR to (SessionPlaybackState.IDLE to false),
        )
        expected.forEach { (state, mapped) ->
            val view = SessionMapping.view(snapshot(state), origin)
            assertEquals(state.name, mapped, view.state to view.playWhenReady)
            assertEquals(state.name, state == NativePlaybackState.PLAYING, view.playing)
            assertEquals(state.name, state == NativePlaybackState.ERROR, view.failed)
        }
    }

    /**
     * Android 3 (owner answers 1 and 2, 2026-11-30): waiting for the server shows as buffering, play
     * wanted and a still position, and giving up as paused; the card's line names the wait.
     */
    @Test
    fun aWaitForTheServerBuffersWithAStillPositionAndGivingUpPausesBothNamedOnTheCard() {
        val waiting = SessionMapping.view(snapshot(NativePlaybackState.BUFFERING).copy(offline = OfflinePhase.WAITING), origin)
        assertEquals(SessionPlaybackState.BUFFERING, waiting.state)
        assertTrue(waiting.playWhenReady)
        assertFalse("the bar holds still", waiting.playing)
        assertEquals("Waiting for connection", SessionMapping.withNotice(waiting, "Waiting for connection").items[1].artist)

        val gaveUp = SessionMapping.view(snapshot(NativePlaybackState.PAUSED).copy(offline = OfflinePhase.GAVE_UP), origin)
        assertEquals(SessionPlaybackState.READY, gaveUp.state)
        assertFalse(gaveUp.playWhenReady)
        assertFalse(gaveUp.failed)
        val noticed = SessionMapping.withNotice(gaveUp, "Paused – no connection")
        assertEquals("Paused – no connection", noticed.items[1].artist)
        assertEquals("only the current item", "Android Acceptance · Playback Ownership", noticed.items[0].artist)
    }

    @Test
    fun theQueueBecomesAPlaylistWithAbsoluteSameOriginArtworkAndNoReferences() {
        val view = SessionMapping.view(snapshot(NativePlaybackState.PLAYING), origin)
        assertEquals(listOf("4:0", "4:1", "4:2"), view.items.map { it.uid })
        assertEquals(1, view.currentIndex)
        assertEquals(2_500, view.positionMs)
        assertEquals("$origin/static/cover-a.jpg", view.items[0].artworkUri)
        assertNull(view.items[1].artworkUri)
        assertEquals(
            Triple("Signal B", "Android Acceptance · Playback Ownership", "Playback Ownership"),
            view.items[1].let { Triple(it.title, it.artist, it.album) },
        )
        assertFalse(view.items.toString().contains("ref-"))
    }

    @Test
    fun theCardLineJoinsTheAlbumToTheArtistUnlessItAddsNothing() {
        assertEquals("Artist · Album", mediaCardArtistLine("Artist", "Album"))
        assertEquals("Artist", mediaCardArtistLine("Artist", ""))
        assertEquals("Artist", mediaCardArtistLine("Artist", "  "))
        assertEquals("Same", mediaCardArtistLine("Same", "same"))
        assertEquals("Album", mediaCardArtistLine("", "Album"))
        assertEquals("Artist · Album · 1999", mediaCardArtistLine("Artist", "Album", "1999"))
        assertEquals("Same · 1999", mediaCardArtistLine("Same", "same", "1999"))
    }

    @Test
    fun controlsFollowThePositionInTheQueue() {
        val all = SystemControl.entries.toSet()
        assertEquals(all, SessionMapping.view(snapshot(NativePlaybackState.PLAYING), origin).controls)
        assertEquals(
            all - SystemControl.PREVIOUS_ITEM,
            SessionMapping.view(snapshot(NativePlaybackState.PAUSED, index = 0), origin).controls,
        )
        // An item of unknown length cannot be scrubbed and the last item has no next.
        assertEquals(
            setOf(SystemControl.PLAY_PAUSE, SystemControl.STOP, SystemControl.PREVIOUS_ITEM),
            SessionMapping.view(snapshot(NativePlaybackState.PLAYING, index = 2), origin).controls,
        )
        assertEquals(emptySet<SystemControl>(), SessionMapping.view(snapshot(NativePlaybackState.IDLE), origin).controls)
    }

    @Test
    fun previousAndNextStopAtTheEndsOfTheItemsAlbum() {
        val albums = items.mapIndexed { position, item -> item.copy(queueGroup = if (position < 2) 0 else 1) }
        fun controls(index: Int) = SessionMapping.view(
            NativePlaybackSnapshot(TEST_CLIENT_ID, NativePlaybackState.PLAYING, 4, index, 0, 120_000, items = albums),
            origin,
        ).controls.filter { it == SystemControl.PREVIOUS_ITEM || it == SystemControl.NEXT_ITEM }.toSet()

        assertEquals(setOf(SystemControl.NEXT_ITEM), controls(0))
        assertEquals(setOf(SystemControl.PREVIOUS_ITEM), controls(1))
        assertEquals(emptySet<SystemControl>(), controls(2))
    }

    @Test
    fun noQueueIsAnEmptyIdlePlayer() {
        val view = SessionMapping.view(
            NativePlaybackSnapshot(TEST_CLIENT_ID, NativePlaybackState.IDLE, 0, null, 0, 0),
            origin,
        )
        assertTrue(view.items.isEmpty())
        assertEquals(SessionPlaybackState.IDLE, view.state)
        assertTrue(view.controls.isEmpty())
    }

    @Test
    fun aRestoredQueueWithoutResumeTokensIsShownIdleWithoutControls() {
        val restored = RestorableQueue(
            origin, TEST_CLIENT_ID, 7, 1, 30_000,
            listOf(RestorableItem("Signal A", "A", "B", "/static/a.jpg", 1_000), RestorableItem("Signal B", "A", "B", null, 2_000)),
        )
        val view = SessionMapping.restoredView(restored)
        assertTrue(view.restored)
        // Idle, so Media3 posts no title-less boot-time notification and answers System UI's resumption browse in full.
        assertEquals(SessionPlaybackState.IDLE, view.state)
        assertFalse(view.playWhenReady)
        assertTrue(view.controls.isEmpty())
        assertEquals(1, view.currentIndex)
        assertEquals(30_000, view.positionMs)
        assertEquals("$origin/static/a.jpg", view.items[0].artworkUri)
    }

    @Test
    fun aResumableRestoredQueueOffersPlayAndSkipsInsideItsAlbumAndShowsResumingAndFailure() {
        fun item(title: String, group: Int, token: String?) =
            RestorableItem(title, "A", "B", null, 1_000, listenKey = "lk-$title", queueGroup = group, resumeToken = token)
        val restored = RestorableQueue(
            origin, TEST_CLIENT_ID, 7, 1, 30_000,
            listOf(item("a", 0, "rt-a"), item("b", 0, "rt-b"), item("c", 1, "rt-c")),
        )
        val view = SessionMapping.restoredView(restored)
        assertEquals(setOf(SystemControl.PLAY_PAUSE, SystemControl.PREVIOUS_ITEM), view.controls)
        val resuming = SessionMapping.restoredView(restored, resuming = true)
        assertEquals(SessionPlaybackState.BUFFERING to true, resuming.state to resuming.playWhenReady)
        // Media3's SimpleBasePlayer refuses a player error outside STATE_IDLE: a paused, failed view
        // threw in getState(), so the session never showed the failure and never entered the foreground.
        val failed = SessionMapping.restoredView(restored, failed = true)
        assertEquals(SessionPlaybackState.IDLE to false, failed.state to failed.playWhenReady)
        assertTrue(failed.failed)
        assertEquals(view.controls, failed.controls)
        val noticed = SessionMapping.withNotice(view, "Sign in")
        assertEquals(listOf("A · B", "Sign in", "A · B"), noticed.items.map { it.artist })
        assertEquals(view, SessionMapping.withNotice(view, null))
        assertTrue(SessionMapping.restoredView(restored.copy(items = listOf(item("a", 0, "rt-a"), item("b", 0, null)))).controls.isEmpty())
    }

    @Test
    fun requestsBecomeRevisionedControllerCommands() {
        val playing = snapshot(NativePlaybackState.PLAYING)
        val paused = snapshot(NativePlaybackState.PAUSED)
        assertEquals(SystemAction.Pause, SessionMapping.route(SystemRequest.SetPlayWhenReady(false), playing))
        assertNull(SessionMapping.route(SystemRequest.SetPlayWhenReady(true), playing))
        assertEquals(SystemAction.Play(4), SessionMapping.route(SystemRequest.SetPlayWhenReady(true), paused))
        assertEquals(
            SystemAction.Play(4),
            SessionMapping.route(SystemRequest.SetPlayWhenReady(true), snapshot(NativePlaybackState.ERROR)),
        )
        assertNull(SessionMapping.route(SystemRequest.SetPlayWhenReady(false), paused))
        // Media3 convention: an ended queue waits for a seek or a new queue.
        assertNull(SessionMapping.route(SystemRequest.SetPlayWhenReady(true), snapshot(NativePlaybackState.ENDED)))

        assertEquals(SystemAction.Seek(4, 9_000), SessionMapping.route(SystemRequest.Seek(1, 9_000), playing))
        assertEquals(SystemAction.Seek(4, 0), SessionMapping.route(SystemRequest.Seek(1, -5), playing))
        assertEquals(SystemAction.Next(4), SessionMapping.route(SystemRequest.Seek(2, 0), playing))
        assertEquals(SystemAction.Previous(4), SessionMapping.route(SystemRequest.Seek(0, 0), playing))
        assertNull(SessionMapping.route(SystemRequest.Seek(3, 0), snapshot(NativePlaybackState.PLAYING, index = 0)))
        // A second press resolved against Media3's pending item before the snapshot followed the first.
        assertEquals(SystemAction.Next(4), SessionMapping.route(SystemRequest.Seek(2, 0), snapshot(NativePlaybackState.PLAYING, index = 0)))
        assertEquals(SystemAction.Previous(4), SessionMapping.route(SystemRequest.Seek(0, 0), snapshot(NativePlaybackState.PLAYING, index = 2)))
        assertEquals(SystemAction.Stop, SessionMapping.route(SystemRequest.Stop, playing))
    }

    @Test
    fun nothingRoutesWithoutAnAppliedQueue() {
        val none = NativePlaybackSnapshot(TEST_CLIENT_ID, NativePlaybackState.IDLE, 0, null, 0, 0)
        assertNull(SessionMapping.route(SystemRequest.SetPlayWhenReady(true), none))
        assertNull(SessionMapping.route(SystemRequest.Stop, none))
    }

    @Test
    fun onlyAPositionThePlaybackClockCannotExplainIsADiscontinuity() {
        assertFalse(SessionMapping.jumped(10_000, 1_000, wasPlaying = true, positionMs = 10_250, nowMs = 1_250))
        assertFalse(SessionMapping.jumped(10_000, 1_000, wasPlaying = false, positionMs = 10_000, nowMs = 9_000))
        assertTrue(SessionMapping.jumped(10_000, 1_000, wasPlaying = true, positionMs = 60_000, nowMs = 1_250))
        assertTrue(SessionMapping.jumped(10_000, 1_000, wasPlaying = false, positionMs = 0, nowMs = 1_250))
    }
    // The paused card's rule (keepsPausedCard) reads Media3's READY and not playWhenReady: a paused native player is that.
    @Test
    fun aPausedNativePlayerIsReadyAndNotPlayWhenReady() {
        val paused = SessionMapping.view(snapshot(NativePlaybackState.PAUSED), origin)
        assertEquals(SessionPlaybackState.READY, paused.state)
        assertFalse(paused.playWhenReady)
    }
}
