package org.albumhaven.shell

import android.app.Activity
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Rect
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.PixelCopy
import android.view.View
import java.io.File
import java.util.Properties
import java.util.concurrent.Executor
import java.util.concurrent.RejectedExecutionException

/**
 * A picture of the page as the user left it. A return shows it until the page draws again, with taps
 * passing to the page; and it stands instead of the Connecting screen while that same page loads
 * again after Android ended the app or its renderer in the background. A full restart opens Home,
 * which never shows it. Kept in the app's private cache.
 */
internal class LastScreen(private val directory: File, private val io: Executor) {
    private val image get() = File(directory, "last-screen.jpg")
    private val about get() = File(directory, "last-screen.properties")
    private val main = Handler(Looper.getMainLooper())

    /**
     * The picture just copied, until its file is written. A return within a second of leaving came
     * back before the file was (it waits behind other saves on [io]) and found no picture: the black
     * canvas showed (owner, 2026-12-19). Main thread only.
     */
    private var unsaved: Taken? = null

    private class Taken(val origin: String, val url: String, val orientation: Int, val bitmap: Bitmap)

    /** Copies what [view] shows now; saving runs on [io]. */
    fun capture(activity: Activity, view: View, origin: String, url: String) {
        if (view.width == 0 || view.height == 0 || !view.isShown) return
        val at = IntArray(2).also(view::getLocationInWindow)
        val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        val orientation = activity.resources.configuration.orientation
        val area = Rect(at[0], at[1], at[0] + view.width, at[1] + view.height)
        // A window whose surface is already gone, as when another app's screen covers it, has nothing to copy.
        try {
            request(activity, area, bitmap, origin, url, orientation)
        } catch (_: IllegalArgumentException) {
            bitmap.recycle()
        }
    }

    private fun request(activity: Activity, area: Rect, bitmap: Bitmap, origin: String, url: String, orientation: Int) {
        PixelCopy.request(activity.window, area, bitmap, { result ->
            if (result != PixelCopy.SUCCESS) {
                Log.i(TAG, "No picture of the page: copy result $result")
                return@request bitmap.recycle()
            }
            val taken = Taken(origin, url, orientation, bitmap).also { unsaved = it }
            try {
                io.execute {
                    save(bitmap, Properties().apply {
                        setProperty(ORIGIN, origin)
                        setProperty(URL, url)
                        setProperty(ORIENTATION, orientation.toString())
                    })
                    main.post { if (unsaved === taken) unsaved = null }
                }
            } catch (_: RejectedExecutionException) {
                // Shutting down: the picture stays in memory only.
            }
        }, main)
    }

    /** Signed out: the picture of the account's last page goes. */
    fun clear() {
        unsaved = null
        try {
            io.execute {
                about.delete()
                image.delete()
            }
        } catch (_: RejectedExecutionException) {
            // Shutting down: the next start finds it, and its page never matches a signed-out one.
        }
    }

    /** The picture of exactly [url] on [origin] in this [orientation], or null. */
    fun load(origin: String, url: String, orientation: Int): Bitmap? {
        unsaved?.let { taken ->
            val matches = taken.origin == origin && taken.url == url && taken.orientation == orientation
            return if (matches) taken.bitmap else null
        }
        return loadSaved(origin, url, orientation)
    }

    private fun loadSaved(origin: String, url: String, orientation: Int): Bitmap? = try {
        val saved = Properties().apply { about.inputStream().use(::load) }
        val matches = saved.getProperty(ORIGIN) == origin && saved.getProperty(URL) == url &&
            saved.getProperty(ORIENTATION) == orientation.toString()
        if (matches) BitmapFactory.decodeFile(image.path) else null
    } catch (_: java.io.IOException) {
        Log.i(TAG, "No saved picture of the page")
        null
    }

    /** Never recycles [bitmap]: it may already show as the page as left. */
    private fun save(bitmap: Bitmap, saved: Properties) {
        try {
            // The description goes last, so a half-written picture is never taken for this page.
            about.delete()
            val written = File(directory, "last-screen.jpg.tmp")
            written.outputStream().use { bitmap.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, it) }
            if (!written.renameTo(image)) return
            about.outputStream().use { saved.store(it, null) }
        } catch (_: java.io.IOException) {
            // No picture: the Connecting screen shows instead.
        }
    }

    private companion object {
        const val ORIGIN = "origin"
        const val URL = "url"
        const val ORIENTATION = "orientation"
        const val JPEG_QUALITY = 85
        const val TAG = "AlbumHavenLastScreen"
    }
}
