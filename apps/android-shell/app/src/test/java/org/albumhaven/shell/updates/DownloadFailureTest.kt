package org.albumhaven.shell.updates

import android.app.DownloadManager
import org.junit.Assert.assertEquals
import org.junit.Test

class DownloadFailureTest {
    @Test
    fun `a connection that failed or broke off mid-download is the server unreachable`() {
        assertEquals(DownloadResult.Denied(AccessFailure.SERVER_UNREACHABLE), downloadFailure(DownloadManager.ERROR_HTTP_DATA_ERROR))
    }

    @Test
    fun `a full phone is named`() {
        assertEquals(DownloadResult.NoSpace, downloadFailure(DownloadManager.ERROR_INSUFFICIENT_SPACE))
    }

    @Test
    fun `a file that could not be written, or an error the server answered with, is a plain failure`() {
        for (reason in listOf(
            DownloadManager.ERROR_FILE_ERROR, DownloadManager.ERROR_DEVICE_NOT_FOUND, DownloadManager.ERROR_UNHANDLED_HTTP_CODE,
            DownloadManager.ERROR_TOO_MANY_REDIRECTS, DownloadManager.ERROR_CANNOT_RESUME, DownloadManager.ERROR_UNKNOWN, 503,
        )) {
            assertEquals("reason $reason", DownloadResult.Failed, downloadFailure(reason))
        }
    }
}
