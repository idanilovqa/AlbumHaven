package org.albumhaven.shell.updates

import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.nio.file.LinkOption

/** How many files beside the expected one are read at most. */
internal const val MAX_OTHER_FILES = 8

/**
 * Copies [manifest]'s APK from [folder], the app's own downloads folder, to [target] and returns the size
 * and SHA-256 of what was copied.
 *
 * `DownloadManager` can start one download twice when it reschedules its own job; the second start finds
 * [name] taken and finishes under another name, leaving [name] incomplete. So when [name] is not the
 * manifest's APK, the folder's other files are tried, and only one with its size and hash is taken. With
 * none, the answer is [name]'s own size and hash, or -1 when it could not be read, and [target] is gone.
 */
internal fun takeDownloadedApk(folder: File, name: String, manifest: UpdateManifest, target: File, maxBytes: Long): Pair<Long, String> {
    val wanted = manifest.apkSize to manifest.sha256
    val expected = copied(File(folder, name), target, maxBytes)
    if (expected == wanted) return expected
    val others = folder.listFiles().orEmpty()
        .filter { it.name != name && it.length() == manifest.apkSize && it.isRegular() }
        .sortedBy { it.name }
        .take(MAX_OTHER_FILES)
    if (others.any { copied(it, target, maxBytes) == wanted }) return wanted
    target.delete()
    return expected
}

/** A file itself: not a folder, and not a link to a file elsewhere. */
private fun File.isRegular() = Files.isRegularFile(toPath(), LinkOption.NOFOLLOW_LINKS)

private fun copied(from: File, target: File, maxBytes: Long): Pair<Long, String> = try {
    target.parentFile?.mkdirs()
    if (from.isRegular()) {
        from.inputStream().use { input -> target.outputStream().use { output -> copyHashing(input, output, maxBytes + 1) } }
    } else {
        -1L to ""
    }
} catch (_: IOException) {
    -1L to ""
}
