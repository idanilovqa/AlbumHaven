"""WavPack (.wv) and TTA (.tta) albums are indexed, reconciled and played on a real isolated Postgres, and so
are Monkey's Audio (.ape), Opus (.opus) and DSF (.dsf) tracks and Alcohol 120% CD images (.mdf + .mds).

Owner decision (2026-12-11, "add, yes"): the library indexes both formats, which already stream as their own
audio. Every WavPack, TTA and Opus file is a synthetic tone FFmpeg makes here; an .ape or .dsf file is a
synthetic header, since FFmpeg writes neither.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from config import Config
from tests.e2e.support import isolatedPostgres
from tests.py.lossless_formats_testing import ImageTrack, write_cd_image, write_lossless_album, write_tagged_track
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation,
    _finish_live_startup,
    watcher_repair_inventory,
)

ARTIST = "Lossless Formats Artist"
ALBUM = "Lossless Formats Album"
TITLES = ["WavPack One", "WavPack Two", "TTA Three", "TTA Four"]


@pytest.fixture
def lossless_inventory(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.config["SUPPORTED_EXTENSIONS"] = set(Config.SUPPORTED_EXTENSIONS)
    folder = Path(fixture.roots[0]["path"]) / ARTIST / ALBUM
    return SimpleNamespace(**vars(fixture), folder=folder)


def _album_tracks(fixture, album=ALBUM):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [tuple(row.values()) for row in connection.execute(
            """
            select albums.title as album, artists.name as artist, albums.release_year, tracks.track_number,
                   tracks.title, tracks.duration_seconds::float as seconds, files.private_path
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library.local_albums albums on albums.id = tracks.album_id
            join library.local_artists artists on artists.id = albums.artist_id
            where files.scan_cache_stale is false and albums.title = %s
            order by tracks.track_number
            """,
            (album,),
        ).fetchall()]


def _expected(paths):
    return [(ALBUM, ARTIST, 2019, number, title, 2.0, str(path))
            for number, (title, path) in enumerate(zip(TITLES, paths), start=1)]


def _sidebar_artists(fixture):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    sidebar = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect).build_root_sidebar_payload()
    return {item["artist"] for item in sidebar["artists_sidebar"]}


def _scan_and_publish(fixture, monkeypatch):
    """A full scan with the production reader, then its publication (cache.py), as a Full Rescan runs them."""
    from music_app.services import cache, gallery_projection_postgres, library_indexing

    root = Path(fixture.roots[0]["path"])
    scan_state = {"file_cache": {}}
    file_cache, _last_scan = library_indexing.scan_library_file_cache(
        scan_state, roots=[root], supported_extensions=fixture.config["SUPPORTED_EXTENSIONS"],
        image_extensions=set(), exception_overrides={}, root_definitions=fixture.roots,
    )
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: fixture.adapter)
    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh",
                        lambda *_args, **_kwargs: None)
    cache.save_cache_to_disk_for_config(
        fixture.config, file_cache, "lossless-formats", 1.0,
        observed_library_root_ids={root["id"] for root in fixture.roots},
        cue_candidates=tuple(scan_state.get("_cue_source_candidates", ())),
    )
    _finish_live_startup(fixture.config)
    return file_cache


def test_live_a_scan_indexes_a_wavpack_and_tta_folder_as_one_album_with_its_tags_and_lengths(
    lossless_inventory, monkeypatch,
):
    fixture = lossless_inventory
    paths = write_lossless_album(fixture.folder, artist=ARTIST, album=ALBUM, year=2019, seconds=2)

    file_cache = _scan_and_publish(fixture, monkeypatch)

    assert {Path(path).suffix for path in file_cache} == {".wv", ".tta"}
    assert {file_cache[str(path)]["codec"] for path in paths} == {"WavPack", "TTA"}
    assert _album_tracks(fixture) == _expected(paths)
    assert ARTIST in _sidebar_artists(fixture)


def test_live_a_scan_indexes_an_ape_opus_and_dsf_folder_with_each_tracks_tags_and_length(
    lossless_inventory, monkeypatch,
):
    fixture = lossless_inventory
    album = "Amberline Formats"
    names = ["01 - Monkey One.ape", "02 - Opus Two.opus", "03 - Stream Three.dsf"]
    paths = write_lossless_album(fixture.folder.parent / album, artist=ARTIST, album=album, year=2021, seconds=3,
                                 names=names)

    file_cache = _scan_and_publish(fixture, monkeypatch)

    assert {file_cache[str(path)]["codec"] for path in paths} == {"APE", "Opus", "DSD"}
    assert _album_tracks(fixture, album) == [
        (album, ARTIST, 2021, number, title, 3.0, str(path))
        for number, (title, path) in enumerate(zip(["Monkey One", "Opus Two", "Stream Three"], paths), start=1)
    ]
    assert ARTIST in _sidebar_artists(fixture)


def test_live_a_cd_image_beside_its_mp3_copy_is_that_albums_tracks_and_its_duplicate(lossless_inventory, monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = lossless_inventory
    album, artist = "Vanishing Lines", "Hollow Pines"
    folder = fixture.folder.parent.parent / artist / album
    titles = ["Glass Orchard", "Northern Hollow", "Copperfield"]
    for number, (title, seconds) in enumerate(zip(titles, (2, 1, 3)), start=1):
        write_tagged_track(folder / f"0{number} - {title}.mp3", seconds=seconds, encoder="libmp3lame", tags={
            "artist": artist, "album_artist": artist, "album": album, "date": "2004", "title": title,
            "track": f"{number}/3"})
    # A mixed-mode disc: its data track is never a track.
    image = write_cd_image(folder, "Vanishing Lines", [ImageTrack(300, audio=False), ImageTrack(150),
                                                       ImageTrack(75), ImageTrack(225)])

    file_cache = _scan_and_publish(fixture, monkeypatch)

    assert {key: file_cache[str(image)][key] for key in ("album", "album_artist", "codec", "duration_seconds")} == {
        "album": album, "album_artist": artist, "codec": "CD-DA", "duration_seconds": 6}
    assert len(file_cache[str(image)]["musicbrainz_disc_id"]) == 28
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        virtual = [tuple(row.values()) for row in connection.execute(
            """
            select albums.title as album, tracks.track_number, tracks.title, segments.start_frame,
                   segments.end_frame, sources.private_path
            from library.cue_track_segments segments
            join library.cue_programs programs on programs.id = segments.program_id
             and programs.is_active is true and programs.is_valid is true
            join library.cue_media_sources sources on sources.id = segments.media_source_id
            join library.local_tracks tracks on tracks.id = segments.track_id
            join library.local_albums albums on albums.id = tracks.album_id
            order by tracks.track_number
            """).fetchall()]
        album_key = connection.execute(
            "select album_key from library.local_albums where title = %s", (album,)).fetchone()["album_key"]
    assert virtual == [(album, number, f"Track {number:02d}", start, end, str(image))
                       for number, start, end in ((2, 0, 150), (3, 150, 225), (4, 225, 450))]
    repository = PostgresLibraryBrowseRepository(fixture.config)
    with repository._connect_to_database() as connection:
        result = repository.compute_duplicate_results_for_album_keys(connection, [album_key])[album_key]
    assert result["has_duplicate_files"] is True


def test_live_a_targeted_watcher_reconcile_picks_up_a_new_wavpack_and_tta_album(lossless_inventory):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = lossless_inventory
    fixture.seed(fixture.entry("Owner/Existing Album/01.flac", album="Existing Album"))
    paths = write_lossless_album(fixture.folder, artist=ARTIST, album=ALBUM, year=2019, seconds=2)

    # The watcher reports the new album folder; the production reader reads each file it holds.
    result = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots, wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id="repair-main", paths=(fixture.folder,), deleted_paths=(), deleted_subtrees=(), moves=(),
    ))
    _finish_live_reconciliation(fixture.config)

    assert result.revision > 0
    assert sorted(result.new_track_paths) == sorted(str(path) for path in paths)
    assert _album_tracks(fixture) == _expected(paths)
    assert ARTIST in _sidebar_artists(fixture)


def test_live_playback_references_of_wavpack_and_tta_tracks_resolve_to_their_files(lossless_inventory, monkeypatch):
    from music_app.services.current_actor import ActorState, CurrentActor, LibraryRelationship
    from music_app.services.playback_references import PlaybackReferenceService

    fixture = lossless_inventory
    paths = write_lossless_album(fixture.folder, artist=ARTIST, album=ALBUM, year=2019, seconds=2)
    _scan_and_publish(fixture, monkeypatch)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        row = connection.execute(
            "select id, owner_account_id from library.libraries where name = 'Local Library'"
        ).fetchone()
        connection.execute(
            "insert into library.library_memberships (library_id, account_id, membership_role) "
            "values (%s, %s, 'owner') on conflict (library_id, account_id) do nothing",
            (row["id"], row["owner_account_id"]),
        )
    actor = CurrentActor(
        state=ActorState.ACTIVE, account_id=row["owner_account_id"], session_id=1,
        username_display="Lossless playback", is_bootstrap_owner=True, current_library_id=row["id"],
        library_relationships=(LibraryRelationship(row["id"], "owner", True),),
    )
    fixture.config["hmac"] = {"secret": "test-playback-reference-secret-at-least-32-bytes", "key_version": 1}
    service = PlaybackReferenceService(fixture.config, connect=isolatedPostgres._connect)

    issued = service.issue_batch(actor, [{"clientKey": path.name, "path": str(path)} for path in paths])

    assert [track["clientKey"] for track in issued["tracks"]] == [path.name for path in paths]
    assert [track["sampleRate"] for track in issued["tracks"]] == [44100] * 4
    assert [Path(service.resolve(actor, track["playbackRef"])) for track in issued["tracks"]] == paths
