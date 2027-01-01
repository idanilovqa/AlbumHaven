"""Rows 7–8 on real isolated PostgreSQL: an Edit Tags rename keeps the album's MusicBrainz match where the album
goes. A whole-album rename to a new title renames the album row in place, so its release decision (automatic or
manual, provenance unchanged) and its tag exceptions follow the new key; a rename of some tracks only is a split,
and the new album starts undecided."""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_postgres_structural_tag_edit import _save_album_edit

GROUP = "c6d7e8f9-0a1b-4c2d-8e3f-0123456789cd"
RELEASE = "d7e8f9a0-1b2c-4d3e-8f4a-0123456789cd"


def _seed_matched_album(fixture, decision_source, titles=("Lantern", "Tidewater", "Copper Sky")):
    entries = {}
    for number, title in enumerate(titles, start=1):
        entry = fixture.entry(f"Brackenfold Choir/2003 - Signal Atlas/{number:02d}. {title}.flac",
                              artist="Brackenfold Choir", album="Signal Atlas")
        entry.update(album_artist="Brackenfold Choir", title=title, track_number=number)
        entries[entry["path"]] = entry
    fixture.seed(*entries.values())
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album = connection.execute("select library_id, album_key from library.local_albums").fetchone()
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Signal Atlas', now())", (GROUP,))
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                           " values (%s, %s, 'Signal Atlas', now())", (RELEASE, GROUP))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, decision_source, matcher_version, observed_at)"
            " values (%s, %s, 'release', %s, %s, %s, 1, now())",
            (album["library_id"], album["album_key"], GROUP, RELEASE, decision_source))
        connection.execute(
            "insert into library.local_album_tag_exceptions (library_id, album_key, field, user_value,"
            " musicbrainz_value, release_mbid, origin, created_at)"
            " values (%s, %s, 'album_artist', 'The Brackenfold Choir', 'Brackenfold Choir', %s, 'confirmed_edit', now())",
            (album["library_id"], album["album_key"], RELEASE))
        connection.commit()
    return entries, album["album_key"]


def _match_by_album(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["title"]: (row["decision_source"], row["release_mbid"], row["exceptions"]) for row in connection.execute(
            """select albums.title, decision.decision_source, decision.release_mbid::text as release_mbid,
                      (select count(*) from library.local_album_tag_exceptions exceptions
                       where exceptions.library_id = albums.library_id
                         and exceptions.album_key = albums.album_key)::int as exceptions
               from library.local_albums albums
               left join library.local_album_musicbrainz_releases decision
                 on decision.library_id = albums.library_id and decision.album_key = albums.album_key""")}


@pytest.mark.parametrize("new_title", ["Signal Atlas Demos", "Signal Atlass"])
@pytest.mark.parametrize("decision_source", ["automatic", "manual"])
def test_live_a_whole_album_rename_keeps_its_match_and_exceptions_with_their_provenance(
        watcher_repair_inventory, monkeypatch, decision_source, new_title):
    fixture = watcher_repair_inventory
    entries, old_key = _seed_matched_album(fixture, decision_source)

    _save_album_edit(fixture, entries, sorted(entries), new_title)

    assert _match_by_album(fixture) == {new_title: (decision_source, RELEASE, 1)}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select count(*) as n from library.local_album_musicbrainz_releases"
                                  " where album_key = %s", (old_key,)).fetchone()["n"] == 0


@pytest.mark.parametrize("finished", [False, True])
def test_live_an_album_that_was_looked_up_can_be_renamed_and_its_look_up_follows_it(watcher_repair_inventory, finished):
    """An unlink and "Search in MusicBrainz" both leave such a request, and it stays as history."""
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_lookup_queue_postgres import start_album_lookup

    fixture = watcher_repair_inventory
    entries, old_key = _seed_matched_album(fixture, "automatic")
    requests = "select id, album_key, state from ops.musicbrainz_lookup_requests order by id"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        start_album_lookup(connection, album_key=old_key, actor_account_id=None, observed_at=datetime.now(timezone.utc))
        if finished:
            connection.execute("update ops.musicbrainz_lookup_requests set state = 'finished', outcome = 'not_matched',"
                               " finished_at = now()")
        connection.commit()
        before = connection.execute(requests).fetchall()
    assert [row["album_key"] for row in before] == [old_key]

    _save_album_edit(fixture, entries, sorted(entries), "Signal Atlas Demos")

    assert _match_by_album(fixture) == {"Signal Atlas Demos": ("automatic", RELEASE, 1)}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        new_key = connection.execute("select album_key from library.local_albums").fetchone()["album_key"]
        after = connection.execute(requests).fetchall()
    assert new_key != old_key
    assert after == [{**row, "album_key": new_key} for row in before], "the same request, at the album's new key"


def test_live_a_rename_of_some_tracks_is_a_split_and_the_new_album_starts_undecided(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")

    _save_album_edit(fixture, entries, sorted(entries)[2:], "Signal Atlas Demos")

    assert _match_by_album(fixture) == {"Signal Atlas": ("automatic", RELEASE, 1),
                                        "Signal Atlas Demos": (None, None, 0)}


def _prepared_intent(fixture, entries, paths, choice, **values):
    """A save's intent as the route prepares it, with the dialog's answer beside it."""
    import uuid

    from psycopg.types.json import Jsonb

    from music_app.services.musicbrainz_tag_edit_choice import RECORD_CHOICE_SQL, with_waiting_song_answers

    intent_id = str(uuid.uuid4())
    changes = with_waiting_song_answers([
        {"path": path, "old_values": {field: entries[path].get(field) or "" for field in values},
         "requested_values": dict(values)} for path in paths])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("insert into library.tag_edit_intents (id, library_root_identity, status, changes)"
                           " values (%s, 'test-root', 'prepared', %s)", (intent_id, Jsonb(changes)))
        connection.execute(RECORD_CHOICE_SQL, {"intent_id": intent_id, "choice": choice, "account_id": None})
        connection.commit()
    return intent_id


def _complete(fixture, intent_id):
    """The step every finish of a save takes, the live save's commit and crash recovery's alike."""
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        PostgresTagEditIntentRepository(fixture.config).complete_in_transaction(connection, intent_id)
        connection.commit()


def _exceptions(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return sorted((row["title"], row["field"], row["user_value"], row["musicbrainz_value"], row["origin"])
                      for row in connection.execute(
            """select albums.title, exceptions.field, exceptions.user_value, exceptions.musicbrainz_value,
                      exceptions.origin
               from library.local_album_tag_exceptions exceptions
               join library.local_albums albums
                 on albums.library_id = exceptions.library_id and albums.album_key = exceptions.album_key"""))


def test_live_continue_keeps_the_big_album_change_as_a_confirmed_exception(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    paths = sorted(entries)
    intent_id = _prepared_intent(fixture, entries, paths, "continue", album="Northern Rooms")

    _save_album_edit(fixture, entries, paths, "Northern Rooms")
    _complete(fixture, intent_id)

    assert _match_by_album(fixture) == {"Northern Rooms": ("automatic", RELEASE, 2)}
    assert _exceptions(fixture) == [
        ("Northern Rooms", "album", "Northern Rooms", "Signal Atlas", "confirmed_edit"),
        ("Northern Rooms", "album_artist", "The Brackenfold Choir", "Brackenfold Choir", "confirmed_edit")]


def test_live_continue_on_a_near_spelling_adds_no_exception(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    paths = sorted(entries)
    intent_id = _prepared_intent(fixture, entries, paths, "continue", album="Signal Atlass")

    _save_album_edit(fixture, entries, paths, "Signal Atlass")
    _complete(fixture, intent_id)

    assert _match_by_album(fixture) == {"Signal Atlass": ("automatic", RELEASE, 1)}


@pytest.mark.parametrize("decision_source", ["automatic", "manual"])
def test_live_continue_and_unlink_removes_the_renamed_album_s_match(watcher_repair_inventory, monkeypatch,
                                                                    decision_source):
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, decision_source)
    paths = sorted(entries)
    intent_id = _prepared_intent(fixture, entries, paths, "unlink", album="Northern Rooms")

    _save_album_edit(fixture, entries, paths, "Northern Rooms")
    _complete(fixture, intent_id)

    assert _match_by_album(fixture) == {"Northern Rooms": (None, None, 0)}


def test_live_a_save_finished_by_recovery_applies_the_same_answer_once(watcher_repair_inventory, monkeypatch):
    """The live save crashed after writing its files: recovery completes the stored intent in a new
    transaction and applies the stored answer; a second completion is refused and changes nothing."""
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    paths = sorted(entries)
    intent_id = _prepared_intent(fixture, entries, paths, "continue", album="Northern Rooms")
    _save_album_edit(fixture, entries, paths, "Northern Rooms")

    _complete(fixture, intent_id)
    first = _exceptions(fixture)
    with pytest.raises(Exception):
        _complete(fixture, intent_id)

    assert _exceptions(fixture) == first and len(first) == 2


def test_live_a_save_without_an_answer_changes_no_exception(watcher_repair_inventory, monkeypatch):
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    paths = sorted(entries)
    intent_id = _prepared_intent(fixture, entries, paths, "continue", album="Northern Rooms")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("delete from ops.tag_edit_match_choices")
        connection.commit()

    _save_album_edit(fixture, entries, paths, "Northern Rooms")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        PostgresTagEditIntentRepository(fixture.config).complete_in_transaction(connection, intent_id)
        connection.commit()

    assert _match_by_album(fixture) == {"Northern Rooms": ("automatic", RELEASE, 1)}


def _compare(fixture):
    """The background comparison that follows a save."""
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    MusicBrainzCorrectionsPostgresRepository(
        fixture.config, connect=lambda _url: isolatedPostgres._connect(fixture.setup_url)).refresh()


def test_live_a_new_artist_on_every_song_costs_the_save_no_statement_and_the_comparison_as_many_as_one_song(
        watcher_repair_inventory):
    from datetime import datetime, timezone

    from music_app.services.musicbrainz_tag_edit_choice import apply_song_answers, apply_tag_edit_match_choice

    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    _credit_the_songs(fixture)

    class Counting:
        def __init__(self, connection):
            self.connection, self.statements = connection, 0

        def execute(self, *args, **more):
            self.statements += 1
            return self.connection.execute(*args, **more)

    def kept(paths):
        intent_id = _prepared_intent(fixture, entries, paths, "continue", artist="Lumo Duo")
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            save, comparison = Counting(connection), Counting(connection)
            apply_tag_edit_match_choice(save, intent_id, datetime.now(timezone.utc))
            apply_song_answers(comparison, intent_id, datetime.now(timezone.utc))
            rows = connection.execute("select count(*) as rows from library.local_album_tag_exceptions"
                                      " where field = 'artist'").fetchone()["rows"]
            connection.rollback()
        return save.statements, comparison.statements, rows

    one, every = kept(sorted(entries)[:1]), kept(sorted(entries))
    assert (one[0], every[0]) == (1, 1), "the save reads the answer, as it does for a save of no song's artist"
    assert (one[2], every[2]) == (1, 3)
    assert every[1] == one[1]


def test_live_an_answer_reads_the_album_s_songs_once_however_many_were_edited(watcher_repair_inventory):
    from music_app.services.musicbrainz_tag_edit_choice import _CHOICE_SQL, _SONG_CHOICE_SQL

    fixture, songs = watcher_repair_inventory, 40
    entries, album_key = _seed_matched_album(fixture, "automatic", [f"Song {n}" for n in range(1, songs + 1)])

    def answered(sql, choice, **values):
        """The albums the statement finds, and how many songs and releases it reads for them."""
        params = {"intent_id": _prepared_intent(fixture, entries, sorted(entries), choice, **values)}
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            albums = connection.execute(sql, params).fetchone()["albums"]
            plan = connection.execute("explain (analyze, format json) " + sql, params).fetchone()["QUERY PLAN"][0]["Plan"]

        def rows(node, table):
            own = node["Actual Rows"] * node["Actual Loops"] if node.get("Relation Name") == table else 0
            return own + sum(rows(child, table) for child in node.get("Plans", ()))

        return [album["album_key"] for album in albums], rows(plan, "local_tracks"), rows(plan, "musicbrainz_releases")

    for sql, choice, values in ((_CHOICE_SQL, "continue", {"album": "Northern Rooms"}),
                                (_CHOICE_SQL, "unlink", {"artist": "Lumo Duo"}),
                                (_SONG_CHOICE_SQL, "continue", {"album": "Northern Rooms", "artist": "Lumo Duo"})):
        found, read, releases = answered(sql, choice, **values)
        assert (found, releases) == ([album_key], 1)
        assert read <= 2 * songs, "the edited songs, and the album's songs once"
    # Nothing of the album is kept for a save of its songs' artist: no release is read.
    found, _read, releases = answered(_CHOICE_SQL, "continue", artist="Lumo Duo")
    assert (found, releases) == ([], 0)


def _credit_the_songs(fixture):
    import json

    media = [{"position": 1, "tracks": [
        {"position": place, "title": title, "artist_credit": [{"name": artist, "artist_name": artist}]}
        for place, (title, artist) in enumerate(
            (("Lantern", "Brackenfold Choir"), ("Tidewater", "Oru Sund"), ("Copper Sky", "Brackenfold Choir")), start=1)]}]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update integration.musicbrainz_releases set media = %s::jsonb where mbid = %s",
                           (json.dumps(media), RELEASE))
        connection.execute("update library.local_album_musicbrainz_releases set match_quality = 'order_exact'")
        connection.commit()


@pytest.mark.parametrize("choice", ["continue", "unlink"])
def test_live_one_song_s_new_name_keeps_its_own_exception_or_unlinks_its_album(watcher_repair_inventory, choice):
    """A song's name far from MusicBrainz's is answered for as its artist is, by the comparison after the save."""
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    _credit_the_songs(fixture)
    [second] = [path for path in entries if "Tidewater" in path]

    _complete(fixture, _prepared_intent(fixture, entries, [second], choice, title="Quiet Engines"))
    assert _match_by_album(fixture) == {"Signal Atlas": ("automatic", RELEASE, 1)}, "the save leaves it to the comparison"
    _compare(fixture)

    if choice == "unlink":
        assert _match_by_album(fixture) == {"Signal Atlas": (None, None, 0)}
        return
    assert ("Signal Atlas", "title", "Quiet Engines", "Tidewater", "confirmed_edit") in _exceptions(fixture)
    assert [row for row in _exceptions(fixture) if row[1] == "artist"] == [], "only what the save set"


def test_live_a_song_s_name_near_musicbrainz_s_adds_no_exception(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    _credit_the_songs(fixture)
    [second] = [path for path in entries if "Tidewater" in path]

    _complete(fixture, _prepared_intent(fixture, entries, [second], "continue", title="Tidewaters"))
    _compare(fixture)

    assert [row for row in _exceptions(fixture) if row[1] == "title"] == []


@pytest.mark.parametrize("choice", ["continue", "unlink"])
def test_live_one_song_s_new_artist_keeps_its_own_exception_or_unlinks_its_album(watcher_repair_inventory, choice):
    """The album still holds the songs the save did not touch, and is the album that was edited all the same."""
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    _credit_the_songs(fixture)
    [second] = [path for path in entries if "Tidewater" in path]

    _complete(fixture, _prepared_intent(fixture, entries, [second], choice, artist="Lumo Duo"))
    assert _match_by_album(fixture) == {"Signal Atlas": ("automatic", RELEASE, 1)}, "the save leaves it to the comparison"
    _compare(fixture)

    if choice == "unlink":
        assert _match_by_album(fixture) == {"Signal Atlas": (None, None, 0)}
        return
    assert _match_by_album(fixture) == {"Signal Atlas": ("automatic", RELEASE, 2)}
    assert ("Signal Atlas", "artist", "Lumo Duo", "Oru Sund", "confirmed_edit") in _exceptions(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert [row["title"] for row in connection.execute(
            "select tracks.title from library.local_album_tag_exceptions kept"
            " join library.local_tracks tracks on tracks.id = kept.local_track_id")] == ["Tidewater"]
        # An answer is applied once: what the user takes back stays taken back.
        connection.execute("delete from library.local_album_tag_exceptions where field = 'artist'")
        connection.commit()
    _compare(fixture)
    assert _match_by_album(fixture) == {"Signal Atlas": ("automatic", RELEASE, 1)}


@pytest.mark.parametrize("choice", ["continue", "unlink"])
def test_live_an_answer_follows_its_song_s_file_moved_before_the_comparison(watcher_repair_inventory, choice):
    """The answer names its file by path; a move between the save and the comparison must not lose the choice."""
    from datetime import datetime, timezone

    from music_app.services.moved_track_files import repoint_track_files
    from music_app.services.musicbrainz_tag_edit_choice import apply_song_answers

    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    _credit_the_songs(fixture)
    [second] = [path for path in entries if "Tidewater" in path]
    intent_id = _prepared_intent(fixture, entries, [second], choice, artist="Lumo Duo")
    _complete(fixture, intent_id)
    with isolatedPostgres._connect(fixture.setup_url) as moving, isolatedPostgres._connect(fixture.setup_url) as comparing:
        assert repoint_track_files(moving, [
            {"old_path": second, "new_path": second.replace("02. Tidewater", "02 - Tidewater")}]) == 1
        # While the move is not finished, the comparison neither waits for it nor uses the answer up.
        comparing.execute("set local lock_timeout = '2s'")
        apply_song_answers(comparing, intent_id, datetime.now(timezone.utc))
        comparing.commit()
        moving.commit()
    assert _match_by_album(fixture) == {"Signal Atlas": ("automatic", RELEASE, 1)}

    _compare(fixture)

    if choice == "unlink":
        assert _match_by_album(fixture) == {"Signal Atlas": (None, None, 0)}
    else:
        assert ("Signal Atlas", "artist", "Lumo Duo", "Oru Sund", "confirmed_edit") in _exceptions(fixture)


def test_live_a_move_to_a_path_already_held_leaves_the_waiting_answer_at_its_file(watcher_repair_inventory):
    from music_app.services.moved_track_files import repoint_track_files

    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    _credit_the_songs(fixture)
    [second] = [path for path in entries if "Tidewater" in path]
    [third] = [path for path in entries if "Copper Sky" in path]
    _complete(fixture, _prepared_intent(fixture, entries, [second], "continue", artist="Lumo Duo"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert repoint_track_files(connection, [{"old_path": second, "new_path": third}]) == 0
        connection.commit()

    _compare(fixture)

    assert ("Signal Atlas", "artist", "Lumo Duo", "Oru Sund", "confirmed_edit") in _exceptions(fixture)


def test_live_an_album_matched_by_hand_after_the_save_is_not_unlinked_by_its_answer(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    _credit_the_songs(fixture)
    [second] = [path for path in entries if "Tidewater" in path]
    _complete(fixture, _prepared_intent(fixture, entries, [second], "unlink", artist="Lumo Duo"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases"
                           " set decision_source = 'manual', decided_at = now()")
        connection.commit()

    _compare(fixture)

    assert _match_by_album(fixture) == {"Signal Atlas": ("manual", RELEASE, 1)}


DESTINATION_GROUP = "e8f9a0b1-2c3d-4e4f-8a5b-0123456789cd"
DESTINATION_RELEASE = "f9a0b1c2-3d4e-4f5a-8b6c-0123456789cd"


@pytest.mark.parametrize("choice", ["continue", "unlink"])
def test_live_a_merge_into_an_album_with_its_own_match_leaves_that_match_alone(watcher_repair_inventory, monkeypatch,
                                                                              choice):
    """The answer is about the edited album's match. When the save merges it into an album that already held its
    own match, that match is the destination's: neither answer changes it or adds an exception to it."""
    fixture = watcher_repair_inventory
    entries, _old_key = _seed_matched_album(fixture, "automatic")
    for number, title in enumerate(("Harbour Lights", "Low Tide"), start=1):
        entry = fixture.entry(f"Brackenfold Choir/2005 - Northern Rooms/{number:02d}. {title}.flac",
                              artist="Brackenfold Choir", album="Northern Rooms")
        entry.update(album_artist="Brackenfold Choir", title=title, track_number=number + 10)
        entries[entry["path"]] = entry
    fixture.seed(*entries.values())
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        destination = connection.execute(
            "select library_id, album_key from library.local_albums where title = 'Northern Rooms'").fetchone()
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Northern Rooms', now())", (DESTINATION_GROUP,))
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                           " values (%s, %s, 'Northern Rooms', now())", (DESTINATION_RELEASE, DESTINATION_GROUP))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, decision_source, matcher_version, observed_at)"
            " values (%s, %s, 'release', %s, %s, 'manual', 1, now())",
            (destination["library_id"], destination["album_key"], DESTINATION_GROUP, DESTINATION_RELEASE))
        connection.commit()
    paths = sorted(path for path in entries if "Signal Atlas" in path)
    intent_id = _prepared_intent(fixture, entries, paths, choice, album="Northern Rooms")

    _save_album_edit(fixture, entries, paths, "Northern Rooms")
    _complete(fixture, intent_id)

    assert _match_by_album(fixture)["Northern Rooms"] == ("manual", DESTINATION_RELEASE, 0)


@pytest.mark.parametrize("choice", ["continue", "unlink"])
def test_live_the_one_dialog_s_answer_to_a_new_album_rename_is_applied_like_either_dialog_s(
        watcher_repair_inventory, monkeypatch, choice):
    """A whole matched album renamed to a title the band has nowhere is both a new album (row 11) and no longer
    the match (rows 7–8): the one dialog sends the same answer. Save anyway keeps the
    rename as a confirmed exception on the kept match; Save anyway & Unlink removes the match."""
    from music_app.services.musicbrainz_new_album_check import load_new_album_facts, new_album_check

    fixture = watcher_repair_inventory
    entries, old_key = _seed_matched_album(fixture, "automatic")
    facts = load_new_album_facts(fixture.config, old_key)
    assert new_album_check(facts, "Northern Rooms", lambda *_: {"classification": "unavailable"})["new_album"]
    paths = sorted(entries)
    intent_id = _prepared_intent(fixture, entries, paths, choice, album="Northern Rooms")

    _save_album_edit(fixture, entries, paths, "Northern Rooms")
    _complete(fixture, intent_id)

    if choice == "unlink":
        assert _match_by_album(fixture) == {"Northern Rooms": (None, None, 0)}
    else:
        assert _match_by_album(fixture) == {"Northern Rooms": ("automatic", RELEASE, 2)}
        assert ("Northern Rooms", "album", "Northern Rooms", "Signal Atlas", "confirmed_edit") in _exceptions(fixture)
