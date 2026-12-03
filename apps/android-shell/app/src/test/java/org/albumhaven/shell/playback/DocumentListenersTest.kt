package org.albumhaven.shell.playback

import org.junit.Assert.assertEquals
import org.junit.Test

class DocumentListenersTest {
    private val heard = mutableListOf<String>()
    private val listeners = DocumentListeners<String>()
    private val oldPage: (String) -> Unit = { heard += "old $it" }
    private val newPage: (String) -> Unit = { heard += "new $it" }

    // Owner report, 2026-12-02 (stable 14): after the 13 to 14 update, One UI's relaunch created the
    // next Activity before it destroyed the old one. The old one's cleanup cleared the only listener,
    // so the visible page heard no playback event: its row sat at 0:00, the mini player kept the song
    // shown before, and Android's advance was never followed.
    @Test
    fun theReplacedActivitysCleanupLeavesTheNewPageHearingEvents() {
        listeners.attach(oldPage)
        listeners.attach(newPage)
        listeners.detach(oldPage)

        listeners.emit("playing")
        listeners.emit("advance")
        assertEquals(listOf("new playing", "new advance"), heard)
    }

    @Test
    fun anOldActivityThatConnectsLateHearsEventsOnlyUntilItIsDestroyed() {
        listeners.attach(newPage)
        listeners.attach(oldPage)
        listeners.emit("loading")
        listeners.detach(oldPage)
        listeners.emit("playing")

        assertEquals(listOf("old loading", "new playing"), heard)
    }

    @Test
    fun aDetachedLastDocumentLeavesEventsUnheard() {
        listeners.attach(newPage)
        listeners.attach(newPage)
        listeners.detach(newPage)
        listeners.emit("playing")

        assertEquals(emptyList<String>(), heard)
    }
}
