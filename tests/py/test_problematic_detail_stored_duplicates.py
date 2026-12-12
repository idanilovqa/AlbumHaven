"""Opening a Problematic Files detail lists its copies from the stored duplicate results (migration 0268).

The save, watcher and scan paths keep each album's duplicate result current through the change journal,
cross-artist and Artist Family copies included. The detail reads its album's stored result by key: it never
runs the duplicate candidate read, the Artist Family read or the copy linking on open, and reads only its own
album's rows, however many copies or library albums there are.
"""
from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace

import pytest

from music_app.services import library_browse_postgres, problematic_albums, problematic_index
from music_app.services.artist_family_links import AlbumArtistFamily

_KEY = "ддт::прекрасная любовь"
_TRACKS = 12


def _rows(album_id: int, album_key: str, artist: str, folder: str) -> list[dict[str, object]]:
    rows = []
    for number in range(1, _TRACKS + 1):
        path = f"{folder}/{number:02d}.flac"
        rows.append({
            "album_id": album_id, "album_key": album_key, "album_title": "Прекрасная Любовь",
            "album_release_year": 2007, "album_cover_path": None,
            "album_metadata": {"album_artist": artist, "artists": [artist]}, "artist_name": artist,
            "track_id": album_id * 1000 + number, "track_key": f"track-{album_id}-{number}",
            "track_title": f"Песня {number}", "track_number": number, "disc_number": 1, "duration_seconds": 200,
            "file_private_path": path,
            "file_entry": {"path": path, "album": "Прекрасная Любовь", "album_artist": artist,
                           "artist": "Юрий Шевчук", "title": f"Песня {number}", "year": 2007,
                           "track_number": number, "disc_number": 1},
            "ignored_repair_keys": [], "separate_release_keys": [], "duplicate_file_count": 1,
            "album_musicbrainz_artist": {
                "album_id": album_id, "mbid": f"00000000-0000-4000-8000-{album_id:012d}", "canonical_name": artist,
                "disambiguation": None, "discogs_artist_id": None, "tag_differs": False, "split": False,
            },
        })
    return rows


def _stored_result(copies: int) -> dict[str, object]:
    """The album's stored result: its own folder and ``copies`` cross-artist and family copies elsewhere."""
    folders = ["/music/ДДТ/Прекрасная Любовь", *(f"/music/Copy {index:04d}/Прекрасная любовь" for index in range(copies))]
    return {
        "has_duplicate_files": True,
        "duplicate_sources": [
            {"index": index, "label": str(index + 1), "folder_path": folder, "folder_name": folder.rsplit("/", 1)[-1],
             "track_count": _TRACKS,
             "tracks": [{"path": f"{folder}/{number:02d}.flac", "title": f"Песня {number}", "year": 2007,
                         "track_number": number, "disc_number": 1, "duration_seconds": 200,
                         "key": f"track-{index}-{number}", "track_ref": f"track-{index}-{number}"}
                        for number in range(1, _TRACKS + 1)]}
            for index, folder in enumerate(folders)
        ],
        "root_provenance_by_year": [],
    }


class _Connection:
    def __init__(self, counts, stored):
        self.counts, self.stored = counts, stored

    def execute(self, sql, params=None):
        text = str(sql)
        if text.startswith("SET LOCAL"):
            return SimpleNamespace(fetchall=lambda: [])
        self.counts["statements"] += 1
        if "library.album_duplicate_results" in text:
            self.counts["stored_reads"] += 1
            assert params == {"album_keys": [_KEY]}
            rows = [{"album_id": 1, "album_key": _KEY, "result": json.dumps(self.stored)}]
            return SimpleNamespace(fetchall=lambda: rows)
        if "library.ignored_repair_intents" in text:
            return SimpleNamespace(fetchall=lambda: [])
        raise AssertionError(f"an unexpected statement on the detail's connection: {text[:160]}")


@pytest.fixture
def detail(monkeypatch):
    repository_type = library_browse_postgres.PostgresLibraryBrowseRepository
    counts: dict[str, object] = {}

    def forbid(name):
        def called(*_args, **_kwargs):
            counts[name] += 1
            raise AssertionError(f"opening a detail ran {name}")
        return called

    for name in ("_load_duplicate_candidate_album_ids", "_artist_family_for_rows", "_duplicate_sources_from_rows"):
        monkeypatch.setattr(library_browse_postgres, name, forbid(name))
    monkeypatch.setattr(problematic_index, "duplicate_results_readable", lambda _repository, **_options: True)
    monkeypatch.setattr(problematic_index, "listed_as_missing", lambda _repository, _key, _connection: False)
    monkeypatch.setattr(problematic_albums, "load_ignored_repair_keys", lambda _config: set())
    # The relation aliases' keyed read is not under test here.
    monkeypatch.setattr(repository_type, "_suggestion_aliases", lambda _self, _albums, **_options: {})

    def execute_problematic_sql(_connection, _database_url, _build_sql, params):
        counts["row_reads"].append(list(params["album_ids"]))
        return SimpleNamespace(fetchall=lambda: _rows(1, _KEY, "ДДТ", "/music/ДДТ/Прекрасная Любовь"))

    monkeypatch.setattr(library_browse_postgres, "_execute_problematic_sql", execute_problematic_sql)

    def run(copies: int) -> tuple[dict[str, object], dict[str, object]]:
        counts.clear()
        counts.update(statements=0, stored_reads=0, leases=0, row_reads=[], _load_duplicate_candidate_album_ids=0,
                      _artist_family_for_rows=0, _duplicate_sources_from_rows=0)
        stored = _stored_result(copies)

        @contextlib.contextmanager
        def lease(_self):
            counts["leases"] += 1
            yield _Connection(counts, stored)

        monkeypatch.setattr(repository_type, "_browse_connection_context", lease)
        payload = repository_type({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"}).build_problematic_file_detail_payload(_KEY)
        return payload, dict(counts)

    return run


@pytest.mark.parametrize("copies", [1, 400], ids=["small", "production"])
def test_opening_a_detail_lists_its_stored_copies_without_running_the_duplicate_checks(detail, copies):
    payload, counts = detail(copies)

    assert payload is not None and payload["key"] == _KEY
    # Every stored copy is listed, the cross-artist and family copies included, exactly as stored.
    assert [source["folder_path"] for source in payload["duplicate_sources"]] == [
        source["folder_path"] for source in _stored_result(copies)["duplicate_sources"]
    ]
    assert payload["has_duplicate_files"] is True
    assert "Duplicate files" in payload["problem_reasons"]
    # The known artist is the opened album's own.
    assert payload["musicbrainz_artist"]["artist_mbid"].endswith("000000000001")
    # No check ran on open: no candidate read, no Artist Family read, no copy linking.
    assert (counts["_load_duplicate_candidate_album_ids"], counts["_artist_family_for_rows"],
            counts["_duplicate_sources_from_rows"]) == (0, 0, 0)
    # One keyed read of the stored result, then the opened album's own rows only, on one lease.
    assert counts["stored_reads"] == 1
    assert counts["row_reads"] == [[1]]
    assert counts["leases"] == 1
    assert counts["statements"] == 2  # the stored result and the pending-intents read


def test_the_track_path_detail_reads_the_known_artist_on_its_own_lease(monkeypatch):
    """Album Details opens a track's problem: the album's known artist is read on the request's one lease."""
    repository_type = library_browse_postgres.PostgresLibraryBrowseRepository
    counts = {"leases": 0, "artist_reads": 0}
    monkeypatch.setattr(problematic_albums, "load_ignored_repair_keys", lambda _config: set())
    # The relation aliases' keyed read is not under test here.
    monkeypatch.setattr(repository_type, "_suggestion_aliases", lambda _self, _albums, **_options: {})
    rows = _rows(1, _KEY, "ДДТ", "/music/ДДТ/Прекрасная Любовь")
    for row in rows:
        row["title"] = "Ã‰tÃ©"  # a problem, so the detail is listed
        row["track_title"] = "Ã‰tÃ©"
    monkeypatch.setattr(repository_type, "_load_problematic_file_rows", lambda _self, **_options: rows)

    class Connection:
        def execute(self, sql, params=None):
            text = str(sql)
            if "library.local_track_files.private_path = %(path)s" in text:
                return SimpleNamespace(fetchall=lambda: [{"album_id": 1}])
            if "library.ignored_repair_intents" in text:
                return SimpleNamespace(fetchall=lambda: [])
            if "local_album_artist_identities" in text:
                counts["artist_reads"] += 1
                return SimpleNamespace(fetchall=lambda: [{
                    "album_id": 1, "mbid": "00000000-0000-4000-8000-000000000001", "canonical_name": "ДДТ",
                    "disambiguation": None, "discogs_artist_id": None, "tag_differs": False, "split": False,
                }])
            raise AssertionError(f"an unexpected statement: {text[:160]}")

    @contextlib.contextmanager
    def lease(_self):
        counts["leases"] += 1
        yield Connection()

    monkeypatch.setattr(repository_type, "_browse_connection_context", lease)
    payload = repository_type({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"}).build_problematic_file_detail_payload_for_track_path(
        rows[0]["file_private_path"],
    )

    assert payload is not None
    assert payload["musicbrainz_artist"]["artist_mbid"].endswith("000000000001")
    assert counts == {"leases": 1, "artist_reads": 1}


def test_a_marked_album_checks_its_copies_from_the_candidate_rows_as_the_list_rebuild_does(monkeypatch):
    """FTC-DUPES-005: a change (an Artist Family link) marked the album and no pass has rewritten its stored
    result, which is from before that change. The list rebuilds the marked album inline with its copies, so the
    detail checks them from the candidate rows too instead of showing the stale result's empty reasons."""
    repository_type = library_browse_postgres.PostgresLibraryBrowseRepository
    counts = {"candidate_reads": [], "family_reads": 0}
    monkeypatch.setattr(problematic_index, "duplicate_results_readable", lambda _repository, **_options: True)
    monkeypatch.setattr(problematic_index, "listed_as_missing", lambda _repository, _key, _connection: False)
    monkeypatch.setattr(problematic_albums, "load_ignored_repair_keys", lambda _config: set())
    monkeypatch.setattr(repository_type, "_suggestion_aliases", lambda _self, _albums, **_options: {})
    own = _rows(1, _KEY, "ДДТ", "/music/ДДТ/Прекрасная Любовь")
    solo = _rows(2, "юрий шевчук::прекрасная любовь", "Юрий Шевчук", "/music/Юрий Шевчук/Прекрасная любовь")

    def candidates(_connection, keys, *, repository):
        counts["candidate_reads"].append(list(keys))
        return [1, 2]

    def family(_connection, _rows):
        counts["family_reads"] += 1
        return AlbumArtistFamily(album_artists={1: 10, 2: 20}, related={10: frozenset({20}), 20: frozenset({10})})

    monkeypatch.setattr(library_browse_postgres, "_load_duplicate_candidate_album_ids", candidates)
    monkeypatch.setattr(library_browse_postgres, "_artist_family_for_rows", family)
    monkeypatch.setattr(
        library_browse_postgres, "_execute_problematic_sql",
        lambda _connection, _url, _build_sql, params: SimpleNamespace(
            fetchall=lambda: [row for row in [*own, *solo] if row["album_id"] in params["album_ids"]]),
    )

    class Connection:
        def execute(self, sql, params=None):
            text = str(sql)
            if text.startswith("SET LOCAL") or "library.ignored_repair_intents" in text:
                return SimpleNamespace(fetchall=lambda: [])
            if "library.album_duplicate_results" in text:
                assert "library.problematic_index_dirty_albums" in text
                # The stored result predates the family link: no copy.
                return SimpleNamespace(fetchall=lambda: [
                    {"album_id": 1, "album_key": _KEY, "result": None, "marked": True}])
            raise AssertionError(f"an unexpected statement: {text[:160]}")

    @contextlib.contextmanager
    def lease(_self):
        yield Connection()

    monkeypatch.setattr(repository_type, "_browse_connection_context", lease)
    payload = repository_type(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture"}).build_problematic_file_detail_payload(_KEY)

    assert payload is not None and payload["key"] == _KEY
    assert "Duplicate files" in payload["problem_reasons"]
    assert counts == {"candidate_reads": [[_KEY]], "family_reads": 1}
