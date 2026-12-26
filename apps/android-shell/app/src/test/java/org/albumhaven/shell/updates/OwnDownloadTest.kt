package org.albumhaven.shell.updates

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class OwnDownloadTest {
    private val store = object : DownloadIdStore {
        override var downloadId: Long? = null
    }

    /** `DownloadManager`'s requests: whether each is an update. They outlive the app's process. */
    private val requests = mutableMapOf<Long, Boolean>()
    private val asked = mutableListOf<Long>()

    /** The app's process started: only [store] and [requests] are left from the last one. */
    private fun started() = OwnDownload(
        store,
        isUpdate = { id -> asked += id; requests[id] == true },
        remove = { id -> requests -= id },
    )

    private fun OwnDownload.enqueue(id: Long) {
        removeLeftover()
        requests[id] = true
        enqueued(id)
    }

    @Test
    fun `a download left by an ended process is removed at the next start`() {
        started().enqueue(7)
        started().removeLeftover()
        assertEquals(emptyMap<Long, Boolean>(), requests)
        assertNull(store.downloadId)
    }

    @Test
    fun `the app never has two downloads of its own`() {
        started().enqueue(7)
        started().enqueue(8)
        assertEquals(setOf(8L), requests.keys)
        assertEquals(8L, store.downloadId)
    }

    @Test
    fun `a request the app does not know is not touched`() {
        requests[5] = true
        val own = started()
        own.removeLeftover()
        own.enqueue(7)
        started().removeLeftover()
        assertEquals(setOf(5L), requests.keys)
        assertEquals(listOf(7L), asked)
    }

    @Test
    fun `a saved id that now belongs to another download removes nothing`() {
        started().enqueue(7)
        requests[7] = false
        started().removeLeftover()
        assertEquals(setOf(7L), requests.keys)
        assertNull(store.downloadId)
    }

    @Test
    fun `an id is forgotten once its request is gone`() {
        started().enqueue(7)
        requests.clear()
        started().removeLeftover()
        assertNull(store.downloadId)
    }
}
