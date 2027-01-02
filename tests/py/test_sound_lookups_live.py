"""The look-ups by sound on real isolated PostgreSQL (0955): which loose tracks and albums become due, each once, and
what a suggestion stores beside the matching by names. Names invented."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from music_app.services.musicbrainz_loose_tracks import LOOSE_TRACK_MATCHER_VERSION as CURRENT
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _seed

LATER = NOW + timedelta(hours=1)
LEASE = timedelta(minutes=10)


def _store(fixture):
    from music_app.services.sound_lookups_postgres import SoundLookups

    return SoundLookups(fixture.config, connect=isolatedPostgres._connect)


def _run(fixture, sql, params=()):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        cursor = connection.execute(sql, params)
        rows = cursor.fetchall() if cursor.description else []
        connection.commit()
    return rows


def _loose(fixture, *states):
    """Loose tracks with a match of each state: (state, reason, matcher version)."""
    tracks = _seed(fixture, *("review" for _ in states))
    _run(fixture, "delete from library.local_track_musicbrainz_corrections")
    for track, (state, reason, version) in zip(tracks, states, strict=True):
        _run(fixture, "update library.local_track_musicbrainz_matches set state = %s, reason = %s, matcher_version = %s"
                      " where track_id = %s", (state, reason, version, track))
        _run(fixture, "update library.local_track_files set metadata = jsonb_set(coalesce(metadata, '{}'::jsonb),"
                      " '{scan_cache}', '{\"file_entry\": {\"local_album_membership_problem\": \"Loose\"}}'::jsonb)"
                      " where track_id = %s", (track,))
    return tracks


def _due(fixture):
    return [row["track_id"] for row in _run(fixture, "select track_id from library.sound_lookups order by track_id")]


def _changes(fixture, track):
    return {row["field"]: (row["proposed_value"], row["found_by"], row["decision"]) for row in _run(
        fixture, "select field, proposed_value, found_by, decision from library.local_track_musicbrainz_corrections"
                 " where track_id = %s", (track,))}


def _change(field, proposed, current=""):
    return {"field": field, "current_value": current, "proposed_value": proposed, "state": "review"}


def test_live_only_songs_without_a_certain_match_become_due_and_each_match_is_read_once(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    tracks = _loose(fixture, ("none", "no_certain_song", CURRENT), ("review", "matched", CURRENT),
                    ("certain", "matched", CURRENT), ("none", "set_apart", CURRENT),
                    ("review", "original_matched", CURRENT), ("none", "no_certain_song", CURRENT - 1))
    store = _store(fixture)
    assert store.find_due(now=LATER) == 6
    assert _due(fixture) == tracks[:2]
    assert store.find_due(now=LATER) == 0  # The cursor stands behind the last match.
    _run(fixture, "update library.local_track_musicbrainz_matches set matcher_version = %s, observed_at = %s"
                  " where track_id = %s", (CURRENT, LATER, tracks[5]))
    assert store.find_due(now=LATER + LEASE) == 1  # Compared again.
    assert _due(fixture) == [tracks[0], tracks[1], tracks[5]]


def test_live_a_suggestion_waits_beside_the_names_own_change_and_goes_with_a_certain_match(watcher_repair_inventory):  # noqa: F811
    fixture = watcher_repair_inventory
    [track] = _loose(fixture, ("review", "matched", CURRENT))
    _run(fixture, "insert into library.local_track_musicbrainz_corrections (library_id, track_id, field, state,"
                  " current_value, proposed_value, sort_title) select library_id, id, 'title', 'review', 'a', 'By name', 'x'"
                  " from library.local_tracks where id = %s", (track,))
    store = _store(fixture)
    store.find_due(now=LATER)
    lookup = store.claim(now=LATER, lease=LEASE)
    assert lookup["track_id"] == track and store.claim(now=LATER, lease=LEASE) is None  # Held.
    found = store.load(lookup)
    [song] = found["songs"]
    file = {"file_size_bytes": 5, "modified_at_ns": 7}
    store.store_sound(lookup, song, file, fingerprint="AQAA", answer="named", recordings=[{"id": "r"}], now=LATER)
    store.finish(lookup, {"result": "suggested"}, due_at=LATER + timedelta(days=30), now=LATER, track=found,
                 changes=[_change("title", "By sound"), _change("artist", "Mirefold")])
    assert _changes(fixture, track) == {"title": ("By name", "names", None), "artist": ("Mirefold", "sound", None)}
    [song] = store.load(lookup)["songs"]
    assert (song["answer"], song["fingerprint"], song["recordings"]) == ("named", "AQAA", [{"id": "r"}])
    assert store.claim(now=LATER + timedelta(days=29), lease=LEASE) is None

    _run(fixture, "update library.local_track_musicbrainz_matches set state = 'certain' where track_id = %s", (track,))
    assert store.load(lookup) is None
    store.drop(lookup)
    assert _changes(fixture, track) == {"title": ("By name", "names", None)} and _due(fixture) == []


@pytest.mark.parametrize("before", [None, "review"])
def test_live_a_change_of_capitals_found_by_sound_is_applied_and_stays_undone_once_undone(
        watcher_repair_inventory, before):  # noqa: F811
    """Listed among the applied ones, with its Undo and no Approve, also where it was stored waiting before."""
    fixture = watcher_repair_inventory
    [track] = _loose(fixture, ("none", "no_certain_song", CURRENT))
    store = _store(fixture)
    store.find_due(now=LATER)
    lookup = store.claim(now=LATER, lease=LEASE)

    def found(state, now):
        store.finish(lookup, {"result": "suggested"}, due_at=now, now=now, track=store.load(lookup), changes=[
            {**_change("title", "Lantern Tide", "lantern tide"), "state": state}, _change("artist", "Mirefold")])

    def stored():
        return {row["field"]: (row["state"], row["queue_section"], row["leaves"], row["decision"]) for row in _run(
            fixture, "select field, state, queue_section, leaves_at < 'infinity' as leaves, decision"
                     " from library.local_track_musicbrainz_corrections where track_id = %s", (track,))}

    if before:
        found(before, LATER)
        assert stored()["title"] == ("review", "review", False, None)
    found("certain", LATER)
    applied = {"title": ("certain", "applied", True, None), "artist": ("review", "review", False, None)}
    assert stored() == applied
    found("certain", LATER + LEASE)
    assert stored() == applied  # Found again: nothing changes.

    _run(fixture, "update library.local_track_musicbrainz_corrections set decision = 'undone', decided_at = %s"
                  " where track_id = %s and field = 'title'", (LATER + LEASE, track))
    undone = stored()["title"]
    found("certain", LATER + 2 * LEASE)
    assert stored()["title"] == undone and undone[3] == "undone"


@pytest.mark.parametrize("state, kept", [("none", True), ("certain", False)])
def test_live_the_names_asked_again_keep_a_suggestion_by_sound_until_they_are_certain(
        watcher_repair_inventory, state, kept):  # noqa: F811
    from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

    fixture = watcher_repair_inventory
    [track] = _loose(fixture, ("none", "no_certain_song", CURRENT))
    store = _store(fixture)
    store.find_due(now=LATER)
    lookup = store.claim(now=LATER, lease=LEASE)
    store.finish(lookup, {"result": "suggested"}, due_at=LATER, now=LATER, track=store.load(lookup),
                 changes=[_change("artist", "Mirefold")])
    LooseTrackJobs(fixture.config, connect=isolatedPostgres._connect).store(
        {"library_id": lookup["library_id"], "track_id": track, "title": "x", "artist": "", "album": "", "year": "",
         "duration_seconds": 200}, {"state": state}, [], reason="no_certain_song", observed_at=LATER)
    assert bool(_changes(fixture, track)) is kept


def test_live_albums_are_read_batch_by_batch_and_again_only_after_a_pause(watcher_repair_inventory, monkeypatch):  # noqa: F811
    from music_app.services import sound_lookups_postgres as module

    fixture = watcher_repair_inventory
    _seed(fixture, "certain")
    _run(fixture, "delete from library.local_track_musicbrainz_matches")
    _run(fixture, "insert into library.local_albums (library_id, album_key, title)"
                  " select libraries.id, 'sound-' || lpad(number::text, 2, '0'), 'Album ' || number"
                  " from (select library_id as id from library.local_tracks limit 1) libraries, generate_series(1, 5) number")
    _run(fixture, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
                  " matcher_version, observed_at) select library_id, album_key, 'unresolved',"
                  " case album_key when 'sound-03' then 'budget_exhausted' else 'no_title_match' end, 1, %s"
                  " from library.local_albums where album_key like 'sound-%%'", (NOW,))
    monkeypatch.setattr(module, "_FIND_ALBUMS_SQL", module._FIND_ALBUMS_SQL.replace(str(module._BATCH), "2"))
    store = _store(fixture)
    assert [store.find_due(now=LATER) for _ in range(4)] == [2, 2, 1, 0]
    assert [row["album_key"] for row in _run(fixture, "select album_key from library.sound_lookups order by 1")] == [
        "sound-01", "sound-02", "sound-04", "sound-05"]
    assert store.find_due(now=LATER + timedelta(hours=7)) == 2

    lookup = store.claim(now=LATER, lease=LEASE)
    found = store.load(lookup)
    assert found["discogs_waits"] and found["songs"] == []
    store.finish(lookup, {"result": "suggested", "release_group_mbid": "33333333-3333-4333-8333-333333333333",
                          "release_group_title": "Harbour Glass", "songs": 4, "asked": 3, "agreeing": 2},
                 due_at=LATER, now=LATER)
    # The album waits in the Edits Queue for a decision, needs no tag corrected, and is saved once approved.
    from music_app.services.musicbrainz_corrections_postgres import (
        _STORE_ROWS_SQL, MusicBrainzCorrectionsPostgresRepository)

    marked = [row["album_key"] for row in _run(fixture, "select albums.album_key from library.local_albums albums join"
              " library.musicbrainz_correction_refresh_marks marks on marks.album_id = albums.id")]
    assert lookup["album_key"] in marked
    _run(fixture, "insert into library.local_tracks (library_id, album_id, track_key, title, duration_seconds) select"
                  " library_id, id, 'sound-song', 'Song', 200 from library.local_albums where album_key = %s",
         (lookup["album_key"],))
    corrections = MusicBrainzCorrectionsPostgresRepository(fixture.config, connect=isolatedPostgres._connect)
    corrections.refresh(album_ids=[row["id"] for row in _run(
        fixture, "select id from library.local_albums where album_key = %s", (lookup["album_key"],))])
    [row] = _run(fixture, "select kind, field, mode, proposed_value, shown_only from"
                          " library.local_album_musicbrainz_correction_rows where album_key = %s", (lookup["album_key"],))
    assert tuple(row.values()) == ("sound_release", "release", "review", "33333333-3333-4333-8333-333333333333", True)
    [counts] = _run(fixture, "select correction_count, review_count from library.local_album_musicbrainz_corrections"
                             " where album_key = %s", (lookup["album_key"],))
    assert tuple(counts.values()) == (0, 0)
    assert [(row["section"], row["grouping"]) for row in _run(
        fixture, "select section, grouping from library.local_album_musicbrainz_correction_groups where album_key = %s"
                 " order by section", (lookup["album_key"],))] == [
                     # The queue's section it is listed in, and its state for the filter.
                     ("review", "sound_release"), ("state_pending", "sound_release")]
    assert store.claim_approved(now=LATER, lease=LEASE) is None
    _run(fixture, "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
                  " disc_number, track_number, current_value, proposed_value, decision, decided_at) select library_id,"
                  " album_key, field, disc_number, track_number, current_value, proposed_value, 'approved', %s from"
                  " library.local_album_musicbrainz_correction_rows where album_key = %s", (LATER, lookup["album_key"]))
    approved = store.claim_approved(now=LATER, lease=LEASE)
    assert (approved["id"], approved["release_group_mbid"]) == (lookup["id"], "33333333-3333-4333-8333-333333333333")
    assert store.claim_approved(now=LATER, lease=LEASE) is None
    [stored] = _run(fixture, "select result, songs, asked, agreeing from library.sound_lookups where id = %s",
                    (lookup["id"],))
    assert tuple(stored.values()) == ("suggested", 4, 3, 2)

    # Open pages are told of the album when its approved release is taken to be saved, when it is not saved after
    # all, and once its row left the queue; of nothing while the row stands.
    def told():
        return [row["refs"] for row in _run(fixture, "select refs from library.change_events"
                                                     " where 'sound_releases' = any(kinds) order by revision")]

    [album] = _run(fixture, "select id, library_id from library.local_albums where album_key = %s", (lookup["album_key"],))
    corrections.refresh(album_ids=[album["id"]])
    kept = {"rows": json.dumps(_run(fixture, "select library_id, album_key, field, disc_number, track_number, current_value,"
                                             " proposed_value, kind, mode, shown_only from"
                                             " library.local_album_musicbrainz_correction_rows where album_key = %s",
                                    (lookup["album_key"],))),
            "now": LATER, "library_ids": [album["library_id"]], "album_keys": [lookup["album_key"]],
            "sound_albums": [lookup["album_key"]]}
    _run(fixture, _STORE_ROWS_SQL, kept)
    saving = {"sound_release_saving_album_keys": [lookup["album_key"]]}
    assert told() == [saving]
    store.hold(approved, LATER)
    held = {"sound_release_held_album_keys": [lookup["album_key"]]}
    assert told() == [saving, held]
    named = {"sound_release_album_keys": [lookup["album_key"]]}
    _run(fixture, _STORE_ROWS_SQL, {**kept, "rows": "[]", "sound_albums": []})
    assert told() == [saving, held, named]
    _run(fixture, _STORE_ROWS_SQL, kept)
    store.drop(lookup)
    corrections.refresh(album_ids=[album["id"]])
    assert told() == [saving, held, named, named]


def _approved_read(fixture):
    """The rows, blocks and milliseconds of one look for an approved release."""
    from music_app.services.sound_lookups_postgres import _CLAIM_APPROVED_SQL

    def nodes(node):
        yield node
        for child in node.get("Plans", ()):
            yield from nodes(child)

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("analyze library.sound_lookups")
        document = next(iter(connection.execute(
            "explain (analyze, buffers, format json) " + _CLAIM_APPROVED_SQL,
            {"now": LATER, "leased_until": LATER + LEASE}).fetchone().values()))
        connection.rollback()
    [answer] = json.loads(document) if isinstance(document, str) else document
    read = sum((node["Actual Rows"] + node.get("Rows Removed by Filter", 0)) * node["Actual Loops"]
               for node in nodes(answer["Plan"]) if node.get("Relation Name") == "sound_lookups"
               and node["Node Type"] != "ModifyTable")
    return read, answer["Plan"]["Shared Hit Blocks"] + answer["Plan"]["Shared Read Blocks"], answer["Execution Time"]


def test_live_looking_for_an_approval_reads_nothing_while_suggestions_wait(
        watcher_repair_inventory, record_property):  # noqa: F811
    fixture = watcher_repair_inventory
    _seed(fixture, "certain")
    group = "33333333-3333-4333-8333-333333333333"
    for total in (20, 2000):
        _run(fixture, "with added as (insert into library.local_albums (library_id, album_key, title)"
                      " select libraries.id, 'open-' || number, 'Album ' || number"
                      " from (select library_id as id from library.local_tracks limit 1) libraries,"
                      " generate_series(1, %s) number on conflict do nothing returning library_id, album_key)"
                      " insert into library.sound_lookups (library_id, album_key, result, release_group_mbid, due_at)"
                      " select library_id, album_key, 'suggested', %s, %s from added", (total, group, LATER))
        read, blocks, milliseconds = _approved_read(fixture)
        record_property(f"open_{total}", f"rows {read}, blocks {blocks}, {milliseconds} ms")
        # A table of one page may be read for its first row; a longer one is not.
        assert read <= (1 if total == 20 else 0)
    decide = ("insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
              " current_value, proposed_value, decision, decided_at) select library_id, album_key, 'release', '',"
              " %s, %s, %s from library.sound_lookups where album_key = 'open-7'"
              " on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)"
              " do update set decision = excluded.decision, decided_at = excluded.decided_at")
    store = _store(fixture)
    _run(fixture, decide, (group, "approved", LATER))
    read, blocks, milliseconds = _approved_read(fixture)
    record_property("one_approved", f"rows {read}, blocks {blocks}, {milliseconds} ms")
    _run(fixture, decide, (group, "undone", LATER))
    assert store.claim_approved(now=LATER, lease=LEASE) is None and _approved_read(fixture)[0] == 0
    # An approval taken back in the Edits Queue is a deleted decision: nothing waits, nothing is read.
    _run(fixture, decide, (group, "approved", LATER))
    _run(fixture, "delete from library.local_album_musicbrainz_correction_decisions where album_key = 'open-7'")
    assert store.claim_approved(now=LATER, lease=LEASE) is None and _approved_read(fixture)[0] == 0
    _run(fixture, decide, (group, "approved", LATER))
    approved = store.claim_approved(now=LATER, lease=LEASE)
    assert approved["album_key"] == "open-7"
    # Found again a month later, it is still approved; another release group is not.
    for found, waits in ((group, True), ("44444444-4444-4444-8444-444444444444", False)):
        store.finish(approved, {"result": "suggested", "release_group_mbid": found, "release_group_title": "Harbour Glass"},
                     due_at=LATER, now=LATER)
        assert (store.claim_approved(now=LATER, lease=LEASE) is not None) is waits
    # Nothing found: the release group, its title and the approval go.
    store.finish(approved, {"result": "not_found"}, due_at=LATER, now=LATER)
    [stored] = _run(fixture, "select result, release_group_mbid, release_group_title, approved_at, leased_until"
                             " from library.sound_lookups where album_key = 'open-7'")
    assert tuple(stored.values()) == ("not_found", None, None, None, None)
