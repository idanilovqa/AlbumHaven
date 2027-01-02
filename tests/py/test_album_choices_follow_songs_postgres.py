"""What a person decided about an album stays with the album's songs, on real isolated PostgreSQL.

The songs' album title or album artist changes outside the app (or in Edit Tags), so all of them move to another
album row and the row they left is removed. Each kind of choice is stored on the album first, as its own service
stores it, and is looked for on the album the songs are on afterwards. Files that are only absent for a while move
nothing: every choice is still there when they come back.

A choice the database has no table or column for yet is left out, so the file also runs on an older schema; one
test names those left out.
"""
from __future__ import annotations

import shutil
import statistics
import time
import warnings
from pathlib import Path
from types import SimpleNamespace

from psycopg import errors
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (fixture)
from tests.py.test_missing_album_auto_removal_postgres import (  # noqa: F401 (fixture)
    ARRIVALS, _delete_by_watcher, _entry as _entry_in, inventory,
)
from tests.py.test_missing_album_reachability_postgres import _files, _scan
from tests.py.test_moved_album_cover_path_postgres import _reconcile

DECISIONS = "library.local_album_musicbrainz_correction_decisions"
ARTIST_MBID = "00000000-0000-4000-8000-0000000000a1"
GROUP_MBID = "00000000-0000-4000-8000-0000000000b1"
RELEASE_MBID = "00000000-0000-4000-8000-0000000000c1"
TITLES = {"title": {"album": "Lantern Fields"},
          "artist": {"album_artist": "Marrow Coast", "artist": "Marrow Coast"}}

# One kind of choice: the statement that stores it on an album, and the one that finds it for an album.
_BY_KEY = "library_id = %(library_id)s and album_key = %(album_key)s"
_CHOICES = {
    "album rating": (
        """insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
           values (%(account_id)s, %(library_id)s, %(album_key)s, 8, 'user')""",
        f"select 1 from app.album_ratings where {_BY_KEY} and rating = 8"),
    "disc rating": (
        """insert into app.album_disc_ratings (account_id, library_id, album_key, disc_key, rating, provenance)
           values (%(account_id)s, %(library_id)s, %(album_key)s, '1', 6, 'user')""",
        f"select 1 from app.album_disc_ratings where {_BY_KEY} and disc_key = '1' and rating = 6"),
    "artist picked by hand": (
        """insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, decision_source,
             matcher_version)
           values (%(library_id)s, %(album_key)s, %(artist_mbid)s, 'manual', 4)""",
        f"""select 1 from library.local_album_artist_identities where {_BY_KEY}
            and decision_source = 'manual'"""),
    "who picked the artist": (
        f"""update library.local_album_artist_identities set decided_by_account_id = %(account_id)s,
              decided_at = now() where {_BY_KEY}""",
        f"""select 1 from library.local_album_artist_identities where {_BY_KEY}
            and decided_by_account_id = %(account_id)s and decided_at is not null"""),
    "release picked by hand": (
        """insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,
             release_mbid, decision_source, matcher_version, observed_at, decided_by_account_id, decided_at)
           values (%(library_id)s, %(album_key)s, 'release', %(group_mbid)s, %(release_mbid)s, 'manual', 1, now(),
             %(account_id)s, now())""",
        f"""select 1 from library.local_album_musicbrainz_releases where {_BY_KEY}
            and decision_source = 'manual' and release_mbid = %(release_mbid)s"""),
    "undo of the picked release": (
        f"""insert into library.musicbrainz_release_choices (library_id, album_key, release_group_mbid, release_mbid,
              chosen_by_account_id, chosen_at, before)
            select library_id, album_key, release_group_mbid, release_mbid, decided_by_account_id, decided_at, '{{}}'
            from library.local_album_musicbrainz_releases where {_BY_KEY} and decision_source = 'manual'""",
        """select 1 from library.musicbrainz_release_choices choices
           join library.local_album_musicbrainz_releases decided on decided.library_id = choices.library_id
            and decided.album_key = choices.album_key and decided.decided_at = choices.chosen_at
           where choices.library_id = %(library_id)s and choices.album_key = %(album_key)s"""),
    "release unlinked": (
        """insert into library.local_album_release_unlinks (library_id, album_key, unlinked_release_group_mbid,
             unlinked_release_mbid, unlinked_by_account_id, unlinked_at)
           values (%(library_id)s, %(album_key)s, %(group_mbid)s, %(release_mbid)s, %(account_id)s, now())""",
        f"select 1 from library.local_album_release_unlinks where {_BY_KEY}"),
    "tag exception on the album": (
        """insert into library.local_album_tag_exceptions (library_id, album_key, field, user_value,
             musicbrainz_value, release_mbid, created_by_account_id, created_at, origin)
           values (%(library_id)s, %(album_key)s, 'year', '2026', '2025', %(release_mbid)s, %(account_id)s, now(),
             'confirmed_edit')""",
        f"select 1 from library.local_album_tag_exceptions where {_BY_KEY} and field = 'year'"),
    "tag exception on a song": (
        """insert into library.local_album_tag_exceptions (library_id, album_key, field, local_track_id, user_value,
             musicbrainz_value, release_mbid, created_by_account_id, created_at, origin)
           select %(library_id)s, %(album_key)s, 'title', min(id), '01', 'First Light', %(release_mbid)s::uuid,
             %(account_id)s, now(), 'removed_correction'
           from library.local_tracks where album_id = %(album_id)s""",
        f"select 1 from library.local_album_tag_exceptions where {_BY_KEY} and field = 'title'"),
    "Edits Queue decision": (
        """insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,
             current_value, proposed_value, decision, decided_by_account_id, decided_at)
           values (%(library_id)s, %(album_key)s, 'year', '2026', '2024', 'undone', %(account_id)s, now())""",
        f"""select 1 from library.local_album_musicbrainz_correction_decisions where {_BY_KEY}
            and field = 'year' and decision = 'undone'"""),
    "Edits Queue row cleared": (
        """insert into library.local_album_musicbrainz_correction_clears (library_id, album_key, field, disc_number,
             track_number, current_value, proposed_value, cleared_at, cleared_by_account_id)
           values (%(library_id)s, %(album_key)s, 'year', 0, 0, '2026', '2024', now(), %(account_id)s)""",
        f"select 1 from library.local_album_musicbrainz_correction_clears where {_BY_KEY}"),
    "folder named for a move": (
        """insert into library.local_album_musicbrainz_move_targets (library_id, album_key, local_track_id,
             parent_path, folder_name, folder_name_custom, saved_by_account_id, saved_at)
           select %(library_id)s, %(album_key)s, min(id), 'Owner', 'Named by hand', true, %(account_id)s, now()
           from library.local_tracks where album_id = %(album_id)s""",
        f"select 1 from library.local_album_musicbrainz_move_targets where {_BY_KEY}"),
    "MusicBrainz lacks it": (
        """insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)
           values (%(library_id)s, 'album', %(album_key)s, 'manual', 'owner_marked')""",
        f"select 1 from library.musicbrainz_contribution_flags where {_BY_KEY} and source = 'manual'"),
    "kept together": (
        """insert into library.album_keep_together (library_id, album_key, folder, account_id)
           values (%(library_id)s, %(album_key)s, '1/owner/quiet harbour', %(account_id)s)""",
        f"select 1 from library.album_keep_together where {_BY_KEY}"),
    "version of another album": (
        """insert into library.manual_versions (library_id, child_key, parent_key)
           values (%(library_id)s, %(album_key)s, 'owner::parent')""",
        """select 1 from library.manual_versions where library_id = %(library_id)s and child_key = %(album_key)s
           and parent_key = 'owner::parent'"""),
    "another album is its version": (
        """insert into library.manual_versions (library_id, child_key, parent_key)
           values (%(library_id)s, 'owner::child', %(album_key)s)""",
        """select 1 from library.manual_versions where library_id = %(library_id)s and child_key = 'owner::child'
           and parent_key = %(album_key)s"""),
    "not a version": (
        "insert into library.ignored_versions (library_id, version_key) values (%(library_id)s, %(album_key)s)",
        """select 1 from library.ignored_versions where library_id = %(library_id)s
           and version_key = %(album_key)s"""),
    "ignored problem": (
        """insert into library.ignored_repairs (library_id, repair_key, metadata)
           values (%(library_id)s, %(album_key)s::text || '::problem-album::missing-year',
                   jsonb_build_object('album_key', %(album_key)s::text))""",
        """select 1 from library.ignored_repairs where library_id = %(library_id)s
           and repair_key = %(album_key)s::text || '::problem-album::missing-year'"""),
    "additional artwork": (
        """insert into library.local_album_additional_artworks (album_id, slot, source_kind, remote_url,
             selected_by_account_id)
           values (%(album_id)s, 1, 'remote', 'https://covers.example/back.jpg', %(account_id)s)""",
        """select 1 from library.local_album_additional_artworks where album_id = %(album_id)s
           and remote_url = 'https://covers.example/back.jpg'"""),
    "cover from the web": (
        """update library.local_albums set metadata = metadata || jsonb_build_object(
             'cover_selection_origin', 'user', 'cover_selection_provenance', 'explicit', 'cover_revision', 'web-1',
             'remote_cover_url', 'https://covers.example/front.jpg', 'remote_cover_source', 'web')
           where id = %(album_id)s""",
        """select 1 from library.local_albums where id = %(album_id)s
           and metadata ->> 'cover_selection_origin' = 'user'
           and metadata ->> 'remote_cover_url' = 'https://covers.example/front.jpg'"""),
    "cover from the folder": (
        """update library.local_albums set cover_path = %(picture)s, metadata = metadata || jsonb_build_object(
             'cover_selection_origin', 'user', 'cover_selection_provenance', 'explicit', 'cover_revision', 'file-1')
           where id = %(album_id)s""",
        """select 1 from library.local_albums where id = %(album_id)s and cover_path = %(picture)s
           and metadata ->> 'cover_selection_origin' = 'user'"""),
}
# A person's mark that keeps the album apart from others of its name. It is about the name and never follows.
_SEPARATE = """insert into library.separate_releases (library_id, release_key, metadata)
    values (%(library_id)s, %(album_key)s, '{"source": "runtime_rule_state_adapter"}')"""
# Each kind of the list (emptied_album_choices.KINDS) with its choices above and the name Log History gives it.
_NAMED = [
    ("holds_manual_artist", ["artist picked by hand", "who picked the artist"], "MusicBrainz artist"),
    ("holds_manual_release", ["release picked by hand", "undo of the picked release"], "MusicBrainz release"),
    ("holds_release_unlink", ["release unlinked"], "MusicBrainz unlink"),
    ("holds_filing", [], "artist page"),
    ("holds_tag_exception", ["tag exception on the album"], "tag exception"),
    ("holds_correction_decision", ["Edits Queue decision"], "Edits Queue decision"),
    ("holds_contribution_flag", ["MusicBrainz lacks it"], '"missing from MusicBrainz" mark'),
    ("holds_keep_together", ["kept together"], '"keep together" mark'),
    ("holds_version_mark", ["version of another album", "another album is its version", "not a version"],
     "version mark"),
    ("holds_ignored_problem", ["ignored problem"], "ignored problem"),
    ("holds_queue_row", ["Edits Queue row cleared"], "cleared Edits Queue row"),
    ("holds_queue_row", ["folder named for a move"], "folder named for a move"),
    ("holds_additional_artwork", ["additional artwork"], "additional artwork"),
    ("holds_chosen_cover", ["cover from the web", "cover from the folder"], "cover"),
    ("holds_separate_release", [], "separate release mark"),
]
# An album holds one front cover, and an unlinked one has no release: two sets hold every kind between them.
_SECOND_SET = {"release unlinked", "cover from the folder"}
_NOT_WITH_SECOND_SET = {"release picked by hand", "undo of the picked release", "artist picked by hand",
                        "who picked the artist", "cover from the web"}
SETS = {"matched": [kind for kind in _CHOICES if kind not in _SECOND_SET],
        "unlinked": [kind for kind in _CHOICES if kind not in _NOT_WITH_SECOND_SET]}
sets = pytest.mark.parametrize("held", sorted(SETS))


def test_every_kind_of_choice_is_in_a_set():
    assert set().union(*SETS.values()) == set(_CHOICES)


def _songs(fixture):
    entries = [{**fixture.entry(f"Owner/Quiet Harbour/0{number}.flac", album="Quiet Harbour"),
                "track_number": number} for number in (1, 2)]
    (Path(entries[0]["path"]).parent / "chosen.jpg").write_bytes(b"picture fixture")
    return entries


def _album_of(fixture, path):
    """The album the song at ``path`` is on now, as the parameters of the statements above."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        row = connection.execute(
            """select albums.id as album_id, albums.album_key, albums.library_id, owners.account_id
               from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               join library.local_albums albums on albums.id = tracks.album_id
               join library.libraries libraries on libraries.id = albums.library_id
               join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
               where files.private_path = %s""", (str(path),)).fetchone()
    return {**row, "artist_mbid": ARTIST_MBID, "group_mbid": GROUP_MBID, "release_mbid": RELEASE_MBID,
            "picture": str(Path(path).parent / "chosen.jpg")}


_MUSICBRAINZ = (
    """insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)
       values (%(artist_mbid)s, 'Marrow Coast', now())""",
    """insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)
       values (%(group_mbid)s, 'Quiet Harbour', now())""",
    """insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)
       values (%(release_mbid)s, %(group_mbid)s, 'Quiet Harbour', now())""",
)


def _store(fixture, album, kinds):
    """Stores each kind on the album; returns those the schema has a place for."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        def stored(statement):
            try:
                with connection.transaction():
                    connection.execute(statement, album)
            except (errors.UndefinedTable, errors.UndefinedColumn):
                return False
            return True

        for statement in _MUSICBRAINZ:
            stored(statement)
        held = [kind for kind in kinds if stored(_CHOICES[kind][0])]
    assert _lost(fixture, album, held) == [], "each choice is stored before the change"
    return held


def _lost(fixture, album, kinds):
    """The kinds of choice the album does not hold."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [kind for kind in kinds if connection.execute(_CHOICES[kind][1], album).fetchone() is None]


def _with_choices(fixture, held):
    """An album of two songs that holds a set's choices."""
    songs = _songs(fixture)
    fixture.seed(*songs)
    album = _album_of(fixture, songs[0]["path"])
    return songs, album, _store(fixture, album, SETS[held])


def _retagged(songs, tags):
    """The songs as another program leaves them: other tags, and files with another size."""
    entries = []
    for song in songs:
        path = Path(song["path"])
        path.write_bytes(path.read_bytes() + b" tagged elsewhere")
        entries.append({**song, **tags, "mtime": path.stat().st_mtime, "size": path.stat().st_size})
    return entries


def _watch(fixture, entries):
    by_path = {entry["path"]: entry for entry in entries}
    _reconcile(fixture, SimpleNamespace(root_id="repair-main", paths=tuple(Path(path) for path in by_path),
                                        deleted_paths=(), deleted_subtrees=(), moves=()),
               lambda path: dict(by_path[str(path)]))


def _where(fixture, places, kinds):
    """Each kind the last place does not hold: the name of an earlier place that still does, or "gone"."""
    *others, (_, last) = places
    left = {kind: next((name for name, album in others if not _lost(fixture, album, [kind])), "gone")
            for kind in kinds}
    return {kind: left[kind] for kind in _lost(fixture, last, kinds)}


def _assert_all_followed(fixture, songs, album, kinds):
    successor = _album_of(fixture, songs[0]["path"])
    assert successor["album_key"] != album["album_key"], "the songs are on another album"
    assert _album_of(fixture, songs[1]["path"])["album_id"] == successor["album_id"]
    assert _where(fixture, [("on the album the songs left", album), ("with the songs", successor)], kinds) == {}


def test_live_every_kind_of_choice_has_its_place_in_the_schema(watcher_repair_inventory):  # noqa: F811
    songs = _songs(watcher_repair_inventory)
    watcher_repair_inventory.seed(*songs)
    left_out = set(_CHOICES) - set(_store(
        watcher_repair_inventory, _album_of(watcher_repair_inventory, songs[0]["path"]), list(_CHOICES)))
    assert left_out == set()


@sets
@pytest.mark.parametrize("change", sorted(TITLES))
@pytest.mark.parametrize("publication", ["full_scan", "watcher"])
def test_live_every_choice_goes_along_when_the_tags_change_outside_the_app(
        watcher_repair_inventory, held, change, publication):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, album, kinds = _with_choices(fixture, held)

    retagged = _retagged(songs, TITLES[change])
    if publication == "full_scan":
        fixture.seed(*retagged)
    else:
        _watch(fixture, retagged)

    _assert_all_followed(fixture, songs, album, kinds)
    fixture.seed(*retagged)
    assert _lost(fixture, _album_of(fixture, songs[0]["path"]), kinds) == [], "the next scan took choices away"


@sets
@pytest.mark.parametrize("destination", ["new", "existing"])
def test_live_every_choice_goes_along_when_edit_tags_renames_the_album(
        watcher_repair_inventory, held, destination):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, album, kinds = _with_choices(fixture, held)
    if destination == "existing":
        third = {**fixture.entry("Owner/Lantern Fields/03.flac", album="Lantern Fields"), "track_number": 3}
        fixture.seed(*songs, third)

    fixture.adapter.persist_structural_tag_edit(
        changed_paths={song["path"] for song in songs},
        previous_file_entries={song["path"]: dict(song) for song in songs},
        updated_file_entries={song["path"]: {**song, **TITLES["title"]} for song in songs},
        changed_field_names={"album"}, rebuild_relation_projection=True,
    )

    if destination == "new":
        _assert_all_followed(fixture, songs, album, kinds)
        return
    joined = _album_of(fixture, songs[0]["path"])
    assert joined["album_id"] == _album_of(fixture, third["path"])["album_id"], "the songs joined the other album"
    # One choice ends by a rule of its own: songs taken out of an album whose folders a person kept together
    # were separated by that person, so that mark goes with the save (album_separation_postgres).
    assert _lost(fixture, album, kinds) == [kind for kind in kinds if kind == "kept together"], (
        "the album keeps every other choice while its songs are away")
    assert _dropped(fixture) == []


@sets
def test_live_every_choice_goes_along_when_the_album_becomes_a_separate_release(
        watcher_repair_inventory, held):  # noqa: F811
    """The mark names the album without its year, and the next scan puts the year in the album's key. The mark
    stays, and so does the album: two more scans change nothing."""
    fixture = watcher_repair_inventory
    songs, album, kinds = _with_choices(fixture, held)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_SEPARATE, album)

    fixture.seed(*songs)

    _assert_all_followed(fixture, songs, album, kinds)
    separate = _album_of(fixture, songs[0]["path"])
    for _ in range(2):
        fixture.seed(*songs)
        assert _album_of(fixture, songs[0]["path"])["album_key"] == separate["album_key"], "not separate any more"
        assert _lost(fixture, separate, kinds) == []
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            assert [row["release_key"] for row in connection.execute(
                "select release_key from library.separate_releases").fetchall()] == [album["album_key"]]


def test_live_a_picked_release_is_undone_on_the_album_its_songs_moved_to(
        watcher_repair_inventory, monkeypatch):  # noqa: F811
    """The choice, the move of its record and the Undo each run as the app's own database role, not as the one that
    owns the table."""
    from datetime import datetime, timezone

    from music_app.services import empty_local_album_retirement as retirement
    from music_app.services.musicbrainz_album_filing import album_owners
    from music_app.services.musicbrainz_album_info_postgres import _LOCK_SQL, _REVISION_SQL
    from music_app.services.musicbrainz_release_choice import record_choice, undo_choice

    fixture = watcher_repair_inventory
    songs = _songs(fixture)
    fixture.seed(*songs)
    album = _album_of(fixture, songs[0]["path"])
    _store(fixture, album, ["MusicBrainz lacks it"])
    role = """select current_user as name, pg_has_role(current_user, relowner, 'member') as owns_the_table
              from pg_class where oid = 'library.musicbrainz_release_choices'::regclass"""
    moved_by, carry = [], retirement.carry_choices

    def carried(connection, emptied):
        moved_by.append(connection.execute(role).fetchone())
        carry(connection, emptied)

    monkeypatch.setattr(retirement, "carry_choices", carried)
    now = datetime.now(timezone.utc)
    ids = "select id, album_key from library.musicbrainz_release_choices"
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        app_role = connection.execute(role).fetchone()
        assert app_role["owns_the_table"] is False
        # The album and its state as the save reads them.
        locked = connection.execute(_LOCK_SQL, {**album, "actor_account_id": album["account_id"]}).fetchone()
        record_choice(connection, locked, state=connection.execute(_REVISION_SQL, locked).fetchone(),
                      owners=album_owners(connection, locked["album_id"]),
                      release_group_mbid=GROUP_MBID, release_mbid=RELEASE_MBID, title="Quiet Harbour", year=2025,
                      actor_account_id=album["account_id"], now=now)
        connection.execute(f"delete from library.musicbrainz_contribution_flags where {_BY_KEY}", album)
        connection.execute(_CHOICES["release picked by hand"][0], album)
        connection.execute(f"update library.local_album_musicbrainz_releases set decided_at = %(now)s where {_BY_KEY}",
                           {**album, "now": now})
        chosen = connection.execute(ids).fetchone()

    fixture.seed(*_retagged(songs, TITLES["title"]))

    successor = _album_of(fixture, songs[0]["path"])
    assert successor["album_key"] != album["album_key"]
    assert moved_by == [app_role]
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert connection.execute(ids).fetchall() == [{"id": chosen["id"], "album_key": successor["album_key"]}]
        assert undo_choice(connection, chosen["id"], actor_account_id=album["account_id"], now=now) is None
    assert _lost(fixture, successor, ["release picked by hand", "MusicBrainz lacks it"]) == ["release picked by hand"]


def _own(fixture, held):
    """The songs' album with a set's choices, and beside it the album they are about to join, one song of its own."""
    songs, album, kinds = _with_choices(fixture, held)
    third = {**fixture.entry("Owner/Lantern Fields/03.flac", album="Lantern Fields"), "track_number": 3}
    fixture.seed(*songs, third)
    return songs, album, kinds, third, _album_of(fixture, third["path"])


# The kinds an album holds one of: the successor's own, made different from the choice that arrives.
_ONE_OF = {
    "album rating": "update app.album_ratings set rating = 3 where {key}",
    "disc rating": "update app.album_disc_ratings set rating = 3 where {key}",
    "artist picked by hand": """update library.local_album_artist_identities
        set artist_mbid = '00000000-0000-4000-8000-0000000000a2' where {key}""",
    "release picked by hand": """update library.local_album_musicbrainz_releases
        set state = 'release_group', release_mbid = null where {key}""",
    "additional artwork": """update library.local_album_additional_artworks
        set remote_url = 'https://covers.example/own-back.jpg' where album_id = %(album_id)s""",
    "cover from the web": """update library.local_albums set metadata = metadata
        || '{{"remote_cover_url": "https://covers.example/own.jpg", "cover_revision": "web-2"}}'
        where id = %(album_id)s""",
}
_VALUES = """select
    (select rating from app.album_ratings where {key}) as rating,
    (select rating from app.album_disc_ratings where {key}) as disc,
    (select artist_mbid::text from library.local_album_artist_identities where {key}) as artist,
    (select state from library.local_album_musicbrainz_releases where {key}) as release,
    (select remote_url from library.local_album_additional_artworks where album_id = %(album_id)s) as artwork,
    (select metadata ->> 'remote_cover_url' from library.local_albums where id = %(album_id)s) as cover"""


def test_live_an_album_that_songs_join_keeps_what_it_held_and_gets_nothing_of_theirs(
        watcher_repair_inventory):  # noqa: F811
    """The songs' album holds every kind of choice; the album they join holds its own of some, automatic results
    of others and none of the rest. It is the same after the songs arrived, and no choice is named as dropped."""
    fixture = watcher_repair_inventory
    songs, album, kinds, third, successor = _own(fixture, "matched")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                           " values ('00000000-0000-4000-8000-0000000000a2', 'Own Artist', now())")
        for kind, change in _ONE_OF.items():
            connection.execute(_CHOICES[kind][0], successor)
            connection.execute(change.format(key=_BY_KEY), successor)
        for table in ("local_album_artist_identities", "local_album_musicbrainz_releases"):
            connection.execute(f"update library.{table} set decision_source = 'automatic' where {_BY_KEY}", successor)
        own = connection.execute(_VALUES.format(key=_BY_KEY), successor).fetchone()
    held_before = [kind for kind in kinds if not _lost(fixture, successor, [kind])]

    fixture.seed(*_retagged(songs, TITLES["title"]), third)

    assert _album_of(fixture, songs[0]["path"])["album_id"] == successor["album_id"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(_VALUES.format(key=_BY_KEY), successor).fetchone() == own
    assert [kind for kind in kinds if not _lost(fixture, successor, [kind])] == held_before
    assert _lost(fixture, album, kinds) == [], "the songs' own album keeps every choice"
    assert _dropped(fixture) == []


def _dropped(fixture, title="Quiet Harbour"):
    """What Log History says was dropped of the album."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [row["message"] for row in connection.execute(
            """select payload ->> 'message' as message from ops.log_history_events
               where payload ->> 'event_type' = 'album_choice_dropped' and payload ->> 'album' = %s""",
            (title,)).fetchall()]


def test_every_kind_of_the_list_is_tried_here():
    from music_app.services.emptied_album_choices import KINDS

    assert {(holds, name) for holds, _choices, name in _NAMED} == {
        (kind.holds, label) for kind in KINDS for label, _lost_sql in kind.lost} - {
        ("holds_correction_decision", "approved change")}  # it has a case of its own


# What a new album does not get when the songs went to several: each is matched again by itself, and the tags took the
# album apart.
_ENDS_WITH_A_SPLIT = {"release picked by hand", "undo of the picked release", "MusicBrainz lacks it", "kept together"}
# One of the new albums gets it: the one with the song, with the disc, or with the most songs.
_OF_ONE_ALBUM = {"tag exception on a song", "folder named for a move", "disc rating", "another album is its version"}


@sets
def test_live_each_of_two_albums_gets_the_choices_about_the_whole_album(watcher_repair_inventory, held):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, album, kinds = _with_choices(fixture, held)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_SEPARATE, album)
    first, second = _retagged(songs, {})

    fixture.seed({**first, "album": "Lantern Fields", "disc_number": 1},
                 {**second, "album": "Harbour Lights", "disc_number": 2})

    one, other = _album_of(fixture, first["path"]), _album_of(fixture, second["path"])
    assert one["album_id"] != other["album_id"]
    ended = _ENDS_WITH_A_SPLIT & set(kinds)
    assert set(_lost(fixture, one, kinds)) == ended | ({"another album is its version"} & set(kinds)), (
        "both hold one song, so the other album is a version of the first by name")
    assert set(_lost(fixture, other, kinds)) == ended | (_OF_ONE_ALBUM - {"another album is its version"}) & set(kinds)
    assert sorted(_dropped(fixture)) == sorted([
        '"missing from MusicBrainz" mark, "keep together" mark dropped: no single album took its files.',
        "Separate release mark dropped: the album's name changed."])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        jobs = connection.execute("""select state from ops.metadata_enrichment_jobs
            where job_kind = 'musicbrainz_album_releases' and reason = 'album_split'""").fetchall()
        assert connection.execute("""select 1 from ops.log_history_events
            where payload ->> 'event_type' = 'album_rating_dropped'""").fetchall() == []
    # An artist MusicBrainz knows is asked; here that is the artist picked by hand.
    assert [job["state"] for job in jobs] == (["queued"] if held == "matched" else [])


def test_live_a_new_albums_own_choices_stay_and_the_other_new_album_gets_the_old_ones(
        watcher_repair_inventory):  # noqa: F811
    """One song joins an album with a cover and a rating of its own, the other one goes to a new album."""
    fixture = watcher_repair_inventory
    songs = _songs(fixture)
    third = {**fixture.entry("Owner/Lantern Fields/03.flac", album="Lantern Fields"), "track_number": 3}
    fixture.seed(*songs, third)
    _store(fixture, _album_of(fixture, songs[0]["path"]), ["cover from the web", "album rating"])
    joined = _album_of(fixture, third["path"])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.local_albums set metadata = metadata || jsonb_build_object(
            'cover_selection_origin', 'user', 'remote_cover_url', 'https://covers.example/own.jpg')
            where id = %(album_id)s""", joined)
        connection.execute("""insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
            values (%(account_id)s, %(library_id)s, %(album_key)s, 3, 'user')""", joined)
    first, second = _retagged(songs, {})

    fixture.seed({**first, "album": "Lantern Fields"}, {**second, "album": "Harbour Lights"}, third)

    assert _album_of(fixture, first["path"])["album_id"] == joined["album_id"]
    assert _lost(fixture, _album_of(fixture, second["path"]), ["cover from the web", "album rating"]) == []
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        own = connection.execute("""select albums.metadata ->> 'remote_cover_url' as cover, ratings.rating
            from library.local_albums albums join app.album_ratings ratings
              on ratings.library_id = albums.library_id and ratings.album_key = albums.album_key
            where albums.id = %(album_id)s""", joined).fetchone()
        ratings = [row["message"] for row in connection.execute(
            """select payload ->> 'message' as message from ops.log_history_events
               where payload ->> 'event_type' = 'album_rating_dropped'""").fetchall()]
    assert (own["cover"], own["rating"]) == ("https://covers.example/own.jpg", 3)
    assert _dropped(fixture) == ["Cover dropped: the album its files joined has its own."]
    assert ratings == ["Rating 8 dropped: 3 stayed on the album its files joined."]


@sets
def test_live_what_no_album_gets_is_named_kind_by_kind(watcher_repair_inventory, held):  # noqa: F811
    """The songs lose their album title and are on no album. Whatever is gone is named in Log History, and nothing
    else is."""
    fixture = watcher_repair_inventory
    songs, album, kinds = _with_choices(fixture, held)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_SEPARATE, album)

    fixture.seed(*_retagged(songs, {"album": ""}))

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select 1 from library.local_albums where id = %(album_id)s",
                                  album).fetchall() == []
    lost = set(_lost(fixture, album, kinds))
    said = " ".join(_dropped(fixture)).casefold()
    wrong = {name: "not named" if gone else "named, but not lost" for _holds, choices, name in _NAMED
             if choices and (gone := bool(lost & set(choices))) != (name.casefold() in said)}
    assert wrong == {}
    (line,) = _dropped(fixture)
    assert "separate release mark" in line and line.endswith(" dropped: no single album took its files.")

    # An album of the old name appears again: what was dropped is not back.
    fixture.seed(*_retagged(songs, {}))
    back = _album_of(fixture, songs[0]["path"])
    assert back["album_key"] == album["album_key"]
    assert set(_lost(fixture, back, sorted(lost))) == lost
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select release_key from library.separate_releases").fetchall() == []


def test_live_of_two_albums_that_join_one_the_choice_left_over_is_named(watcher_repair_inventory):  # noqa: F811
    """Both albums' covers were chosen, and the album they become can show one."""
    fixture = watcher_repair_inventory
    songs = _songs(fixture)
    third = {**fixture.entry("Owner/Harbour Lights/03.flac", album="Harbour Lights"), "track_number": 3}
    fixture.seed(*songs, third)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for number, song in enumerate((songs[0], third)):
            album = _album_of(fixture, song["path"])
            connection.execute(_CHOICES["cover from the web"][0], album)
            connection.execute("""update library.local_albums set metadata = metadata
                                    || jsonb_build_object('remote_cover_url', %s::text) where id = %s""",
                               (f"https://covers.example/{number}.jpg", album["album_id"]))

    fixture.seed(*_retagged([*songs, third], TITLES["title"]))

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        cover = connection.execute(
            "select metadata ->> 'remote_cover_url' as url from library.local_albums where id = %s",
            (_album_of(fixture, third["path"])["album_id"],)).fetchone()["url"]
    other = {"https://covers.example/0.jpg": "Harbour Lights", "https://covers.example/1.jpg": "Quiet Harbour"}[cover]
    kept = {"Harbour Lights": "Quiet Harbour", "Quiet Harbour": "Harbour Lights"}[other]
    assert (_dropped(fixture, other), _dropped(fixture, kept)) == (
        ["Cover dropped: the album its files joined has its own."], [])


# The record a hand-picked release keeps for its Undo (musicbrainz_release_choice), as the save stores it.
_UNDO_RECORD = f"""insert into library.musicbrainz_release_choices (library_id, album_key, release_group_mbid,
      release_mbid, chosen_by_account_id, chosen_at, before)
    select library_id, album_key, release_group_mbid, release_mbid, decided_by_account_id, decided_at, '{{}}'::jsonb
    from library.local_album_musicbrainz_releases where {_BY_KEY} returning id"""


@pytest.mark.parametrize("by", ["another program", "Edit Tags"])
def test_live_a_release_picked_by_hand_can_still_be_undone_after_the_album_is_renamed(
        watcher_repair_inventory, by):  # noqa: F811
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_release_choice import undo_choice

    fixture = watcher_repair_inventory
    songs = _songs(fixture)
    fixture.seed(*songs)
    album = _album_of(fixture, songs[0]["path"])
    assert _store(fixture, album, ["release picked by hand"]) == ["release picked by hand"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        choice_id = connection.execute(_UNDO_RECORD, album).fetchone()["id"]

    if by == "another program":
        _watch(fixture, _retagged(songs, TITLES["title"]))
    else:
        fixture.adapter.persist_structural_tag_edit(
            changed_paths={song["path"] for song in songs},
            previous_file_entries={song["path"]: dict(song) for song in songs},
            updated_file_entries={song["path"]: {**song, **TITLES["title"]} for song in songs},
            changed_field_names={"album"}, rebuild_relation_projection=True)

    renamed = _album_of(fixture, songs[0]["path"])
    assert renamed["album_key"] != album["album_key"], "the songs are on another album"
    assert _lost(fixture, renamed, ["release picked by hand"]) == []
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert [row["album_key"] for row in connection.execute(
            "select album_key from library.musicbrainz_release_choices where id = %s", (choice_id,)).fetchall()] == [
                renamed["album_key"]], "the entry in Log History names this record by its id"
        refused = undo_choice(connection, choice_id, actor_account_id=album["account_id"],
                              now=datetime.now(timezone.utc))
        assert refused is None, "Undo is refused after the rename"
    assert _lost(fixture, renamed, ["release picked by hand"]) == ["release picked by hand"], "the choice is undone"


def _shown(fixture, album):
    """Where an album shows: the gallery's cards of its key (the entries the gallery and its counts are read
    from), the album facts that search and the artist lists are built from, and its Problematic Files items."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            """select (select count(*) from library.gallery_membership_entries
                       where album_key = %(album_key)s) as gallery,
                      (select count(*) from library.local_relation_album_facts
                       where album_id = %(album_id)s) as facts,
                      (select count(*) from library.problematic_index_items
                       where album_id = %(album_id)s) as problematic""",
            {"album_key": album["album_key"], "album_id": album["album_id"]}).fetchone()


@pytest.mark.parametrize("by", ["full scan", "watcher", "Edit Tags"])
def test_live_an_album_renamed_onto_another_albums_name_and_back_is_as_it_was(
        watcher_repair_inventory, by):  # noqa: F811
    """Every song of an album is given the name of an album that is there, then its own name again. In between the
    other album is as it was and the first album shows nowhere; afterwards the first album has its rating, its
    chosen cover, its hand-picked release and that release's Undo, and the other album still has only its own."""
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_release_choice import undo_choice

    fixture = watcher_repair_inventory
    songs, album, kinds, third, other = _own(fixture, "matched")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        choice_id = connection.execute(_UNDO_RECORD, album).fetchone()["id"]
        for kind in ("album rating", "cover from the web"):
            connection.execute(_CHOICES[kind][0], other)
            connection.execute(_ONE_OF[kind].format(key=_BY_KEY), other)
        own = connection.execute(_VALUES.format(key=_BY_KEY), other).fetchone()
        mine = connection.execute(_VALUES.format(key=_BY_KEY), album).fetchone()
    assert (mine["rating"], own["rating"]) == (8, 3), "each album has a rating of its own"

    def rename(before, tags):
        after = _retagged(before, tags) if by != "Edit Tags" else [{**song, **tags} for song in before]
        if by == "full scan":
            fixture.seed(*after, third)
        elif by == "watcher":
            _watch(fixture, after)
        else:
            fixture.adapter.persist_structural_tag_edit(
                changed_paths={song["path"] for song in before},
                previous_file_entries={song["path"]: dict(song) for song in before},
                updated_file_entries={song["path"]: dict(song) for song in after},
                changed_field_names={"album"}, rebuild_relation_projection=True)
        return after

    assert _shown(fixture, album)["gallery"] > 0, "the album is in the gallery before its songs leave"
    renamed = rename(songs, TITLES["title"])

    assert {_album_of(fixture, song["path"])["album_id"] for song in renamed} == {other["album_id"]}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(_VALUES.format(key=_BY_KEY), other).fetchone() == own, "the other album changed"
        assert connection.execute(_VALUES.format(key=_BY_KEY), album).fetchone() == mine
    assert _dropped(fixture) == [] and _dropped(fixture, "Lantern Fields") == []
    assert dict(_shown(fixture, album)) == {"gallery": 0, "facts": 0, "problematic": 0}, "an empty album shows"

    rename(renamed, {"album": "Quiet Harbour"})

    assert {_album_of(fixture, song["path"])["album_id"] for song in songs} == {album["album_id"]}, (
        "the songs are on the album they left")
    assert _album_of(fixture, third["path"])["album_id"] == other["album_id"]
    assert _shown(fixture, album)["gallery"] > 0, "the album is in the gallery again"
    # Edit Tags ends a keep-together mark when it takes the songs out of the album, by a rule of its own.
    assert _lost(fixture, album, kinds) == [
        kind for kind in kinds if kind == "kept together" and by == "Edit Tags"], "a choice did not come back"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(_VALUES.format(key=_BY_KEY), album).fetchone() == mine
        assert connection.execute(_VALUES.format(key=_BY_KEY), other).fetchone() == own, "the other album changed"
        assert [row["album_key"] for row in connection.execute(
            "select album_key from library.musicbrainz_release_choices where id = %s", (choice_id,)).fetchall()] == [
                album["album_key"]]
        assert undo_choice(connection, choice_id, actor_account_id=album["account_id"],
                           now=datetime.now(timezone.utc)) is None, "Undo of the picked release is refused"
    assert _dropped(fixture) == [] and _dropped(fixture, "Lantern Fields") == []


def test_live_an_album_kept_for_its_songs_goes_when_they_leave_the_album_they_joined(
        watcher_repair_inventory):  # noqa: F811
    """The songs joined another album, then were given a third name: none of them is on the album they joined any
    more, so the row kept for them goes, and what it held is named as dropped."""
    fixture = watcher_repair_inventory
    songs, album, _kinds, third, other = _own(fixture, "matched")
    renamed = _retagged(songs, TITLES["title"])
    fixture.seed(*renamed, third)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select 1 from library.local_albums where id = %s",
                                  (album["album_id"],)).fetchone() is not None, "the album is kept while they are there"

    fixture.seed(*_retagged(renamed, {"album": "Harbour Lights"}), third)

    assert _album_of(fixture, songs[0]["path"])["album_id"] not in (album["album_id"], other["album_id"])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select 1 from library.local_albums where id = %s",
                                  (album["album_id"],)).fetchone() is None, "an empty album row stays for ever"
        assert connection.execute("select count(*) as rows from library.local_album_song_returns").fetchone()["rows"] == 0
    assert _dropped(fixture) != [], "what the album held went without a word"


@pytest.mark.parametrize("by", ["another program", "Edit Tags"])
def test_live_a_release_no_longer_picked_by_hand_takes_no_undo_record_to_the_renamed_album(
        watcher_repair_inventory, by):  # noqa: F811
    """The record of an earlier pick stays behind when the album's release is an automatic one again: the album
    the songs go to is matched on its own and has nothing of a person's to undo. Edit Tags renames the album's own
    row, so there the record is still that album's, under its new key; no other album gets it."""
    fixture = watcher_repair_inventory
    songs = _songs(fixture)
    fixture.seed(*songs)
    album = _album_of(fixture, songs[0]["path"])
    assert _store(fixture, album, ["release picked by hand"]) == ["release picked by hand"]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        choice_id = connection.execute(_UNDO_RECORD, album).fetchone()["id"]
        connection.execute(
            f"update library.local_album_musicbrainz_releases set decision_source = 'automatic' where {_BY_KEY}",
            album)

    if by == "another program":
        _watch(fixture, _retagged(songs, TITLES["title"]))
    else:
        fixture.adapter.persist_structural_tag_edit(
            changed_paths={song["path"] for song in songs},
            previous_file_entries={song["path"]: dict(song) for song in songs},
            updated_file_entries={song["path"]: {**song, **TITLES["title"]} for song in songs},
            changed_field_names={"album"}, rebuild_relation_projection=True)

    renamed = _album_of(fixture, songs[0]["path"])
    assert renamed["album_key"] != album["album_key"], "the songs are on another album"
    in_place = renamed["album_id"] == album["album_id"]
    assert in_place == (by == "Edit Tags"), "another program's change moves the songs to another album row"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert [row["album_key"] for row in connection.execute(
            "select album_key from library.musicbrainz_release_choices where id = %s", (choice_id,)).fetchall()] == (
                [renamed["album_key"]] if in_place else [])
        assert connection.execute(
            f"select decision_source from library.local_album_musicbrainz_releases where {_BY_KEY}"
            " and decision_source = 'manual'", renamed).fetchall() == [], "no pick of a person's came along"


@pytest.mark.parametrize("by", ["another program", "Edit Tags"])
def test_live_a_separate_release_mark_left_with_the_old_name_is_named(watcher_repair_inventory, by):  # noqa: F811
    fixture = watcher_repair_inventory
    songs = _songs(fixture)
    fixture.seed(*songs)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_SEPARATE, _album_of(fixture, songs[0]["path"]))
    fixture.seed(*songs)
    assert _dropped(fixture) == [], "the mark itself drops nothing"

    if by == "another program":
        fixture.seed(*_retagged(songs, TITLES["title"]))
    else:
        fixture.adapter.persist_structural_tag_edit(
            changed_paths={song["path"] for song in songs},
            previous_file_entries={song["path"]: dict(song) for song in songs},
            updated_file_entries={song["path"]: {**song, **TITLES["title"]} for song in songs},
            changed_field_names={"album"}, rebuild_relation_projection=True)

    said = _dropped(fixture) + _dropped(fixture, "Lantern Fields")
    assert said == ["Separate release mark dropped: the album's name changed."]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select release_key from library.separate_releases").fetchall() == []


def test_live_a_separate_release_mark_stays_for_the_other_album_under_it(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    first, second = _songs(fixture)
    second = {**second, "year": 1999}
    fixture.seed(first, second)
    marked = _album_of(fixture, first["path"])["album_key"].split("::year::")[0]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_SEPARATE, {**_album_of(fixture, first["path"]), "album_key": marked})
    fixture.seed(first, second)
    assert _album_of(fixture, first["path"])["album_id"] != _album_of(fixture, second["path"])["album_id"]

    fixture.seed(*_retagged([first], TITLES["title"]), second)

    assert _dropped(fixture) == ["Separate release mark dropped: the album's name changed."]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert [row["release_key"] for row in connection.execute(
            "select release_key from library.separate_releases").fetchall()] == [marked]


@sets
def test_live_a_drive_that_is_off_for_a_while_takes_no_choice_away(watcher_repair_inventory, held):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, album, kinds = _with_choices(fixture, held)

    for _ in range(2):
        _scan(fixture, [], unreachable_root_ids=["repair-main"])
        away = _files(fixture)
        assert {away[song["path"]][:2] for song in songs} == {(True, "unreachable")}
        assert _album_of(fixture, songs[0]["path"])["album_id"] == album["album_id"]
        assert _lost(fixture, album, kinds) == [], "choices gone while the drive was off"
    _scan(fixture, songs)

    assert {_files(fixture)[song["path"]][0] for song in songs} == {False}, "the files are back"
    assert _album_of(fixture, songs[0]["path"])["album_id"] == album["album_id"]
    assert _lost(fixture, album, kinds) == [], "choices gone after the drive came back"


@sets
def test_live_files_deleted_and_put_back_find_every_choice(watcher_repair_inventory, held):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, album, kinds = _with_choices(fixture, held)

    folder = Path(songs[0]["path"]).parent
    away = shutil.move(folder, folder.with_name("Elsewhere"))
    _scan(fixture, [])
    assert {_files(fixture)[song["path"]][:2] for song in songs} == {(True, "deleted")}
    assert _lost(fixture, album, kinds) == [], "choices gone while the files were away"
    shutil.move(away, folder)
    _scan(fixture, songs)

    assert _album_of(fixture, songs[0]["path"])["album_id"] == album["album_id"]
    assert _lost(fixture, album, kinds) == [], "choices gone after the files came back"


@sets
@pytest.mark.parametrize("change", sorted(TITLES))
def test_live_every_choice_goes_along_when_the_tags_changed_while_the_drive_was_off(
        watcher_repair_inventory, held, change):  # noqa: F811
    fixture = watcher_repair_inventory
    songs, album, kinds = _with_choices(fixture, held)
    _scan(fixture, [], unreachable_root_ids=["repair-main"])

    _scan(fixture, _retagged(songs, TITLES[change]))

    _assert_all_followed(fixture, songs, album, kinds)


@sets
def test_live_no_choice_is_gone_when_the_songs_come_back_as_new_files(watcher_repair_inventory, held):  # noqa: F811
    """Other tags in another folder, as new files: the songs' records are made anew, so nothing says which album
    they were on. Each choice is with the songs or on the album that now misses its files."""
    fixture = watcher_repair_inventory
    songs, album, kinds = _with_choices(fixture, held)
    shutil.rmtree(Path(songs[0]["path"]).parent)
    anew = [{**fixture.entry(f"Owner/Lantern Fields/{song['track_number']}.flac", album="Lantern Fields"),
             "track_number": song["track_number"]} for song in songs]

    fixture.seed(*anew)

    successor = _album_of(fixture, anew[0]["path"])
    assert successor["album_id"] != album["album_id"]
    left = _where(fixture, [("on the album that misses its files", album), ("with the songs", successor)], kinds)
    assert [kind for kind, place in left.items() if place == "gone"] == []


# An album of New Arrivals is removed by itself once its files are deleted, unless the user did something to it.
@pytest.mark.parametrize("kind", [kind for kind in _CHOICES if kind not in {
    "cover from the web", "cover from the folder", "additional artwork",  # a picture never counts there
    "who picked the artist", "undo of the picked release"}])  # each only beside the choice it belongs to
def test_live_a_new_arrivals_album_with_a_choice_stays_when_its_files_are_deleted(inventory, kind):  # noqa: F811
    song = _entry_in(inventory, "Owner/Quiet Harbour/01.flac", album="Quiet Harbour")
    inventory.seed(song)
    album = _album_of(inventory, song["path"])
    if not _store(inventory, album, [kind]):
        pytest.skip("this schema has no place for it")

    _delete_by_watcher(inventory, SimpleNamespace(root_id=ARRIVALS, folder=Path(song["path"]).parent))

    assert _lost(inventory, album, [kind]) == [], "the choice went with the album"
    with isolatedPostgres._connect(inventory.setup_url) as connection:
        assert connection.execute("select 1 from library.local_albums where id = %s",
                                  (album["album_id"],)).fetchone(), "the album was removed by itself"


def test_live_an_approval_that_does_not_name_its_song_waits_again(watcher_repair_inventory):  # noqa: F811
    """An approval is for one exact change. One of the album, or one that names its song, goes along; one that
    only names a place on a disc does not: another song may be in that place on the album joined."""
    fixture = watcher_repair_inventory
    songs = _songs(fixture)
    fixture.seed(*songs)
    album = _album_of(fixture, songs[0]["path"])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        song = connection.execute("select min(id) as id from library.local_tracks where album_id = %s",
                                  (album["album_id"],)).fetchone()["id"]
        for field, disc, track, track_id in (("year", 0, 0, None), ("title", 1, 1, song), ("title", 1, 2, None)):
            connection.execute(
                f"""insert into {DECISIONS} (library_id, album_key, field, disc_number, track_number, current_value,
                      proposed_value, decision, decided_at, local_track_id)
                    values (%s, %s, %s, %s, %s, 'old', 'new', 'approved', now(), %s)""",
                (album["library_id"], album["album_key"], field, disc, track, track_id))

    fixture.seed(*_retagged(songs, TITLES["title"]))

    successor = _album_of(fixture, songs[0]["path"])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        kept = connection.execute(f"select field, track_number from {DECISIONS} where album_key = %s order by field",
                                  (successor["album_key"],)).fetchall()
        logged = connection.execute("""select payload ->> 'message' as message from ops.log_history_events
                                       where payload ->> 'event_type' = 'album_choice_dropped'""").fetchall()
    assert [(row["field"], row["track_number"]) for row in kept] == [("title", 1), ("year", 0)]
    assert [row["message"] for row in logged] == [
        "Approved change not written: the album's tags changed. It waits for approval again."]


def test_live_a_rename_costs_two_statements_without_a_choice_and_is_timed(
        watcher_repair_inventory, monkeypatch):  # noqa: F811
    """Fifteen albums whose title changes outside the app, with and without a cover and a rating chosen: the
    statements the retirement sends, and its time, as a warning in the run's report."""
    from music_app.services import scan_cache_persistence as persistence

    fixture = watcher_repair_inventory
    spent, sent, real = [], [], persistence.retire_vacated_local_albums

    class Counting:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, *args, **kwargs):
            sent.append(args[0])
            return self.connection.execute(*args, **kwargs)

    def timed(connection, moves, **named):
        started = time.perf_counter()
        kept = real(Counting(connection), list(moves), **named)
        spent.append((time.perf_counter() - started) * 1000)
        return kept

    monkeypatch.setattr(persistence, "retire_vacated_local_albums", timed)
    counts, times = {}, {}
    for chosen in ("nothing", "cover and rating"):
        counts[chosen], times[chosen] = set(), []
        for number in range(15):
            name = f"{chosen} {number}"
            song = fixture.entry(f"Owner/{name}/01.flac", album=name)
            fixture.seed(song)
            album = _album_of(fixture, song["path"])
            if chosen != "nothing":
                with isolatedPostgres._connect(fixture.setup_url) as connection:
                    for kind in ("album rating", "cover from the web"):
                        connection.execute(_CHOICES[kind][0], album)
            fixture.seed(song)
            spent.clear(), sent.clear()
            unmoved = _retagged([song], {})
            fixture.seed(*unmoved)
            assert len(sent) <= 1, "songs that stay cost one read at most"
            spent.clear(), sent.clear()
            fixture.seed(*_retagged([song], {"album": f"{name} again"}))
            counts[chosen].add(len(sent))
            times[chosen].append(sum(spent))
    warnings.warn("retirement of one renamed album, median ms: " + ", ".join(
        f"{chosen} {statistics.median(values):.2f}" for chosen, values in times.items()))
    assert counts == {"nothing": {2}, "cover and rating": {7}}
