"""Folders that are albums by their own and their files' names, on real isolated PostgreSQL: albums at once, before any look-up,
and through every later change of their files. Names and MusicBrainz invented."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services import album_local_membership, loose_track_store, untagged_folder_albums
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_untagged_folders import HARBOUR, _mbid
from tests.py.test_musicbrainz_untagged_folders_live import AMBERLINE, Library

NAMED = ("Harbour", "Amberline")


@pytest.fixture
def library(watcher_repair_inventory):  # noqa: F811
    return Library(watcher_repair_inventory)


def _save(library, *entries, deleted=()):
    library.fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={entry["path"]: dict(entry) for entry in entries},
        deleted_paths=tuple(deleted))


def _tracks(library):
    return {row["private_path"].replace("\\", "/").rsplit("/", 1)[1]: (row["id"], row["title"], row["track_number"])
            for row in library.run(
        "select files.private_path, tracks.id, tracks.title, tracks.track_number from library.local_track_files files"
        " join library.local_tracks tracks on tracks.id = files.track_id where files.scan_cache_stale is false")}


def _artists(library):
    """The artists the songs are stored under."""
    return {row["name"] for row in library.run(
        "select distinct artists.name from library.local_tracks tracks"
        " join library.local_artists artists on artists.id = tracks.artist_id"
        " join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false"
        " where tracks.album_id is not null")}


def _loose(library):
    """The files Loose Tracks lists, by its own readers: the candidates and what of them it shows."""
    from music_app.services import library_browse_postgres
    from music_app.services.library_inventory_postgres import PostgresLibraryInventoryRepository

    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        rows = PostgresLibraryInventoryRepository(library.fixture.config).load_non_album_candidates(
            connection=connection, all_roots=True, unlimited=True)
    entries = [library_browse_postgres._non_album_entry_from_inventory_candidate(row) for row in rows]
    listed = [entry for entry in entries if library_browse_postgres.is_listed_loose_entry(
        entry, str(entry.get("exception_type") or ""))]
    assert len(listed) == len(entries), "the database and the list agree"
    return {entry["path"].replace("\\", "/").split("/")[-2] for entry in listed}


def _once_each(library, count):
    assert len(library.grouped()) == count
    assert library.run("select count(*) as held from library.local_tracks tracks where exists (select 1 from"
                       " library.local_track_files files where files.track_id = tracks.id"
                       " and files.scan_cache_stale is false)")[0]["held"] == count


def test_live_a_folder_with_an_artist_and_an_album_is_an_album_before_any_look_up(library):
    library.add("New/Amberline - Harbour (1998)", HARBOUR, track_number=None)
    for entry, title in zip(library.entries, HARBOUR):  # as a scan stores a file without a title tag
        entry.update(title=entry["path"].replace("\\", "/").rsplit("/", 1)[1].removesuffix(".flac"),
                     artists=["Unknown Artist"])
    library.add("New/Private tapes", ("Oak", "Elm", "Ash"), seconds=71, step=10)
    library.scan()

    assert library.albums_of("Amberline - Harbour (1998)") == {NAMED}
    assert library.albums_of("Private tapes") == {None}
    assert _artists(library) == {"Amberline"}, "each song too, not only its album"
    assert _loose(library) == {"Private tapes"}, "a song on its folder's album is no loose track"
    assert [track[1:] for name, track in sorted(_tracks(library).items()) if track[1] in HARBOUR] == [
        (title, place) for place, title in enumerate(HARBOUR, start=1)]
    stored = library.run("select metadata #> '{scan_cache,file_entry}' as entry from library.local_track_files"
                         " where private_path like '%%Harbour (1998)%%'")
    assert {(row["entry"]["album"], row["entry"]["artist"]) for row in stored} == {("", "Unknown Artist")}
    assert all(row["entry"]["album_from_names"]["album"] == "Harbour" for row in stored), "marked as the names' own"
    assert [row["folder"].rsplit("/", 1)[1].casefold() for row in library.run(
        "select folder from library.untagged_folder_matches")] == ["private tapes"], "matched as every other album is"

    library.scan()
    assert library.albums_of("Amberline - Harbour (1998)") == {NAMED}, "a rescan keeps it"
    _once_each(library, len(HARBOUR) + 3)


def test_live_a_tag_set_on_one_song_wins_and_leaves_the_others_where_they_are(library):
    library.add("New/Amberline - Harbour", HARBOUR)
    library.scan()
    before = _tracks(library)
    other = {"artist": "Slow Lantern", "album_artist": "Slow Lantern", "album": "Evening Post"}
    for tagged, entry in enumerate(library.entries, start=1):
        entry.update(other, title=HARBOUR[tagged - 1])
        _save(library, entry)
        albums = list(library.grouped().values())
        assert albums.count(("Evening Post", "Slow Lantern")) == tagged
        assert albums.count(NAMED) == len(HARBOUR) - tagged, "to the last untagged song"
        _once_each(library, len(HARBOUR))
    assert {name: track[0] for name, track in _tracks(library).items()} == {
        name: track[0] for name, track in before.items()}, "ratings, playlists and listens keep their songs"

    for entry in library.entries:
        entry.update(artist="Unknown Artist", album_artist="Unknown Artist", album="")
    _save(library, *library.entries)
    assert set(library.grouped().values()) == {NAMED}, "without the tags the names count again"


def test_live_an_artist_tag_alone_keeps_the_album_together_under_that_artist(library):
    library.add("New/Amberline - Harbour", HARBOUR)
    library.scan()
    for entry in library.entries:
        entry.update(artist="Slow Lantern", album_artist="Slow Lantern")
    _save(library, *library.entries)
    assert set(library.grouped().values()) == {("Harbour", "Slow Lantern")}
    library.scan()
    _once_each(library, len(HARBOUR))


def test_live_tags_that_say_what_the_names_said_are_one_album_with_the_rest(library):
    library.add("New/Amberline - Harbour", HARBOUR)
    library.scan()
    library.entries[0].update(AMBERLINE)
    _save(library, library.entries[0])
    assert set(library.grouped().values()) == {NAMED}
    _once_each(library, len(HARBOUR))


@pytest.mark.parametrize("new, album", [
    ("Amberline - Harbour Nights", ("Harbour Nights", "Amberline")), ("Private tapes", ("Private tapes", "Unknown Artist")),
    ("Unknown Album", None)])
def test_live_a_renamed_folder_is_grouped_by_its_new_name(library, new, album):
    library.add("New/Amberline - Harbour", HARBOUR)
    library.scan()
    before = _tracks(library)
    library.move("Amberline - Harbour", new)
    _save(library, *library.entries)
    assert library.albums_of(new) == {album} and len(library.grouped()) == len(HARBOUR)
    assert {track[0] for track in _tracks(library).values()} == {track[0] for track in before.values()}
    _once_each(library, len(HARBOUR))


def test_live_songs_that_come_and_go_leave_the_rest_an_album(library):
    library.add("New/Amberline - Harbour", HARBOUR[:-1])
    library.scan()
    library.add("New/Amberline - Harbour", HARBOUR[-1:], name="05 - {title}.flac")
    _save(library, library.entries[-1])
    assert set(library.grouped().values()) == {NAMED}
    _once_each(library, len(HARBOUR))
    _save(library, deleted=[library.entries[0]["path"]])
    assert set(library.grouped().values()) == {NAMED} and len(library.grouped()) == len(HARBOUR) - 1


def test_live_folders_stored_as_loose_tracks_become_albums_one_job_each(library, monkeypatch):
    library.add("New/Amberline - Harbour", HARBOUR)
    library.add("New/Slow Lantern - Evening Post", HARBOUR[:3])
    with monkeypatch.context() as earlier:
        earlier.setattr(untagged_folder_albums, "names_from_folders", lambda *_args, **_options: {})
        library.scan()
    assert set(library.grouped().values()) == {None}

    library.match()

    assert library.albums_of("Amberline - Harbour") == {NAMED}
    assert library.albums_of("Slow Lantern - Evening Post") == {("Evening Post", "Slow Lantern")}
    assert not library.run("select 1 from library.untagged_folder_matches"), "a named folder needs no match of its own"
    assert not library.musicbrainz.asked


def test_live_albums_of_placeholder_tags_are_regrouped_once(library, monkeypatch):
    placeholders = {"artist": "Artista desconocido", "album_artist": "Artista desconocido",
                    "artists": ["Artista desconocido"],
                    "album": "Álbum desconocido (12/03/2009 10:15:22)"}
    library.add("New/Amberline - Harbour", HARBOUR, **placeholders)
    library.add("Odds", ["Paper Coat", "Late Mill"], artist="Amberline", album_artist="Amberline", album="Album inconnu")
    with monkeypatch.context() as earlier:
        _only_english_placeholders(earlier)
        library.scan()
    assert {artist for _album, artist in library.grouped().values()} == {"Artista desconocido", "Amberline"}
    library.run("insert into library.placeholder_album_passes (library_id) select id from library.libraries"
                " on conflict (library_id) do update set after_album_id = 0, finished_at = null")

    library.match()

    assert library.albums_of("Amberline - Harbour") == {NAMED} and _artists(library) == {"Amberline"}
    assert library.albums_of("Odds") == {None}, "songs of an unnamed album are loose tracks"
    assert library.run("select finished_at is not null as done from library.placeholder_album_passes")[0]["done"]
    assert not library.jobs().regroup_placeholder_albums(), "once"


def _only_english_placeholders(earlier):
    """The rule before a ripping program's placeholder of another language counted beside a tag that names something."""
    earlier.setattr(album_local_membership, "artist_tag_missing", lambda artist: artist in (None, "", "Unknown Artist"))
    earlier.setattr(album_local_membership, "_album_tag_missing",
                    lambda album, _artist_missing: album in (None, "", "Unknown Album"))


def _again(library):
    """The one-time passes as migration 0962 leaves them for a library stored before it."""
    library.run("insert into library.placeholder_album_passes (library_id) select id from library.libraries"
                " on conflict (library_id) do nothing")
    library.run((Path(__file__).parents[2] / "migrations/postgres"
                 / "0962_give_stored_songs_the_artist_beside_them.sql").read_text(encoding="utf-8").replace("%", "%%"))


def _not_on_harbour(library):
    return {name for name, album in library.grouped().items() if album != NAMED}


def test_live_songs_stored_without_an_artist_take_the_one_beside_them_once(library, monkeypatch):
    nobody = {"artist": "Unknown Artist", "album_artist": "Unknown Artist", "artists": ["Unknown Artist"]}
    library.add("OST/Amberline/2004 - Harbour", HARBOUR, **AMBERLINE, year=2004)
    for entry in library.entries[1:3]:
        entry.update(nobody)
    library.entries[-1].update(artist="harbour", album_artist="harbour", artists=["harbour"])
    library.add("Mixed/Quay Songs", ("Paper Coat", "Late Mill"), **nobody, album="Quay Songs", year=2004)
    with monkeypatch.context() as earlier:
        earlier.setattr(album_local_membership, "_album_artist_beside", lambda *_album: (None, []))
        library.scan()
    before = _tracks(library)
    nobodys = {"Quay Songs/01 - Paper Coat.flac", "Quay Songs/02 - Late Mill.flac"}
    assert _not_on_harbour(library) == {
        "2004 - Harbour/02 - Lantern Street.flac", "2004 - Harbour/03 - Salt and Timber.flac", *nobodys}, (
        "a wrong tag alone keeps no song off its album")

    _again(library)
    library.match()

    assert _not_on_harbour(library) == nobodys, "no one names the artist of these"
    assert {name: track[0] for name, track in _tracks(library).items()} == {
        name: track[0] for name, track in before.items()}, "the same songs"
    stored = library.run("select metadata #>> '{scan_cache,file_entry,artist}' as artist from library.local_track_files"
                         " where metadata #> '{scan_cache,file_entry,album_from_names}' is not null")
    assert [row["artist"] for row in stored] == ["Unknown Artist"] * 2, "no tag is changed"
    assert not library.jobs().regroup_songs_without_artist(), "once"
    library.scan()
    assert _not_on_harbour(library) == nobodys, "a scan keeps it"


def test_live_a_loose_song_never_answered_is_asked_about_and_one_answered_is_not(library):
    library.add("Mixed", HARBOUR[:3], artist="Amberline", album_artist="Amberline", album="")
    library.scan()
    repository = PostgresLibraryBrowseRepository(library.fixture.config, connect=isolatedPostgres._connect)
    loose_track_store.build(repository._inventory_repository, repository._owned_connection_context)
    rows = library.run("select library_id, track_id from library.non_album_track_rows order by track_id")
    assert len(rows) == 3
    library.run("delete from ops.metadata_enrichment_jobs where job_kind = 'musicbrainz_loose_track'")
    library.run("insert into library.local_track_musicbrainz_matches (library_id, track_id, state, reason,"
                " compared_title, compared_artist, compared_album, compared_seconds, matcher_version, observed_at)"
                " values (%s, %s, 'none', 'no_certain_song', '', '', '', 0, 3, now())",
                (rows[0]["library_id"], rows[0]["track_id"]))
    for _twice in range(2):
        _again(library)
        assert [row["track_id"] for row in library.run(
            "select files.track_id from ops.metadata_enrichment_jobs jobs join library.local_track_files files"
            " on files.id = jobs.local_track_file_id where jobs.job_kind = 'musicbrainz_loose_track'"
            " order by files.track_id")] == [row["track_id"] for row in rows[1:]]


def test_live_discogs_is_asked_about_a_folder_s_album_musicbrainz_has_nothing_for(library):
    """The album is looked up as every other: with the names its folder and files give."""
    from datetime import timedelta

    from music_app.services.musicbrainz_album_discogs_lookup_postgres import AlbumDiscogsLookupPostgresRepository

    library.add("New/Amberline - Harbour", HARBOUR, track_number=None)
    library.scan()
    (album,) = library.run("select albums.id, albums.library_id, albums.album_key, albums.artist_id"
                           " from library.local_albums albums where albums.title = 'Harbour'")
    library.run("insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, artist_kind, refreshed_at)"
                " values (%s, 'Amberline', 'Amberline', 'Group', now())", (_mbid(900),))
    library.run("insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state, artist_mbid,"
                " decision_source, confidence, evidence_summary, matcher_version, first_observed_at, last_observed_at,"
                " created_at, updated_at) values (%s, %s, 'matched', %s, 'automatic', 1, 'x', 5, now(), now(), now(), now())",
                (album["library_id"], album["artist_id"], _mbid(900)))
    library.run("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
                " matcher_version, observed_at) values (%s, %s, 'unresolved', 'no_title_match', 19, now())",
                (album["library_id"], album["album_key"]))
    lookups = AlbumDiscogsLookupPostgresRepository(library.fixture.config, connect=isolatedPostgres._connect)
    assert lookups.enqueue(local_artist_id=album["artist_id"], reason="test", observed_at=library.now)
    job = lookups.claim_due_job(worker_id="worker", now=library.now, lease_duration=timedelta(minutes=10))
    (asked,) = lookups.load_albums(job_id=job["id"], worker_id="worker", limit=20, observed_at=library.now)
    assert (asked["id"], asked["title"], asked["local_name"], asked["reason"]) == (
        album["id"], "Harbour", "Amberline", "no_title_match")
    assert [(track["track_number"], track["title"]) for track in asked["tracks"]] == list(enumerate(HARBOUR, start=1))


def test_live_the_works_of_a_cycle_are_albums_of_their_composer_disc_by_disc(library):
    works = (("First Opera", 2), ("Second Opera", 3), ("Third Opera", 4), ("Fourth Opera", 2))
    for place, (work, discs) in enumerate(works, start=1):
        for disc in range(1, discs + 1):
            library.add(f"Ada North/Quiet Cycle/{place:02d}-{work}/CD {disc}", HARBOUR[:3], seconds=100 * disc,
                        name=f"{work} - Disk {disc} - {{place:02d}} - {{title}}.flac", track_number=None)
    library.scan()
    assert {(row["title"], row["artist"], row["discs"], row["songs"]) for row in library.run(
        "select albums.title, artists.name as artist, count(distinct tracks.disc_number) as discs,"
        " count(*) as songs from library.local_albums albums"
        " join library.local_artists artists on artists.id = albums.artist_id"
        " join library.local_tracks tracks on tracks.album_id = albums.id"
        " join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false"
        " group by albums.id, artists.name")} == {(work, "Ada North", discs, 3 * discs) for work, discs in works}
    assert not library.run("select 1 from library.untagged_folder_matches"), "none was ever loose"


def test_live_a_release_corrects_the_empty_tags_and_the_album_stays_where_it_is(library):
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    library.add("New/Amberlin - Harbor", HARBOUR)
    for entry in library.entries:
        entry["track_number"] = None  # The files' names alone give it.
    library.scan()
    (album,) = library.run("select album_key from library.local_albums where title = 'Harbor'")
    media = [{"position": 1, "track_count": len(HARBOUR), "tracks": [
        {"position": place, "title": title, "length": (200 + 7 * (place - 1)) * 1000,
         "artist_credit": [{"name": "Amberline", "artist_name": "Amberline"}]}
        for place, title in enumerate(HARBOUR, start=1)]}]
    library.run("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                " values (%s, 'Harbour', now())", (_mbid(501),))
    library.run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
                " refreshed_at) values (%s, %s, 'Harbour', %s, %s, now())",
                (_mbid(1), _mbid(501), json.dumps([{"name": "Amberline", "artist_name": "Amberline"}]),
                 json.dumps(media)))
    library.run("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                " release_group_mbid, release_mbid, matcher_version, observed_at, match_quality)"
                " select library_id, album_key, 'release', %s, %s, 18, now(), 'order_exact' from library.local_albums"
                " where album_key = %s", (_mbid(501), _mbid(1), album["album_key"]))
    corrections = MusicBrainzCorrectionsPostgresRepository(library.fixture.config, connect=isolatedPostgres._connect)
    corrections.refresh(observed_at=library.now)

    def rows():
        return {(row["field"], row["track_number"]): (row["current_value"], row["proposed_value"])
                for row in corrections.album_rows(album_key=album["album_key"])}

    assert rows()["album", 0] == ("", "Harbour") and rows()["album_artist", 0] == ("", "Amberline")
    assert rows()["title", 1] == ("", HARBOUR[0]) and rows()["track_number", 1] == ("", "1")
    assert [row["album_key"] for row in library.run("select album_key from library.local_albums where title = 'Harbor'")
            ] == [album["album_key"]]

    # Undo brings the folder's names back, and the next comparison leaves them.
    (change,) = [row for row in corrections.album_rows(album_key=album["album_key"]) if row["field"] == "album"]
    assert corrections.decide(decision="undone", from_states=("applied", "pending"), actor_account_id=None,
                              observed_at=library.now, rows=[{**{key: change[key] for key in (
                                  "field", "disc_number", "track_number", "current_value", "proposed_value")},
                                  "album_key": album["album_key"]}])
    corrections.refresh(observed_at=library.now)
    states = {row["field"]: row["state"] for row in corrections.album_rows(album_key=album["album_key"])}
    assert states["album"] == "undone" and set(library.grouped().values()) == {("Harbor", "Amberlin")}

    # Tags that say what the names said: the shown album is the same, and only the real tags are corrected.
    for place, (entry, title) in enumerate(zip(library.entries, HARBOUR), start=1):
        entry.update(artist="Amberlin", album_artist="Amberlin", album="Harbor", title=title, track_number=place)
    _save(library, *library.entries)
    corrections.refresh(observed_at=library.now)
    assert rows()["album", 0] == ("Harbor", "Harbour"), "compared again though its shown names are unchanged"
    assert not {field for field, _place in rows()} & {"title", "track_number"}
