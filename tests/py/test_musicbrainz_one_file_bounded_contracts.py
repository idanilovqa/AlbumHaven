"""Bounded-interaction contracts for an album in one file: indexing the CUE sheet the app wrote, and its Undo.

Each contract runs the registered entrypoint at the registry's small and production cardinalities in a library of
that many sibling albums. Only Postgres is replaced (the CUE contracts' in-memory stand-in, counting each lease); the
filesystem work is real and counted."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.in_process_route_proofs import in_process_proof
from tests.py.test_cue_bounded_contracts import _Cursor, _CueConnection, _adapter, _image_album, _registered, _sibling_albums

_CONFIG = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@127.0.0.1:1/unreachable",
           "SUPPORTED_EXTENSIONS": {".flac"}}


def test_a_written_cue_sheet_is_indexed_reading_only_its_own_folder_at_production_library_size(tmp_path, monkeypatch):
    from music_app.services import scan_cache_persistence as persistence
    from music_app.services.cue_external_writer import reconcile_external_cue

    def run(album_count: int) -> OperationCounts:
        root = (tmp_path / f"library-{album_count}").resolve()
        _sibling_albums(root, album_count)
        image, sheet = _image_album(root / "Image Artist" / "Image Album")
        counts = OperationCounts()
        adapter = _adapter(counts, monkeypatch)
        monkeypatch.setattr(persistence, "select_scan_cache_adapter", lambda _config: adapter)
        with count_filesystem_and_media(monkeypatch, counts):
            candidates = reconcile_external_cue(_CONFIG, root_path=root, root_id="main", source_path=sheet,
                                                media_durations={str(image): 60.0})
        assert len(candidates) == 1 and not candidates[0].program.problems
        return counts

    measure_scale_pair(run=run, **_registered("py:services/cue_external_writer.py#reconcile_external_cue"))


class _WrittenConnection(_CueConnection):
    """Answers the Undo's own statements besides the CUE writer's: the album's written sheet, read by its key."""

    def __init__(self, counts: OperationCounts, written: dict[str, object]):
        super().__init__(counts)
        self._written = written

    def execute(self, sql, params=None):
        if "select revision from moved" in str(sql):
            self._counts.count("sql_statements")
            return _Cursor([{"revision": 1}])  # begin_file_change: its locks and the inventory revision
        if "musicbrainz_written_cue_sheets" in str(sql) and "select" in str(sql).casefold():
            self._counts.count("sql_statements")
            self._counts.returned_rows += 1
            return _Cursor([self._written])
        if "cue_retire_removed_sheets" in str(sql):
            # The written sheet was indexed: taking it away takes its two songs out of the album.
            self._counts.count("sql_statements")
            return _Cursor([{"songs": 2, "retired": 2}])
        return super().execute(sql, params)


def test_undo_of_a_written_cue_sheet_removes_and_indexes_only_its_own_sheet_at_production_library_size(
    tmp_path, monkeypatch,
):
    from music_app.services import library_roots, postgres_connections
    from music_app.services.musicbrainz_one_file_steps import OneFileSteps
    from music_app.services import scan_cache_persistence as persistence
    from tests.py.test_musicbrainz_corrections_asgi import app
    from tests.py.test_musicbrainz_enrichment_asgi import actor_with
    from tests.py.test_musicbrainz_lookup_asgi import request

    # The keyed library reconcile the app installs at startup indexes the file again; its call is recorded here.
    queued = []
    monkeypatch.setattr(OneFileSteps, "_queue", lambda _self, path: queued.append(path))
    # The album's publication in the Undo's transaction is recorded, not run: its own cost is the Postgres row
    # contract's. Asked for this one album, once, and published in the transaction (nothing deferred).
    from music_app.services import scoped_relation_projection

    published = []

    def publish(_connection, **options):
        published.append((set(options["album_ids"]), options.get("reason")))
        return {"published": True, "deferred": False}

    monkeypatch.setattr(scoped_relation_projection, "publish_affected_relation_projection_or_defer", publish)
    # Queued once, off the request: the journal's drain is a background entry of its own.
    from music_app.services import gallery_projection_postgres

    drains = []
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", drains.append)

    def run(album_count: int) -> OperationCounts:
        root = (tmp_path / f"library-{album_count}").resolve()
        _sibling_albums(root, album_count)
        image, sheet = _image_album(root / "Image Artist" / "Image Album")
        content = sheet.read_bytes()
        # As the Undo reads it: with its album's id, so the album is published without another read.
        written = {"library_id": 1, "album_id": 1, "cue_path": str(sheet), "audio_path": str(image), "content": content,
                   "content_sha256": hashlib.sha256(content).hexdigest(),
                   "tracks": json.dumps([{"title": "First"}, {"title": "Second"}])}
        counts = OperationCounts()
        adapter = _adapter(counts, monkeypatch)
        monkeypatch.setattr(persistence, "select_scan_cache_adapter", lambda _config: adapter)
        monkeypatch.setattr(postgres_connections, "leased_connection", lambda _url: _WrittenConnection(counts, written))
        monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [{"id": "main", "path": str(root)}])
        built = app(actor_with("library.problems.read", "library.metadata_matches.review", "library.files.edit_tags",
                               "capability.admin"))
        built.state.config.update(_CONFIG, ALBUM_HAVEN_MB_FILE_WRITES_ENABLED=True)
        with count_filesystem_and_media(monkeypatch, counts):
            status, payload = request(built, "POST", "/api/musicbrainz/corrections/written-cue/undo",
                                      json_body={"album_key": "image artist|image album"})
        assert (status, payload) == (200, {"undone": True})
        assert not sheet.exists() and image.exists()
        assert queued[-1] == str(image)
        assert published == [({1}, "file_change")] and len(drains) == 1
        published.clear()
        drains.clear()
        return counts

    measure_scale_pair(run=run, **in_process_proof("py:routes/musicbrainz_corrections_asgi.py#undo_written_cue"))
