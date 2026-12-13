package org.albumhaven.shell.playback

/**
 * The documents that hear playback events, used on the main thread. The newest attached one hears
 * them; a document that detaches removes only its own listener. Android can create the next
 * Activity before it destroys the one it replaces (a relaunch after an update), and the old one's
 * cleanup must not leave the new page without events.
 */
class DocumentListeners<E> {
    private val listeners = ArrayList<(E) -> Unit>()

    fun attach(listener: (E) -> Unit) {
        listeners.remove(listener)
        listeners += listener
    }

    fun detach(listener: (E) -> Unit) {
        listeners.remove(listener)
    }

    fun emit(event: E) {
        listeners.lastOrNull()?.invoke(event)
    }
}
