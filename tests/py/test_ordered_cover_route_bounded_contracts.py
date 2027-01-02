"""Bounded-interaction contracts for the ordered (multi-cover) selection routes.

Each contract drives the real route through ASGI at the registry's small and
production library sizes. Only the Postgres seams are replaced: the album
context read, the saved-selection read and, for a save, the adapter commit,
which runs the real in-mutation source checks (`prepare_selection`) on the root
settings it reads once. Filesystem and image work is real and counted.
"""

from __future__ import annotations

from uuid import uuid4

from music_app.services.library_roots import get_library_roots
from tests.e2e.support.backgroundWork import quiesce_background_executors
from tests.py.asgi_testing import decode_json, run_asgi_request
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.in_process_route_proofs import in_process_proof
from tests.py.test_library_route_bounded_contracts import (  # noqa: F401 - library_app is a fixture
    _COVER_LIBRARY_ID,
    _cover_lookup_library,
    _named_cover_path,
    library_app,
)

_ALBUM_ID = 72


def _selected_album(app, tmp_path, album_count: int):
    """The selected album with a second local image, beside `album_count` sibling albums."""
    from PIL import Image

    album_root, track_paths, counts = _cover_lookup_library(app, tmp_path / f"main-{album_count}", album_count)
    Image.new("RGB", (900, 900), "blue").save(album_root / "back.jpg")
    return album_root, track_paths, counts


def _album_context(monkeypatch, track_paths):
    """The Postgres album context read: the album's own track paths, one scoped query."""
    from music_app.services.album_cover_candidate_snapshots_postgres import AlbumCoverCandidateSnapshotRepository

    monkeypatch.setattr(
        AlbumCoverCandidateSnapshotRepository, "resolve_album_track_context",
        lambda _self, **_kwargs: {
            "album_id": _ALBUM_ID, "library_id": _COVER_LIBRARY_ID,
            "album_key": "selected::album", "track_paths": list(track_paths),
        },
    )


def test_selected_covers_read_route_contract_probes_only_the_selected_album_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes
    from music_app.services import covers

    saved: dict[str, object] = {}
    monkeypatch.setattr(api_wave_d_asgi_routes, "load_cover_selections_for_config", lambda _config, ids: {
        album_id: dict(saved) for album_id in ids if album_id == _ALBUM_ID
    })

    def run(album_count: int) -> OperationCounts:
        album_root, track_paths, counts = _selected_album(library_app, tmp_path, album_count)
        _album_context(monkeypatch, track_paths)
        sources = [album_root / "front.jpg", album_root / "back.jpg"]
        saved.clear()
        saved.update({
            "selected_covers": [{"selection_id": str(uuid4()), "kind": "local", "path": str(path)} for path in sources],
            "selected_covers_revision": 1,
            "selected_cover_path": str(sources[0]),
        })

        def request():
            status, _headers, body = run_asgi_request(library_app, "GET", f"/albums/{_ALBUM_ID}/selected-covers")
            assert status == 200, body
            slots = decode_json(body)["selected_covers"]
            assert [_named_cover_path(library_app, slot.get("candidate_cover_ref")) for slot in slots] == [
                str(path) for path in sources
            ]
            assert not any(slot.get("unavailable") for slot in slots)

        request()
        counts.__init__()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            request()
        return counts

    measure_scale_pair(run=run, **in_process_proof("py:routes/api_wave_d_asgi_routes.py#albums_selected_covers_read"))


def test_selected_covers_save_route_contract_checks_only_the_selected_album_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes
    from music_app.services import covers
    from music_app.services.ordered_cover_selection import prepare_selection, validate_save_request

    def persist(config, *, track_paths, album_root, expected_album_id, expected_revision, mutation_id,
                references, commit_guard, downloads, settle_written):
        # The adapter's cover mutation: it reads the root settings once on its connection and settles
        # every selected source in `prepare_selection` before the commit.
        request = validate_save_request(
            expected_album_id=expected_album_id, expected_revision=expected_revision,
            mutation_id=mutation_id, references=references,
        )
        _patch, value = prepare_selection(
            metadata={}, expected_revision=expected_revision, request=request, references=references,
            config=config, album_root=album_root, track_paths=set(track_paths), snapshot=None,
            configured_roots=get_library_roots(config), album_id=expected_album_id,
            library_id=_COVER_LIBRARY_ID, downloads=downloads,
        )
        value.update(inventory_mutation_revision=1, cover_revision=None, replay_publication_required=False)
        commit_guard(lambda: value)
        return value

    monkeypatch.setattr(api_wave_d_asgi_routes, "persist_ordered_cover_selection_for_config", persist)

    def run(album_count: int) -> OperationCounts:
        album_root, track_paths, counts = _selected_album(library_app, tmp_path, album_count)
        _album_context(monkeypatch, track_paths)
        sources = [album_root / "back.jpg", album_root / "front.jpg"]
        refs = library_app.state.cover_reference_store.references_for(
            _COVER_LIBRARY_ID, {str(path): "candidate" for path in sources},
        )

        def request():
            status, _headers, body = run_asgi_request(
                library_app, "PUT", f"/albums/{_ALBUM_ID}/selected-covers",
                json_body={"expected_revision": 0, "mutation_id": str(uuid4()), "references": [
                    {"kind": "local", "candidate_cover_ref": refs[str(path)]} for path in sources
                ]},
            )
            assert status == 200, body
            assert _named_cover_path(library_app, decode_json(body)["selected_cover_ref"]) == str(sources[0])

        request()
        counts.__init__()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            request()
            # The save queues the gallery drain; its work belongs to the save, so all of it is counted.
            quiesce_background_executors()
        return counts

    measure_scale_pair(run=run, **in_process_proof("py:routes/api_wave_d_asgi_routes.py#albums_selected_covers_save"))
