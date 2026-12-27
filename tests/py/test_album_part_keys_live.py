"""Separated parts become albums on real isolated PostgreSQL (album separation, slice 3).

When the folder rule separates a tag album, the relation pass that stores its parts (0422) also gives each part
its own album in the same transaction. The part holding the album's earliest track keeps the album's key, id and
everything set for the whole album; every other part becomes ``<key>::part::<digest>`` and its tracks move there
(the identity triggers record the lineage). A choice tied to a track follows the track. When the folders join
again the tracks go back to the key and the emptied part album is retired as any emptied album is: what it holds
for the whole album is carried to the key's album unless that one holds its own, and a row still holding a choice
is kept. The same folder always gets the same part key. An album that doesn't separate keeps its key exactly.
"""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


def _length(title):
    """A song's length, from its title: different songs differ, the same song keeps its length. Folders whose
    songs are equally long at every shared position stay one album (the same songs, b8ee73fae)."""
    return 150 + sum(map(ord, title)) % 200


def _songs(fixture, folder, prefix, count):
    entries = []
    for number in range(1, count + 1):
        entry = fixture.entry(f"Library/{folder}/{number:02}.flac", album="Solenium")
        entry.update(title=f"{prefix} song {number}", track_number=number,
                     duration_seconds=_length(f"{prefix} song {number}"))
        entries.append(entry)
    return entries


def _separate(fixture):
    """The album separation pass (0464), which the app runs in the background after a publication."""
    from music_app.services.album_separation_drain import drain

    drain(fixture.config, connect=isolatedPostgres._connect)


def _persist(fixture, entries):
    from music_app.services.gallery_projection_postgres import drain_journaled_relations

    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={entry["path"]: entry for entry in entries})
    drain_journaled_relations(fixture.config)
    _separate(fixture)


def _albums(connection):
    """Each Solenium album with tracks: key -> (id, sorted folder names)."""
    rows = connection.execute(
        """select albums.id, albums.album_key, files.private_path
           from library.local_albums albums
           join library.local_tracks tracks on tracks.album_id = albums.id
           join library.local_track_files files on files.track_id = tracks.id
           where lower(albums.title) = 'solenium'""").fetchall()
    albums: dict[str, tuple[int, set[str]]] = {}
    for row in rows:
        folder = row["private_path"].replace("\\", "/").rsplit("/", 2)[-2].casefold()
        albums.setdefault(row["album_key"], (row["id"], set()))[1].add(folder)
    return {key: (album_id, sorted(folders)) for key, (album_id, folders) in albums.items()}


def _albums_titled(connection, title):
    """Each album of the given lower-case title with tracks: key -> (id, sorted folder names)."""
    rows = connection.execute(
        """select albums.id, albums.album_key, files.private_path
           from library.local_albums albums
           join library.local_tracks tracks on tracks.album_id = albums.id
           join library.local_track_files files on files.track_id = tracks.id
           where lower(albums.title) = %(title)s""", {"title": title}).fetchall()
    albums: dict[str, tuple[int, set[str]]] = {}
    for row in rows:
        folder = row["private_path"].replace("\\", "/").rsplit("/", 2)[-2].casefold()
        albums.setdefault(row["album_key"], (row["id"], set()))[1].add(folder)
    return {key: (album_id, sorted(folders)) for key, (album_id, folders) in albums.items()}


def _album_rows(connection, album_key):
    return connection.execute(
        "select count(*) as count from library.local_albums where album_key = %(key)s",
        {"key": album_key}).fetchone()["count"]


def _rate(connection, library_id, album_key, rating):
    account_id = connection.execute("select id from app.accounts order by id limit 1").fetchone()["id"]
    connection.execute(
        """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
           values (%(account)s, %(library)s, %(key)s, %(rating)s, 'user')
           on conflict (account_id, library_id, album_key) do update set rating = excluded.rating""",
        {"account": account_id, "library": library_id, "key": album_key, "rating": rating})


def _ratings(connection, library_id):
    return sorted((row["album_key"], row["rating"]) for row in connection.execute(
        "select album_key, rating from app.album_ratings where library_id = %(library)s",
        {"library": library_id}).fetchall())


def _rejoin(fixture, offset):
    _persist(fixture, [{**entry, "title": f"Tampa song {entry['track_number']}", "mtime": entry["mtime"] + offset,
                        "duration_seconds": _length(f"Tampa song {entry['track_number']}")}
                       for entry in _songs(fixture, "Solenium (Polish)", "Polish", 4)])


def _transitions(connection):
    return connection.execute(
        "select count(*) as count from library.local_album_identity_transitions").fetchone()["count"]


def test_live_a_separated_album_gives_its_other_part_an_album_and_keeps_its_own_key(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    tampa = _songs(fixture, "Solenium (Tampa)", "Tampa", 3)
    fixture.seed(*tampa)
    _separate(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        before = _albums(connection)
    assert len(before) == 1
    (key, (album_id, folders)), = before.items()
    assert folders == ["solenium (tampa)"]
    assert "::part::" not in key

    # The second folder holds other songs on the same positions: two albums. The first folder holds the album's
    # earliest track, so it keeps the key and the id, though the new folder has more tracks.
    _persist(fixture, _songs(fixture, "Solenium (Polish)", "Polish", 4))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        split = _albums(connection)
        transitions = _transitions(connection)
        lineage = connection.execute(
            """select successor_album_key from library.local_album_identity_transitions
               where predecessor_album_id = %(id)s""", {"id": album_id}).fetchall()
    assert split[key] == (album_id, ["solenium (tampa)"])
    (part_key,) = set(split) - {key}
    assert part_key.startswith(f"{key}::part::")
    assert "polish" not in part_key.casefold() and "library" not in part_key.casefold(), "no path in a key"
    assert split[part_key][1] == ["solenium (polish)"]
    assert part_key in {row["successor_album_key"] for row in lineage}

    # Persisting the same files again follows the stored parts: no track moves, no new lineage.
    _persist(fixture, _songs(fixture, "Solenium (Polish)", "Polish", 4))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _albums(connection) == split
        assert _transitions(connection) == transitions

    # The second folder's songs become the first folder's: one album again, under the key. The part album held
    # nothing chosen, so it is retired.
    same = [{**entry, "title": f"Tampa song {entry['track_number']}", "mtime": entry["mtime"] + 1,
             "duration_seconds": _length(f"Tampa song {entry['track_number']}")}
            for entry in _songs(fixture, "Solenium (Polish)", "Polish", 4)]
    _persist(fixture, same)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _albums(connection) == {key: (album_id, ["solenium (polish)", "solenium (tampa)"])}
        assert _album_rows(connection, part_key) == 0

    # Separating again gives the same folder the same part key.
    _persist(fixture, [{**entry, "mtime": entry["mtime"] + 2} for entry in _songs(fixture, "Solenium (Polish)", "Polish", 4)])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        again = _albums(connection)
    assert again[key] == (album_id, ["solenium (tampa)"])
    assert again[part_key][1] == ["solenium (polish)"]


def _split_with_library(fixture):
    fixture.seed(*_songs(fixture, "Solenium (Tampa)", "Tampa", 3))
    _separate(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (key, (album_id, _folders)), = _albums(connection).items()
        library_id = connection.execute(
            "select library_id from library.local_albums where id = %(id)s", {"id": album_id}).fetchone()["library_id"]
        return key, library_id


def test_live_an_album_rating_goes_to_every_part_when_the_album_separates(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    key, library_id = _split_with_library(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        _rate(connection, library_id, key, 8)
        connection.commit()

    _persist(fixture, _songs(fixture, "Solenium (Polish)", "Polish", 4))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (part_key,) = set(_albums(connection)) - {key}
        assert _ratings(connection, library_id) == sorted([(key, 8), (part_key, 8)]), (
            "the album's rating goes to every part, and the key's album keeps it")


def test_live_a_parts_rating_joins_the_key_on_rejoin_unless_the_key_holds_another(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    key, library_id = _split_with_library(fixture)
    _persist(fixture, _songs(fixture, "Solenium (Polish)", "Polish", 4))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (part_key,) = set(_albums(connection)) - {key}
        _rate(connection, library_id, part_key, 6)
        connection.commit()

    # The key's album has no rating: the part's is carried there and the part retired.
    _rejoin(fixture, 1)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _ratings(connection, library_id) == [(key, 6)]
        assert _album_rows(connection, part_key) == 0

    # Separate again, rate the part differently from the key: the app does not join them by itself. Both albums
    # stay, each with its tracks and its own rating, until the user combines them; no empty row is kept.
    _persist(fixture, [{**entry, "mtime": entry["mtime"] + 2} for entry in _songs(fixture, "Solenium (Polish)", "Polish", 4)])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert part_key in _albums(connection)
        _rate(connection, library_id, part_key, 9)
        connection.commit()
    _rejoin(fixture, 3)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert set(_albums(connection)) == {key, part_key}, "differently rated parts stay two albums"
        assert all(folders for _album_id, folders in _albums(connection).values()), "each keeps its tracks"
        assert _ratings(connection, library_id) == sorted([(key, 6), (part_key, 9)]), "nothing chosen is dropped"


def test_live_a_tracks_musicbrainz_tag_exception_follows_its_track_to_its_part(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    key, library_id = _split_with_library(fixture)
    polish = _songs(fixture, "Solenium (Polish)", "Polish", 4)
    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-main", active_file_entries={entry["path"]: entry for entry in polish[3:]})
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        # Polish song 4 clashes with no Tampa song (1 to 3), so the album does not separate yet: every track is on
        # the key. Before the pass that separates them, one Polish track and one Tampa track
        # each carry a MusicBrainz tag exception (fictional release).
        tracks = {row["folder"]: row["id"] for row in connection.execute(
            """select distinct on (folder) tracks.id,
                 lower(split_part(replace(files.private_path, '\\', '/'), '/', -2)) as folder
               from library.local_tracks tracks join library.local_track_files files on files.track_id = tracks.id
               join library.local_albums albums on albums.id = tracks.album_id
               where albums.album_key = %(key)s order by folder, tracks.id""", {"key": key}).fetchall()}
        assert set(tracks) == {"solenium (polish)", "solenium (tampa)"}
        connection.execute(
            """insert into integration.musicbrainz_releases (mbid, title, refreshed_at)
               values ('00000000-0000-4000-8000-000000000429', 'Solenium', now())""")
        for track_id in tracks.values():
            connection.execute(
                """insert into library.local_album_tag_exceptions
                     (library_id, album_key, field, local_track_id, user_value, musicbrainz_value, release_mbid,
                      origin, created_at)
                   values (%(library)s, %(key)s, 'title', %(track)s, 'Kept', 'Other',
                           '00000000-0000-4000-8000-000000000429', 'confirmed_edit', now())""",
                {"library": library_id, "key": key, "track": track_id})
        connection.commit()

    _persist(fixture, polish)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (part_key,) = set(_albums(connection)) - {key}
        exceptions = {row["local_track_id"]: row["album_key"] for row in connection.execute(
            "select local_track_id, album_key from library.local_album_tag_exceptions").fetchall()}
    assert exceptions == {tracks["solenium (tampa)"]: key, tracks["solenium (polish)"]: part_key}


def test_live_applying_0429_to_an_existing_library_rewrites_no_album_and_rebuilds_no_identity_index(
        watcher_repair_inventory):
    """0429 replaces the discriminator function, adds the family index, the part-keeping trigger and the move
    function. On a library that already has albums it rewrites no row (each keeps its tuple and discriminator) and
    leaves the table and its unique semantic identity index in their files (no rewrite, no rebuild)."""
    from pathlib import Path

    fixture = watcher_repair_inventory
    fixture.seed(*_songs(fixture, "Solenium (Tampa)", "Tampa", 3))
    _separate(fixture)
    migration = (Path(__file__).resolve().parents[2] / "migrations/postgres/0429_part_album_semantic_identity.sql")

    def state(connection):
        files = {row["relname"]: row["relfilenode"] for row in connection.execute(
            """select relname, relfilenode from pg_class
               where relname in ('local_albums', 'local_albums_semantic_identity_key',
                                 'local_albums_library_album_key_idx')""").fetchall()}
        rows = sorted((row["id"], row["xmin"], row["semantic_identity_discriminator"]) for row in connection.execute(
            "select id, xmin::text as xmin, semantic_identity_discriminator from library.local_albums").fetchall())
        return files, rows

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        before = state(connection)
        assert len(before[0]) == 3 and before[1]
        connection.execute(migration.read_text(encoding="utf-8"))
        connection.commit()
        assert state(connection) == before


def _split(fixture):
    key, library_id = _split_with_library(fixture)
    polish = _songs(fixture, "Solenium (Polish)", "Polish", 4)
    _persist(fixture, polish)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (part_key,) = set(_albums(connection)) - {key}
    return key, part_key, polish


def test_live_an_edit_tags_move_takes_a_part_track_to_its_new_album(watcher_repair_inventory):
    from music_app.services.gallery_projection_postgres import drain_journaled_relations

    fixture = watcher_repair_inventory
    key, part_key, polish = _split(fixture)
    moved = {**polish[0], "album": "Elsewhere"}
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={moved["path"]}, previous_file_entries={moved["path"]: polish[0]},
        updated_file_entries={moved["path"]: moved}, changed_field_names={"album"})
    drain_journaled_relations(fixture.config)
    _separate(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection)
        elsewhere = connection.execute(
            """select count(*) as count from library.local_tracks tracks
               join library.local_track_files files on files.track_id = tracks.id
               join library.local_albums albums on albums.id = tracks.album_id
               where lower(albums.title) = 'elsewhere' and files.private_path = %(path)s""",
            {"path": moved["path"]}).fetchone()["count"]
    assert elsewhere == 1, "the trigger never keeps a track the user moved to another album"
    assert albums[key][1] == ["solenium (tampa)"]
    assert albums[part_key][1] == ["solenium (polish)"]


def test_live_an_edit_tags_save_that_makes_the_folders_one_album_rejoins_the_part(watcher_repair_inventory):
    from music_app.services.gallery_projection_postgres import drain_journaled_relations

    fixture = watcher_repair_inventory
    key, part_key, polish = _split(fixture)
    retitled = {entry["path"]: {**entry, "title": f"Tampa song {entry['track_number']}"} for entry in polish}
    fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(retitled), previous_file_entries={entry["path"]: entry for entry in polish},
        updated_file_entries=retitled, changed_field_names={"title"})
    drain_journaled_relations(fixture.config)
    _separate(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        albums = _albums(connection)
        retired = _album_rows(connection, part_key)
    assert set(albums) == {key}
    assert albums[key][1] == ["solenium (polish)", "solenium (tampa)"]
    assert retired == 0


def test_live_a_split_by_edit_tags_stays_two_albums_in_the_gallery_through_the_pass(watcher_repair_inventory):
    """A user's split is never undone: four songs of a one-folder album saved to another album title in Edit
    Tags (a fifth chosen with them is gone from disk and stays unsaved, with the rest, on the album) are their
    own album under the same artist, in the gallery, after the save, after the separation pass and after the
    journal is drained again."""
    from pathlib import Path

    from music_app.services.gallery_projection_postgres import drain_journaled_relations

    fixture = watcher_repair_inventory
    songs = _songs(fixture, "Solenium", "Tampa", 7)
    fixture.seed(*songs)
    Path(songs[4]["path"]).unlink()  # chosen for the split, gone before the write: not saved
    moved = {entry["path"]: {**entry, "album": "Solenium Two"} for entry in songs[:4]}

    fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(moved), previous_file_entries={entry["path"]: entry for entry in songs[:4]},
        updated_file_entries=moved, changed_field_names={"album"})

    def state():
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            albums = {row["title"]: row for row in connection.execute(
                """select albums.title, albums.album_key, albums.artist_id, count(tracks.id) as songs,
                          exists (select 1 from library.gallery_membership_entries entries
                                  where entries.library_id = albums.library_id
                                    and entries.album_key = albums.album_key) as in_gallery
                   from library.local_albums albums
                   left join library.local_tracks tracks on tracks.album_id = albums.id
                   where albums.title in ('Solenium', 'Solenium Two')
                   group by albums.id""").fetchall()}
        return {title: (row["songs"], row["in_gallery"]) for title, row in albums.items()}, {
            row["artist_id"] for row in albums.values()}

    for step in ("the save", "the journal drain", "the separation pass", "a second drain"):
        if step in ("the journal drain", "a second drain"):
            drain_journaled_relations(fixture.config)
        elif step == "the separation pass":
            _separate(fixture)
        shown, artists = state()
        published = step != "the save"  # the save journals the new album; the drain lists it
        assert shown == {"Solenium": (3, True), "Solenium Two": (4, published)}, step
        assert len(artists) == 1, step


def _kept(connection):
    return sorted((row["album_key"], row["folder"].rsplit("/", 1)[-1].casefold(), row["decided_by"], row["account_id"])
                  for row in connection.execute(
                      "select album_key, folder, decided_by, account_id from library.album_keep_together").fetchall())


def _owner_account(connection):
    return connection.execute("select account_id from app.bootstrap_owners"
                              " where owner_key = 'local-bootstrap-owner'").fetchone()["account_id"]


def _merge_by_edit_tags(fixture, entries, album, account_id):
    from music_app.services.gallery_projection_postgres import drain_journaled_relations
    from music_app.services.scan_cache_persistence import edit_save_actor

    updated = {entry["path"]: {**entry, "album": album} for entry in entries}
    with edit_save_actor(account_id):
        fixture.adapter.persist_structural_tag_edit(
            changed_paths=set(updated), previous_file_entries={entry["path"]: entry for entry in entries},
            updated_file_entries=updated, changed_field_names={"album"})
    drain_journaled_relations(fixture.config)
    _separate(fixture)
    return list(updated.values())


def _two_clashing_albums(fixture):
    """Tampa songs 1 to 3 as "Solenium", Polish songs 1 to 4 as "Polonaise": the same positions hold different
    songs, so under one album tag the folder rule would separate them."""
    tampa = _songs(fixture, "Solenium (Tampa)", "Tampa", 3)
    polish = [{**entry, "album": "Polonaise"} for entry in _songs(fixture, "Solenium (Polish)", "Polish", 4)]
    fixture.seed(*tampa, *polish)
    _separate(fixture)
    return tampa, polish


def test_live_an_edit_tags_merge_of_two_folders_stays_one_album_and_records_who_kept_them(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    tampa, polish = _two_clashing_albums(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        account_id = _owner_account(connection)
    _merge_by_edit_tags(fixture, tampa + polish, "Solenium Complete", account_id)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        merged = {key: folders for key, (_id, folders) in _albums_titled(connection, "solenium complete").items()}
        kept = _kept(connection)
    (key,) = merged
    assert merged[key] == ["solenium (polish)", "solenium (tampa)"], "the user's merge is never split back"
    assert kept == [(key, "solenium (polish)", "user", account_id), (key, "solenium (tampa)", "user", account_id)]


def test_live_a_later_edit_tags_save_that_separates_the_kept_folders_clears_the_decision(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    tampa, polish = _two_clashing_albums(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        account_id = _owner_account(connection)
    merged = _merge_by_edit_tags(fixture, tampa + polish, "Solenium Complete", account_id)
    polish_merged = [entry for entry in merged if "Polish" in entry["path"]]
    _merge_by_edit_tags(fixture, polish_merged, "Polonaise", account_id)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _kept(connection) == []
        assert [folders for _id, folders in _albums_titled(connection, "solenium complete").values()] == [
            ["solenium (tampa)"]]
        assert [folders for _id, folders in _albums_titled(connection, "polonaise").values()] == [
            ["solenium (polish)"]]


def test_live_folders_tagged_as_one_album_outside_the_app_get_no_decision_and_are_separated(watcher_repair_inventory):
    """A keep-together decision is only ever recorded by an Edit Tags save: tags written by another tool and
    read by a scan or the watcher, and the separation refresh the backfill runs, never create one."""
    from music_app.services.album_separation_postgres import refresh_album_separation_parts

    fixture = watcher_repair_inventory
    key, part_key, _polish = _split(fixture)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        base = connection.execute(
            "select library_id, id from library.local_albums where album_key = %(key)s", {"key": key}).fetchone()
        refresh_album_separation_parts(connection, base["library_id"], [base["id"]])
        connection.commit()
        assert _kept(connection) == []
        assert set(_albums(connection)) == {key, part_key}


def _band(fixture, folder, titles):
    """One band's self-titled album "Halcyon Drift": artist tag only (no album artist), tracks 1..n."""
    entries = []
    for number, title in enumerate(titles, 1):
        entry = fixture.entry(f"Library/{folder}/{number:02} - {title}.flac", artist="Halcyon Drift", album="Halcyon Drift")
        entry.update(album_artist="", title=title, track_number=number, duration_seconds=_length(title))
        entries.append(entry)
    return entries


def test_live_two_same_name_bands_self_titled_albums_stored_as_one_row_become_two_albums(watcher_repair_inventory):
    """Two bands named alike, each with a self-titled album in its own folder: the same artist and album tags,
    the same track numbers holding different songs, no song shared. A library that stored them as one album
    (before part albums existed, or from a full scan, which leaves separation to the backfill) gets two albums
    from the keyed separation refresh, one folder each, so each can be matched on its own; the refresh repeated
    changes nothing."""
    from music_app.services.album_separation_postgres import refresh_album_separation_parts

    fixture = watcher_repair_inventory
    synth = _band(fixture, "Unsorted/Halcyon Drift/1998 - Halcyon Drift",
                  ["Glass Harbour", "Echo Field", "Northern Wire", "Chaos Garden", "Paper Kingdom",
                   "Holy Static", "Mirage Line", "Cards of Truth", "She and He", "Eco Hymn"])
    metal = _band(fixture, "Metal/Halcyon Drift/1997 - Halcyon Drift",
                  ["Together We Stand", "Believe Again", "Marigold", "Come Home", "Almost Heaven",
                   "Hold the Line", "Gabriel", "Let You Go", "Unbroken"])
    fixture.seed(*synth, *metal)
    _separate(fixture)

    def albums():
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            return {key: (album_id, folders)
                    for key, (album_id, folders) in _albums_titled(connection, "halcyon drift").items()}

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        stored = connection.execute(
            "select library_id, id from library.local_albums where lower(title) = 'halcyon drift'").fetchall()
        refresh_album_separation_parts(connection, stored[0]["library_id"], [row["id"] for row in stored])
        connection.commit()
    split = albums()
    assert sorted(folders for _id, folders in split.values()) == [
        ["1997 - halcyon drift"], ["1998 - halcyon drift"]], "one album per band's folder"
    assert len({album_id for album_id, _folders in split.values()}) == 2
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        counts = sorted(row["count"] for row in connection.execute(
            """select count(*) as count from library.local_tracks tracks
               join library.local_albums albums on albums.id = tracks.album_id
               where lower(albums.title) = 'halcyon drift' group by albums.id""").fetchall())
        assert counts == [9, 10]
        # Both albums hold other songs now: their artist's albums are queued for MusicBrainz comparison.
        jobs = connection.execute(
            """select jobs.target_kind, artists.name, jobs.reason from ops.metadata_enrichment_jobs jobs
               join library.local_artists artists on artists.id = jobs.local_artist_id
               where jobs.job_kind = 'musicbrainz_album_releases' and jobs.state = 'queued'""").fetchall()
        assert [(job["target_kind"], job["name"], job["reason"]) for job in jobs] == [
            ("artist", "Halcyon Drift", "album_separated")]
        refresh_album_separation_parts(connection, stored[0]["library_id"], [album_id for album_id, _f in split.values()])
        connection.commit()
    assert albums() == split


def test_live_a_family_joined_by_one_release_stays_one_album_when_its_files_are_published_again(
        watcher_repair_inventory):
    """The relation pass's full publish over a joined family: the same files persisted again keep the family one
    album under its key, and its join record stays, though the key's decision now pairs only its own folder."""
    from music_app.services.album_separation_drain import drain
    from tests.py.test_album_separation_release_order_postgres import _musicbrainz_release

    fixture = watcher_repair_inventory
    key, library_id = _split_with_library(fixture)
    polish = _songs(fixture, "Solenium (Polish)", "Polish", 4)
    _persist(fixture, polish)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        (part_key,) = set(_albums(connection)) - {key}
        _musicbrainz_release(connection, library_id, {key: 3, part_key: 4})
        connection.commit()
    drain(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        joined = _albums(connection)
        assert list(joined) == [key] and joined[key][1] == ["solenium (polish)", "solenium (tampa)"]
        records = connection.execute("select count(*) as n from library.album_separation_joins where library_id = %s",
                                     (library_id,)).fetchone()["n"]
        assert records == 1

    _persist(fixture, [{**entry, "mtime": entry["mtime"] + 1} for entry in polish])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _albums(connection) == joined, "the publish keeps the family one album"
        assert connection.execute("select count(*) as n from library.album_separation_joins where library_id = %s",
                                  (library_id,)).fetchone()["n"] == 1, "the join record stays"


def _move_by_edit_tags(fixture, entries, album):
    """The save's timed steps."""
    from music_app.services.edit_tag_timings import collect_persistence_stages

    updated = {entry["path"]: {**entry, "album": album} for entry in entries}
    with collect_persistence_stages() as stages:
        fixture.adapter.persist_structural_tag_edit(
            changed_paths=set(updated), previous_file_entries={entry["path"]: entry for entry in entries},
            updated_file_entries=updated, changed_field_names={"album"})
    return stages


def test_live_songs_of_one_folder_moved_to_a_new_album_cost_no_keep_together_step(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    songs = _songs(fixture, "Solenium", "Tampa", 5)
    fixture.seed(*songs)
    stages = _move_by_edit_tags(fixture, songs[:2], "Solenium Two")
    assert "structural_sql" in stages and "album_keep_together" not in stages
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _kept(connection) == []


def test_live_songs_of_two_folders_moved_to_a_new_album_are_kept_together(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    tampa, polish = _songs(fixture, "Solenium/CD1", "Tampa", 3), _songs(fixture, "Solenium/CD2", "Polish", 3)
    fixture.seed(*tampa, *polish)
    stages = _move_by_edit_tags(fixture, [tampa[0], polish[0]], "Solenium Two")
    assert "album_keep_together" in stages
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert [(folder, by) for _key, folder, by, _account in _kept(connection)] == [("cd1", "user"), ("cd2", "user")]
