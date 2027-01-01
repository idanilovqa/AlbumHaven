"""An album with tracks whose recording is unclear is labelled "MBID: Recordings unclear" in the persisted
Problematic Files index (real Postgres), with each track and why; a stored track identity that becomes, changes or
stops being such a case marks its album, and one stored again unchanged marks nothing (0564)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services import musicbrainz_problem_labels as labels
from tests.e2e.support import isolatedPostgres
from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    _album,
    _by_name,
    _clear_marks,
    _marked,
    _page,
    _sql,
    labelled_library,
    watcher_repair_inventory,
)

_STORE = ("insert into library.local_track_identities (track_id, library_id, state, reason, matcher_version,"
          " observed_at) select tracks.id, tracks.library_id, 'unresolved', %(reason)s, 1, now()"
          " from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id"
          " where albums.library_id = %(library_id)s and albums.album_key = %(album_key)s"
          " on conflict (track_id) do update set reason = excluded.reason, observed_at = excluded.observed_at")


def test_live_tracks_with_an_unclear_recording_label_their_album_and_only_a_change_marks_it(labelled_library):
    fixture = labelled_library
    album = _album(fixture, "Plain Album")
    _clear_marks(fixture)
    _sql(fixture, _STORE, {**album, "reason": "album_undecided"})
    assert not _marked(fixture, album), "an undecided album is no unclear recording"
    _sql(fixture, _STORE, {**album, "reason": "length_conflict"})
    assert _marked(fixture, album)

    found = _by_name(_page(fixture))["Plain Album"]
    assert labels.UNCLEAR_RECORDINGS_LABEL in found["problem_reasons"]
    tracks = found["musicbrainz_unclear_recordings"]["tracks"]
    assert tracks and {track["reason"] for track in tracks} == {"length_conflict"} and all(
        track["track_id"] and track["title"] for track in tracks)
    assert "musicbrainz_unclear_recordings" not in _by_name(_page(fixture, owner=False)).get("Plain Album", {})

    # 0567 and 0568: another artist at the place is such a case too.
    _clear_marks(fixture)
    _sql(fixture, _STORE, {**album, "reason": "credit_conflict"})
    assert _marked(fixture, album)
    assert {track["reason"] for track in _by_name(_page(fixture))["Plain Album"]["musicbrainz_unclear_recordings"][
        "tracks"]} == {"credit_conflict"}
    _sql(fixture, _STORE, {**album, "reason": "length_conflict"})

    _clear_marks(fixture)
    _sql(fixture, _STORE, {**album, "reason": "length_conflict"})
    assert not _marked(fixture, album), "the same result stored again marks nothing"
    _sql(fixture, "delete from library.local_track_identities identity using library.local_tracks tracks,"
                  " library.local_albums albums where tracks.id = identity.track_id and albums.id = tracks.album_id"
                  " and albums.album_key = %(album_key)s", album)
    assert _marked(fixture, album)
    assert labels.UNCLEAR_RECORDINGS_LABEL not in _by_name(_page(fixture)).get("Plain Album", {}).get(
        "problem_reasons", [])


# Plans the statement %s inside a trigger, where the changed rows can be read, and keeps the plan for the session.
_PLAN_IN_A_TRIGGER = """
    create function library.plan_of_changed_rows() returns trigger language plpgsql set search_path = pg_catalog as $plan$
    declare
      plan json;
    begin
      execute 'explain (format json) ' || %s into plan;
      perform set_config('album_haven_test.plan', plan::text, false);
      return null;
    end $plan$;
    create trigger plan_of_changed_rows after update on library.local_track_identities
      referencing old table as old_rows new table as new_rows
      for each statement execute function library.plan_of_changed_rows();
"""


def _rows_joined_by(node):
    """How the plan joins the old rows with the new ones, and how often changed rows are read below ``node``. A plan
    does not name the changed rows it reads: the statement reads the old ones once and the new ones once."""
    read, joins = int(node["Node Type"] == "Named Tuplestore Scan"), []
    for child in node.get("Plans", []):
        below, found = _rows_joined_by(child)
        read, joins = read + below, joins + found
    if read == 2 and not joins and "Join Type" in node:
        joins = [(node["Node Type"], node["Join Type"])]
    return read, joins


def _join_after_one_changed_row(connection, track_id):
    """The join that a session keeps for the trigger's update statement after an update of one row."""
    definition = connection.execute("select pg_get_functiondef('library.mark_unclear_recording_albums()'"
                                    "::regprocedure) as text").fetchone()["text"]
    statement = definition.rsplit("for selected in", 1)[1].split("loop perform", 1)[0]
    with connection.transaction(force_rollback=True):
        connection.execute(_PLAN_IN_A_TRIGGER.replace("%s", f"$statement${statement}$statement$"))
        connection.execute("update library.local_track_identities set reason = 'title_conflict' where track_id = %s",
                           (track_id,))
        plan = json.loads(connection.execute("select current_setting('album_haven_test.plan') as plan").fetchone()["plan"])
    return _rows_joined_by(plan[0]["Plan"])


def test_changed_rows_are_matched_once_whatever_the_session_updated_first(labelled_library):
    """0576: a session keeps the plan of its first update, so the one made for a single row has to suit any number."""
    fixture = labelled_library
    album = _album(fixture, "Plain Album")
    _sql(fixture, _STORE, {**album, "reason": "length_conflict"})
    [before] = (Path(__file__).resolve().parents[2] / "migrations" / "postgres").glob("0568_*.sql")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        track_id = connection.execute("select min(track_id) as id from library.local_track_identities").fetchone()["id"]
        read, [(_node, join_type)] = _join_after_one_changed_row(connection, track_id)
        assert (read, join_type) == (2, "Full")
        # The function before it compared each old row with each new one.
        connection.execute(before.read_text(encoding="utf-8"))
        assert _join_after_one_changed_row(connection, track_id) == (2, [("Nested Loop", "Inner")])
        connection.rollback()

        # The same session, one row and then all of them: the album is marked each time.
        change = "update library.local_track_identities set reason = %s where track_id = any(%s)"
        tracks = [row["track_id"] for row in connection.execute("select track_id from library.local_track_identities")]
        for reason, changed in (("title_conflict", [track_id]), ("credit_conflict", tracks)):
            _clear_marks(fixture)
            connection.execute(change, (reason, changed))
            connection.commit()
            assert _marked(fixture, album)


_RECORDING = "0000000a-0000-4000-8000-00000000000%d"
_RELEASE = "0000000b-0000-4000-8000-000000000001"


@pytest.mark.parametrize(("titles", "lengths", "finding", "proposed"), [
    # The lengths agree in place and the titles differ: the titles are proposed.
    (("Other Light", "Second Light"), (60, 121), "rename", [
        {"field": "title", "old": "First Light", "new": "Other Light"}, None]),
    # Each length is the other place's: the places are proposed.
    (("First Light", "Second Light"), (120, 60), "reorder", [
        {"field": "position", "old": 1, "new": 2}, {"field": "position", "old": 2, "new": 1}]),
    # One agrees in place and one fits nowhere: nothing is proposed.
    (("Other Light", "Second Light"), (60, 300), None, [None, None]),
])
def test_live_unclear_tracks_are_compared_with_their_places_on_the_release(labelled_library, titles, lengths, finding, proposed):
    fixture = labelled_library
    fixture.seed(*({**fixture.entry(f"Owner/Two Lights/{title}.flac", album="Two Lights"), "track_number": number,
                    "duration_seconds": number * 60} for number, title in enumerate(("First Light", "Second Light"), start=1)))
    album = _album(fixture, "Two Lights")
    for number, (title, seconds) in enumerate(zip(titles, lengths), start=1):
        row = {"mbid": _RECORDING % number, "release": _RELEASE, "number": number, "title": title, "length": seconds * 1000}
        _sql(fixture, "insert into integration.musicbrainz_recordings (mbid, title, title_key, length_ms, refreshed_at)"
                      " values (%(mbid)s, %(title)s, lower(%(title)s), %(length)s, now())", row)
        _sql(fixture, "insert into integration.musicbrainz_release_recordings (release_mbid, medium_position,"
                      " track_position, recording_mbid, title, length_ms)"
                      " values (%(release)s, 1, %(number)s, %(mbid)s, %(title)s, %(length)s)", row)
    _sql(fixture, _STORE.replace("(track_id, library_id, state,", "(track_id, library_id, release_mbid, state,").replace(
        "tracks.library_id, 'unresolved'", "tracks.library_id, %(release)s::uuid, 'unresolved'"),
        {**album, "reason": "title_conflict", "release": _RELEASE})

    shown = _by_name(_page(fixture))["Two Lights"]["musicbrainz_unclear_recordings"]
    assert shown["finding"] == finding
    assert [track.get("proposed") for track in shown["tracks"]] == proposed
    assert [(track["title"], track["seconds"], track["release_title"], track["release_seconds"]) for track in shown["tracks"]] == [
        ("First Light", 60, titles[0], lengths[0]), ("Second Light", 120, titles[1], lengths[1])]
    assert {(track["artist"], track["release_artist"]) for track in shown["tracks"]} == {(None, None)}

    # Where it is the artist that differs, both are named.
    _sql(fixture, "update integration.musicbrainz_recordings set artist_credit = 'Amberline' where mbid::text like %(like)s",
         {"like": "0000000a-%"})
    _sql(fixture, "update library.local_tracks tracks set metadata = tracks.metadata || '{\"artist\": \"Paper Kites Club\"}'"
                  " from library.local_albums albums where albums.id = tracks.album_id and albums.library_id = %(library_id)s"
                  " and albums.album_key = %(album_key)s", album)
    _sql(fixture, _STORE, {**album, "reason": "credit_conflict"})
    shown = _by_name(_page(fixture))["Two Lights"]["musicbrainz_unclear_recordings"]
    assert {(track["artist"], track["release_artist"]) for track in shown["tracks"]} == {("Paper Kites Club", "Amberline")}
