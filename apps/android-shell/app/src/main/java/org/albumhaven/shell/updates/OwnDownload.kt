package org.albumhaven.shell.updates

/** The updater's `DownloadManager` request, kept across process death. */
internal interface DownloadIdStore {
    var downloadId: Long?
}

/**
 * Keeps the updater to one `DownloadManager` request. `DownloadManager` goes on with a request after
 * Android ended the app, so its ID is saved, and what is left of it is removed when the app starts and
 * before another is enqueued.
 */
internal class OwnDownload(
    private val store: DownloadIdStore,
    /** Whether the request with this ID is there and downloads an APK; the app's other downloads never do. */
    private val isUpdate: (Long) -> Boolean,
    private val remove: (Long) -> Unit,
) {
    fun enqueued(id: Long) {
        store.downloadId = id
    }

    /** `DownloadManager` can give an ID out again once its own data was cleared, so the request is checked first. */
    fun removeLeftover() {
        val id = store.downloadId ?: return
        if (isUpdate(id)) remove(id)
        store.downloadId = null
    }
}
