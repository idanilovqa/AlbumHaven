"""Album Details lists an album's copies from the stored duplicate results (migration 0268).

The save, watcher and scan paths keep each album's duplicate result current album by album through the change
journal. Opening Album Details reads its album's stored result by key: it never runs the duplicate candidate read,
the Artist Family read or the copy linking (nor evaluates waiting marks), however many albums the library holds.
"""
from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _clone_first_album_rows,
    _finish_live_reconciliation,
    watcher_repair_inventory,
)
from tests.py.test_library_route_bounded_contracts import _registered

INTERACTION = "py:routes/api_read_asgi_routes.py#album_details"
_TRACKS = 3
# The work that finds an album's copies. Opening Album Details runs none of it.
_DUPLICATE_WORK = ("_load_duplicate_candidate_album_ids", "_artist_family_for_rows", "_duplicate_sources_from_rows")


def _copy(
    fixture, folder: str, *, root: int, album: str, artist: str = "Pair", track_artist: str | None = None,
) -> list[dict[str, object]]:
    entries = []
    for number in range(1, _TRACKS + 1):
        entry = fixture.entry(f"{artist}/{folder}/{number:02d}.flac", root=root, artist=track_artist or artist, album=album)
        entry.update(album_artist=artist, year=2001, track_number=number, title=f"Song {number}")
        entries.append(entry)
    return entries


def _album_key(fixture, entry) -> str:
    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return connection.execute(
            """select albums.album_key from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               join library.local_albums albums on albums.id = tracks.album_id
               where files.private_path = %s and files.scan_cache_stale is false""",
            (entry["path"],),
        ).fetchone()["album_key"]


def _stored_versions(fixture) -> dict[int, str]:
    """Each stored duplicate result's row version: a rewrite changes it."""
    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return {row["album_id"]: row["version"] for row in connection.execute(
            "select album_id, xmin::text as version from library.album_duplicate_results",
        ).fetchall()}


def _marked_album_ids(fixture) -> set[int]:
    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return {row["album_id"] for row in connection.execute(
            "select album_id from library.problematic_index_dirty_albums where album_id <> 0").fetchall()}


def _album_ids(fixture, *entries) -> set[int]:
    from tests.e2e.support import isolatedPostgres

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return {row["album_id"] for row in connection.execute(
            """select distinct tracks.album_id from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               where files.private_path = any(%s) and files.scan_cache_stale is false""",
            ([entry["path"] for entry in entries],),
        ).fetchall()}


@contextlib.contextmanager
def _counted_duplicate_work(monkeypatch, counts: OperationCounts):
    """Each call of the work that finds copies, or that evaluates waiting marks, is a builder call."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services import problematic_index

    with monkeypatch.context() as patch:
        for owner, name in [*((browse, name) for name in _DUPLICATE_WORK), (problematic_index, "refresh")]:
            original = getattr(owner, name)

            def counted(*args, _original=original, **kwargs):
                counts.builder_calls += 1
                return _original(*args, **kwargs)

            patch.setattr(owner, name, counted)
        yield


@contextlib.contextmanager
def _counted_sql(monkeypatch, counts: OperationCounts):
    """Every statement any connection runs and every row it returns, whichever module or thread runs it."""
    import psycopg

    with monkeypatch.context() as patch:
        cursor = psycopg.Cursor
        execute, executemany = cursor.execute, cursor.executemany
        fetchone, fetchmany, fetchall = cursor.fetchone, cursor.fetchmany, cursor.fetchall

        def counted_execute(self, *args, **kwargs):
            counts.sql_statements += 1
            return execute(self, *args, **kwargs)

        def counted_executemany(self, query, params_seq, *args, **kwargs):
            params_seq = list(params_seq)
            counts.sql_statements += len(params_seq)
            return executemany(self, query, params_seq, *args, **kwargs)

        def counted_fetchone(self, *args, **kwargs):
            row = fetchone(self, *args, **kwargs)
            counts.returned_rows += row is not None
            return row

        def counted_fetchmany(self, *args, **kwargs):
            rows = fetchmany(self, *args, **kwargs)
            counts.returned_rows += len(rows)
            return rows

        def counted_fetchall(self, *args, **kwargs):
            rows = fetchall(self, *args, **kwargs)
            counts.returned_rows += len(rows)
            return rows

        patch.setattr(cursor, "execute", counted_execute)
        patch.setattr(cursor, "executemany", counted_executemany)
        patch.setattr(cursor, "fetchone", counted_fetchone)
        patch.setattr(cursor, "fetchmany", counted_fetchmany)
        patch.setattr(cursor, "fetchall", counted_fetchall)
        yield


@pytest.fixture
def stored_duplicates(watcher_repair_inventory, monkeypatch):
    from music_app.services import problematic_index

    # conftest switches the index off to keep its backfill away from other tests; the server reads it.
    monkeypatch.setenv("ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED", "1")
    # The background pass runs only where a test runs it.
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    return watcher_repair_inventory


# DDT-DUPES-01 (owner, 2026-12-07): "ДДТ • Прекрасная любовь", every track by Юрий Шевчук, and Юрий Шевчук's own
# copy are one album copied under a band and under its singer. Opened from either card, Album Details lists both
# copies from the stored results, on that card's copy, with no more work than any other album.
def _band_and_singer(fixture):
    return (
        _copy(fixture, "Прекрасная любовь", root=0, album="Прекрасная любовь", artist="ДДТ", track_artist="Юрий Шевчук"),
        _copy(fixture, "Прекрасная любовь", root=0, album="Прекрасная любовь", artist="Юрий Шевчук"),
    )


def _same_artist(fixture):
    return (
        _copy(fixture, "Same Release", root=0, album="Same Release"),
        _copy(fixture, "Same Release", root=1, album="Same Release"),
    )


# The cards Album Details opens from: an artist's album copied to another root, and each card of the pair above.
_CARDS = ("same-artist", "band-card", "singer-card")

# Library size -> each card's counts. Every card opens from one library a size, built by the first test that needs
# it: only the counts outlive that test, never its database.
_MEASURED: dict[int, dict[str, OperationCounts]] = {}


def _measure_opens(fixture, app, monkeypatch, album_count: int) -> dict[str, OperationCounts]:
    """What opening each of ``_CARDS`` costs in a library of ``album_count`` albums."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services import problematic_index
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from tests.e2e.support import isolatedPostgres
    from tests.py.asgi_testing import decode_json, run_asgi_request

    isolatedPostgres.reset_to_prepared_baseline(fixture.setup_url, fixture.runtime_url)
    PostgresLibraryRootSettingsStore(fixture.config).save_settings({
        "main_library_roots": [fixture.roots[0]], "hoarding_library_roots": [fixture.roots[1]],
        "new_arrivals_roots": [],
    })
    template = fixture.entry("Artist 0000/Album 00000/01.flac", artist="Artist 0000", album="Album 00000")
    template["album_artist"] = "Artist 0000"
    same_artist, band_and_singer = _same_artist(fixture), _band_and_singer(fixture)
    pairs = {"same-artist": same_artist, "band-card": band_and_singer, "singer-card": band_and_singer[::-1]}
    fixture.seed(template, *(entry for pair in (same_artist, band_and_singer) for copy in pair for entry in copy))
    problematic_index.prepare_for_serving(browse.PostgresLibraryBrowseRepository(fixture.config))
    # The rest of the library: the template's rows cloned, one statement per table (as a scan journals them).
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        seeded = connection.execute("select count(*) as n from library.local_albums").fetchone()["n"]
        _clone_first_album_rows(connection, album_count - seeded + 1)
        assert connection.execute("select count(*) as n from library.local_albums").fetchone()["n"] == album_count

    measured = {}
    for card in _CARDS:
        main, other = pairs[card]
        browse.invalidate_postgres_utility_projection_cache()
        album_key = _album_key(fixture, main[0])

        def request():
            status, _headers, body = run_asgi_request(app, "GET", "/album-details", query={"album_key": album_key})
            assert status == 200, (card, body)
            album = decode_json(body)["album"]
            # Its two copies, one per root, each with the copy's own tracks; the queue holds one copy.
            assert [copy["track_count"] for copy in album["duplicate_copy_review"]] == [_TRACKS, _TRACKS], card
            assert sorted(copy["folder_path"] for copy in album["duplicate_copy_review"]) == sorted(
                str(Path(copy[0]["path"]).parent) for copy in (main, other)), card
            assert len(album["tracks"]) == _TRACKS, card
            if card != "same-artist":
                # Two albums, two cards: the queue holds the opened card's own copy, the copy (matched by track
                # reference, as the client matches it) whose folder is the card's. Same-artist copies are one album.
                queued = sorted(track["path"] for track in album["tracks"])
                assert [source["folder_path"] for source in album["duplicate_sources"]
                        if sorted(track["path"] for track in source["tracks"]) == queued] == [
                    str(Path(main[0]["path"]).parent)], card

        request()  # uncounted: settles process-wide setup (pool, actor, helper checks)
        counts = measured[card] = OperationCounts()
        with _counted_duplicate_work(monkeypatch, counts), _counted_sql(monkeypatch, counts), \
                count_filesystem_and_media(monkeypatch, counts):
            request()
    return measured


@pytest.mark.parametrize("pair", _CARDS)
def test_album_details_route_contract_reads_stored_copies_at_production_album_count(
    stored_duplicates, tmp_path, monkeypatch, pair,
):
    import config as app_config

    from tests.py.asgi_testing import create_test_asgi_app

    fixture = stored_duplicates
    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    app = create_test_asgi_app(tmp_path / "album-details-app", monkeypatch)
    app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = fixture.runtime_url
    app.state.config["ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED"] = "1"

    def run(album_count: int) -> OperationCounts:
        if album_count not in _MEASURED:
            _MEASURED[album_count] = _measure_opens(fixture, app, monkeypatch, album_count)
        return _MEASURED[album_count][pair]

    small, large = measure_scale_pair(run=run, **_registered(INTERACTION))
    # The open reads its own album by key: the same statements and rows at every library size.
    assert (large.sql_statements, large.returned_rows) == (small.sql_statements, small.returned_rows)


def test_live_a_save_or_watcher_change_rewrites_only_its_albums_stored_copies_and_album_details_reads_them(
    stored_duplicates, monkeypatch,
):
    from music_app.services import library_browse_postgres as browse
    from music_app.services import problematic_index
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = stored_duplicates
    first = _copy(fixture, "One", root=0, album="Same Release")
    second = _copy(fixture, "Two", root=0, album="Other Release")
    kept = _copy(fixture, "Kept", root=0, album="Kept Pair", artist="Kept")
    kept_copy = _copy(fixture, "Kept", root=1, album="Kept Pair", artist="Kept")
    alone = _copy(fixture, "Alone", root=0, album="Alone", artist="Third")
    fixture.seed(*first, *second, *kept, *kept_copy, *alone)
    repository = browse.PostgresLibraryBrowseRepository(fixture.config)
    problematic_index.prepare_for_serving(repository)

    def folders(entries) -> str:
        return str(Path(entries[0]["path"]).parent)

    def copies(entries) -> list[str]:
        """The copies Album Details lists for the album of ``entries``, with no duplicate work on open."""
        counts = OperationCounts()
        with _counted_duplicate_work(monkeypatch, counts):
            album = repository.build_album_detail_payload(_album_key(fixture, entries[0]))
        assert counts.builder_calls == 0, "opening Album Details computed copies"
        assert album is not None
        return sorted(source["folder_path"] for source in album.get("duplicate_sources") or [])

    assert copies(first) == []
    assert copies(kept) == sorted([folders(kept), folders(kept_copy)])
    unrelated = _album_ids(fixture, *kept, *kept_copy)
    before = _stored_versions(fixture)

    # A tag save forms a pair: it stores both albums' results before it commits.
    previous = {entry["path"]: dict(entry) for entry in second}
    fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(previous), previous_file_entries=previous,
        updated_file_entries={path: {**entry, "album": "Same Release"} for path, entry in previous.items()},
        changed_field_names={"album"}, rebuild_relation_projection=True,
    )
    after_save = _stored_versions(fixture)
    assert {album_id: after_save.get(album_id) for album_id in unrelated} == {
        album_id: before.get(album_id) for album_id in unrelated}, "the save rewrote another album's copies"
    assert copies(first) == sorted([folders(first), folders(second)])
    assert copies(kept) == sorted([folders(kept), folders(kept_copy)])
    # The save's marks wait for the Problematic Files items; the background pass evaluates them before the watcher.
    problematic_index.refresh(repository)
    after_save = _stored_versions(fixture)

    # A watcher adds a copy of a single album in the Hoard: the journal marks it and the background pass stores it.
    added = _copy(fixture, "Alone", root=1, album="Alone", artist="Third")
    TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {**next(entry for entry in added if entry["path"] == str(path)), "path": str(path)},
        wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id="repair-hoard", paths=tuple(Path(entry["path"]) for entry in added),
        deleted_paths=(), deleted_subtrees=(), moves=(),
    ))
    _finish_live_reconciliation(fixture.config)
    marked = _marked_album_ids(fixture)
    problematic_index.refresh(repository)  # the background pass the watcher's marks queue
    after_watcher = _stored_versions(fixture)
    paired = _album_ids(fixture, *first, *second)
    assert {album_id: after_watcher.get(album_id) for album_id in unrelated | paired} == {
        album_id: after_save.get(album_id) for album_id in unrelated | paired}, (
        f"the watcher rewrote another album's copies (marked {marked}, alone {_album_ids(fixture, *alone, *added)}, "
        f"kept {unrelated}, paired {paired})")
    assert copies(alone) == sorted([folders(alone), folders(added)])
    assert copies(first) == sorted([folders(first), folders(second)])
