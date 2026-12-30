"""A track keeps what is stored for it by key when its key changes (0468), on real isolated PostgreSQL.

A moved file (repoint_track_files) re-keys its track to the new path. Its rating and love tier, Last.fm love,
plays, pending scrobble and Rules override, stored by the old key without a track id, follow it, so they are
still shown. A new key that already holds an older orphan row for the same account keeps that row aside under a
key no file can have, with a Log History entry when its values differ; nothing is overwritten.
"""
from __future__ import annotations

import time

from psycopg.types.json import Jsonb

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import album_identity_lineage_inventory  # noqa: F401 (live fixture)

OLD = "C:\\Music\\Vellum Harbor\\01 - Low Tide.flac"
NEW = "C:\\Music\\Vellum Harbor (2019)\\01 - Low Tide.flac"


def _account(connection):
    return connection.execute("select id from app.accounts order by id limit 1").fetchone()["id"]


def _track(connection, fixture, path):
    track_id = connection.execute(
        """insert into library.local_tracks (library_id, album_id, track_key, title)
           values (%s, %s, %s, 'Low Tide') returning id""",
        (fixture.library_id, fixture.album_ids["old"], path)).fetchone()["id"]
    connection.execute("insert into library.local_track_files (track_id, private_path) values (%s, %s)",
                       (track_id, path))
    return track_id


def _store_by_key(connection, fixture, account, key):
    """Everything stored by key alone, as older rows are: no track id."""
    connection.execute("""insert into app.track_preferences (account_id, library_id, track_key, rating, love_tier)
                          values (%s, %s, %s, 4, 'loved')""", (account, fixture.library_id, key))
    connection.execute("""insert into integration.lastfm_loved_tracks (account_id, library_id, track_key)
                          values (%s, %s, %s)""", (account, fixture.library_id, key))
    for _ in range(3):
        connection.execute("""insert into integration.listen_history (library_id, account_id, track_key, played_at)
                              values (%s, %s, %s, now())""", (fixture.library_id, account, key))
    connection.execute("""insert into integration.pending_scrobbles (library_id, account_id, track_key, played_at)
                          values (%s, %s, %s, now())""", (fixture.library_id, account, key))
    connection.execute("""insert into library.exception_overrides (library_id, track_key, override_payload)
                          values (%s, %s, '{"exception_type": "Interview"}')""", (fixture.library_id, key))


def _held_by(connection, key):
    return {
        "preference": connection.execute(
            "select rating, love_tier, track_id from app.track_preferences where track_key = %s", (key,)).fetchall(),
        "loved": connection.execute(
            "select track_id from integration.lastfm_loved_tracks where track_key = %s", (key,)).fetchall(),
        "plays": connection.execute(
            "select count(*) as count from integration.listen_history where track_key = %s", (key,)).fetchone()["count"],
        "scrobbles": connection.execute(
            "select count(*) as count from integration.pending_scrobbles where track_key = %s",
            (key,)).fetchone()["count"],
        "override": connection.execute(
            "select override_payload from library.exception_overrides where track_key = %s", (key,)).fetchall(),
    }


def test_live_a_moved_file_keeps_its_rating_love_plays_scrobbles_and_rules_entry(album_identity_lineage_inventory):
    from music_app.services.moved_track_files import repoint_track_files

    fixture = album_identity_lineage_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        track_id = _track(connection, fixture, OLD)
        _store_by_key(connection, fixture, _account(connection), OLD)
        connection.commit()
        assert repoint_track_files(connection, [{"old_path": OLD, "new_path": NEW}]) == 1
        connection.commit()
        moved, left = _held_by(connection, NEW), _held_by(connection, OLD)
    assert [(row["rating"], row["love_tier"], row["track_id"]) for row in moved["preference"]] == [(4, "loved", track_id)]
    assert [row["track_id"] for row in moved["loved"]] == [track_id]
    assert (moved["plays"], moved["scrobbles"]) == (3, 1)
    assert [row["override_payload"] for row in moved["override"]] == [{"exception_type": "Interview"}]
    assert left == {"preference": [], "loved": [], "plays": 0, "scrobbles": 0, "override": []}


def test_live_a_moved_songs_play_and_waiting_scrobble_name_its_new_path(album_identity_lineage_inventory):
    """The trigger has re-keyed their rows by then; the item stored in each names the song by its path too."""
    from music_app.services.moved_track_files import repoint_track_files

    fixture = album_identity_lineage_inventory
    item = {"path": OLD, "track_ref": OLD, "title": "Low Tide", "album": OLD}
    other = {"path": "C:\\Music\\Another.flac", "title": "Another"}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _track(connection, fixture, OLD)
        ids = (fixture.library_id, _account(connection), OLD)
        for stored in (item, other):
            connection.execute("""insert into integration.listen_history (library_id, account_id, track_key, played_at,
                                    metadata) values (%s, %s, %s, now(), %s)""",
                               (*ids, Jsonb({"source_payload": stored, "kept": 1})))
        connection.execute("""insert into integration.pending_scrobbles (library_id, account_id, track_key, played_at,
                                payload) values (%s, %s, %s, now(), %s)""", (*ids, Jsonb(item)))
        connection.commit()
        assert repoint_track_files(connection, [{"old_path": OLD, "new_path": NEW}]) == 1
        connection.commit()
        plays = [row["metadata"] for row in connection.execute(
            "select metadata from integration.listen_history where track_key = %s order by id", (NEW,)).fetchall()]
        waiting = [row["payload"] for row in connection.execute(
            "select payload from integration.pending_scrobbles where track_key = %s", (NEW,)).fetchall()]
    moved = {**item, "path": NEW, "track_ref": NEW}
    assert plays == [{"source_payload": moved, "kept": 1}, {"source_payload": other, "kept": 1}]
    assert waiting == [moved]


def test_live_an_update_of_another_column_carries_nothing(album_identity_lineage_inventory):
    fixture = album_identity_lineage_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        track_id = _track(connection, fixture, OLD)
        _store_by_key(connection, fixture, _account(connection), OLD)
        connection.execute("update library.local_tracks set title = 'Low Tide (Live)' where id = %s", (track_id,))
        connection.commit()
        kept = _held_by(connection, OLD)
    assert [row["track_id"] for row in kept["preference"]] == [None], "untouched, not even its track id filled"


def test_live_an_older_orphan_row_on_the_new_key_is_kept_aside_and_logged(album_identity_lineage_inventory):
    fixture = album_identity_lineage_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        account = _account(connection)
        track_id = _track(connection, fixture, OLD)
        _store_by_key(connection, fixture, account, OLD)
        # An orphan of the new path from before: another rating, the same Last.fm love.
        orphan = connection.execute("""insert into app.track_preferences (account_id, library_id, track_key, rating)
                                       values (%s, %s, %s, 3) returning id""",
                                    (account, fixture.library_id, NEW)).fetchone()["id"]
        connection.execute("""insert into integration.lastfm_loved_tracks (account_id, library_id, track_key)
                              values (%s, %s, %s)""", (account, fixture.library_id, NEW))
        logged_before = connection.execute("select count(*) as count from ops.log_history_events").fetchone()["count"]
        connection.execute("update library.local_tracks set track_key = %s where id = %s", (NEW, track_id))
        connection.commit()
        shown = _held_by(connection, NEW)
        aside = connection.execute("select rating, track_key from app.track_preferences where id = %s",
                                   (orphan,)).fetchone()
        loves_aside = connection.execute(
            "select count(*) as count from integration.lastfm_loved_tracks where track_key like 'superseded:%%'"
        ).fetchone()["count"]
        logged = connection.execute(
            """select payload from ops.log_history_events where library_id = %s order by revision""",
            (fixture.library_id,)).fetchall()[logged_before:]
    assert [(row["rating"], row["track_id"]) for row in shown["preference"]] == [(4, track_id)], "the shown row"
    assert aside["rating"] == 3 and aside["track_key"] == f"superseded:{orphan}:{NEW}"
    assert loves_aside == 1
    # One entry: the differing rating; the equal Last.fm love moves aside without one.
    assert [entry["payload"]["event_type"] for entry in logged] == ["track_copy_superseded"]
    message = logged[0]["payload"]["message"]
    assert "older rating 3" in message and '"Low Tide"' in message
    assert "Vellum Harbor" not in message, "the song by its title, never its path"


def test_live_a_row_of_another_library_on_the_new_key_is_left_alone_and_the_move_still_commits(
        album_identity_lineage_inventory):
    fixture = album_identity_lineage_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        account = _account(connection)
        track_id = _track(connection, fixture, OLD)
        _store_by_key(connection, fixture, account, OLD)
        other_library = connection.execute(
            """insert into library.libraries (owner_account_id, name, library_kind)
               values (%s, 'Second Shelf', 'local') returning id""", (account,)).fetchone()["id"]
        # The same account's rating and love of a song at the same path in its other library.
        other = connection.execute("""insert into app.track_preferences (account_id, library_id, track_key, rating)
                                      values (%s, %s, %s, 2) returning id""",
                                   (account, other_library, NEW)).fetchone()["id"]
        connection.execute("""insert into integration.lastfm_loved_tracks (account_id, library_id, track_key)
                              values (%s, %s, %s)""", (account, other_library, NEW))
        logged_before = connection.execute("select count(*) as count from ops.log_history_events").fetchone()["count"]
        connection.execute("update library.local_tracks set track_key = %s where id = %s", (NEW, track_id))
        connection.commit()
        others = connection.execute("select id, library_id, rating, track_key from app.track_preferences"
                                    " where track_key = %s", (NEW,)).fetchall()
        stays = connection.execute("select rating, track_id from app.track_preferences where track_key = %s",
                                   (OLD,)).fetchall()
        loves = connection.execute("select library_id, track_key, track_id from integration.lastfm_loved_tracks"
                                   " order by library_id").fetchall()
        moved = _held_by(connection, NEW)
        logged = connection.execute(
            """select payload from ops.log_history_events where library_id = %s order by revision""",
            (fixture.library_id,)).fetchall()[logged_before:]
    assert [(row["id"], row["library_id"], row["rating"]) for row in others] == [(other, other_library, 2)], \
        "the other library's row is untouched"
    assert [(row["rating"], row["track_id"]) for row in stays] == [(4, track_id)], "ours stays, linked by id"
    assert [(row["library_id"], row["track_key"], row["track_id"]) for row in loves] == [
        (fixture.library_id, OLD, track_id), (other_library, NEW, None)]
    assert (moved["plays"], moved["scrobbles"], len(moved["override"])) == (3, 1, 1), "the rest moved"
    assert [entry["payload"]["message"] for entry in logged] == [
        'The rating of "Low Tide" stays on its old path: another library of the account has a song at the new one.',
        'The Last.fm love of "Low Tide" stays on its old path: another library of the account has a song at the'
        ' new one.']


def test_live_a_folder_move_of_1000_tracks_carries_their_keys_in_bounded_work(album_identity_lineage_inventory, capsys):
    from music_app.services.moved_track_files import repoint_track_files

    fixture = album_identity_lineage_inventory
    count = 1000
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        account = _account(connection)
        for index in range(count):
            path = f"C:\\Music\\Vellum Harbor\\{index:04d}.flac"
            _track(connection, fixture, path)
            connection.execute("""insert into app.track_preferences (account_id, library_id, track_key, rating)
                                  values (%s, %s, %s, 5)""", (account, fixture.library_id, path))
        connection.commit()
        moves = [{"old_path": f"C:\\Music\\Vellum Harbor\\{index:04d}.flac",
                  "new_path": f"C:\\Music\\Vellum Harbor (2019)\\{index:04d}.flac"} for index in range(count)]
        copies = """select coalesce(sum(seq_tup_read), 0)::bigint as seq, coalesce(sum(idx_tup_fetch), 0)::bigint as idx
                    from pg_stat_xact_user_tables
                    where relname in ('track_preferences', 'lastfm_loved_tracks', 'listen_history',
                                      'pending_scrobbles', 'exception_overrides', 'exception_override_intents')"""
        before = connection.execute(copies).fetchone()
        started = time.perf_counter()
        assert repoint_track_files(connection, moves) == count
        elapsed = time.perf_counter() - started
        after = connection.execute(copies).fetchone()
        connection.commit()
        carried = connection.execute(
            "select count(*) as count from app.track_preferences where track_key like '%%(2019)%%' and rating = 5"
        ).fetchone()["count"]
    with capsys.disabled():
        print(f"\n1000-track folder move with key copies: {round(elapsed * 1000)} ms, "
              f"copy-table rows read by index {after['idx'] - before['idx']}, by scan {after['seq'] - before['seq']}")
    assert carried == count
    # A scan of the 1,000 preference rows per moved track would read a million; by key it is a few per track.
    assert after["seq"] - before["seq"] < 10 * count, "every copy table reached by its key index"
