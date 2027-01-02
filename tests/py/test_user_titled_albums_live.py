"""A split the user saved in Edit Tags stays a split when its folder is built again (migration 0494).

Four of a ten-track album's files are saved to a title one letter from the old one. The title-typo rule would
join the two again at the next build of the folder; the save records the title as the user's, and the rule
leaves it.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_rows_postgres import ALBUM, ARTIST, _rows, _write_mp3
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip, _finish_live_startup

SPLIT = f"{ALBUM}s"  # one letter from the album it leaves: what the typo rule would join
ROOT = "rows-root"


@pytest.fixture
def ten_track_album(monkeypatch, tmp_path):
    """The real app on an isolated database with one ten-track mp3 album, after startup."""
    import imageio_ffmpeg

    import config as app_config
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.asgi_testing import create_test_asgi_app

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    try:
        monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        app = create_test_asgi_app(tmp_path / "split-asgi", monkeypatch)
        config = app.state.config
        config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_url
        music_dir = Path(config["MUSIC_DIR"])
        base_audio = tmp_path / "split-base.mp3"
        generated = subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
             "-i", "sine=frequency=440:duration=0.05:sample_rate=44100", "-codec:a", "libmp3lame", "-q:a", "9",
             str(base_audio)],
            capture_output=True, text=True, check=False, creationflags=0x08000000 if os.name == "nt" else 0)
        assert generated.returncode == 0, generated.stderr
        entries = {}
        for number in range(1, 11):
            path = music_dir / ARTIST / ALBUM / f"{number:02d} Song {number}.mp3"
            entries[str(path)] = _write_mp3(base_audio, path, title=f"Song {number}", number=number)
        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [{"id": ROOT, "path": str(music_dir), "layout_mode": "artist"}],
            "hoarding_library_roots": [], "new_arrivals_roots": []})
        adapter = PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect)
        adapter.save_snapshot(entries, "rows-root-identity", 1.0, observed_library_root_ids={ROOT})
        _finish_live_startup(config)
        album = _rows(setup_url, "select id, album_key from library.local_albums where title = %s", (ALBUM,))[0]
        yield SimpleNamespace(app=app, config=config, setup_url=setup_url, runtime_url=runtime_url,
                              music_dir=music_dir, entries=entries, album=album, adapter=adapter)
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def _state(route):
    """Each of the two albums: its id, how many tracks it holds and whether the gallery lists it."""
    return {row["title"]: (row["id"], row["songs"], row["in_gallery"]) for row in _rows(route.setup_url, """
        select albums.title, albums.id, count(tracks.id) as songs,
               exists (select 1 from library.gallery_membership_entries entries
                       where entries.library_id = albums.library_id
                         and entries.album_key = albums.album_key) as in_gallery
        from library.local_albums albums
        left join library.local_tracks tracks on tracks.album_id = albums.id
        where albums.title in (%s, %s) group by albums.id""", (ALBUM, SPLIT))}


def _titled(route):
    return [(row["artist_key"], row["title_key"]) for row in _rows(
        route.setup_url, "select artist_key, title_key from library.user_titled_albums order by title_key")]


def test_live_a_saved_one_letter_split_stays_a_split_when_its_folder_is_built_again(ten_track_album):
    from music_app.services.library_roots import get_library_roots
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    from tests.py.asgi_testing import decode_json, run_asgi_request

    route = ten_track_album
    paths = list(route.entries)
    chosen = paths[:4]
    status, _headers, body = run_asgi_request(route.app, "POST", "/utilities/edit-tags", json_body={
        "confirmed": True,
        "album": {"album_id": route.album["id"], "key": route.album["album_key"], "name": ALBUM,
                  "album_artist": ARTIST, "year": 2026,
                  "tracks": [{"path": path, "title": entry["title"]} for path, entry in route.entries.items()]},
        "updates": {path: {"album": SPLIT} for path in chosen},
    })
    assert status == 200, decode_json(body)
    assert {title: shown[1] for title, shown in _state(route).items()} == {ALBUM: 6, SPLIT: 4}
    from music_app.services.user_titled_albums import title_identity

    assert _titled(route) == [title_identity({"album_artist": ARTIST, "album": SPLIT})[:2]], \
        "the save records the title it set, and only it"

    reconciler = TargetedLibraryReconciler(
        route.config, repository=route.adapter, root_definitions=get_library_roots(route.config),
        wait=lambda _seconds: None)
    for request in ({"paths": tuple(Path(path) for path in chosen)}, {"paths": tuple(Path(path) for path in paths)}):
        result = reconciler.reconcile(SimpleNamespace(**{
            "root_id": ROOT, "paths": (), "deleted_paths": (), "deleted_subtrees": (), "moves": (), **request}))
        assert result.health == "healthy"
        assert {title: shown[1] for title, shown in _state(route).items()} == {ALBUM: 6, SPLIT: 4}


def _rows_read(connection):
    return int(connection.execute(
        "select coalesce(sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0)), 0) as read "
        "from pg_stat_xact_user_tables where relname = 'user_titled_albums'").fetchone()["read"])


def test_live_a_build_reads_only_the_titles_it_builds_at_three_sizes(ten_track_album):
    """The read of the user's titles is keyed: with 2,000, 4,000 and 8,000 other titles recorded, one build
    reads the same rows of the table."""
    from music_app.services.user_titled_albums import title_identity, titles_set_by_user_for_build

    route = ten_track_album
    read = {}
    with isolatedPostgres._connect(route.setup_url) as connection:
        for size in (2000, 4000, 8000):
            connection.execute("""
                insert into library.user_titled_albums (library_id, title_key, artist_key)
                select libraries.id, 'other title ' || number, 'other artist'
                from library.libraries as libraries, generate_series(1, %s) as number
                on conflict do nothing""", (size,))
            connection.execute("insert into library.user_titled_albums (library_id, title_key, artist_key) "
                               "select id, %s, %s from library.libraries on conflict do nothing",
                               tuple(reversed(title_identity({"album_artist": ARTIST, "album": ALBUM})[:2])))
            connection.commit()
            connection.execute("analyze library.user_titled_albums")
            connection.commit()
            before = _rows_read(connection)  # this transaction's own count, so far
            with titles_set_by_user_for_build(connection, route.entries.values()):
                pass
            read[size] = _rows_read(connection) - before
            connection.rollback()
    print("ROWS READ of user_titled_albums by one build:", read)
    assert read[2000] == read[4000] == read[8000] <= 2, read
