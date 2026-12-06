"""LIB-010 one-time MP3 length check in real Postgres (migration 0353).

On a published library: the pass counts the MP3 track files, re-publishes through the watcher's targeted
reconciliation only the file whose stored length is wrong, leaves a correct one and a corrupt one alone, and
stops at its completion marker; the corrected length is what the library stores afterwards.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

FRAME_128 = bytes.fromhex("fffb9044") + bytes(417 - 4)
FRAME_320 = bytes.fromhex("fffbe044") + bytes(1044 - 4)


def _stored_lengths(fixture):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            """select private_path, metadata #>> '{scan_cache,file_entry,duration_seconds}' as seconds
               from library.local_track_files where lower(private_path) like '%%.mp3' order by private_path"""
        ).fetchall()
    return {Path(row["private_path"]).name: int(row["seconds"]) if row["seconds"] else None for row in rows}


def test_live_the_check_corrects_only_a_wrong_stored_length_and_sets_its_marker(watcher_repair_inventory):
    from music_app.services import track_length_correction as correction
    from music_app.services.metadata import read_metadata_for_file
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    # The live fixture's roots hold FLAC by default; the app supports MP3 too.
    fixture.config["SUPPORTED_EXTENSIONS"] = {".flac", ".mp3"}
    entries = {}
    for name, audio in (("01-vbr.mp3", FRAME_320 + (FRAME_128 * 3 + FRAME_320) * 200),
                        ("02-cbr.mp3", FRAME_128 * 400), ("03-corrupt.mp3", b"not audio")):
        entry = fixture.entry(f"Owner/Length Album/{name}", album="Length Album")
        Path(entry["path"]).write_bytes(audio)
        stat = Path(entry["path"]).stat()
        # As stored before the fix: the VBR file's header-based length was 4 s.
        entry.update(size=stat.st_size, mtime=stat.st_mtime, duration_seconds=4 if name == "01-vbr.mp3" else 10)
        entries[entry["path"]] = entry
    fixture.seed(*entries.values())
    real_vbr = int(801 * 1152 / 44100)

    def reconcile(request):
        return TargetedLibraryReconciler(
            fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
            metadata_reader=lambda path: {**entries[str(path)], **{
                key: value for key, value in read_metadata_for_file(Path(path)).items()
                if key in ("duration_seconds", "audio_incomplete", "decoded_duration_seconds")}},
            wait=lambda _seconds: None,
        ).reconcile(SimpleNamespace(root_id=request.root_id, paths=tuple(Path(path) for path in request.paths),
                                    deleted_paths=(), deleted_subtrees=(), moves=()))

    requests = []
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = correction.library_id(connection)
        state = correction.start(connection, library_id)
        assert state["total"] == 3
        assert correction.run_batch(connection, library_id, state,
                                    reconcile=lambda request: (requests.append(request), reconcile(request))) is False
        state = correction.read_state(connection, library_id)
        assert (state["checked"], state["corrected"], state["incomplete"]) == (3, 1, 0)
        assert correction.run_batch(connection, library_id, state, reconcile=reconcile) is True
        assert correction.read_state(connection, library_id)["status"] == "completed"
    assert [sorted(Path(path).name for path in request.paths) for request in requests] == [["01-vbr.mp3"]]
    assert requests[0].root_id == "repair-main"
    assert _stored_lengths(fixture)["01-vbr.mp3"] == real_vbr
    assert _stored_lengths(fixture)["02-cbr.mp3"] == 10
