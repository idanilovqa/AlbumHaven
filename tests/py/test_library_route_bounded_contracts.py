"""Bounded-interaction contracts that drive real routes and workers.

Each contract runs the registered entrypoint itself (an ASGI request through
the real route, or the real background function) at the registry's small and
production cardinalities and measures it under the entry's own id. Only the
Postgres-backed seams are replaced, by in-memory stand-ins that count their
use; the filesystem, media, and library-building work is real and counted.
"""

from __future__ import annotations

import contextlib
import os
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import library_roots as library_roots_module
from music_app.services.library_roots import normalize_library_root_settings
from tests.py.made_up_song_files import use_made_up_song_files
from tests.py.asgi_testing import InMemoryTrackReferences, create_test_asgi_app, decode_json, run_asgi_request
from tests.py.bounded_interactions import CountingConnection, OperationCounts, measure_in_process_proof, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.in_process_route_proofs import in_process_proof


pytestmark = pytest.mark.usefixtures("whole_alias_maps_bridge")


def _registered(interaction_id: str, registry: dict[str, object] | None = None) -> dict[str, object]:
    from tests.py.bounded_interactions import _checked_in_entries

    entries = _checked_in_entries() if registry is None else {item["id"]: item for item in registry["interactions"]}
    entry = entries[interaction_id]
    growth = entry["growth"]
    return {
        "interaction_id": interaction_id,
        "small": entry["cardinalities"]["small"],
        "large": entry["cardinalities"]["production"],
        "budgets": entry["budgets"],
        "growth": (growth["metric"], growth["largeMinusSmallMax"]),
    }


# The Problematic Files detail routes' in-process proof: the registered budgets but scanned_rows, which only a real
# database measures (test_problematic_files_scanned_rows_postgres, owner 2026-12-10), with this proof's own growth
# metric. The selected album's rows only, at 20 and 160,000 library tracks.
_PROBLEMATIC_DETAIL_IN_PROCESS_CONTRACTS = {"interactions": [
    {
        "id": interaction_id,
        "cardinalities": {"small": 20, "production": 160000},
        "budgets": {"membership_rows": 0, "candidate_rows": 12, "sql_statements": 5, "filesystem_enumerations": 0,
                    "returned_rows": 23, "pending_intent_rows": 2},
        "growth": {"metric": "candidate_rows", "largeMinusSmallMax": 0},
    }
    for interaction_id in ("py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail",
                           "py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail_query")
]}


# Postgres seams without a stand-in fail fast here instead of reaching any server.
_UNREACHABLE_DATABASE_URL = "postgresql://album_haven_app@127.0.0.1:1/pytest_unreachable"


class _RootSettingsStore:
    """Stands in for the Postgres root-settings store."""

    settings: dict[str, object] = {}

    def __init__(self, _config):
        pass

    def load_settings(self, **_kwargs):
        return deepcopy(type(self).settings)

    def save_settings(self, raw_payload, **_kwargs):
        type(self).settings = deepcopy(raw_payload)
        return deepcopy(raw_payload)


@pytest.fixture
def library_app(tmp_path, monkeypatch):
    from music_app.routes import api_read_asgi_routes, api_wave_d_asgi_routes
    from music_app.services import album_details, rule_state_postgres

    import psycopg

    app = create_test_asgi_app(tmp_path, monkeypatch)
    # Postgres-backed seams are selected; each one used here has a stand-in,
    # and any other connection attempt fails at once without reaching a server.
    app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = _UNREACHABLE_DATABASE_URL

    def refuse_connection(*_args, **_kwargs):
        raise psycopg.OperationalError("bounded-interaction contracts never connect to Postgres")

    # The refusal has an undo stack of its own: a failed undo of the test's other patches can never leave
    # psycopg refusing connections for the rest of the session.
    refusal = pytest.MonkeyPatch()
    refusal.setattr(psycopg, "connect", refuse_connection)
    refusal.setattr(psycopg.Connection, "connect", classmethod(lambda cls, *args, **kwargs: refuse_connection()))
    # A refresh or rule write here queues an ignored-repair drain against this unreachable database. Run in the
    # background, it fails and retries every minute for the rest of the session, and its work was counted
    # against later contracts (news_center, 11-25). These contracts record the request instead.
    from music_app.services import ignored_repair_intents

    app.state.queued_ignored_repair_drains = []
    monkeypatch.setattr(ignored_repair_intents, "queue_drain", app.state.queued_ignored_repair_drains.append)
    monkeypatch.setattr(library_roots_module, "PostgresLibraryRootSettingsStore", _RootSettingsStore)
    # The in-memory inventory below is the published library: no hydration runs.
    monkeypatch.setattr(api_read_asgi_routes, "request_library_hydration_for_state", lambda *_args, **_kwargs: True)
    for module in (api_read_asgi_routes, api_wave_d_asgi_routes):
        if hasattr(module, "request_library_hydration_for_state"):
            monkeypatch.setattr(module, "request_library_hydration_for_state", lambda *_args, **_kwargs: True)
    # The move-availability probes are reachable only on the in-memory browse
    # path; the persistence-selection seam picks it, as on a file-backed host.
    monkeypatch.setattr(
        api_read_asgi_routes, "select_runtime_persistence_adapter",
        lambda seam_id, _config: SimpleNamespace(seam_id=seam_id, effective_backend="file"),
    )
    # The Postgres track-preference store holds no preferences for this library.
    monkeypatch.setattr(album_details, "build_track_preference_overlay_lookup", lambda *_args, **_kwargs: {})
    # The Postgres rule-state store holds no rules for this library.
    monkeypatch.setattr(rule_state_postgres.RuleStatePostgresAdapter, "_load_rows", lambda _self, _sql: [])
    try:
        yield app
    finally:
        refusal.undo()


def _use_roots(app, settings: dict[str, object]) -> None:
    _RootSettingsStore.settings = normalize_library_root_settings(
        settings, fallback_main_root=Path(app.state.config["MUSIC_DIR"]).resolve(),
    )
    app.state.config.pop(library_roots_module._CONFIGURED_ROOT_PATHS_SNAPSHOT_KEY, None)


def _arrival_library(app, scale_root: Path, artist_count: int):
    """`artist_count` artist folders in the Main Library and one New Arrivals
    album whose artist folder already exists there; returns the album."""
    from music_app.services.library import build_albums_from_file_cache

    main_root = scale_root / "main"
    arrivals_root = scale_root / "arrivals"
    for index in range(artist_count):
        (main_root / f"Artist {index:05d}").mkdir(parents=True)
    (main_root / "Broadcast").mkdir()
    track = arrivals_root / "Broadcast" / "Tender Buttons" / "01 - I Found the F.mp3"
    track.parent.mkdir(parents=True)
    track.write_bytes(b"track")
    _use_roots(app, {
        "main_library_roots": [{"id": "main", "path": str(main_root), "layout_mode": "artist"}],
        "hoarding_library_roots": [],
        "new_arrivals_roots": [{"id": "arrivals-1", "path": str(arrivals_root)}],
        "move_policy": {"preferred_main_write_root": "main"},
    })
    file_cache = {str(track): {
        "path": str(track), "title": "I Found the F", "album": "Tender Buttons", "album_artist": "Broadcast",
        "artist": "Broadcast", "year": 2004, "track_number": 1,
    }}
    (album,) = build_albums_from_file_cache(file_cache)
    album.library_root_id = "arrivals-1"
    album.library_root_category = "new_arrivals"
    album.root_provenance = {
        "root_ids": ["arrivals-1"], "categories": ["new_arrivals"], "category_labels": ["New Arrivals"],
        "primary_category": "new_arrivals", "primary_category_label": "New Arrivals", "badges": ["New"], "is_mixed": False,
    }
    state = app.state.library_state
    state["albums"] = [album]
    state["file_cache"] = file_cache
    return album, main_root


def _measure(monkeypatch, request) -> OperationCounts:
    """Counts one warm request; the uncounted first one settles process-wide setup."""
    request()
    counts = OperationCounts()
    with count_filesystem_and_media(monkeypatch, counts):
        request()
    return counts


def test_album_details_route_contract_adds_a_fixed_number_of_file_probes_at_production_artist_count(
    library_app, tmp_path, monkeypatch,
):
    """The album-details route's own work around its Postgres read (here a stand-in that counts its use; this
    fixture never connects) makes a fixed number of file probes whatever the number of artist folders under the
    roots. The table rows the real read scans are measured on a real database by
    test_library_route_scanned_rows_postgres.py (audit 2026-12-09; formerly the file-backed path, whose move
    availability probed one artist folder)."""
    from music_app.routes import api_read_asgi_routes

    reads: list[str] = []

    class AlbumDetailsRepository:
        def __init__(self, _config):
            pass

        def build_album_detail_payload(self, album_key, *, client_surface_class=None):
            reads.append(album_key)
            album = library_app.state.library_state["albums"][0]
            return {"key": album.key, "name": album.name, "album_id": None,
                    "tracks": [{"path": path} for path in library_app.state.library_state["file_cache"]]}

    class CoverCandidateSnapshots:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return None

    monkeypatch.setattr(api_read_asgi_routes, "PostgresLibraryBrowseRepository", AlbumDetailsRepository)
    monkeypatch.setattr(api_read_asgi_routes, "AlbumCoverCandidateSnapshotRepository", CoverCandidateSnapshots)

    def run(artist_count: int) -> OperationCounts:
        album, _main_root = _arrival_library(library_app, tmp_path / f"scale-{artist_count}", artist_count)

        def request():
            status, _headers, body = run_asgi_request(library_app, "GET", "/album-details", query={"album_key": album.key})
            assert status == 200, body
            assert decode_json(body)["album"]["key"] == album.key

        reads.clear()
        counts = _measure(monkeypatch, request)
        assert reads == [album.key, album.key]
        return counts

    measure_scale_pair(run=run, **_registered("py:routes/api_read_asgi_routes.py#album_details"))


def test_fetch_cover_route_contract_probes_one_artist_folder_at_production_artist_count(library_app, tmp_path, monkeypatch):
    from music_app.routes import api_wave_d_asgi_routes
    from music_app.services import problematic_albums
    from music_app.services import state as state_service

    # The Postgres rule-state store holds no ignored repairs for this library.
    monkeypatch.setattr(problematic_albums, "load_ignored_repair_keys", lambda _config: set())
    refreshed: list[set[str]] = []

    def refresh_cover_artwork(_state, _config, _logger, track_paths, **_kwargs):
        # The cover provider search is network work outside this contract.
        refreshed.append(set(track_paths))
        return {"processed": 1, "downloaded": 0, "skipped": 1, "failed": 0, "job_results": []}

    monkeypatch.setattr(state_service, "refresh_cover_artwork_for_track_paths_for_state", refresh_cover_artwork)
    selected: list[dict] = []

    class AlbumsByTrackPaths:
        """Stands in for the Postgres reads of the fetched album and its Problematic Files detail by track paths."""

        def __init__(self, _config):
            pass

        def build_album_payloads_by_track_paths(self, _track_paths):
            return list(selected)

        def build_problematic_album_payload_by_track_paths(self, _track_paths):
            return None

    monkeypatch.setattr(api_wave_d_asgi_routes, "PostgresLibraryBrowseRepository", AlbumsByTrackPaths)

    def run(artist_count: int) -> OperationCounts:
        album, _main_root = _arrival_library(library_app, tmp_path / f"scale-{artist_count}", artist_count)
        selected[:] = [{"key": album.key}]
        tracks = [{"path": str(track.path)} for track in album.tracks]

        def request():
            status, _headers, body = run_asgi_request(
                library_app, "POST", "/utilities/fetch-cover", json_body={"album": {"name": album.name, "tracks": tracks}},
            )
            assert status == 200, body
            assert decode_json(body)["processed_count"] == 1

        counts = _measure(monkeypatch, request)
        assert refreshed[-1] == {track["path"] for track in tracks}
        return counts

    measure_scale_pair(run=run, **in_process_proof("py:routes/api_wave_d_asgi_routes.py#utilities_fetch_cover"))


def _contaminated_file_cache(root: Path, album_count: int) -> tuple[dict[str, dict[str, object]], Path, Path]:
    """`album_count` albums of 160 tracks plus one album whose inherited cover
    comes from a stray copy of one of its tracks; returns the cache, the real
    album's own cover, and its folder."""
    from PIL import Image

    album_root = root / "Artist" / "Real Album"
    random_root = root / "Random songs"
    (album_root / "CD1").mkdir(parents=True)
    random_root.mkdir()
    good = album_root / "cover.png"
    unrelated = random_root / "cover.png"
    Image.new("RGB", (1600, 1600), "red").save(good)
    Image.new("RGB", (200, 200), "blue").save(unrelated)
    file_cache = {
        str(path): {
            "path": str(path), "title": title, "album": "Real Album", "album_artist": "Artist",
            "cover_path": str(unrelated), "cover_selection_origin": "automatic",
        }
        for path, title in (
            (album_root / "CD1" / "1.mp3", "One"),
            (album_root / "CD1" / "2.mp3", "Two"),
            (random_root / "copied-song.mp3", "One"),
        )
    }
    for album_index in range(album_count):
        folder = root / "library" / f"Artist {album_index:04d}" / "Album"
        for track_index in range(160):
            track_path = str(folder / f"{track_index:03d}.mp3")
            file_cache[track_path] = {
                "path": track_path, "album": f"Album {album_index}", "album_artist": f"Artist {album_index}",
                "title": f"Track {track_index}", "track_number": track_index + 1, "cover_path": str(folder / "cover.jpg"),
            }
    return file_cache, good, album_root


def _real_album_cover(albums, album_root: Path) -> Path:
    (repaired,) = [album for album in albums if album.name == "Real Album" and Path(album.cover_path or "").is_relative_to(album_root)]
    return Path(repaired.cover_path)


def test_partial_scan_publication_contract_repairs_only_contaminated_albums_at_production_track_count(tmp_path, monkeypatch):
    from music_app.services import covers
    from music_app.services.library_indexing import _publish_partial_scan_albums

    def run(album_count: int) -> OperationCounts:
        file_cache, good, album_root = _contaminated_file_cache(tmp_path / f"scale-{album_count}", album_count)
        library_state: dict[str, object] = {}
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            _publish_partial_scan_albums(library_state, file_cache)
        assert _real_album_cover(library_state["albums"], album_root) == good
        assert len(library_state["albums"]) >= album_count + 1
        return counts

    measure_scale_pair(run=run, **_registered("py:services/library_indexing.py#_publish_partial_scan_albums"))


def test_relation_snapshot_contract_republishes_repaired_covers_without_probing_the_library_at_production_track_count(
    library_app, tmp_path, monkeypatch,
):
    from music_app.services import covers
    from music_app.services import state as state_service

    def run(album_count: int) -> OperationCounts:
        file_cache, good, album_root = _contaminated_file_cache(tmp_path / f"scale-{album_count}", album_count)
        state = library_app.state.library_state
        state.update({"file_cache": file_cache, "albums": [], "scan_generation": 1, "last_scan": 1.0})
        repaired_path = str(album_root / "CD1" / "1.mp3")
        committed: list[int] = []

        def save_snapshot(_config, cache, *_args, **_kwargs):
            # The Postgres cache commit reports the album whose stray cover it repaired.
            committed.append(len(cache))
            return {"repaired_cover_entries": {repaired_path: {"cover_path": str(good), "cover_selection_origin": "automatic"}},
                    "relation_views": {"artists": []}}

        monkeypatch.setattr(state_service, "save_cache_to_disk_for_config", save_snapshot)
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            state_service.refresh_relation_views_for_state(state, library_app.state.config)
        assert committed == [len(file_cache)]
        assert _real_album_cover(state["albums"], album_root) == good
        return counts

    measure_scale_pair(run=run, **_registered("py:services/state.py#refresh_relation_views_for_state"))


def _published_library(app, root: Path, album_count: int) -> None:
    """A published, freshly scanned library of `album_count` albums."""
    import time

    from music_app.services.library import build_albums_from_file_cache

    file_cache = {}
    for index in range(album_count):
        for number in (1, 2):
            path = str(root / f"Artist {index:04d}" / "Album" / f"{number:02d}.mp3")
            file_cache[path] = {
                "path": path, "title": f"Track {number}", "album": f"Album {index}", "album_artist": f"Artist {index}",
                "artist": f"Artist {index}", "track_number": number,
            }
    state = app.state.library_state
    state.update({
        "file_cache": file_cache,
        "albums": build_albums_from_file_cache(file_cache),
        "last_scan": time.time(),
        "relation_views": {"artists": [{"name": "Artist 0000"}]},
        "relation_projection_ready": True,
        "scan_in_progress": False,
    })


@pytest.mark.parametrize("interaction_id", [
    "py:services/state.py#refresh_library_for_state",
    "py:services/state.py#_refresh_library_worker",
    "py:services/scan_state.py#refresh_library_state",
    "py:services/library_scan_job.py#run_scan_job",
])
def test_refresh_worker_contract_converges_without_rescanning_a_fresh_library_at_production_size(
    library_app, tmp_path, monkeypatch, interaction_id,
):
    from music_app.services import library_scan_job, state as state_service

    def run(album_count: int) -> OperationCounts:
        _published_library(library_app, tmp_path / f"library-{album_count}", album_count)
        state, config, logger = library_app.state.library_state, library_app.state.config, library_app.state.logger
        if interaction_id.endswith("#run_scan_job"):
            # The worker's job on the published state; the job's own load of it reads Postgres only (outside this
            # contract's filesystem and media counts), and its announcements go to a connection that records nothing.
            monkeypatch.setattr(library_scan_job, "_hydrated_library_state", lambda _config, _logger: state)
            monkeypatch.setattr(library_scan_job, "_connection", lambda _config: _AnnouncementSink())
            refresh = lambda: library_scan_job.run_scan_job(_ScanJobContext(config, logger))  # noqa: E731
        elif interaction_id.endswith("#_refresh_library_worker"):
            refresh = lambda: state_service._refresh_library_worker(state, config, logger, False)  # noqa: E731
        else:
            refresh = lambda: state_service.refresh_library_for_state(state, config, logger, force=False)  # noqa: E731
        counts = _measure(monkeypatch, refresh)
        assert state["scan_outcome"] == "completed"
        assert len(state["file_cache"]) == album_count * 2
        return counts

    measure_scale_pair(run=run, **_registered(interaction_id))


class _AnnouncementSink:
    """The worker's connection for a scan job's announcements and job-state reads: the job stays running."""

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, _sql, _params=None):
        return type("Result", (), {"fetchone": lambda _self: {"state": "running"}})()

    def commit(self):
        pass


class _ScanJobContext:
    """A claimed `library.scan` job as the scan lane hands it to its handler."""

    def __init__(self, config, logger):
        self.config, self.logger, self.payload = config, logger, {"force": False, "scan_mode": "background"}
        self.job = type("Job", (), {"id": 1})()
        self.lease_lost = False

    def stop_requested(self):
        return False

    def progress(self, **_fields):
        pass


class _CountingAlbums(list):
    """A published album list that counts every album a reader walks."""

    counts = OperationCounts()

    def __iter__(self):
        for album in super().__iter__():
            self.counts.candidate_rows += 1
            yield album


def _published_versions_library(app, album_count: int) -> tuple[_CountingAlbums, str, str]:
    """`album_count` albums published through the library publisher; returns
    the published list and the keys of two releases by one artist."""
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.library_album_index import publish_library_albums

    file_cache = {}
    releases = [("Broadcast", "Tender Buttons"), ("Broadcast", "Tender Buttons (Demos)")]
    releases += [(f"Artist {index:05d}", "Album") for index in range(album_count - 2)]
    for artist, album in releases:
        path = f"/music/{artist}/{album}/01.mp3"
        file_cache[path] = {"path": path, "title": "One", "album": album, "album_artist": artist, "artist": artist}
    albums = _CountingAlbums(build_albums_from_file_cache(file_cache))
    # The publisher indexes the list on its own thread, before any request.
    publish_library_albums(app.state.library_state, albums)
    albums.counts = OperationCounts()
    keys = {album.name: album.key for album in list.__iter__(albums) if album.album_artist == "Broadcast"}
    return albums, keys["Tender Buttons (Demos)"], keys["Tender Buttons"]


def test_mark_version_route_contract_reads_two_albums_by_key_at_production_album_count(library_app, monkeypatch):
    from music_app.services import manual_versions, rule_state_postgres

    saved: list[dict[str, str]] = []
    # The Postgres rule-state store saves the link set it is given.
    monkeypatch.setattr(
        rule_state_postgres.RuleStatePostgresAdapter, "save_manual_version_links",
        lambda _self, links: saved.append(dict(links)),
    )
    from music_app.routes import api_wave_a_asgi_routes
    from music_app.services.library_album_index import library_album_index

    # The route reads its two albums by key from Postgres (H7; the live contract in
    # test_versions_mark_postgres.py measures that read); here the keyed read answers from the published index.
    monkeypatch.setattr(api_wave_a_asgi_routes, "load_version_link_albums", lambda _config, keys: (
        {album.key: album for album in library_album_index(library_app.state.library_state).albums_with_keys(keys)},
        {},
    ))

    def run(album_count: int) -> OperationCounts:
        albums, album_key, parent_key = _published_versions_library(library_app, album_count)
        manual_versions._MANUAL_VERSION_LINKS_CACHE.clear()
        status, _headers, body = run_asgi_request(
            library_app, "POST", "/versions/mark", json_body={"album_key": album_key, "parent_album_key": parent_key},
        )
        assert status == 200, body
        assert decode_json(body)["manual_version_links"] == {album_key: parent_key}
        assert saved[-1] == {album_key: parent_key}
        return albums.counts

    measure_scale_pair(run=run, **in_process_proof("py:routes/api_wave_a_asgi_routes.py#mark_album_version"))


def test_cover_gallery_mark_seen_route_contract_probes_only_the_selected_album_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes

    snapshot = {"candidates": [], "automatic_improvement_revision": 2, "seen_automatic_improvement_revision": 2}
    marked: list[int] = []

    class SnapshotRepository:
        """The Postgres candidate-snapshot store for the selected album."""

        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return 7

        def mark_seen(self, *, album_id):
            marked.append(album_id)
            return dict(snapshot)

    monkeypatch.setattr(api_wave_d_asgi_routes, "AlbumCoverCandidateSnapshotRepository", SnapshotRepository)

    def run(album_count: int) -> OperationCounts:
        main_root = (tmp_path / f"main-{album_count}").resolve()
        for index in range(album_count):
            sibling = main_root / f"Artist {index:04d}" / "Album" / "01.mp3"
            sibling.parent.mkdir(parents=True)
            sibling.write_bytes(b"track")
        track = main_root / "Selected" / "Album" / "CD1" / "01.mp3"
        track.parent.mkdir(parents=True)
        track.write_bytes(b"track")
        (main_root / "Selected" / "Album" / "CD2").mkdir()
        _use_roots(library_app, {"main_library_roots": [{"id": "main", "path": str(main_root), "layout_mode": "artist"}]})

        def request():
            status, _headers, body = run_asgi_request(
                library_app, "POST", "/utilities/cover-lookup/gallery/mark-seen",
                json_body={"album": {"id": 7, "name": "Album", "tracks": [{"path": str(track)}]}},
            )
            assert status == 200, body
            assert decode_json(body)["candidate_snapshot"]["candidates"] == []
            assert marked[-1] == 7

        return _measure(monkeypatch, request)

    # BI-20 (audit 2026-12-09): the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets.
    measure_in_process_proof(
        interaction_id="py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_gallery_mark_seen", small=20, large=1_000, run=run,
        budgets={"filesystem_enumerations": 1, "stat_calls": 14, "open_calls": 0},
        growth=("stat_calls", 0),
    )


class _CountingFileCache(dict):
    """A published scan cache that counts every entry a reader walks or copies."""

    counts = OperationCounts()

    def __iter__(self):
        for path in super().__iter__():
            self.counts.membership_rows += 1
            yield path

    def keys(self):
        # A view, as on a dict: walking it is counted, a membership test or a
        # subset check against a few entries is not.
        from collections.abc import KeysView

        return KeysView(self)

    def items(self):
        return [(path, self[path]) for path in self]

    def values(self):
        return [self[path] for path in self]


def _repairable_library(app, root: Path, track_count: int) -> tuple[list[str], OperationCounts]:
    """One 12-track album with a mis-decoded title among `track_count` tracks;
    every album and cache entry a request walks is counted."""
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.library_album_index import publish_library_albums

    album_root = root / "Broadcast" / "Tender Buttons"
    album_root.mkdir(parents=True)
    album_cache = {}
    for number in range(1, 13):
        path = album_root / f"{number:02d}.mp3"
        path.write_bytes(b"track")
        album_cache[str(path)] = {
            "path": str(path), "title": "Ã‰tÃ©" if number == 1 else f"Song {number}", "album": "Tender Buttons",
            "album_artist": "Broadcast", "artist": "Broadcast", "track_number": number, "year": 2005,
        }
    unrelated_cache = {}
    unrelated_albums = []
    for album_index in range((track_count - 12) // 4):
        tracks = []
        for number in range(1, 5):
            path = f"/library/Artist {album_index:05d}/Album/{number:02d}.mp3"
            unrelated_cache[path] = {"path": path, "title": f"Track {number}", "album": "Album", "album_artist": f"Artist {album_index:05d}"}
            tracks.append(SimpleNamespace(path=path))
        unrelated_albums.append(SimpleNamespace(
            key=f"artist {album_index:05d}::album", name="Album", album_artist=f"Artist {album_index:05d}", year=None, tracks=tracks,
        ))
    counts = OperationCounts()
    albums = _CountingAlbums(sorted(
        [*build_albums_from_file_cache(album_cache), *unrelated_albums], key=lambda album: album.album_artist.lower(),
    ))
    file_cache = _CountingFileCache({**unrelated_cache, **album_cache})
    state = app.state.library_state
    state.update({"file_cache": file_cache, "relation_views": {}, "separate_release_keys": set()})
    publish_library_albums(state, albums)
    albums.counts = file_cache.counts = counts
    return sorted(album_cache), counts


@pytest.mark.parametrize("repair", ["separate-release", "selected-rows"])
def test_repair_album_route_contract_reads_only_the_repaired_album_at_production_track_count(
    library_app, tmp_path, monkeypatch, repair,
):
    from music_app.routes import api_wave_a_asgi_routes
    from music_app.services import ignored_repairs, rule_state_postgres
    from music_app.services.library_album_index import library_album_index

    select_backend = api_wave_a_asgi_routes.select_runtime_persistence_adapter
    # The in-memory library browse path, as on a file-backed host.
    monkeypatch.setattr(
        api_wave_a_asgi_routes, "select_runtime_persistence_adapter",
        lambda seam_id, config: (
            SimpleNamespace(seam_id=seam_id, effective_backend="file")
            if seam_id == "library_browse" else select_backend(seam_id, config)
        ),
    )
    saved_separate_keys: list[set[str]] = []
    # The Postgres rule-state store keeps the separate releases it is given
    # and holds no ignored repairs.
    monkeypatch.setattr(
        rule_state_postgres.RuleStatePostgresAdapter, "save_separate_release_keys",
        lambda _self, keys: saved_separate_keys.append(set(keys)),
    )
    monkeypatch.setattr(ignored_repairs, "load_ignored_repair_keys", lambda _config: set())
    written: list[tuple[str, dict[str, str]]] = []
    # The tag writer is media I/O outside this contract; it reports the fields it wrote.
    monkeypatch.setattr(
        api_wave_a_asgi_routes, "_apply_repairs_worker",
        lambda path, repairs: written.append((path, dict(repairs))) or (path, True, sorted(repairs)),
    )
    use_made_up_song_files(monkeypatch)
    finalized: list[dict[str, object]] = []
    # The save task finalizes on its own registered worker.
    monkeypatch.setattr(api_wave_a_asgi_routes, "queue_finalize_save_task", lambda **kwargs: finalized.append(kwargs))

    def run(track_count: int) -> OperationCounts:
        album_paths, counts = _repairable_library(library_app, tmp_path / f"library-{track_count}", track_count)
        payload = {"confirmed": True, "album": {"name": "Tender Buttons", "tracks": [{"path": path} for path in album_paths]}}
        if repair == "separate-release":
            payload.update(selected_rows=[], separate_release_keys=["broadcast::tender buttons"])
        else:
            payload["selected_rows"] = [f"{album_paths[0]}::title"]
        with count_filesystem_and_media(monkeypatch, counts):
            status, _headers, body = run_asgi_request(library_app, "POST", "/utilities/repair-album", json_body=payload)
        assert status == 200, body
        result = decode_json(body)
        if repair == "separate-release":
            assert saved_separate_keys[-1] == {"broadcast::tender buttons"}
            # Responses name each track by its reference.
            assert {track["path"] for album in result["updated_albums"] for track in album["tracks"]} == {
                InMemoryTrackReferences.reference(path) for path in album_paths
            }
            # The release now splits by year, in the response and in the published albums.
            assert result["updated_problematic_album"]["key"] == "broadcast::tender buttons::year::2005"
            assert library_album_index(library_app.state.library_state).album("broadcast::tender buttons::year::2005")
            assert library_album_index(library_app.state.library_state).album("broadcast::tender buttons") is None
        else:
            assert written[-1] == (album_paths[0], {"title": "Été"})
            assert result["changed_count"] == 1
            assert result["updated_album"]["tracks"][0]["title"] == "Été"
            assert set(finalized[-1]["updated_file_cache"]) == set(finalized[-1]["previous_file_cache"]) == {album_paths[0]}
        return counts

    # BI-20: the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets.
    measure_in_process_proof(
        interaction_id="py:routes/api_wave_a_asgi_routes.py#utilities_repair_album",
        small=20,
        large=160_000,
        run=run,
        budgets={"candidate_rows": 0, "membership_rows": 0, "filesystem_enumerations": 0, "stat_calls": 1},
        growth=("candidate_rows", 0),
    )


class _OneStatementReservations:
    """An uncontended Postgres media-write reservation, counted as the one statement it runs."""

    def __init__(self, database):
        from tests.py.media_write_reservation_fakes import InProcessMediaWriteReservations

        self._database = database
        self._queue = InProcessMediaWriteReservations()

    def acquire(self, resource_keys, *, caller="unnamed", cancel_event=None):
        self._database.statement()
        return self._queue.acquire(resource_keys, caller=caller, cancel_event=cancel_event)

    async def acquire_async(self, resource_keys, *, caller="unnamed"):
        self._database.statement()
        return await self._queue.acquire_async(resource_keys, caller=caller)


class _EditTagsDatabase:
    """Stands in for every Postgres store the Edit Tags route and its save task
    reach: each call is one statement and counts the rows it reads or writes."""

    def __init__(self, entries: dict[str, dict[str, object]], album_key: str, album_paths: list[str], counts: OperationCounts):
        self.entries = {path: dict(entry) for path, entry in entries.items()}
        self.album_key = album_key
        self.album_paths = album_paths
        self.counts = counts
        self.completed_exception_updates: list[dict[str, object]] = []
        self.persisted_paths: list[set[str]] = []

    def statement(self, *, read: int = 0, written: int = 0) -> None:
        self.counts.sql_statements += 1
        self.counts.returned_rows += read
        self.counts.affected_rows += written

    # PostgresLibraryBrowseRepository
    def build_track_file_entries_by_paths(self, paths, *, as_scanned=False):
        found = {path: dict(self.entries[path]) for path in paths if path in self.entries}
        self.statement(read=len(found))
        return found

    def build_album_payloads_by_track_paths(self, paths):
        albums = []
        if set(paths) & set(self.album_paths):
            albums.append({"key": self.album_key, "tracks": [{"path": path} for path in self.album_paths]})
        self.statement(read=sum(len(album["tracks"]) for album in albums))
        return albums

    # Targeted inventory and structural persistence
    def commit(self, updated_entries, paths, before_commit) -> None:
        for path in paths:
            self.entries[path] = dict(updated_entries[path])
        if before_commit is not None:
            before_commit(None)
        self.persisted_paths.append(set(paths))
        self.statement(written=len(paths))

    def schedule_cache_updates_save(self, _config, changed_entries, *, baseline_file_cache=None, before_commit=None):
        from concurrent.futures import Future

        self.commit(changed_entries, set(changed_entries), before_commit)
        committed = Future()
        committed.set_result({})
        return committed

    def validate_structural_tag_edit(self, _config, *, changed_paths, previous_file_entries, updated_file_entries, changed_field_names,
                                     allow_targeted_identity=True):
        assert all(path in previous_file_entries and path in updated_file_entries for path in changed_paths)
        self.statement(read=len(changed_paths))

    def persist_structural_tag_edit(self, _config, *, changed_paths, updated_file_entries, before_commit=None, **_options):
        self.commit(updated_file_entries, set(changed_paths), before_commit)
        return {
            "inventory_mutation_revision": 1, "destination_album_id": 2, "destination_album_key": "broadcast::tender buttons (demos)",
            "destination_artist_name": "Broadcast", "cover_inherited_from_structural_edit": True,
        }

    # PostgresTagEditIntentRepository
    def intent_repository(self):
        database = self

        class Intents:
            def __init__(self, _config):
                pass

            prepared_intent_id = ""

            def intent_lease(self, _request_id=""):
                return self

            def release(self):
                pass

            def prepare_intent(self, *, library_root_identity, changes):
                database.statement(written=len(changes))
                return "intent-edit-tags"

            def mark_files_verified(self, _intent_id):
                database.statement(written=1)

            def complete(self, _intent_id, *, exception_updates=None, **_kwargs):
                database.completed_exception_updates.append(dict(exception_updates or {}))
                database.statement(written=1 + len(exception_updates or {}))

            def complete_in_transaction(self, _connection, intent_id, *, exception_updates=None, **kwargs):
                self.complete(intent_id, exception_updates=exception_updates, **kwargs)

            def mark_terminal(self, *_args, **_kwargs):
                database.statement(written=1)

            def mark_recovery_failed(self, *_args, **_kwargs):
                database.statement(written=1)

        return Intents


def _install_edit_tags_database(monkeypatch, database) -> None:
    """Every Postgres store an Edit Tags save reaches, from the route to its save task, is `database`."""
    from music_app.routes import api_wave_a_asgi_routes
    from music_app.services import log_history, save_tasks

    for owner, name, stand_in in (
        (api_wave_a_asgi_routes, "PostgresLibraryBrowseRepository", lambda _config: database),
        (api_wave_a_asgi_routes, "PostgresTagEditIntentRepository", database.intent_repository()),
        (api_wave_a_asgi_routes, "schedule_cache_updates_save_for_config", database.schedule_cache_updates_save),
        (api_wave_a_asgi_routes, "validate_structural_tag_edit_for_config", database.validate_structural_tag_edit),
        (api_wave_a_asgi_routes, "persist_structural_tag_edit_for_config", database.persist_structural_tag_edit),
        (api_wave_a_asgi_routes, "load_separate_release_keys", lambda _config: database.statement() or set()),
        (log_history, "LogHistoryPostgresAdapter", lambda _config: SimpleNamespace(append=lambda *_a, **_k: database.statement(written=1))),
        # The Postgres media-write reservation: an uncontended one is one statement (design 2026-12-08, step 3).
        (save_tasks, "_media_writes", lambda: _OneStatementReservations(database)),
    ):
        monkeypatch.setattr(owner, name, stand_in)


# The contract forbids Postgres, so a save that changes a field the fold rule reads fails its fold read as a database
# failure does: the save still answers, without folds, and the warning carries its traceback, logged off the event
# loop (run 51058187926 formatted it on the loop, a 256 ms EventLoopStall). A successful fold read is not measured here.
@pytest.mark.parametrize("edit", ["in-memory-album-move", "postgres-exception", "postgres-album-move-fold-read-fails"])
def test_edit_tags_route_contract_reads_only_the_edited_albums_at_production_track_count(
    library_app, tmp_path, monkeypatch, caplog, edit,
):
    from music_app.routes import api_wave_a_asgi_routes
    from music_app.services import edit_state, ignored_repairs
    from music_app.services.library_album_index import library_album_index
    from music_app.services.save_tasks import save_task_result

    select_backend = api_wave_a_asgi_routes.select_runtime_persistence_adapter
    if edit.startswith("in-memory"):
        # The in-memory library browse path, as on a file-backed host.
        monkeypatch.setattr(
            api_wave_a_asgi_routes, "select_runtime_persistence_adapter",
            lambda seam_id, config: (
                SimpleNamespace(seam_id=seam_id, effective_backend="file")
                if seam_id == "library_browse" else select_backend(seam_id, config)
            ),
        )
    # The Postgres rule-state store holds no ignored repairs.
    monkeypatch.setattr(ignored_repairs, "load_ignored_repair_keys", lambda _config: set())
    monkeypatch.setattr(api_wave_a_asgi_routes, "library_root_cache_identity", lambda _config: "contract-root")
    # The tag writer is media I/O outside this contract; it reports the fields it wrote.
    monkeypatch.setattr(api_wave_a_asgi_routes, "_apply_repairs_worker", lambda path, repairs: (path, True, sorted(repairs)))
    use_made_up_song_files(monkeypatch)
    real_builder = edit_state.build_albums_from_file_cache
    builder_counts: list[OperationCounts] = []

    def counted_builder(*args, **kwargs):
        builder_counts[-1].builder_calls += 1
        return real_builder(*args, **kwargs)

    monkeypatch.setattr(edit_state, "build_albums_from_file_cache", counted_builder)

    def run(track_count: int) -> OperationCounts:
        album_paths, counts = _repairable_library(library_app, tmp_path / f"{edit}-{track_count}", track_count)
        builder_counts.append(counts)
        state = library_app.state.library_state
        file_cache = state["file_cache"]
        moved, sibling = album_paths[0], album_paths[1]
        cover = str(Path(moved).parent / "cover.jpg")
        for path in album_paths:
            dict.__getitem__(file_cache, path)["cover_path"] = cover
        database = _EditTagsDatabase({path: dict.__getitem__(file_cache, path) for path in album_paths}, "broadcast::tender buttons", album_paths, counts)
        _install_edit_tags_database(monkeypatch, database)
        caplog.clear()
        update = {"exception_type": "Non-album rarity"} if edit == "postgres-exception" else {"album": "Tender Buttons (Demos)"}
        payload = {
            "confirmed": True,
            "album": {"key": "broadcast::tender buttons", "name": "Tender Buttons", "album_artist": "Broadcast",
                      "tracks": [{"path": path} for path in album_paths]},
            "updates": {moved: update},
        }
        with count_filesystem_and_media(monkeypatch, counts):
            status, _headers, body = run_asgi_request(library_app, "POST", "/utilities/edit-tags", json_body=payload)
        assert status == 200, body
        # Lock keys are lexical path keys: no path is resolved on disk (design 2026-12-08).
        assert counts.path_resolves == 0
        result = decode_json(body)
        # Owner rule (2026-11-29): an exception on a track with an Album tag also clears that tag.
        written = sorted({*update, "album"}) if edit == "postgres-exception" else sorted(update)
        assert result["ok"] is True
        assert [(item["path"], item["fields"]) for item in result["changed_files"]] == [
            (InMemoryTrackReferences.reference(moved), written)
        ]
        assert save_task_result(result["save_task_id"])["status"] == "completed"
        fold_warnings = [
            (record.levelname, record.exc_info is not None) for record in caplog.records
            if record.getMessage() == "The folds of a saved album could not be read."
        ]
        assert fold_warnings == ([("WARNING", True)] if edit.endswith("fold-read-fails") else [])
        assert "folds" not in result
        # Persisted and published: the store holds the edit, and the live cache
        # entry and the published albums reflect it.
        assert database.persisted_paths in ([], [{moved}])
        file_cache = state["file_cache"]
        live_entry = dict.__getitem__(file_cache, moved)
        if edit == "postgres-exception":
            assert database.completed_exception_updates == [{moved: "Non-album rarity"}]
            assert live_entry["exception_type"] == "Non-album rarity"
            assert live_entry["album"] == ""
        else:
            assert database.persisted_paths == [{moved}] and database.entries[moved]["album"] == "Tender Buttons (Demos)"
            assert live_entry["album"] == "Tender Buttons (Demos)"
            index = library_album_index(state)
            assert [album.key for album in index.albums_with_any_track({moved})] == ["broadcast::tender buttons (demos)"]
            (source,) = index.albums_with_any_track({sibling})
            assert source.key == "broadcast::tender buttons" and len(source.tracks) == 11
        if edit == "postgres-album-move-fold-read-fails":
            # The moved track and its former album share that album's cover.
            assert live_entry["cover_inherited_from_structural_edit"] is True
            assert dict.__getitem__(file_cache, sibling)["cover_inherited_from_structural_edit"] is True
        return counts

    measure_scale_pair(run=run, **in_process_proof("py:routes/api_wave_a_asgi_routes.py#utilities_edit_tags"))


class _CorrectionsDatabase(_EditTagsDatabase):
    """The Edit Tags stand-in for a library with several albums holding pending display corrections, plus the
    reads only the corrections writer makes: the pending files, and each album's Problematic Files detail."""

    def __init__(self, entries, albums: dict[str, list[str]], counts: OperationCounts):
        super().__init__(entries, "", [], counts)
        self.albums = albums

    def build_album_payloads_by_track_paths(self, paths):
        albums = [{"key": key, "tracks": [{"path": path} for path in album_paths]}
                  for key, album_paths in self.albums.items() if set(paths) & set(album_paths)]
        self.statement(read=sum(len(album["tracks"]) for album in albums))
        return albums

    def pending_correction_albums(self, _config):
        pending = {key: [{"album_key": key, "library_id": 1, "track_file_id": index, "private_path": paths[0],
                          "text_corrections": _ARTIST_CORRECTION, "updated_at": "2026-12-22"}]
                   for index, (key, paths) in enumerate(self.albums.items())}
        self.statement(read=len(pending))
        return pending

    def build_problematic_file_detail_payload(self, album_key):
        from music_app.services.problem_suggestions import build_problem_suggestions

        paths = self.albums[album_key]
        self.statement(read=len(paths))
        return {"key": album_key, "name": self.entries[paths[0]]["album"], "album_artist": "Broadcast",
                "track_paths": paths, "tracks": [{"path": path} for path in paths],
                "suggested_edits": build_problem_suggestions(paths[0], self.entries[paths[0]])}

    def build_problematic_album_payload_by_track_paths(self, paths):
        self.statement(read=len(paths))
        return None

    def alias_to_canonical_for_names(self, names):
        self.statement(read=0)
        return {}

    def build_problem_suggestion_entries_by_paths(self, paths):
        found = {path: dict(self.entries[path]) for path in paths if path in self.entries}
        self.statement(read=len(found))
        return found


_MISDECODED_ARTIST = "\u00c3\u00a9milie Simon"
_ARTIST_CORRECTION = {"artist": {"original": _MISDECODED_ARTIST, "corrected": "\u00e9milie Simon", "kind": "decoded"}}
_SILENT_MP3: list[bytes] = []


def _write_tagged_mp3(path: Path, *, title: str, artist: str) -> None:
    from mutagen.id3 import ID3, TIT2, TPE1, TPE2

    if not _SILENT_MP3:
        import subprocess

        import imageio_ffmpeg

        made = subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
             "sine=frequency=440:duration=0.05:sample_rate=44100", "-codec:a", "libmp3lame", "-q:a", "9", "-f", "mp3", "-"],
            capture_output=True, check=True,
        )
        _SILENT_MP3.append(made.stdout)
    path.write_bytes(_SILENT_MP3[0])
    tags = ID3()
    tags.add(TIT2(encoding=3, text=[title]))
    tags.add(TPE1(encoding=3, text=[artist]))
    tags.add(TPE2(encoding=3, text=["Broadcast"]))
    tags.save(path)


def _correction_library(app, root: Path, track_count: int, pending_albums: int):
    """`pending_albums` 12-track albums, each with one mis-decoded track artist to correct, among `track_count`
    tracks; every album and cache entry the writer walks is counted."""
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.library_album_index import publish_library_albums

    album_cache, albums = {}, {}
    for album in range(pending_albums):
        name = f"Tender Buttons {album:03d}"
        album_root = root / "Broadcast" / name
        album_root.mkdir(parents=True)
        album_paths = []
        for number in range(1, 13):
            path = album_root / f"{number:02d}.mp3"
            # The first track's artist credit is mis-decoded: the display correction the writer writes, which
            # the save verifies against the file's own tags.
            artist = _MISDECODED_ARTIST if number == 1 else "Broadcast"
            if number == 1:
                _write_tagged_mp3(path, title=f"Song {number}", artist=artist)
                # A library's song, not one written this moment: a save opens such a file once more to be sure of it.
                os.utime(path, (1_700_000_000, 1_700_000_000))
            else:
                path.write_bytes(b"track")
            album_cache[str(path)] = {
                "path": str(path), "title": f"Song {number}", "album": name, "album_artist": "Broadcast",
                "artist": artist, "track_number": number, "year": 2005,
                "mtime": path.stat().st_mtime, "size": path.stat().st_size,
            }
            album_paths.append(str(path))
        albums[f"broadcast::{name.lower()}"] = album_paths
    unrelated_cache, unrelated_albums = {}, []
    for album_index in range(max(0, track_count - 12 * pending_albums) // 4):
        tracks = []
        for number in range(1, 5):
            path = f"/library/Artist {album_index:05d}/Album/{number:02d}.mp3"
            unrelated_cache[path] = {"path": path, "title": f"Track {number}", "album": "Album", "album_artist": f"Artist {album_index:05d}"}
            tracks.append(SimpleNamespace(path=path))
        unrelated_albums.append(SimpleNamespace(
            key=f"artist {album_index:05d}::album", name="Album", album_artist=f"Artist {album_index:05d}", year=None, tracks=tracks,
        ))
    counts = OperationCounts()
    published = _CountingAlbums(sorted(
        [*build_albums_from_file_cache(album_cache), *unrelated_albums], key=lambda album: album.album_artist.lower(),
    ))
    file_cache = _CountingFileCache({**unrelated_cache, **album_cache})
    state = app.state.library_state
    state.update({"file_cache": file_cache, "relation_views": {}, "separate_release_keys": set()})
    publish_library_albums(state, published)
    published.counts = file_cache.counts = counts
    database = _CorrectionsDatabase({path: dict.__getitem__(file_cache, path) for path in album_cache}, albums, counts)
    return database, counts


def _measure_corrections_writer(library_app, tmp_path, monkeypatch, track_count: int, pending_albums: int) -> OperationCounts:
    import asyncio

    from music_app.routes import api_wave_a_asgi_routes, library_data_corrections_asgi as corrections
    from music_app.services import edit_state, ignored_repairs, library_browse_postgres

    monkeypatch.setattr(ignored_repairs, "load_ignored_repair_keys", lambda _config: set())
    monkeypatch.setattr(api_wave_a_asgi_routes, "library_root_cache_identity", lambda _config: "contract-root")
    monkeypatch.setattr(api_wave_a_asgi_routes, "_apply_repairs_worker", lambda path, repairs: (path, True, sorted(repairs)))
    use_made_up_song_files(monkeypatch)
    database, counts = _correction_library(library_app, tmp_path / f"corrections-{track_count}-{pending_albums}", track_count, pending_albums)
    # The real builder even when an earlier size of the same test counted it: each size counts its own calls.
    real_builder = getattr(edit_state.build_albums_from_file_cache, "__wrapped__", edit_state.build_albums_from_file_cache)

    def counted_builder(*args, **kwargs):
        counts.builder_calls += 1
        return real_builder(*args, **kwargs)

    counted_builder.__wrapped__ = real_builder
    monkeypatch.setattr(edit_state, "build_albums_from_file_cache", counted_builder)
    _install_edit_tags_database(monkeypatch, database)
    monkeypatch.setattr(library_browse_postgres, "PostgresLibraryBrowseRepository", lambda _config: database)
    monkeypatch.setattr(corrections, "pending_correction_albums", database.pending_correction_albums)
    monkeypatch.setattr(corrections, "library_writes_tags", lambda _config: database.statement() or True)
    writer = corrections.LibraryDataCorrectionsWriter(library_app)
    with count_filesystem_and_media(monkeypatch, counts):
        written = asyncio.run(writer.write_pending())
    assert written == pending_albums
    assert sorted(database.persisted_paths, key=sorted) == sorted(({paths[0]} for paths in database.albums.values()), key=sorted)
    return counts


CORRECTIONS_WRITER = "py:routes/library_data_corrections_asgi.py#LibraryDataCorrectionsWriter._run"


def test_corrections_writer_contract_writes_one_pending_album_alike_at_production_track_count(
    library_app, tmp_path, monkeypatch,
):
    """One pass writes one pending album with the same work at 20 and 160,000 tracks: every counter equal.

    Measured 2026-12-22 (stand-in repository calls, not SQL): 18 at either size, 2 for the pass (whether the
    library writes tags, the pending rows) and 16 for the album (its detail, then a suggestion save).
    """
    measured = []

    def run(track_count):
        counts = _measure_corrections_writer(library_app, tmp_path, monkeypatch, track_count, 1)
        measured.append(counts)
        return counts

    measure_scale_pair(run=run, **_registered(CORRECTIONS_WRITER))
    small, large = (
        {name: value for name, value in vars(counts).items() if name != "by_thread"} for counts in measured
    )
    assert small == large, "a pending correction's work grew with the library"


@pytest.mark.parametrize("pending_albums", [1, 4, 16])
def test_corrections_writer_contract_grows_only_with_the_pending_albums(
    library_app, tmp_path, monkeypatch, pending_albums,
):
    counts = _measure_corrections_writer(library_app, tmp_path, monkeypatch, 2000, pending_albums)
    assert counts.sql_statements == 2 + 16 * pending_albums
    assert counts.membership_rows == 0


class _Rows:
    description = ("rows",)
    rowcount = -1

    def __init__(self, rows=()):
        self._rows = list(rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _PublishedGalleryDatabase:
    """Postgres double for a library of `track_count` tracks (12 per album)
    whose root gallery projection is published. Each read returns what its
    statement selects; a statement it does not know fails the contract."""

    page_cover: Path | None = None

    def __init__(self, track_count: int):
        self.album_count = max(1, track_count // 12)
        self.unknown: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def rollback(self):
        pass

    def close(self):
        pass

    def _occurrence(self, ordinal: int) -> dict[str, object]:
        return {
            "artist_id": ordinal, "artist_name": f"Artist {ordinal:06d}", "artist_sort_name": f"Artist {ordinal:06d}",
            "album_id": ordinal + 1, "album_key": f"artist {ordinal:06d}::album", "album_title": "Album",
            "album_release_year": 2000,
        }

    def _album_row(self, album_id: int) -> dict[str, object]:
        ordinal = album_id - 1
        return {
            **self._occurrence(ordinal),
            "album_cover_path": str(self.page_cover) if self.page_cover else None,
            "album_metadata": {"album_artist": f"Artist {ordinal:06d}", "artists": [f"Artist {ordinal:06d}"]},
            "track_id": album_id * 100, "track_key": f"album-{album_id}-track", "track_title": "Track",
            "disc_number": 1, "track_number": 1, "duration_seconds": 90,
            "file_private_path": f"/library/Artist {ordinal:06d}/Album/01.flac", "file_library_root_id": 1,
            "file_library_root_category": "main_library", "track_count": 12, "total_duration_seconds": 1080,
        }

    def execute(self, sql, params=None):
        text = " ".join(str(sql).split()).lower()
        params = params or {}
        if text.startswith(("set transaction", "set local enable_seqscan")):
            return _Rows()
        if "bootstrap_context_ready" in text:
            return _Rows([{"bootstrap_context_ready": 1}])
        if "to_regclass('library.gallery_projection_state')" in text:
            return _Rows([{"installed": True}])
        if "information_schema.columns" in text:
            return _Rows([{"compatible": True}])
        if "join library.gallery_projection_state state" in text:
            return _Rows([{"library_id": 1, "generation": 7}])
        if "from library.gallery_projection_snapshots" in text:
            sidebar = [
                {"artist": f"Artist {index:06d}", "artist_display": f"Artist {index:06d}", "count": 1}
                for index in range(self.album_count)
            ]
            return _Rows([{"revision": "r1", "sidebar": sidebar, "album_count": self.album_count, "occurrence_count": self.album_count}])
        if "select payload from library.gallery_projection_occurrences" in text:
            return _Rows(
                {"payload": self._occurrence(ordinal)}
                for ordinal in range(params["offset"], min(params["end"], self.album_count))
            )
        if "facts_album_ids" in params:
            return _Rows([])  # none of the page's artists has a split name, a collaboration or a Discogs stand-in
        if "gallery_album_ids" in params:
            return _Rows(self._album_row(album_id) for album_id in sorted(params["gallery_album_ids"]))
        if "alias_to_canonical" in text:
            return _Rows([{"alias_to_canonical": {}, "canonical_to_aliases": {}}])
        if "ignored_version_state as" in text and "manual_version_state as" in text:
            return _Rows([{"ignored_version_keys": [], "manual_version_links": {}}])
        if "from app.album_ratings" in text or "from app.album_disc_ratings" in text:
            return _Rows()
        self.unknown.append(text[-300:])
        return _Rows()


@pytest.fixture
def published_gallery(library_app, tmp_path, monkeypatch):
    """The Postgres library browse path, reading a published root gallery from
    the `_PublishedGalleryDatabase` stand-in at the browse connection seam."""
    import contextlib

    from music_app.routes import api_read_asgi_routes, web_asgi
    from music_app.services import covers, gallery_projection_postgres
    from music_app.services import library_browse_postgres as browse

    monkeypatch.setattr(
        api_read_asgi_routes, "select_runtime_persistence_adapter",
        lambda seam_id, _config: SimpleNamespace(seam_id=seam_id, effective_backend="postgres"),
    )
    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    # Background projection and display-variant work are their own registered entries.
    monkeypatch.setattr(gallery_projection_postgres, "_schedule_gallery_projection_refresh", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(covers, "queue_cover_display_variant_generation", lambda *_args, **_kwargs: None)
    cover = tmp_path / "page-cover.jpg"
    cover.write_bytes(b"cover")
    current: dict[str, object] = {}

    @contextlib.contextmanager
    def browse_connection(_database_url, **_options):
        yield CountingConnection(current["database"], current["counts"])

    monkeypatch.setattr(browse, "_pooled_connection", browse_connection)

    def install(track_count: int) -> tuple[_PublishedGalleryDatabase, OperationCounts]:
        database = _PublishedGalleryDatabase(track_count)
        database.page_cover = cover
        current.update(database=database, counts=OperationCounts())
        return database, current["counts"]

    return install


@pytest.mark.parametrize("route", [
    ("py:routes/api_read_asgi_routes.py#view_data", "/view-data", {"surface": "albums", "gallery_page_size": "50"}),
    ("py:routes/web_asgi.py#bootstrap_data", "/bootstrap-data", {"surface": "albums"}),
], ids=["view-data", "bootstrap-data"])
def test_root_gallery_route_contract_reads_one_published_page_at_production_track_count(
    library_app, published_gallery, monkeypatch, route,
):
    from music_app.services import covers

    interaction_id, path, query = route

    def run(track_count: int) -> OperationCounts:
        database, counts = published_gallery(track_count)

        def request():
            status, _headers, body = run_asgi_request(library_app, "GET", path, query=query)
            assert status == 200, body
            payload = decode_json(body)
            view = payload.get("initial_view", payload)
            albums = [album for group in view["artist_groups"] for album in group["albums"]]
            assert [album["key"] for album in albums] == [f"artist {index:06d}::album" for index in range(len(albums))]
            assert 0 < len(albums) <= 50
            assert view["album_count"] == database.album_count
            assert database.unknown == []

        request()
        counts.__init__()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            request()
        return counts

    measure_scale_pair(run=run, **_registered(interaction_id))


# The test actor's current library, whose covers the reference boundary names.
_COVER_LIBRARY_ID = 1


def _named_cover_path(app, reference: str | None) -> str | None:
    """The file a response's cover reference names in the test library."""
    named = app.state.cover_reference_store.resolve(_COVER_LIBRARY_ID, reference) if reference else None
    return named[0] if named else None


def _stand_in_ordered_cover_preflight(monkeypatch, routes, selected: dict[str, object]) -> list[set[str]]:
    """The single-cover saves' ordered-selection preflight: one indexed Postgres read of the selected
    album's tracks, here an album without an ordered selection."""
    checked: list[set[str]] = []

    class PreflightAdapter:
        def assert_legacy_cover_mutation_allowed(self, *, track_paths, deleting_source_path=None):
            assert set(track_paths) == set(selected["track_paths"])
            checked.append(set(track_paths))
            return {}

        def demote_single_ordered_cover_selection(self, *, track_paths):
            assert set(track_paths) == set(selected["track_paths"])
            return False

        def prepare_single_cover_save(self, *, track_paths):
            # Local select and save remote check and demote in this one read.
            assert set(track_paths) == set(selected["track_paths"])
            checked.append(set(track_paths))

    monkeypatch.setattr(routes, "select_scan_cache_adapter", lambda _config: PreflightAdapter())
    return checked


def _cover_lookup_library(app, root: Path, album_count: int) -> tuple[Path, list[str], OperationCounts]:
    """`album_count` sibling albums in the Main Library (folders and cache
    entries) plus one selected two-track album; returns its folder, its track
    paths, and the counts every cache walk is recorded in."""
    from PIL import Image

    main_root = root.resolve()
    library_cache = {}
    for index in range(album_count):
        sibling = main_root / f"Artist {index:04d}" / "Album" / "01.mp3"
        sibling.parent.mkdir(parents=True)
        sibling.write_bytes(b"track")
        library_cache[str(sibling)] = {"path": str(sibling), "title": "Track", "album": "Album", "album_artist": f"Artist {index:04d}"}
    album_root = main_root / "Selected" / "Album"
    album_root.mkdir(parents=True)
    track_paths = []
    for number in (1, 2):
        track = album_root / f"{number:02d}.mp3"
        track.write_bytes(b"track")
        track_paths.append(str(track))
        library_cache[str(track)] = {
            "path": str(track), "title": f"Song {number}", "album": "Album", "album_artist": "Selected", "track_number": number,
        }
    Image.new("RGB", (1200, 1200), "red").save(album_root / "front.jpg")
    _use_roots(app, {"main_library_roots": [{"id": "main", "path": str(main_root), "layout_mode": "artist"}]})
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services.library_album_index import publish_library_albums

    albums = _CountingAlbums([
        *build_albums_from_file_cache({path: library_cache[path] for path in track_paths}),
        *(SimpleNamespace(key=f"artist {index:04d}::album", tracks=[SimpleNamespace(path=path)])
          for index, path in enumerate(path for path in library_cache if path not in track_paths)),
    ])
    file_cache = _CountingFileCache(library_cache)
    state = app.state.library_state
    state.update({"file_cache": file_cache, "relation_views": {}})
    publish_library_albums(state, albums)
    counts = albums.counts = file_cache.counts = OperationCounts()
    return album_root, track_paths, counts


def _stub_cover_lookup_task_store(monkeypatch, current_counts):
    """The Postgres task store: a reusable-task lookup is one scoped row read (counted), and the
    guarded notification write is one transaction like the unguarded one."""
    from music_app.services import cover_lookup_tasks

    def load_reusable(*_args, **_kwargs):
        if current_counts.get("counts") is not None:
            current_counts["counts"].sql_statements += 1
        return None

    monkeypatch.setattr(cover_lookup_tasks, "load_reusable_cover_lookup_notification", load_reusable)
    # Reading one task back is one row read by id; the live run stays authoritative.
    monkeypatch.setattr(cover_lookup_tasks, "load_cover_lookup_notification", load_reusable)
    monkeypatch.setattr(cover_lookup_tasks, "upsert_guarded_cover_lookup_notifications", lambda *_args, **_kwargs: None)


def _indexed_cover_inventory(monkeypatch, app, album_root):
    """The local cover index as the worker publishes it: the selected album's folder listing is read
    from Postgres by root, never from the folder, so the route does no library-sized work for it."""
    listing = [{
        "path": str(album_root / "front.jpg"), "filename": "front.jpg", "is_squareish": True,
        "width": 1200, "height": 1200, "sha256": "a" * 64,
    }]
    worker = SimpleNamespace(
        repository=SimpleNamespace(
            root_for_tracks=lambda _paths: album_root,
            get=lambda _root: {"available": True, "complete": True, "candidates": listing},
        ),
        note_foreground_activity=lambda: None,
        request=lambda _root: None,
        request_context=lambda _paths: {"root_path": str(album_root)},
        recheck_context=lambda _paths: None,
        wait_for_context=lambda _paths, _since, _timeout: None,
        wait_for_listing=lambda _root, _since, _timeout: None,
        queue_depth=lambda: {}, finished_ticket=lambda: 0,
    )
    # Starlette's State keeps its attributes in one dict. Patched as an item, the worker is restored
    # however many times a contract installs it; an attribute patch can record the attribute as absent
    # and fail its own undo with a KeyError, aborting every undo queued behind it.
    monkeypatch.setitem(app.state._state, "local_cover_inventory", worker)


def test_cover_lookup_add_remote_route_contract_reads_only_the_selected_album_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes
    from music_app.services import covers

    from music_app.services import cover_lookup_tasks

    notified: list[str] = []
    # The Postgres notification store keeps the tasks it is given in one write.
    monkeypatch.setattr(
        cover_lookup_tasks, "upsert_cover_lookup_notifications",
        lambda _config, tasks: notified.extend(str(task.get("id")) for task, _revision in tasks),
    )
    match = {"id": "pasted-1", "image_url": "https://covers.example/front.jpg", "source": "manual", "width": 1200, "height": 1200}
    # Fetching the pasted pages is provider network work outside this contract.
    monkeypatch.setattr(api_wave_d_asgi_routes, "add_manual_cover_candidates_from_urls", lambda urls, **_kwargs: [dict(match)])
    current_counts = {"counts": None}
    _stub_cover_lookup_task_store(monkeypatch, current_counts)

    def run(album_count: int) -> OperationCounts:
        album_root, track_paths, counts = _cover_lookup_library(library_app, tmp_path / f"main-{album_count}", album_count)
        current_counts["counts"] = counts
        _indexed_cover_inventory(monkeypatch, library_app, album_root)

        def request():
            status, _headers, body = run_asgi_request(
                library_app, "POST", "/utilities/cover-lookup/add-remote",
                json_body={"album": {"name": "Album", "album_artist": "Selected", "tracks": [{"path": path} for path in track_paths]},
                           "urls": ["https://covers.example/album"]},
            )
            assert status == 200, body
            payload = decode_json(body)
            assert [item["id"] for item in payload["task"]["possible_matches"]] == ["pasted-1"]
            # The gallery names the album's local covers only by reference.
            assert "album_root" not in payload["gallery"]
            assert [_named_cover_path(library_app, item["candidate_cover_ref"])
                    for item in payload["gallery"]["local_covers"]] == [str(album_root / "front.jpg")]

        request()
        counts.__init__()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            request()
        return counts

    # BI-20 (audit 2026-12-09): the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets.
    measure_in_process_proof(
        interaction_id="py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_add_remote", small=20, large=1_000, run=run,
        budgets={"candidate_rows": 0, "membership_rows": 0, "filesystem_enumerations": 1, "stat_calls": 18, "open_calls": 0,
                 "media_parses": 0},
        growth=("stat_calls", 0),
    )


def test_cover_lookup_additional_artwork_remove_route_contract_reads_only_the_selected_album_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    """The second artbox's remove route reads and checks only the selected album. (Its choose route has its own
    contract below; this one shared that test's name, so the later definition hid it and the remove entry was
    never measured.)"""
    route = "additional-artwork/remove"
    from music_app.routes import api_wave_d_asgi_routes
    from music_app.services import album_additional_artworks_postgres, covers, library_browse_postgres

    saved: list[tuple[str, dict[str, object]]] = []

    class AlbumIdentity:
        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return 7

    class SelectedAlbumDetail:
        def __init__(self, _config, **_kwargs):
            pass

        def album_cover_by_id(self, album_id):
            return {"id": album_id, "cover_path": None}

    class Artworks:
        """The Postgres artwork rows: one write of the chosen slot."""

        def __init__(self, _config):
            pass

        def save(self, **values):
            saved.append(("save", values))
            return [{"slot": values["slot"]}]

        def remove(self, **values):
            saved.append(("remove", values))
            return []

    monkeypatch.setattr(api_wave_d_asgi_routes, "AlbumCoverCandidateSnapshotRepository", AlbumIdentity)
    monkeypatch.setattr(library_browse_postgres, "PostgresLibraryBrowseRepository", SelectedAlbumDetail)
    monkeypatch.setattr(album_additional_artworks_postgres, "AlbumAdditionalArtworkRepository", Artworks)
    interaction = "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_additional_artwork_remove"

    def run(album_count: int) -> OperationCounts:
        album_root, track_paths, counts = _cover_lookup_library(library_app, tmp_path / f"{route[-6:]}-{album_count}", album_count)
        _indexed_cover_inventory(monkeypatch, library_app, album_root)
        payload = {"album": {"name": "Album", "album_artist": "Selected", "tracks": [{"path": path} for path in track_paths]},
                   "slot": 1, "source_kind": "local", "source_path": str(album_root / "front.jpg")}

        def request():
            saved.clear()
            status, _headers, body = run_asgi_request(library_app, "POST", f"/utilities/cover-lookup/{route}", json_body=payload)
            assert status == 200, body
            assert decode_json(body)["album_id"] == 7
            assert [kind for kind, _values in saved] == ["remove"]

        request()
        counts.__init__()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            request()
        return counts

    # BI-20 (audit 2026-12-09): the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets.
    measure_in_process_proof(
        interaction_id=interaction, small=20, large=1_000, run=run,
        budgets={"filesystem_enumerations": 1, "stat_calls": 4, "path_resolves": 7},
        growth=("stat_calls", 0),
    )


def test_cover_lookup_local_select_route_contract_reads_only_the_selected_album_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    from contextlib import nullcontext

    from music_app.routes import api_wave_d_asgi_routes
    from music_app.services import covers, library_browse_postgres, user_cover_choice

    selected: dict[str, object] = {}

    class SelectedAlbumRepository:
        """The Postgres browse reads of the selected album."""

        def __init__(self, _config, **_kwargs):
            pass

        def build_album_payloads_by_track_paths(self, _track_paths):
            return [{"tracks": [{"path": path} for path in selected["track_paths"]]}]

        def build_track_file_entries_by_paths(self, track_paths):
            cache = library_app.state.library_state["file_cache"]
            return {path: dict(cache[path]) for path in track_paths}

    monkeypatch.setattr(library_browse_postgres, "PostgresLibraryBrowseRepository", SelectedAlbumRepository)
    monkeypatch.setattr(api_wave_d_asgi_routes, "PostgresLibraryBrowseRepository", SelectedAlbumRepository)
    persisted: list[tuple[set[str], str]] = []

    def persist_cover_selection(track_paths, cover_path, *, commit_guard, prepare_selection, **_options):
        # The Postgres cover-selection commit for the selected tracks, settling the clicked image as it does.
        prepare_selection(None)
        persisted.append((set(track_paths), str(cover_path)))
        return commit_guard(lambda: {"album_rows_updated": 1, "track_file_rows_updated": len(track_paths)})

    monkeypatch.setattr(api_wave_d_asgi_routes, "persist_cover_selection_for_tracks", persist_cover_selection)
    preflights = _stand_in_ordered_cover_preflight(monkeypatch, api_wave_d_asgi_routes, selected)
    read_chosen_image = user_cover_choice.read_chosen_image
    # One indexed Postgres read of the clicked file's recorded automatic writes; none is recorded here.
    monkeypatch.setattr(user_cover_choice, "_automatic_writes", lambda _connection, _path, accept=False: [
        {"accepted_order": 1, "album_id": None, "write_id": None, "revision": None, "is_current": None},
    ] if accept else [])
    monkeypatch.setattr(user_cover_choice, "_claim_file", lambda _connection, _chosen: False)
    monkeypatch.setattr(
        user_cover_choice, "read_chosen_image",
        lambda _connect, path: read_chosen_image(nullcontext, path),
    )

    def run(album_count: int) -> OperationCounts:
        album_root, track_paths, counts = _cover_lookup_library(library_app, tmp_path / f"main-{album_count}", album_count)
        selected["track_paths"] = track_paths
        # The lookup gallery named the local image as a candidate before the user picked it.
        source_ref = library_app.state.cover_reference_store.references_for(
            _COVER_LIBRARY_ID, {str(album_root / "front.jpg"): "candidate"},
        )[str(album_root / "front.jpg")]

        def request():
            status, _headers, body = run_asgi_request(
                library_app, "POST", "/utilities/cover-lookup/local-select",
                json_body={"album": {"name": "Album", "album_artist": "Selected", "tracks": [{"path": path} for path in track_paths]},
                           "source_cover_ref": source_ref},
            )
            assert status == 200, body
            # Owner 2026-12-06: the clicked file itself is the cover; nothing is copied to cover.jpg.
            assert _named_cover_path(library_app, decode_json(body)["selected_cover_ref"]) == str(album_root / "front.jpg")
            assert persisted[-1] == (set(track_paths), str(album_root / "front.jpg"))
            assert preflights[-1] == set(track_paths)

        request()
        counts.__init__()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            request()
        return counts

    # BI-20 (audit 2026-12-09): the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets.
    measure_in_process_proof(
        interaction_id="py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_local_select", small=20, large=1_000, run=run,
        budgets={"candidate_rows": 0, "membership_rows": 0, "filesystem_enumerations": 0, "stat_calls": 25, "open_calls": 5,
                 "media_parses": 1},
        growth=("stat_calls", 0),
    )


class _ArtboxConnection:
    """Postgres for the second-artbox save: its clicked-image and artbox statements, each scoped to one file or album."""

    def __init__(self, stored):
        self._stored = stored

    def execute(self, query, _params=None):
        from music_app.services import album_additional_artworks_postgres, artbox_same_picture, user_cover_choice

        rows = []
        if query == artbox_same_picture.ARTBOX_PICTURES_SQL:
            # The same-picture rule's one keyed row (owner 2026-12-08): both artboxes and the folder's signatures.
            rows = [{"first_artbox": [], "second_artbox": [self._stored["source"]], "signatures": {}}]
        if query == user_cover_choice._ACCEPT_AND_READ_AUTOMATIC_WRITES_SQL:
            rows = [{"accepted_order": 1, **write} for write in self._stored["automatic_writes"]] or [
                {"accepted_order": 1, "album_id": None, "write_id": None, "revision": None, "is_current": None}]
        elif query == user_cover_choice._AUTOMATIC_WRITES_SQL:
            rows = list(self._stored["automatic_writes"])
        elif query == user_cover_choice._CLAIM_FILE_SQL:
            rows = [{"accepted_order": 1, "newer": False}]
        elif query == user_cover_choice._RECORD_WRITE_BACK_SQL:
            rows = [{"private_path": path, "origin": "automatic"} for path in self._stored["track_paths"]]
        elif query == album_additional_artworks_postgres._SAVE_SQL:
            rows = [{"slot": 1, "source_kind": "local", "cover_path": self._stored["source"], "remote_url": None}]
        return SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: rows[0] if rows else None,
                               description=True, rowcount=-1)

    def commit(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def test_cover_lookup_additional_artwork_route_contract_reads_only_the_selected_album_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    """One normal save plus one save that writes back over an automatic write: the budgets are the two saves' sum."""
    import hashlib
    import os

    from music_app.routes import api_wave_d_asgi_routes
    from music_app.services import (
        album_additional_artworks_postgres, covers, library_browse_postgres, postgres_connections, user_cover_choice,
    )

    current: dict[str, object] = {"counts": OperationCounts(), "automatic_writes": [], "job_write": None}

    def scoped_read():
        current["counts"].sql_statements += 1

    class SelectedAlbumRepository:
        """The Postgres reads of the selected album; each is one scoped statement."""

        def __init__(self, _config, **_kwargs):
            pass

        def build_album_payloads_by_track_paths(self, _track_paths):
            scoped_read()
            return [{"tracks": [{"path": path} for path in current["track_paths"]]}]

        def album_cover_by_id(self, _album_id):
            scoped_read()
            return {"cover_path": ""}

    def lease(*_args, **_kwargs):
        current["counts"].pool_leases += 1
        return CountingConnection(_ArtboxConnection(current), current["counts"])

    def album_identity(*_args):
        scoped_read()
        return None, 41, None

    read_chosen_images = user_cover_choice.read_chosen_images

    def read_then_wait(connect, paths):
        chosen = read_chosen_images(connect, paths)
        if current["job_write"]:  # an automatic job replaces the clicked file and commits while the save waits
            prepared, current["automatic_writes"] = current["job_write"]
            os.replace(prepared, paths[0])
        return chosen

    monkeypatch.setattr(library_browse_postgres, "PostgresLibraryBrowseRepository", SelectedAlbumRepository)
    monkeypatch.setattr(api_wave_d_asgi_routes, "PostgresLibraryBrowseRepository", SelectedAlbumRepository)
    monkeypatch.setattr(api_wave_d_asgi_routes, "_resolved_snapshot_album_context", album_identity)
    monkeypatch.setattr(postgres_connections, "leased_connection", lease)
    monkeypatch.setattr(album_additional_artworks_postgres, "_pooled_connection", lease)
    monkeypatch.setattr(user_cover_choice, "read_chosen_images", read_then_wait)
    invalidated: list[set[str]] = []

    def invalidate_artwork_listing(paths):
        scoped_read()
        invalidated.append(set(paths))

    monkeypatch.setitem(library_app.state.config, "_LOCAL_COVER_INVENTORY",
                        SimpleNamespace(invalidate_paths=invalidate_artwork_listing))

    def run(album_count: int) -> OperationCounts:
        album_root, track_paths, counts = _cover_lookup_library(library_app, tmp_path / f"main-{album_count}", album_count)
        source = album_root / "front.jpg"
        clicked = source.read_bytes()
        current.update(counts=OperationCounts(), track_paths=track_paths, source=str(source), automatic_writes=[],
                       job_write=None)
        # The lookup gallery named the local image as a candidate before the user picked it.
        source_ref = library_app.state.cover_reference_store.references_for(
            _COVER_LIBRARY_ID, {str(source): "candidate"},
        )[str(source)]
        prepared = album_root.parent / "job-write.tmp"
        prepared.write_bytes(clicked + b"\0")
        job_write = (prepared, [{
            "album_id": 7, "revision": hashlib.sha256(clicked + b"\0").hexdigest(), "write_id": "job-write",
            "is_current": True,
        }])

        def request():
            status, _headers, body = run_asgi_request(
                library_app, "POST", "/utilities/cover-lookup/additional-artwork",
                json_body={"album": {"name": "Album", "album_artist": "Selected", "tracks": [{"path": path} for path in track_paths]},
                           "slot": 1, "covers": [{"source_kind": "local", "source_cover_ref": source_ref}]},
            )
            assert status == 200, body

        request()
        counts.__init__()
        current["counts"] = counts
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            request()
            current["job_write"] = job_write
            request()
        current["job_write"] = None
        assert source.read_bytes() == clicked, "the write-back did not run"
        assert invalidated[-1] == set(track_paths), "the artwork listing is refreshed for more than the album"
        entries = library_app.state.library_state["file_cache"]
        assert all(entries[path]["cover_revision"] == hashlib.sha256(clicked).hexdigest() for path in track_paths)
        return counts

    # BI-20 (audit 2026-12-09): the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets. sql_statements 21 and
    # returned_rows 11: one keyed same-picture check per save.
    measure_in_process_proof(
        interaction_id="py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_additional_artwork", small=20, large=1_000, run=run,
        budgets={"candidate_rows": 0, "membership_rows": 0, "filesystem_enumerations": 0, "stat_calls": 15, "path_resolves": 27,
                 "open_calls": 5, "media_parses": 1, "sql_statements": 21, "returned_rows": 11, "pool_leases": 4},
        growth=("stat_calls", 0),
    )


def test_cover_lookup_save_remote_route_contract_reads_only_the_selected_album_at_production_library_size(
    library_app, tmp_path, monkeypatch,
):
    from music_app.routes import api_wave_d_asgi_routes
    from music_app.services import cover_lookup_tasks, covers

    # The Postgres notification store keeps the tasks it is given in one write.
    monkeypatch.setattr(cover_lookup_tasks, "upsert_cover_lookup_notifications", lambda *_args, **_kwargs: None)

    class SnapshotRepository:
        """The Postgres candidate-snapshot store resolves the selected album."""

        def __init__(self, _config):
            pass

        def resolve_album_id_for_track_paths(self, *, track_paths):
            return 7

    monkeypatch.setattr(api_wave_d_asgi_routes, "AlbumCoverCandidateSnapshotRepository", SnapshotRepository)
    # The save's accepted order (0322): one nextval, whatever the library's size.
    monkeypatch.setattr(api_wave_d_asgi_routes, "_accept_cover_save", lambda _config: 1)
    queued: list[tuple[str, set[str]]] = []
    # Downloading and saving the image runs on its own registered worker.
    monkeypatch.setattr(
        api_wave_d_asgi_routes, "queue_cover_lookup_save_remote_task",
        lambda task_id, _album_root, track_paths, candidate_id, *_args, **_kwargs: queued.append((candidate_id, set(track_paths))),
    )
    selected: dict[str, object] = {}
    preflights = _stand_in_ordered_cover_preflight(monkeypatch, api_wave_d_asgi_routes, selected)
    match = {"id": "remote-1", "url": "https://covers.example/front.jpg", "source": "musicbrainz", "art_kind": "cover", "width": 1200, "height": 1200}

    current_counts = {"counts": None}
    _stub_cover_lookup_task_store(monkeypatch, current_counts)

    def run(album_count: int) -> OperationCounts:
        album_root, track_paths, counts = _cover_lookup_library(library_app, tmp_path / f"main-{album_count}", album_count)
        current_counts["counts"] = counts
        _indexed_cover_inventory(monkeypatch, library_app, album_root)
        album = {"id": 7, "name": "Album", "album_artist": "Selected", "tracks": [{"path": path} for path in track_paths]}
        selected["track_paths"] = track_paths
        task_id, _cancel = cover_lookup_tasks.create_cover_lookup_task(album, set(track_paths), config=library_app.state.config)
        cover_lookup_tasks.update_cover_lookup_task(
            task_id, config=library_app.state.config, possible_matches=[dict(match)], status="completed",
        )

        def request():
            status, _headers, body = run_asgi_request(
                library_app, "POST", "/utilities/cover-lookup/save-remote",
                json_body={"album": album, "task_id": task_id, "candidate_id": "remote-1"},
            )
            assert status == 200, body
            assert _named_cover_path(library_app, decode_json(body)["optimistic_cover_ref"]) == str(album_root / "cover.jpg")
            assert queued[-1] == ("remote-1", set(track_paths))
            assert preflights[-1] == set(track_paths)

        request()
        counts.__init__()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            request()
        return counts

    # BI-20 (audit 2026-12-09): the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets.
    measure_in_process_proof(
        interaction_id="py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_save_remote", small=20, large=1_000, run=run,
        budgets={"candidate_rows": 0, "membership_rows": 0, "filesystem_enumerations": 0, "stat_calls": 12, "open_calls": 0,
                 "media_parses": 0},
        growth=("stat_calls", 0),
    )


def _problematic_rows(track_count: int) -> list[dict[str, object]]:
    """Inventory rows for `track_count` tracks, 12 per album; the first album
    has a mis-decoded title."""
    rows = []
    for track_index in range(track_count):
        album_index = track_index // 12
        artist = "Broadcast" if album_index == 0 else f"Artist {album_index:05d}"
        title = "Ã‰tÃ©" if track_index == 0 else f"Song {track_index}"
        path = f"/library/{artist}/Tender Buttons/{track_index % 12 + 1:02d}.mp3"
        rows.append({
            "album_id": album_index + 1, "album_key": f"{artist.casefold()}::tender buttons",
            "album_title": "Tender Buttons", "album_release_year": 2005, "album_cover_path": None,
            "album_metadata": {"album_artist": artist, "artists": [artist]}, "artist_name": artist,
            "track_id": track_index + 1, "track_key": f"track-{track_index}", "track_title": title,
            "track_number": track_index % 12 + 1, "disc_number": 1, "duration_seconds": 90,
            "file_private_path": path,
            "file_entry": {"path": path, "album": "Tender Buttons", "album_artist": artist, "artist": artist,
                           "title": title, "year": 2005, "track_number": track_index % 12 + 1, "disc_number": 1},
            "ignored_repair_keys": [], "separate_release_keys": [], "duplicate_file_count": 1,
        })
    return rows


class _DetailConnection:
    """The detail request's one connection: the index's listed-as-missing read and the read of the
    ignored-repair intents a held publication kept (deadlock part 3), each counted. Nothing else reaches it."""

    PENDING = (
        {"id": 1, "action": "upsert", "repair_keys": ["broadcast::tender buttons::problem-album::missing-cover-art"],
         "album_keys": {"broadcast::tender buttons::problem-album::missing-cover-art": "broadcast::tender buttons"},
         "remove_keys": []},
        {"id": 2, "action": "delete", "repair_keys": None, "album_keys": {}, "remove_keys": []},
    )

    def __init__(self, counts, current):
        self.counts, self.current = counts, current

    def execute(self, sql, params=None):
        text = str(sql)
        if text.startswith("SET LOCAL"):
            return SimpleNamespace(fetchall=lambda: [])
        if "%(missing_reasons)s::text[] as missing" in text:
            # problematic_index.listed_as_missing: the index lists this album as present.
            self.current["asked_the_index"] = True
            self.counts.sql_statements += 1
            self.counts.returned_rows += 1
            return SimpleNamespace(fetchone=lambda: {"missing": False})
        if "library.ignored_repair_intents" in text:
            self.counts.sql_statements += 1
            # Scoped to the album's own rows: its key and its files, never every pending intent.
            selected = self.current["selected"]
            assert set(params["identities"]) == {"broadcast::tender buttons", *(row["file_private_path"] for row in selected)}
            assert "scope_identities && %(identities)s::text[]" in text
            rows = [dict(intent) for intent in self.PENDING]
            # The Unignore names the stored file rule of the encoding problem's file, wherever it now lies.
            rows[1]["repair_keys"] = [f"{selected[0]['file_private_path']}::problem-file::encoding-problem"]
            self.counts.pending_intent_rows += len(rows)
            return SimpleNamespace(fetchall=lambda: rows)
        if "%(paths)s::text[]" in text and "as physical_parent" in text:
            # The mixed rows' folders (2026-11-25), keyed by the album's own mixed files.
            self.counts.sql_statements += 1
            assert set(params["paths"]) <= {row["file_private_path"] for row in self.current["selected"]}
            rows = [{"private_path": path, "library_root_id": 1, "physical_parent": path.rsplit("/", 1)[0]}
                    for path in params["paths"]]
            self.counts.returned_rows += len(rows)
            return SimpleNamespace(fetchall=lambda: rows)
        if "unnest(%(roots)s::bigint[], %(parents)s::text[])" in text:
            # Those folders' files, read by folder: the album's own files there and one neighbour album's file.
            self.counts.sql_statements += 1
            rows = [
                {"library_root_id": 1, "physical_parent": parent, "album": album, "album_artist": "Broadcast", "year": "2005"}
                for parent in params["parents"]
                for album in ("Tender Buttons", "Neighbour")
            ]
            self.counts.returned_rows += len(rows)
            return SimpleNamespace(fetchall=lambda: rows)
        raise AssertionError(f"an unexpected statement on the detail's connection: {text[:120]}")

# Mixed-folder candidates belong to the Postgres projection: only that backend has them.
# The routes never build a detail from the in-memory library (review pass 1): they answer 409 without Postgres
# (test_api_read_asgi_routes), so this contract measures the Postgres path only.
@pytest.mark.parametrize("candidate_folders", [0, 1, 5])
@pytest.mark.parametrize("route", [
    ("py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail", "/utilities/problematic-files/broadcast::tender buttons", {}),
    ("py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail_query", "/utilities/problematic-files/detail",
     {"album_key": "broadcast::tender buttons"}),
], ids=["path", "query"])
def test_problematic_file_detail_route_contract_reads_only_the_selected_album_at_production_track_count(
    library_app, monkeypatch, route, candidate_folders,
):
    """The strict multi-album folder verdict comes in the keyed row read itself (2026-11-24). Mixed rows name what
    differs across their folders (2026-11-25): two keyed statements read those folders' files, whatever the
    library's size."""
    from music_app.routes import api_read_asgi_routes
    from music_app.services import library_browse_postgres, problematic_albums, problematic_index

    interaction_id, path, query = route
    # The server's path (6.5, 11-24): the persisted index is on, so a Postgres detail first asks it whether the
    # album is listed as missing (tests/py/conftest.py switches it off for every other test).
    monkeypatch.setenv(problematic_index.ENABLED_KEY, "1")
    # The Postgres rule-state store holds no ignored repairs for this library.
    monkeypatch.setattr(problematic_albums, "load_ignored_repair_keys", lambda _config: set())
    current: dict[str, object] = {}
    monkeypatch.setattr(
        api_read_asgi_routes, "select_runtime_persistence_adapter",
        lambda seam_id, _config: SimpleNamespace(seam_id=seam_id, effective_backend="postgres"),
    )
    repository = library_browse_postgres.PostgresLibraryBrowseRepository

    def selected_album_rows():
        rows = [dict(row) for row in current["rows"] if row["album_key"] == "broadcast::tender buttons"]
        for index, row in enumerate(rows):
            if candidate_folders:
                # The selected album's files spread over the candidate folders the SQL marked mixed.
                folder = f"/library/Shared {index % candidate_folders}"
                row["file_private_path"] = f"{folder}/{index:02d}.mp3"
                row["file_entry"] = {**row["file_entry"], "path": row["file_private_path"]}
                row["file_mixed_album_folder"] = True
        # The encoding problem's file rule is stored; a held publication keeps its Unignore pending.
        rows[0]["ignored_repair_keys"] = [f"{rows[0]['file_private_path']}::problem-file::encoding-problem"]
        # The album's known artist comes with its rows, not in a statement of its own.
        for row in rows:
            row["album_musicbrainz_artist"] = {
                "album_id": 1, "mbid": "00000000-0000-4000-8000-000000000001", "canonical_name": "Broadcast",
                "disambiguation": None, "discogs_artist_id": 101, "tag_differs": False, "split": False,
            }
        return rows

    def execute_problematic_sql(_connection, _database_url, _build_sql, params):
        # The keyed Postgres read of the album's rows (`album_id = any(%(album_ids)s)`), uncounted as before.
        assert params == {"album_ids": [1]}
        rows = current["selected"] = selected_album_rows()
        current["counts"].candidate_rows += len(rows)
        return SimpleNamespace(fetchall=lambda: rows)

    # The real loader runs: its keyed reads answer above; the pending intents laid over the rows
    # (deadlock part 3) go through the request's connection.
    monkeypatch.setattr(library_browse_postgres, "_execute_problematic_sql", execute_problematic_sql)
    # The server serves only with ready stored duplicate results (problematic_index.refuse_to_serve_until_ready),
    # so the detail lists its copies from them: one keyed read of the album and its stored result, uncounted as
    # the candidate read it replaced was. Opening a detail never runs the duplicate checks themselves
    # (tests/py/test_problematic_detail_stored_duplicates.py counts both).
    monkeypatch.setattr(problematic_index, "duplicate_results_readable", lambda _repository, **_options: True)

    def stored_duplicates(_connection, keys):
        assert keys == ["broadcast::tender buttons"]
        return [1], {}

    def duplicate_check(*_args, **_options):
        raise AssertionError("opening a detail ran a duplicate check")

    monkeypatch.setattr(library_browse_postgres, "_albums_with_stored_duplicate_results", stored_duplicates)
    for check in ("_load_duplicate_candidate_album_ids", "_artist_family_for_rows", "_duplicate_sources_from_rows"):
        monkeypatch.setattr(library_browse_postgres, check, duplicate_check)

    def load_relation_alias_maps(_self, **_options):
        # One Postgres read of the relation alias maps per request.
        current["counts"].sql_statements += 1
        return {"alias_to_canonical": {}}

    def load_missing_album_rows(_self, album_key=None, **_options):
        # The keyed missing-album read (`where album_key = ...`); this album is present.
        selected: list[dict[str, object]] = []
        current["counts"].candidate_rows += len(selected)
        return selected

    @contextlib.contextmanager
    def browse_connection_context(_self):
        # The request leases one pooled connection for all of its reads.
        current["counts"].pool_leases += 1
        yield _DetailConnection(current["counts"], current)

    monkeypatch.setattr(repository, "_load_relation_alias_maps", load_relation_alias_maps)
    monkeypatch.setattr(repository, "_load_missing_album_rows", load_missing_album_rows)
    monkeypatch.setattr(repository, "_browse_connection_context", browse_connection_context)

    def run(track_count: int) -> OperationCounts:
        counts = OperationCounts()
        current.update(rows=_problematic_rows(track_count), counts=counts)
        status, _headers, body = run_asgi_request(library_app, "GET", path, query=query)
        assert status == 200, body
        payload = decode_json(body)
        assert payload["key"] == "broadcast::tender buttons"
        assert len(payload["tracks"]) == 12
        assert "Encoding problem" in payload["problem_reasons"]
        # The detail's index marker: it asked the persisted index first, as the server does.
        assert current.pop("asked_the_index", False)
        # The pending Ignore and Unignore show as made: the cover problem is ignored, the encoding problem back.
        assert "Missing cover art" not in payload["problem_reasons"]
        assert not payload.get("album_problem_rows")
        # The index's listed-as-missing read (1 row), the alias read and the pending-intents read, with any
        # number of candidate folders. The intents read returns this album's two kept intents.
        folder_statements = 2 if candidate_folders else 0
        assert counts.sql_statements == 3 + folder_statements
        # The listed-as-missing row; with mixed folders, the 12 mixed files' folders and two files per folder.
        assert counts.returned_rows == 1 + (12 + 2 * candidate_folders if candidate_folders else 0)
        assert counts.pending_intent_rows == 2
        # Find on MusicBrainz and Find on Discogs open the known artist pages.
        assert payload["musicbrainz_artist"]["musicbrainz_url"].endswith("/artist/00000000-0000-4000-8000-000000000001")
        assert payload["musicbrainz_artist"]["discogs_url"] == "https://www.discogs.com/artist/101"
        if candidate_folders:
            mixed = [row for row in payload["track_problem_rows"] if "Mixed album metadata in one folder" in row["reasons"]]
            assert mixed and all([value["label"] for value in row["current_values"]][:1] == ["Album"] for row in mixed)
        return counts

    # The registered contract's scanned_rows and its growth are the real database's (audit 2026-12-09, BI-20:
    # test_problematic_files_scanned_rows_postgres); this proof measures the other budgets.
    measure_scale_pair(run=run, registry=_PROBLEMATIC_DETAIL_IN_PROCESS_CONTRACTS, **_registered(
        interaction_id, _PROBLEMATIC_DETAIL_IN_PROCESS_CONTRACTS))


_SEPARATE_RELEASE_KEY = "broadcast::tender buttons"
_SEPARATE_RELEASE_STORED_KEY = "broadcast & trish keenan::tender buttons"


def _separate_release_rows(track_count: int) -> list[dict[str, object]]:
    """`_problematic_rows`, with the first album a release the owner separated by year: stored under a composite
    artist credit, its canonical album artist Broadcast, six tracks from 2005 and six from 2006."""
    rows = _problematic_rows(track_count)
    for row in rows:
        if row["album_id"] != 1:
            continue
        year = 2005 if row["track_number"] <= 6 else 2006
        row.update(album_key=_SEPARATE_RELEASE_STORED_KEY, album_release_year=None,
                   separate_release_keys=[_SEPARATE_RELEASE_KEY], file_entry={**row["file_entry"], "year": year})
    return rows


class _SeparateReleaseDetailConnection:
    """A separate-release detail's one connection. An album read the index does not drive answers with every
    album of the library, as Postgres does for an unscoped read, so a whole-library read shows in returned_rows."""

    def __init__(self, counts, current):
        self.counts, self.current = counts, current

    def _albums(self, album_ids=None):
        identities = {}
        for row in self.current["rows"]:
            if album_ids is None or row["album_id"] in album_ids:
                identities.setdefault(row["album_id"], {
                    "album_key": row["album_key"], "album_title": row["album_title"],
                    "album_artist": row["album_metadata"]["album_artist"], "album_edition": None,
                })
        return list(identities.values())

    def execute(self, sql, params=None):
        text = " ".join(str(sql).split())
        if text.startswith("SET LOCAL"):
            return SimpleNamespace(fetchall=lambda: [])
        self.counts.sql_statements += 1
        if "%(missing_reasons)s::text[] as missing" in text:
            self.counts.returned_rows += 1
            return SimpleNamespace(fetchone=lambda: {"missing": False})
        if "library.ignored_repair_intents" in text:
            return SimpleNamespace(fetchall=lambda: [])
        if "library.problematic_index_items" in text and "item_key" in (params or {}):
            # The persisted index names the item's albums by key, in the local library only.
            self.current["asked_the_index"] = True
            assert params["item_key"] == f"{_SEPARATE_RELEASE_KEY}::year::2005"
            assert params["release_key"] == _SEPARATE_RELEASE_KEY
            assert "owners.owner_key = 'local-bootstrap-owner'" in text
            rows = self._albums({1})
        elif "library.local_albums" in text:
            rows = self._albums()  # an unscoped album read: every album of the library
        else:
            raise AssertionError(f"an unexpected statement on the detail's connection: {text[:120]}")
        self.counts.returned_rows += len(rows)
        return SimpleNamespace(fetchall=lambda: rows)


@pytest.mark.parametrize("route", [
    ("py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail",
     f"/utilities/problematic-files/{_SEPARATE_RELEASE_KEY}::year::2005", {}),
    ("py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail_query", "/utilities/problematic-files/detail",
     {"album_key": f"{_SEPARATE_RELEASE_KEY}::year::2005"}),
], ids=["path", "query"])
def test_separate_release_detail_route_contract_reads_no_album_list_at_production_track_count(
    library_app, monkeypatch, route,
):
    """Owner (2026-12-08): a separated release's year item (`<release key>::year::<year>`) opened its detail by
    reading every album of the library, to find the albums whose canonical artist credit names the release. Its
    albums come from the persisted index instead (the item's tracks, read by key): the same statements and rows
    at 20 and 160,000 tracks."""
    from music_app.routes import api_read_asgi_routes
    from music_app.services import library_browse_postgres, problematic_index

    interaction_id, path, query = route
    monkeypatch.setenv(problematic_index.ENABLED_KEY, "1")
    monkeypatch.setattr(
        api_read_asgi_routes, "select_runtime_persistence_adapter",
        lambda seam_id, _config: SimpleNamespace(seam_id=seam_id, effective_backend="postgres"),
    )
    repository = library_browse_postgres.PostgresLibraryBrowseRepository
    current: dict[str, object] = {}

    def execute_problematic_sql(_connection, _database_url, _build_sql, params):
        assert params == {"album_ids": [1]}
        rows = [dict(row) for row in current["rows"] if row["album_id"] == 1]
        current["counts"].candidate_rows += len(rows)
        return SimpleNamespace(fetchall=lambda: rows)

    def stored_duplicates(_connection, keys):
        # The year item is no stored album; the album stored under the composite credit is.
        return ([1], {}) if keys == [_SEPARATE_RELEASE_STORED_KEY] else ([], {})

    def load_relation_alias_maps(_self, **_options):
        current["counts"].sql_statements += 1
        return {"alias_to_canonical": {}}

    @contextlib.contextmanager
    def browse_connection_context(_self):
        current["counts"].pool_leases += 1
        yield _SeparateReleaseDetailConnection(current["counts"], current)

    monkeypatch.setattr(library_browse_postgres, "_execute_problematic_sql", execute_problematic_sql)
    monkeypatch.setattr(problematic_index, "duplicate_results_readable", lambda _repository, **_options: True)
    monkeypatch.setattr(library_browse_postgres, "_albums_with_stored_duplicate_results", stored_duplicates)
    monkeypatch.setattr(repository, "_load_relation_alias_maps", load_relation_alias_maps)
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda _self, **_options: [])
    monkeypatch.setattr(repository, "_browse_connection_context", browse_connection_context)

    def run(track_count: int) -> OperationCounts:
        counts = OperationCounts()
        current.update(rows=_separate_release_rows(track_count), counts=counts)
        status, _headers, body = run_asgi_request(library_app, "GET", path, query=query)
        assert status == 200, body
        payload = decode_json(body)
        assert payload["key"] == f"{_SEPARATE_RELEASE_KEY}::year::2005"
        assert str(payload["year"]) == "2005"
        # Only the 2005 half of the stored album (responses carry track references, not paths).
        assert sorted(track["title"] for track in payload["tracks"]) == sorted(
            ["Ã‰tÃ©", *(f"Song {index}" for index in range(1, 6))])
        assert "Encoding problem" in payload["problem_reasons"]
        assert current.pop("asked_the_index", False), "the item's albums come from the persisted index"
        # Listed-as-missing, the item's albums by key, the pending intents and the alias read; one album row.
        assert counts.sql_statements == 4
        assert counts.returned_rows == 2
        return counts

    measure_scale_pair(run=run, **_registered(interaction_id))


# The route's own contract is the live Postgres page (6.5, 11-24: test_ignored_repair_intents_bounded_postgres);
# this in-memory summary proves the prewarm.
@pytest.mark.parametrize("interaction_id", [
    "py:services/problematic_albums.py#_run_problematic_albums_prewarm",
])
def test_problematic_files_summary_contract_builds_once_per_library_publication_at_production_trigger_count(
    library_app, tmp_path, monkeypatch, interaction_id,
):
    """The in-memory Problematic Files summary covers every album: one
    deliberate whole-library pass per published library. Repeated requests and
    prewarm triggers coalesce into that one pass and then converge on its
    cached payload, however many arrive."""
    from music_app.services import problematic_albums

    builds = [0]
    build = problematic_albums.build_problematic_albums_read_payload

    def counted_build(**kwargs):
        builds[0] += 1
        return build(**kwargs)

    monkeypatch.setattr(problematic_albums, "build_problematic_albums_read_payload", counted_build)
    # The Postgres rule-state store holds no ignored repairs for this library.
    monkeypatch.setattr(problematic_albums, "load_ignored_repair_keys", lambda _config: set())
    submitted: list = []
    monkeypatch.setattr(
        problematic_albums, "_PROBLEMATIC_ALBUMS_PREWARM_EXECUTOR",
        SimpleNamespace(submit=lambda function, *args, **kwargs: submitted.append((function, args, kwargs))),
    )
    config, logger = library_app.state.config, library_app.state.logger

    def run(trigger_count: int) -> OperationCounts:
        builds[0] = 0
        submitted.clear()
        # A freshly published library of 120 tracks in 28 albums.
        _album_paths, counts = _repairable_library(library_app, tmp_path / f"library-{trigger_count}", 120)
        state = library_app.state.library_state
        state.update({"scan_in_progress": False, "covers_in_progress": False})
        for _wave in range(2):
            queued = [
                problematic_albums.queue_problematic_albums_prewarm(library_state=state, config=config, logger=logger)
                for _trigger in range(trigger_count)
            ]
            counts.queue_claims += sum(queued)
            while submitted:
                function, args, kwargs = submitted.pop(0)
                function(*args, **kwargs)
            assert problematic_albums.has_cached_problematic_albums_payload(state, config=config)
        counts.builder_calls = builds[0]
        return counts

    measure_scale_pair(run=run, **_registered(interaction_id))


def test_structural_save_finalize_contract_resolves_only_the_edited_albums_at_production_track_count(
    library_app, tmp_path, monkeypatch,
):
    """A structural save's finalizer marks the edited albums' inherited cover;
    resolving a cover path asks the (possibly network) filesystem, so it must
    resolve only the edited albums' covers. The real finalizer moves one track of a
    12-track album to a new album among unrelated cached files that each have a
    cover; it must probe the filesystem, resolve cover paths, walk the cache and
    rebuild albums the same number of times however many unrelated files there
    are. Only the Postgres commit is a stand-in."""
    from music_app.services import edit_state
    from music_app.services.library_album_index import library_album_index
    from music_app.services.save_tasks import (
        create_save_task,
        finalize_structural_tag_edit_save_task,
        save_task_result,
    )

    real_builder = edit_state.build_albums_from_file_cache
    builder_counts: list[OperationCounts] = []

    def counted_builder(*args, **kwargs):
        builder_counts[-1].builder_calls += 1
        return real_builder(*args, **kwargs)

    monkeypatch.setattr(edit_state, "build_albums_from_file_cache", counted_builder)

    def run(track_count: int) -> OperationCounts:
        album_paths, counts = _repairable_library(library_app, tmp_path / f"finalize-{track_count}", track_count)
        builder_counts.append(counts)
        state = library_app.state.library_state
        file_cache = state["file_cache"]
        moved, sibling = album_paths[0], album_paths[1]
        cover = str(Path(moved).parent / "cover.jpg")
        for path in dict.keys(file_cache):
            entry = dict.__getitem__(file_cache, path)
            entry["cover_path"] = cover if path in album_paths else str(Path(path).parent / "cover.jpg")
        previous = {moved: dict(dict.__getitem__(file_cache, moved))}
        updated = {moved: {**previous[moved], "album": "Tender Buttons (Demos)"}}
        commits: list[set[str]] = []

        def persist_structural_tag_edit(*, changed_paths, **_options):
            counts.sql_statements += 1
            commits.append(set(changed_paths))
            return {
                "inventory_mutation_revision": 1, "destination_album_id": 2,
                "destination_album_key": "broadcast::tender buttons (demos)",
                "destination_artist_name": "Broadcast", "cover_inherited_from_structural_edit": True,
                "relation_views": {}, "relations_last_built": 1.0,
            }

        task_id = create_save_task("edit_tags")
        with count_filesystem_and_media(monkeypatch, counts):
            finalize_structural_tag_edit_save_task(
                task_id,
                config=library_app.state.config,
                logger=library_app.state.logger,
                get_state=lambda: state,
                rebuild_affected_albums_in_state=edit_state.rebuild_affected_albums_in_state,
                persist_structural_tag_edit=persist_structural_tag_edit,
                append_log_history=lambda _config, _entry: None,
                log_app_event=lambda *_args, **_kwargs: None,
                find_albums_by_track_paths=lambda _paths: [],
                find_problematic_album_by_track_paths=lambda _paths: None,
                updated_file_cache=updated,
                previous_file_cache=previous,
                changed_paths={moved},
                requested_track_paths={moved},
                separate_release_keys=set(),
                changed_field_names={"album"},
                structural_edit_fields={"album", "album_artist"},
                log_entry={"action": "Edit tags"},
            )
        result = save_task_result(task_id)
        assert result["status"] == "completed" and not result.get("warnings"), result.get("warnings")
        assert commits == [{moved}]
        # Published: the moved track joined its new album, which inherits the
        # source cover, and the source album kept its other eleven tracks.
        live = state["file_cache"]
        assert dict.__getitem__(live, moved)["album"] == "Tender Buttons (Demos)"
        assert dict.__getitem__(live, moved)["cover_inherited_from_structural_edit"] is True
        assert dict.__getitem__(live, sibling)["cover_inherited_from_structural_edit"] is True
        index = library_album_index(state)
        assert [album.key for album in index.albums_with_any_track({moved})] == ["broadcast::tender buttons (demos)"]
        (source,) = index.albums_with_any_track({sibling})
        assert source.key == "broadcast::tender buttons" and len(source.tracks) == 11
        return counts

    measure_scale_pair(run=run, **_registered("py:services/save_tasks.py#finalize_structural_tag_edit_save_task"))


@pytest.mark.parametrize("track_count", [60, 5012])
def test_blank_album_finalize_reads_its_container_evidence_from_one_index_build_per_library_publication(
    library_app, tmp_path, monkeypatch, track_count,
):
    """Blank-Album inference weighs every cached entry in the edited track's
    album container, as main did. The background finalizer reads them through a
    container index built from the published cache once, by the first blank-Album
    edit after a publication: every later edit reads only its own container, and
    a newly published cache is indexed once again. The request path never
    indexes (see the utilities_edit_tags contract)."""
    from music_app.services import edit_state
    from music_app.services.non_album_view_payloads import infer_blank_album_membership
    from music_app.services.save_tasks import (
        create_save_task,
        finalize_structural_tag_edit_save_task,
        save_task_result,
    )

    album_paths, counts = _repairable_library(library_app, tmp_path / f"blank-{track_count}", track_count)
    state = library_app.state.library_state
    inferred: list[str | None] = []
    evidence_sizes: list[int] = []

    def persist_structural_tag_edit(*, changed_paths, updated_file_entries, blank_album_evidence, **_options):
        # The real blank-Album persistence weighs exactly this evidence.
        siblings = blank_album_evidence(set(changed_paths))
        evidence_sizes.append(len(siblings))
        evidence = {**siblings, **updated_file_entries}
        inferred.extend(
            infer_blank_album_membership(updated_file_entries[path], evidence.values()) for path in changed_paths
        )
        return {"inventory_mutation_revision": 1, "relation_views": {}, "relations_last_built": 1.0}

    def clear_album(path: str) -> None:
        previous = {path: dict(dict.__getitem__(state["file_cache"], path))}
        task_id = create_save_task("edit_tags")
        finalize_structural_tag_edit_save_task(
            task_id,
            config=library_app.state.config,
            logger=library_app.state.logger,
            get_state=lambda: state,
            rebuild_affected_albums_in_state=edit_state.rebuild_affected_albums_in_state,
            persist_structural_tag_edit=persist_structural_tag_edit,
            append_log_history=lambda _config, _entry: None,
            log_app_event=lambda *_args, **_kwargs: None,
            find_albums_by_track_paths=lambda _paths: [],
            find_problematic_album_by_track_paths=lambda _paths: None,
            updated_file_cache={path: {**previous[path], "album": ""}},
            previous_file_cache=previous,
            changed_paths={path},
            requested_track_paths={path},
            separate_release_keys=set(),
            changed_field_names={"album"},
            structural_edit_fields={"album", "album_artist"},
            log_entry={"action": "Edit tags"},
        )
        result = save_task_result(task_id)
        assert result["status"] == "completed" and not result.get("warnings"), result.get("warnings")

    # Tracks 02-09 of the 12-track album, cleared one save at a time.
    for path in album_paths[1:9]:
        clear_album(path)
        if path == album_paths[1]:
            assert counts.membership_rows == track_count, "the first blank-Album edit indexes the published cache once"
    assert counts.membership_rows == track_count, "later edits read only their own container"
    assert evidence_sizes == [11] * 8, "each edit weighs exactly its album folder's other tracks"
    assert inferred == ["Tender Buttons"] * 8

    # A newly published cache is indexed once more, by its first blank-Album edit.
    republished = type(state["file_cache"])(dict(state["file_cache"].items()))
    republished.counts = counts
    state["file_cache"] = republished
    counts.membership_rows = 0
    clear_album(album_paths[9])
    assert counts.membership_rows == track_count
    clear_album(album_paths[10])
    assert counts.membership_rows == track_count
