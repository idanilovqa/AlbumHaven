package org.albumhaven.shell.playback

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

/** Keeps entries in memory, as the outbox's directory would on disk. */
class MemoryOutboxStorage : ListenOutboxStorage {
    val entries = linkedMapOf<String, String>()
    override fun readAll(): Map<String, String> = LinkedHashMap(entries)
    override fun write(name: String, text: String) {
        entries[name] = text
    }
    override fun delete(name: String) {
        entries.remove(name)
    }
}

/** A completion body as [ListenSessions] builds it. */
fun completionBody(session: String, sequence: Long, startedAtUnix: Long = 1_793_613_600, ref: String = "ref-a.sig"): JSONObject =
    JSONObject()
        .put("measurement_version", ListenSessions.MEASUREMENT_VERSION)
        .put("device_id", TEST_DEVICE_ID)
        .put("session_id", session)
        .put("sequence", sequence)
        .put("finalized", true)
        .put("playbackRef", ref)
        .put("started_at_unix", startedAtUnix)
        .put("completion_reason", "paused")

class ListenOutboxTest {
    @get:Rule val folder = TemporaryFolder()

    private val sessionA = "00000000-0000-4000-8000-000000000001"
    private val sessionB = "00000000-0000-4000-8000-000000000002"
    private val origin = "https://music.example.test"

    private fun directory() = File(folder.root, "listen-outbox")

    @Test
    fun buildingTheOutboxReadsNothingUntilItsFirstUse() {
        var reads = 0
        val storage = object : ListenOutboxStorage by MemoryOutboxStorage() {
            override fun readAll(): Map<String, String> {
                reads += 1
                return emptyMap()
            }
        }
        val outbox = ListenOutbox(storage)
        assertEquals("the service builds it on the main thread", 0, reads)
        outbox.records()
        outbox.knownOwner(origin)
        assertEquals(1, reads)
    }

    @Test
    fun recordsAndTheKnownOwnerSurviveARestart() {
        val first = ListenOutbox(FileListenOutboxStorage(directory()))
        first.ownerSeen(origin, "owner-1")
        first.keep(completionBody(sessionA, 2), "rt1.a", "owner-1")
        first.keep(completionBody(sessionB, 1, startedAtUnix = 1_793_613_000), null, "owner-1")

        val restarted = ListenOutbox(FileListenOutboxStorage(directory()))
        assertEquals("owner-1", restarted.knownOwner(origin))
        assertNull(restarted.knownOwner("https://other.example"))
        val records = restarted.records().associateBy { it.key }
        assertEquals(setOf("$TEST_DEVICE_ID:$sessionA", "$TEST_DEVICE_ID:$sessionB"), records.keys)
        val a = records.getValue("$TEST_DEVICE_ID:$sessionA")
        assertEquals("owner-1", a.owner)
        assertEquals(2L, a.sequence)
        assertEquals(1_793_613_600L, a.startedAtUnix)
        assertEquals("rt1.a", a.resumeToken)
        assertEquals(completionBody(sessionA, 2).toString(), a.payload.toString())
        assertNull(records.getValue("$TEST_DEVICE_ID:$sessionB").resumeToken)
    }

    @Test
    fun aWriteInterruptedByProcessDeathLeavesNoRecordAndNeverCorruptsOne() {
        val outbox = ListenOutbox(FileListenOutboxStorage(directory()))
        outbox.keep(completionBody(sessionA, 1), null, "owner-1")
        val record = directory().listFiles()!!.single()
        val before = record.readText()
        // A crash between the temp write and its rename: a newer checkpoint half written beside the record,
        // and an orphan of a record that never landed.
        File(directory(), record.name.removeSuffix(".json") + ".json.tmp").writeText("{\"key\":\"half")
        File(directory(), "r-$TEST_DEVICE_ID.$sessionB.json.tmp").writeText(before.take(10))

        val restarted = ListenOutbox(FileListenOutboxStorage(directory()))
        assertEquals(listOf("$TEST_DEVICE_ID:$sessionA"), restarted.records().map { it.key })
        assertEquals(1L, restarted.records().single().sequence)
        assertEquals(before, record.readText())
        // Leftovers are cleaned, never parsed.
        assertEquals(listOf(record.name), directory().list()!!.toList())
    }

    @Test
    fun aNewerSequenceReplacesAnOlderOneAndNeverTheReverse() {
        val storage = MemoryOutboxStorage()
        val outbox = ListenOutbox(storage)
        outbox.keep(completionBody(sessionA, 2), null, "owner-1")
        outbox.keep(completionBody(sessionA, 3).put("completion_reason", "track-change"), null, "owner-1")
        outbox.keep(completionBody(sessionA, 1).put("completion_reason", "stale"), null, "owner-1")

        val record = ListenOutbox(storage).records().single()
        assertEquals(3L, record.sequence)
        assertEquals("track-change", record.payload.getString("completion_reason"))
    }

    @Test
    fun anAcceptedCheckpointRemovesItsRecordButANewerOneWrittenMeanwhileSurvives() {
        val storage = MemoryOutboxStorage()
        val outbox = ListenOutbox(storage)
        outbox.keep(completionBody(sessionA, 1), null, "owner-1")
        outbox.keep(completionBody(sessionA, 2), null, "owner-1")
        outbox.accepted("$TEST_DEVICE_ID:$sessionA", 1)
        assertEquals(2L, outbox.records().single().sequence)

        outbox.accepted("$TEST_DEVICE_ID:$sessionA", 2)
        assertTrue(outbox.records().isEmpty())
        assertTrue(storage.entries.keys.none { it.startsWith("r-") })
    }

    @Test
    fun aFailedRecordIsKeptAndMarkedOnlyForTheSequenceThatFailed() {
        val storage = MemoryOutboxStorage()
        val outbox = ListenOutbox(storage)
        outbox.keep(completionBody(sessionA, 1), null, "owner-1")
        outbox.markFailed("$TEST_DEVICE_ID:$sessionA", 1)
        assertTrue(ListenOutbox(storage).records().single().failed)

        outbox.keep(completionBody(sessionA, 2), null, "owner-1")
        outbox.markFailed("$TEST_DEVICE_ID:$sessionA", 1)
        assertFalse(outbox.records().single().failed)
    }

    @Test
    fun claimCredentialsAreNeverStored() {
        val storage = MemoryOutboxStorage()
        val outbox = ListenOutbox(storage)
        outbox.keep(completionBody(sessionA, 1).put("clientId", TEST_CLIENT_ID).put("claimToken", "held-secret"), null, "owner-1")
        val raw = storage.entries.values.joinToString()
        assertFalse(raw.contains("held-secret"))
        assertFalse(raw.contains("claimToken"))
        assertFalse(raw.contains(TEST_CLIENT_ID))
    }

    @Test
    fun aBodyWithoutAListenIdentityIsNotKept() {
        val outbox = ListenOutbox(MemoryOutboxStorage())
        outbox.keep(completionBody("../../escape", 1), null, "owner-1")
        outbox.keep(completionBody(sessionA, 1).apply { remove("sequence") }, null, "owner-1")
        assertTrue(outbox.records().isEmpty())
    }
}
