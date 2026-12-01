package org.albumhaven.shell.playback

import org.json.JSONException
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.nio.file.Files
import java.nio.file.StandardCopyOption

/**
 * One listen kept on the device until the server has it: the exact `/playback/session/complete`
 * body the live write sends (never with claim credentials), the [owner] token known when it was
 * written, and the track's [resumeToken], which unlike the payload's playback reference never expires.
 */
data class ListenRecord(
    /** `device_id:session_id`: a newer checkpoint of the same listen replaces the older one. */
    val key: String,
    val owner: String,
    val startedAtUnix: Long,
    val sequence: Long,
    val resumeToken: String?,
    val payload: JSONObject,
    /** The server refused it for good; it is kept, but never replayed automatically. */
    val failed: Boolean = false,
)

/** Named text entries that are either written whole or not at all. */
interface ListenOutboxStorage {
    /** Every entry completely written; a write a crash interrupted is never among them. */
    fun readAll(): Map<String, String>
    fun write(name: String, text: String)
    fun delete(name: String)
}

/**
 * One JSON file per entry in app-private storage (the no-backup directory on Android), written to
 * a temp file and renamed over the old one, so process death or a reboot mid-write leaves either
 * the old entry or the new one. Temp files such a crash leaves are deleted at the next read.
 */
class FileListenOutboxStorage(private val directory: File) : ListenOutboxStorage {
    override fun readAll(): Map<String, String> {
        val files = directory.listFiles() ?: return emptyMap()
        files.filter { it.name.endsWith(TEMP) }.forEach { it.delete() }
        return files.filter { it.isFile && it.name.endsWith(ENTRY) }.mapNotNull { file ->
            try {
                file.name.removeSuffix(ENTRY) to file.readText()
            } catch (_: IOException) {
                null
            }
        }.toMap()
    }

    override fun write(name: String, text: String) {
        directory.mkdirs()
        val target = File(directory, name + ENTRY)
        val temp = File(directory, name + ENTRY + TEMP)
        FileOutputStream(temp).use { stream ->
            stream.write(text.toByteArray(Charsets.UTF_8))
            // On disk before it replaces anything, so a reboot cannot leave an empty entry.
            stream.fd.sync()
        }
        Files.move(temp.toPath(), target.toPath(), StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING)
    }

    override fun delete(name: String) {
        File(directory, name + ENTRY).delete()
    }

    private companion object {
        const val ENTRY = ".json"
        const val TEMP = ".tmp"
    }
}

/**
 * The listen outbox: completions the native player heard, kept until the server accepts them, so
 * an outage, process death or a lapsed claim never loses a listen. It also keeps the latest
 * `listenOwner` each origin answered, which stamps new records and decides which records may be
 * replayed. Records have no size limit or expiry: another account's wait until it is seen again.
 * Shared by the current and a retiring controller, so every method is synchronized.
 */
class ListenOutbox(private val storage: ListenOutboxStorage) {
    private val records = LinkedHashMap<String, ListenRecord>()
    private val owners = mutableMapOf<String, String>()
    private var loaded = false

    /** Changes with every kept, removed or failed record and every new owner, so readers can cache. */
    @Volatile
    var revision = 0L
        private set

    /**
     * Reads the kept entries on first use, never at construction: the service builds the outbox on
     * the main thread, while every use runs on the playback, listen or network threads.
     */
    private fun load() {
        if (loaded) return
        loaded = true
        storage.readAll().forEach { (name, text) ->
            try {
                if (name == OWNERS) {
                    val json = JSONObject(text)
                    json.keys().forEach { origin -> (json.opt(origin) as? String)?.let { owners[origin] = it } }
                } else if (name.startsWith(RECORD)) {
                    decode(JSONObject(text))?.takeIf { name == fileName(it.key) }?.let { records[it.key] = it }
                }
            } catch (_: JSONException) {
                // An entry that does not parse is left as it is, never replayed.
            }
        }
    }

    @Synchronized
    fun knownOwner(origin: String): String? {
        load()
        return owners[origin]
    }

    @Synchronized
    fun ownerSeen(origin: String, owner: String) {
        load()
        if (owners[origin] == owner) return
        owners[origin] = owner
        revision += 1
        persist(OWNERS, JSONObject(owners as Map<*, *>).toString())
    }

    @Synchronized
    fun records(): List<ListenRecord> {
        load()
        return records.values.toList()
    }

    /** Keeps [body] unless a newer checkpoint of the same listen is already kept. */
    @Synchronized
    fun keep(body: JSONObject, resumeToken: String?, owner: String) {
        load()
        val device = body.optString("device_id")
        val session = body.optString("session_id")
        val sequence = body.opt("sequence") as? Number ?: return
        if (!IDENTITY.matches(device) || !IDENTITY.matches(session)) return
        val key = "$device:$session"
        if ((records[key]?.sequence ?: Long.MIN_VALUE) >= sequence.toLong()) return
        val payload = JSONObject(body.toString()).apply {
            CLAIM_FIELDS.forEach(::remove)
        }
        val record = ListenRecord(key, owner, body.optLong("started_at_unix"), sequence.toLong(), resumeToken, payload)
        records[key] = record
        revision += 1
        persist(fileName(key), encode(record))
    }

    /** The server accepted [sequence] of [key]: its record goes, unless a newer checkpoint was kept meanwhile. */
    @Synchronized
    fun accepted(key: String, sequence: Long) {
        load()
        val record = records[key] ?: return
        if (record.sequence > sequence) return
        records.remove(key)
        revision += 1
        try {
            storage.delete(fileName(key))
        } catch (_: IOException) {
            // Replayed again later; the server takes the same sequence once.
        }
    }

    /** [accepted] for a live completion's [body]. */
    fun accepted(body: JSONObject) {
        val sequence = body.opt("sequence") as? Number ?: return
        accepted("${body.optString("device_id")}:${body.optString("session_id")}", sequence.toLong())
    }

    /** The server refused [sequence] of [key] for good; a newer checkpoint kept since is still replayed. */
    @Synchronized
    fun markFailed(key: String, sequence: Long) {
        load()
        val record = records[key]?.takeIf { it.sequence == sequence } ?: return
        val failed = record.copy(failed = true)
        records[key] = failed
        revision += 1
        persist(fileName(key), encode(failed))
    }

    /** A full disk keeps the record in memory, so it is still replayed while the process lives. */
    private fun persist(name: String, text: String) {
        try {
            storage.write(name, text)
        } catch (_: IOException) {
        }
    }

    private fun encode(record: ListenRecord) = JSONObject()
        .put("version", VERSION)
        .put("key", record.key)
        .put("owner", record.owner)
        .put("startedAtUnix", record.startedAtUnix)
        .put("sequence", record.sequence)
        .put("resumeToken", record.resumeToken ?: JSONObject.NULL)
        .put("failed", record.failed)
        .put("payload", record.payload)
        .toString()

    private fun decode(json: JSONObject): ListenRecord? {
        if (json.opt("version") != VERSION) return null
        val key = json.opt("key") as? String ?: return null
        val payload = json.opt("payload") as? JSONObject ?: return null
        if ("${payload.optString("device_id")}:${payload.optString("session_id")}" != key) return null
        return ListenRecord(
            key = key,
            owner = json.opt("owner") as? String ?: return null,
            startedAtUnix = (json.opt("startedAtUnix") as? Number)?.toLong() ?: return null,
            sequence = (json.opt("sequence") as? Number)?.toLong() ?: return null,
            resumeToken = (json.opt("resumeToken") as? String)?.takeIf(QueueItem::isResumeToken),
            payload = payload,
            failed = json.opt("failed") == true,
        )
    }

    /** The key's parts are checked identities, so the name cannot leave the directory. */
    private fun fileName(key: String) = RECORD + key.replace(':', '.')

    private companion object {
        const val VERSION = 1
        const val OWNERS = "owners"
        const val RECORD = "r-"
        val IDENTITY = Regex("^[A-Za-z0-9-]{1,64}$")
        val CLAIM_FIELDS = listOf("clientId", "claimToken")
    }
}
