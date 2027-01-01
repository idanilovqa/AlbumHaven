"""An Edit Tags join whose database step fails after its files are written, on the real route.

The files keep the new tags and the catch-up finishes the join from them. The choice is not part of the catch-up,
so none is written: the destination keeps its own rating, and the emptied album's row goes with it (logged as
dropped once the retirement's hook is merged). Files and library agree afterwards.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_always_save_rows_postgres import ALBUM, ARTIST, TITLES, _rows, _write_mp3
from tests.py.test_edits_always_save_verified_postgres import _fail_first, _file_album, _intent_statuses, _until
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip, _finish_live_startup

OTHER = "Other Row Album"


@pytest.fixture
def two_albums(monkeypatch, tmp_path):
    import imageio_ffmpeg
    from mutagen.id3 import ID3, TALB

    import config as app_config
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.asgi_testing import create_test_asgi_app

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    try:
        monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        app = create_test_asgi_app(tmp_path / "join-asgi", monkeypatch)
        config = app.state.config
        config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_url
        music_dir = Path(config["MUSIC_DIR"])
        base_audio = tmp_path / "join-base.mp3"
        generated = subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
             "-i", "sine=frequency=440:duration=0.05:sample_rate=44100", "-codec:a", "libmp3lame", "-q:a", "9",
             str(base_audio)],
            capture_output=True, text=True, check=False, creationflags=0x08000000 if os.name == "nt" else 0)
        assert generated.returncode == 0, generated.stderr
        entries = {}
        for number, title in enumerate(TITLES, 1):
            path = music_dir / ARTIST / ALBUM / f"{number:02d} {title}.mp3"
            entries[str(path)] = _write_mp3(base_audio, path, title=title, number=number)
        joining = music_dir / ARTIST / OTHER / "01 Fourth Row Track.mp3"
        entry = _write_mp3(base_audio, joining, title="Fourth Row Track", number=1)
        tags = ID3(joining)
        tags.add(TALB(encoding=3, text=[OTHER]))
        tags.save(joining)
        entries[str(joining)] = {**entry, "album": OTHER, "mtime": joining.stat().st_mtime,
                                 "size": joining.stat().st_size}
        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [{"id": "rows-root", "path": str(music_dir), "layout_mode": "artist"}],
            "hoarding_library_roots": [], "new_arrivals_roots": []})
        PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
            entries, "rows-root-identity", 1.0, observed_library_root_ids={"rows-root"})
        _finish_live_startup(config)
        albums = {row["title"]: row for row in _rows(
            setup_url, "select id, album_key, title, library_id from library.local_albums")}
        owner = _rows(setup_url, "select owner_account_id from library.libraries where id = %s",
                      (albums[ALBUM]["library_id"],))[0]["owner_account_id"]
        yield SimpleNamespace(app=app, setup_url=setup_url, joining=str(joining), entries=entries,
                              kept=albums[ALBUM], other=albums[OTHER], account_id=owner)
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def _post_join(route, choice=None):
    from tests.py.asgi_testing import decode_json, run_asgi_request

    status, _headers, body = run_asgi_request(route.app, "POST", "/utilities/edit-tags", json_body={
        "confirmed": True,
        "album": {"album_id": route.other["id"], "key": route.other["album_key"], "name": OTHER,
                  "album_artist": ARTIST, "year": 2026,
                  "tracks": [{"path": route.joining, "title": "Fourth Row Track"}]},
        "updates": {route.joining: {"album": ALBUM}},
        **({"rating_choice": choice} if choice else {}),
    })
    return status, decode_json(body)


def _ratings(route):
    return {row["album_key"]: (row["rating"], row["provenance"]) for row in _rows(
        route.setup_url, "select album_key, rating, provenance from app.album_ratings where account_id = %s",
        (route.account_id,))}


def test_live_a_join_whose_db_step_fails_after_its_files_are_written_catches_up_with_no_choice(
        two_albums, monkeypatch):
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    route = two_albums
    for album, rating in ((route.kept, 6), (route.other, 8)):
        _rows(route.setup_url, """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
            values (%s, %s, %s, %s, 'file_tag_scan') returning id""",
              (route.account_id, album["library_id"], album["album_key"], rating))
    status, refusal = _post_join(route)
    assert (status, refusal.get("error")) == (409, "rating_choice_required"), refusal
    assert _file_album(route.joining) == OTHER, "the save wrote a file before asking"

    injected = _fail_first(monkeypatch, PostgresScanCacheAdapter, "persist_structural_tag_edit", 1,
                           RuntimeError("the database connection was lost"))
    status, payload = _post_join(route, {"copy_ref": route.other["album_key"], "ratings_ref": refusal["ratings_ref"]})

    assert injected, "The injected DB-step failure never ran; this check would prove nothing."
    assert status in (200, 202) and payload.get("ok") is True, payload
    assert _file_album(route.joining) == ALBUM, "the files' new tags were put back"

    def caught_up():
        return _rows(route.setup_url, """select albums.title from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library.local_albums albums on albums.id = tracks.album_id
            where files.private_path = %s""", (route.joining,)) == [{"title": ALBUM}]

    assert _until(caught_up) is not None, "the library never caught up with the files"
    assert _until(lambda: _intent_statuses(route) <= {"completed", "reconciled_external"}) is not None
    assert not _rows(route.setup_url, "select 1 from library.local_albums where title = %s", (OTHER,))
    assert _ratings(route) == {route.kept["album_key"]: (6, "file_tag_scan")}, "the catch-up wrote a choice"
    assert not _rows(route.setup_url, "select 1 from ops.log_history_events"
                                      " where payload ->> 'event_type' = 'album_rating_chosen'")
