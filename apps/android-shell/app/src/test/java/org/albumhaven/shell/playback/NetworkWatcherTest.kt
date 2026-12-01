package org.albumhaven.shell.playback

import org.junit.Assert.assertEquals
import org.junit.Test

class NetworkWatcherTest {
    private class FakeSource : DefaultNetworkSource {
        var registered = 0
        var closed = 0
        var listener: ((Any?, Boolean) -> Unit)? = null

        override fun register(onChange: (network: Any?, validated: Boolean) -> Unit): AutoCloseable {
            registered += 1
            listener = onChange
            return AutoCloseable {
                closed += 1
                listener = null
            }
        }
    }

    private val source = FakeSource()
    private var usable = 0
    private val watcher = NetworkWatcher(source) { usable += 1 }

    /** Android 3 (owner answers, 2026-11-30): listened to only while play is wanted, so a paused or gave-up player keeps no callback. */
    @Test
    fun itListensOnlyWhilePlayIsWanted() {
        watcher.follow(NativePlaybackState.LOADING)
        watcher.follow(NativePlaybackState.PLAYING)
        watcher.follow(NativePlaybackState.BUFFERING)
        assertEquals(1, source.registered)

        for (stopped in listOf(NativePlaybackState.PAUSED, NativePlaybackState.IDLE, NativePlaybackState.ENDED, NativePlaybackState.ERROR)) {
            watcher.follow(NativePlaybackState.PLAYING)
            watcher.follow(stopped)
            assertEquals("$stopped lets go", source.registered, source.closed)
        }
        watcher.follow(NativePlaybackState.PLAYING)
        watcher.stop()
        assertEquals(source.registered, source.closed)
    }

    @Test
    fun onlyANewlyValidatedNetworkCounts() {
        watcher.follow(NativePlaybackState.BUFFERING)
        val wifi = Any()
        val mobile = Any()
        val report = checkNotNull(source.listener)
        report(wifi, false)
        assertEquals("connected but not validated", 0, usable)
        report(wifi, true)
        report(wifi, true)
        assertEquals("a repeated change of one network counts once", 1, usable)
        report(mobile, true)
        assertEquals(2, usable)
        report(null, false)
        report(mobile, true)
        assertEquals("back after a loss counts again", 3, usable)

        watcher.follow(NativePlaybackState.PAUSED)
        watcher.follow(NativePlaybackState.BUFFERING)
        checkNotNull(source.listener)(mobile, true)
        assertEquals("a new registration starts over", 4, usable)
    }
}
