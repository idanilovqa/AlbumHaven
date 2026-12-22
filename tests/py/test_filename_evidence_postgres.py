"""File-name evidence rows (migration 0285) on real isolated PostgreSQL, written per album only.

Each test owns its own library rows (a unique token), in the freshly prepared isolated database.
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services.filename_evidence_postgres import filename_evidence, refresh_filename_evidence
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_disc_split_displays_postgres import CountingConnection

OTHER_ALBUMS = 400  # production-calibration: untagged albums the refresh is not asked about


@pytest.fixture
def library():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "filename-evidence-" + uuid4().hex
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()["id"]
        root = f"C:\\{token}\\Root Folder"
        root_id = connection.execute("""insert into library.library_roots
            (library_id,root_path,root_kind,is_active) values(%s,%s,'main_library',true) returning id""",
            (library_id, root)).fetchone()["id"]
        artists: dict[str, int] = {}
        albums: dict[str, dict[str, object]] = {}

        def artist(name: str | None) -> int | None:
            if name is None:
                return None
            if name not in artists:
                artists[name] = connection.execute("""insert into library.local_artists
                    (library_id,artist_key,name) values(%s,%s,%s) returning id""",
                    (library_id, f"{token}-{name}", name)).fetchone()["id"]
            return artists[name]

        def album(key: str, *, title: str, artist_name: str | None, folder: str,
                  files: list[tuple[str, str]], cue_source: str | None = None) -> None:
            artist_id = artist(artist_name)
            # Several fixtures share an artist and title; each is its own edition, as separate releases are.
            row = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title,metadata)
                values(%s,%s,%s,%s,%s) returning id, album_key""",
                (library_id, artist_id, f"{token}-{key}", title, Jsonb({"edition": key}))).fetchone()
            albums[key] = dict(row)
            for number, (file_name, track_title) in enumerate(files, start=1):
                track_id = connection.execute("""insert into library.local_tracks
                    (library_id,album_id,artist_id,track_key,title,disc_number,track_number,duration_seconds)
                    values(%s,%s,%s,%s,%s,1,%s,%s) returning id""",
                    (library_id, row["id"], artist_id, f"{token}-{key}-{number}", track_title, number,
                     180 + number)).fetchone()["id"]
                connection.execute("""insert into library.local_track_files
                    (track_id,library_root_id,private_path,metadata) values(%s,%s,%s,%s)""",
                    (track_id, root_id, file_name if file_name.startswith("cue:") else f"{root}\\{folder}\\{file_name}",
                     Jsonb({"scan_cache": {"stale": False}})))
            if cue_source:
                connection.execute("""insert into library.cue_media_sources (library_id,library_root_id,private_path)
                    values(%s,%s,%s)""", (library_id, root_id, f"{root}\\{folder}\\{cue_source}"))

        album("named", title="", artist_name="Unknown Artist", folder="Example Band\\1999 - Harbour Lights",
              files=[("01 - Harbour Lights.mp3", "Track 01"), ("02 - Evening Set.mp3", "")])
        album("unparsed", title="Unknown Album", artist_name=None, folder="Example Band\\Loose",
              files=[("track1.mp3", "Track 01"), ("AUD-2003.mp3", "Untitled")])
        album("tagged", title="Quiet Room", artist_name="Example Band", folder="Example Band\\Quiet Room",
              files=[("01 - Quiet Room.mp3", "Quiet Room")])
        album("artist only", title="Low Tide", artist_name=None, folder="Low Tide",
              files=[("track1.mp3", "Low Tide")])
        album("one untitled", title="Harbour Lights", artist_name="Example Band",
              folder="Example Band\\2004 - Harbour Lights",
              files=[("01. Harbour Lights.mp3", "01. Harbour Lights"), ("02. Untitled.mp3", "Untitled"),
                     ("03. Evening Set.mp3", "03. Evening Set")])
        album("no numbers", title="Harbour Lights", artist_name="Example Band",
              folder="New 2\\Example Band — 1999 — Harbour Lights",
              files=[("Harbour Lights.mp3", "Harbour Lights"), ("Evening Set.mp3", "Evening Set"),
                     ("Low Tide.mp3", "Low Tide")])
        album("cue image", title="", artist_name="Example Band", folder="Example Band\\Harbour Lights",
              files=[("Example Band - Harbour Lights.flac", "Example Band - Harbour Lights"),
                     (f"cue:{token}-1", "Opening"), (f"cue:{token}-2", "Track 02")],
              cue_source="Example Band - Harbour Lights.flac")
        for index in range(OTHER_ALBUMS):
            album(f"other {index:03d}", title="", artist_name=None, folder=f"Other {index:03d}",
                  files=[(f"01 - Other {index:03d}.mp3", "Track 01")])
    yield setup_url, library_id, albums


def _ids(albums, *keys):
    return [albums[key]["id"] for key in keys]


def test_a_qualifying_album_stores_its_parsed_names_in_bounded_statements(library):
    setup_url, library_id, albums = library
    with isolatedPostgres._connect(setup_url) as connection:
        counting = CountingConnection(connection)
        changed = refresh_filename_evidence(counting, library_id, _ids(albums, "named", "unparsed", "tagged"))
        assert counting.statements <= 4
        rows = filename_evidence(connection, library_id, [albums[key]["album_key"] for key in albums])
    assert changed == tuple(sorted((albums["named"]["album_key"], albums["unparsed"]["album_key"])))
    named = rows[albums["named"]["album_key"]]
    assert (named["state"], named["reason"], named["parsed_album"], named["parsed_year"], named["artist_hint"]) == \
        ("parsed", None, "Harbour Lights", 1999, "Example Band")
    assert [(track["number"], track["title"], track["disc"], track["artist"]) for track in named["tracks"]] == \
        [(1, "Harbour Lights", None, None), (2, "Evening Set", None, None)]
    assert all(isinstance(track["track_id"], int) for track in named["tracks"])
    # Placeholder names still give their numbers; the folder names the album.
    unparsed = rows[albums["unparsed"]["album_key"]]
    assert (unparsed["state"], unparsed["reason"], unparsed["parsed_album"]) == ("parsed", None, "Loose")
    assert [(track["number"], track["title"]) for track in unparsed["tracks"]] == [(1, None)]
    # Real tags everywhere: nothing to derive. Only the albums asked about were read or written.
    assert set(rows) == {albums["named"]["album_key"], albums["unparsed"]["album_key"]}


def test_a_repeat_with_unchanged_names_writes_nothing(library):
    setup_url, library_id, albums = library
    ids = _ids(albums, "named", "unparsed")
    with isolatedPostgres._connect(setup_url) as connection:
        refresh_filename_evidence(connection, library_id, ids)
        counting = CountingConnection(connection)
        assert refresh_filename_evidence(counting, library_id, ids) == ()
        assert counting.statements <= 2


def test_the_statement_count_does_not_grow_with_the_albums_asked_about(library):
    setup_url, library_id, albums = library
    others = [albums[key]["id"] for key in albums if key.startswith("other ")]
    with isolatedPostgres._connect(setup_url) as connection:
        small, large = CountingConnection(connection), CountingConnection(connection)
        refresh_filename_evidence(small, library_id, others[:2])
        refresh_filename_evidence(large, library_id, others[2:])
        rows = filename_evidence(connection, library_id, [albums[key]["album_key"] for key in albums])
    assert large.statements == small.statements <= 4
    assert len(rows) == len(others)


def test_tracks_with_real_titles_need_no_file_names(library):
    setup_url, library_id, albums = library
    with isolatedPostgres._connect(setup_url) as connection:
        refresh_filename_evidence(connection, library_id, _ids(albums, "artist only"))
        row = filename_evidence(connection, library_id, [albums["artist only"]["album_key"]])[
            albums["artist only"]["album_key"]]
    # Only the artist is missing and the album folder sits directly under the root: the root's own
    # folder name is never an artist hint.
    assert (row["state"], row["reason"], row["parsed_album"], row["artist_hint"]) == ("parsed", None, "Low Tide", None)


def test_fixed_tags_drop_the_row_and_a_deleted_album_drops_it_too(library):
    setup_url, library_id, albums = library
    named, unparsed = albums["named"], albums["unparsed"]
    with isolatedPostgres._connect(setup_url) as connection:
        refresh_filename_evidence(connection, library_id, [named["id"], unparsed["id"]])
        connection.execute("update library.local_albums set title='Harbour Lights' where id=%s", (named["id"],))
        connection.execute("update library.local_tracks set title='Song ' || track_number where album_id=%s",
                           (named["id"],))
        connection.execute("update library.local_albums set artist_id=(select id from library.local_artists "
                           "where library_id=%s and name='Example Band') where id=%s", (library_id, named["id"]))
        assert refresh_filename_evidence(connection, library_id, [named["id"]]) == (named["album_key"],)
        connection.execute("delete from library.local_track_files where track_id in "
                           "(select id from library.local_tracks where album_id=%s)", (unparsed["id"],))
        connection.execute("delete from library.local_tracks where album_id=%s", (unparsed["id"],))
        connection.execute("delete from library.local_albums where id=%s", (unparsed["id"],))
        rows = filename_evidence(connection, library_id, [named["album_key"], unparsed["album_key"]])
    assert rows == {}


def _row(library, key):
    setup_url, library_id, albums = library
    with isolatedPostgres._connect(setup_url) as connection:
        refresh_filename_evidence(connection, library_id, _ids(albums, key))
        return filename_evidence(connection, library_id, [albums[key]["album_key"]])[albums[key]["album_key"]]


def test_one_untitled_file_is_unknown_on_its_own_and_the_other_names_are_kept(library):
    row = _row(library, "one untitled")
    assert (row["state"], row["reason"]) == ("parsed", None)
    assert [(track["number"], track["title"]) for track in row["tracks"]] == \
        [(1, "Harbour Lights"), (2, None), (3, "Evening Set")]


def test_names_without_numbers_are_titles_ordered_by_their_tag_numbers(library):
    row = _row(library, "no numbers")
    assert (row["state"], row["parsed_album"], row["parsed_year"], row["artist_hint"]) == \
        ("parsed", "Harbour Lights", 1999, "Example Band")
    # Stored in file order; each place is its tag number.
    assert sorted((track["number"], track["title"]) for track in row["tracks"]) == \
        [(1, "Harbour Lights"), (2, "Evening Set"), (3, "Low Tide")]


def test_the_whole_disc_image_behind_a_cue_sheet_is_no_track_name(library):
    row = _row(library, "cue image")
    assert row["state"] == "parsed"
    assert row["tracks"] == []


def test_a_lone_disc_image_gives_its_folder_but_no_track_name():
    """No database: the per-album parse alone."""
    from music_app.services.filename_evidence_postgres import _evidence

    root = "C:\\Root Folder"
    files = [{"track_id": 1, "track_title": "Example Band-Harbour Lights-1999", "disc_number": None,
              "track_number": None,
              "private_path": f"{root}\\Example Band\\1999 - Harbour Lights\\Example Band-Harbour Lights-1999.iso.wv",
              "root_path": root, "cue_source": False}]
    row = _evidence({"album_key": "k", "album_title": "", "artist_name": "Example Band"}, files)
    assert (row["state"], row["parsed_album"], row["parsed_year"], row["tracks"]) == \
        ("parsed", "Harbour Lights", 1999, [])


def test_an_album_job_refreshes_its_own_albums_file_name_evidence_before_matching(library):
    # An album with no local artist is matched by an album job: its file names are read first,
    # as an artist job reads its artist's albums.
    from music_app.services.musicbrainz_release_identity_postgres import (
        JOB_KIND,
        MusicBrainzReleaseIdentityPostgresRepository,
    )

    setup_url, library_id, albums = library
    with isolatedPostgres._connect(setup_url) as connection:
        job_id = connection.execute(
            "insert into ops.metadata_enrichment_jobs (library_id, local_album_id, target_kind, job_kind, reason,"
            " state, lease_owner, lease_expires_at, next_attempt_at, created_at, updated_at)"
            " values (%s, %s, 'album', %s, 'test', 'leased', 'w', now() + interval '5 minutes', now(), now(), now())"
            " returning id", (library_id, albums["unparsed"]["id"], JOB_KIND)).fetchone()["id"]
        connection.commit()
    repository = MusicBrainzReleaseIdentityPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    repository.load_context(job_id=job_id, worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        rows = filename_evidence(connection, library_id, [albums[key]["album_key"] for key in albums])
    # The job's own album only.
    assert set(rows) == {albums["unparsed"]["album_key"]}


def test_files_whose_tags_give_no_number_take_the_number_their_names_give():
    """Titles tagged, numbers not: the album still keeps the file names' numbers as order evidence."""
    from music_app.services.filename_evidence_postgres import _evidence
    album = {"album_key": "k", "album_title": "Harbour Lights", "artist_name": "Example Band"}
    files = [{"track_id": 100 + number, "track_title": title, "private_path": f"C:/m/Harbour Lights/({number:02d}) - {title}.mp3",
              "root_path": "C:/m", "disc_number": None, "track_number": None}
             for number, title in ((2, "Second Song"), (1, "First Song"))]
    evidence = _evidence(album, files)
    assert evidence and {track["track_id"]: track["number"] for track in evidence["tracks"]} == {102: 2, 101: 1}
    tagged = [{**file, "track_number": index + 1} for index, file in enumerate(files)]
    assert _evidence(album, tagged) is None
