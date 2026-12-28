"""What the Edits Queue proposes and writes for songs the grouping put on an album, on real Postgres: a joined extra
disc keeps the name its files' album tag gives it, and a song without an artist tag is proposed its artist."""
from __future__ import annotations

from uuid import uuid4

import pytest

from music_app.services.album_bonus_join_apply import apply_bonus_joins
from music_app.services.album_bonus_joins import songs_signature
from music_app.services.library_browse_postgres import _album_release_pages
from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository
from music_app.services.musicbrainz_corrections_write import album_updates
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_bonus_join_apply_live import _on, _stored as _joined_record
from tests.py.test_album_bonus_join_scan_live import _join, _rescan
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_missing_artist_folder_album_postgres import _entries, _stored
from tests.py.test_musicbrainz_corrections_postgres import _credit, _decide, _medium, _rows, _store_release
from tests.py.test_musicbrainz_release_identity_postgres import NOW, RELEASE, _seed


def _repository(setup_url):
    return MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))


def _harbor_with_a_joined_disc(monkeypatch, title="Amber Cedar", bonus_disc=2):
    """"Harbor Field", matched to the release "Harbour Field", holds the two songs of the joined album ``title``."""
    setup_url, _identities, _artists, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = %s where id = %s", (title, albums["cedar"]))
        connection.execute("update library.local_tracks set title = 'Ferry Song ' || track_number where album_id = %s",
                           (albums["cedar"],))
        connection.execute("""insert into library.local_track_files (track_id, private_path, metadata)
            select id, 'C:/Music/' || track_key || '.flac', '{"scan_cache": {"stale": false}}'::jsonb
            from library.local_tracks""")
        _store_release(connection, RELEASE, "Harbour Field", _credit("Amberline"),
                       [_medium(1, ("Song 1", "Amberline"), ("Song 2", "Amberline"))])
        _decide(connection, "rel-harbor")
        songs = {name: [dict(row) for row in connection.execute(
            "select id, title, disc_number, track_number, duration_seconds from library.local_tracks"
            " where album_id = %s order by id", (albums[name],)).fetchall()] for name in ("harbor", "cedar")}
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["harbor"],)).fetchone()["library_id"]
        connection.execute("""insert into library.album_bonus_joins (library_id, bonus_album_key, state, main_album_key,
              release_mbid, bonus_track_ids, bonus_signature, main_signature, bonus_disc)
            values (%s, 'rel-cedar', 'joined', 'rel-harbor', %s, %s, %s, %s, %s)""",
            (library_id, str(uuid4()), [song["id"] for song in songs["cedar"]], songs_signature(songs["cedar"]),
             songs_signature(songs["harbor"]), bonus_disc))
        assert "rel-harbor" in apply_bonus_joins(connection, library_id, [albums["cedar"]])
    return setup_url, songs


def test_live_a_joined_discs_own_title_is_no_change_the_queue_proposes(monkeypatch):
    setup_url, songs = _harbor_with_a_joined_disc(monkeypatch)
    repository = _repository(setup_url)
    repository.refresh(observed_at=NOW)

    assert repository.album_rows(album_key="rel-cedar") == []
    rows = repository.album_rows(album_key="rel-harbor")
    assert [(row["current_value"], row["proposed_value"]) for row in rows if row["field"] == "album"] == [
        ("Harbor Field", "Harbour Field")], "the main album's own title, nothing about the disc's"
    disc = {song["id"] for song in songs["cedar"]}
    assert not [row for row in rows if row.get("local_track_id") in disc or "Ferry" in str(row["current_value"])]


@pytest.mark.parametrize("title,bonus_disc,keeps_its_name", [
    ("Amber Cedar", 2, True), ("Harbor Field (Bonus Disc)", 2, False), ("Amber Cedar", None, False)],
    ids=["a named disc", "a disc without a name", "loose bonus songs"])
def test_live_a_title_change_of_the_main_album_leaves_out_the_files_of_a_named_disc_alone(
        monkeypatch, title, bonus_disc, keeps_its_name):
    """A disc keeps the name Album Details heads it by, which only its files' album tag holds."""
    setup_url, songs = _harbor_with_a_joined_disc(monkeypatch, title, bonus_disc)
    repository = _repository(setup_url)
    repository.refresh(observed_at=NOW)

    album = repository.album_write(album_key="rel-harbor", picked=True)
    [change] = [row for row in album["rows"] if row["field"] == "album"]
    updates, _count = album_updates(album, [change])

    paths = {track["track_id"]: track["path"] for track in album["tracks"]}
    assert {path for path, tags in updates.items() if tags.get("album") == "Harbour Field"} == {
        paths[song["id"]] for name in ("harbor",) + (() if keeps_its_name else ("cedar",)) for song in songs[name]}


def test_live_a_written_title_is_done_and_the_discs_differing_title_does_not_bring_it_back(monkeypatch):
    setup_url, _songs = _harbor_with_a_joined_disc(monkeypatch)
    repository = _repository(setup_url)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = 'Harbour Field' where album_key = 'rel-harbor'")
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'stale'")

    repository.refresh(observed_at=NOW)

    assert [row for row in repository.album_rows(album_key="rel-harbor") if row["field"] == "album"] == []
    assert not [row for row in repository.album_write(album_key="rel-harbor", picked=True)["rows"] if row["field"] == "album"]
    assert "rel-harbor" not in {row["album_key"] for row in repository.list_summaries()["items"]}


@pytest.mark.parametrize("title,named", [("Night Ferry", True), ("Solenium (Bonus Disc)", False)])
def test_live_an_approved_title_keeps_the_disc_on_its_album_and_is_proposed_no_more(
        watcher_repair_inventory, monkeypatch, title, named):  # noqa: F811
    """What the approval writes, saved as Edit Tags saves it: a named disc's stored album tag stays, the other disc's
    takes the title; each stays a disc of the renamed album under the heading it had, and the album, matched again,
    proposes no title."""
    fixture = watcher_repair_inventory
    monkeypatch.setattr("music_app.services.musicbrainz_corrections_postgres._utc_now", lambda: NOW)
    main_entries, disc_entries, library_id, main, disc = _join(
        # Songs of their own: under the main songs' titles they would stand for them, and the whole album wait.
        fixture, bonus_title=title, bonus_disc=2, bonus_songs="Night Ferry")
    songs = _medium(1, *((entry["title"], "Owner") for entry in main_entries))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _store_release(connection, RELEASE, "Solenium Harbour", _credit("Owner"), [songs])
        _decide(connection, main["album_key"])
    repository = _repository(fixture.setup_url)
    repository.refresh(observed_at=NOW)
    album = repository.album_write(album_key=main["album_key"], picked=True)
    [change] = [row for row in album["rows"] if row["field"] == "album"]
    updates, _count = album_updates(album, [change])
    before = {entry["path"]: entry for entry in (*main_entries, *(() if named else disc_entries))}
    assert set(updates) == set(before)

    fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(updates), previous_file_entries=before,
        updated_file_entries={path: {**before[path], **changes} for path, changes in updates.items()},
        changed_field_names={"album"}, rebuild_relation_projection=True)  # as the app saves an album's title
    _rescan(fixture)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        tags = {row["private_path"]: row["tag"] for row in connection.execute(
            "select private_path, metadata #>> '{scan_cache,file_entry,album}' as tag from library.local_track_files").fetchall()}
        assert {tags[entry["path"]] for entry in disc_entries} == {title if named else "Solenium Harbour"}
        assert {tags[entry["path"]] for entry in main_entries} == {"Solenium Harbour"}
        [key] = [row["album_key"] for row in connection.execute(
            "select album_key from library.local_albums where title = 'Solenium Harbour'").fetchall()]
        assert _on(connection, disc["track_ids"]) == {key}
        assert _joined_record(connection, library_id, disc)["state"] == "joined"
        placed, _links, _discs = _album_release_pages(connection, connection.execute(
            "select id from library.local_albums where album_key = %s", (key,)).fetchone()["id"])
        assert {(item["edition_disc"]["title"], item["named_disc"]) for item in placed if item.get("joined_bonus")} == {(title if named else "Bonus Disc", named)}
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = %s", (key,))
        _decide(connection, key)
    repository.refresh(observed_at=NOW)
    assert [row for row in repository.album_rows(album_key=key) if row["field"] == "album"] == []


def test_live_songs_without_an_artist_tag_on_their_folders_album_are_proposed_its_artist(
        watcher_repair_inventory, monkeypatch):  # noqa: F811
    fixture = watcher_repair_inventory
    monkeypatch.setattr("music_app.services.musicbrainz_corrections_postgres._utc_now", lambda: NOW)
    fixture.seed(*_entries(fixture, (1, 2, 3, 6)), *_entries(fixture, (4, 5), artist="Unknown Artist"))
    [key] = {album_key for album_key, _artist, _problem in _stored(fixture).values()}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _store_release(connection, RELEASE, "Harbour Lights", _credit("Owner"),
                       [_medium(1, *((f"Harbour song 1-{number}", "Owner") for number in range(1, 7)))])
        _decide(connection, key)
    repository = _repository(fixture.setup_url)
    repository.refresh(observed_at=NOW)

    assert sorted((row["track_number"], row["proposed_value"], row["kind"]) for row in repository.album_rows(album_key=key)
                  if row["field"] == "artist") == [(4, "Owner", "placeholder"), (5, "Owner", "placeholder")]
    assert {row[0] for row in _rows(repository, key)} == {"artist"}, "nothing else differs"
