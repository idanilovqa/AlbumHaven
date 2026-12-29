"""The loose tracks' changes by their stored key (0961) on real isolated PostgreSQL: what each key means, the pages in
their order, and the writes of many changes, which tell the totals once and lock in one order. Names invented."""
from __future__ import annotations

import itertools
import threading

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_loose_state_totals_live import _CHANGES, _agree, _ledger_rows
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _also, _edits, _picked
from tests.py.test_musicbrainz_loose_tracks_live import _run, _seeded

# What a change's own columns mean for the filter, written out apart from the key.
_MEANING = """case
  when decision = 'undone' then case when leaves_at = '-infinity' then 'state_gone' else 'state_undone' end
  when written_at is not null then case when leaves_at = '-infinity' then 'state_gone' else 'state_written' end
  when decision is null and state = 'review' then case when leaves_at = '-infinity' then 'state_gone' else 'state_pending' end
  else 'state_' || case when leaves_at = '-infinity' then 'left_' else '' end
    || case when write_failed_at is not null then 'failed_' else '' end
    || case when decision is null then 'applied' when state = 'certain' then 'chosen' else 'approved' end end"""


def _in_every_state(fixture, copies=1):
    """``copies`` changes in each of the 48 states a row can hold, each on a track of its own; the track ids."""
    every = list(itertools.product(("certain", "review"), (None, "approved", "undone"), (None, NOW), (None, NOW),
                                   ("infinity", "-infinity"))) * copies
    tracks = _seeded(fixture, *["review"] * len(every))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for track, (state, decision, written, failed, leaves) in zip(tracks, every, strict=True):
            connection.execute(
                f"update {_CHANGES} set state = %s, decision = %s, written_at = %s, write_failed_at = %s,"
                " leaves_at = %s::timestamptz where track_id = %s", (state, decision, written, failed, leaves, track))
        connection.commit()
    return tracks


def test_live_a_key_names_the_state_its_columns_mean_in_the_database_and_in_the_app(watcher_repair_inventory):
    from music_app.services.edits_queue_states import SECTION_OF
    from music_app.services.loose_track_states import STATE_OF_KEY

    fixture = watcher_repair_inventory
    _in_every_state(fixture)
    rows = _run(fixture, f"select state_key, library.loose_track_state(state_key) as told, {_MEANING} as meant,"
                         f" queue_section from {_CHANGES}")
    assert {row["state_key"] for row in rows} == set(STATE_OF_KEY) and len(rows) == 48
    for row in rows:
        assert row["told"] == row["meant"] == (STATE_OF_KEY[row["state_key"]] or "state_gone"), row
        if row["told"] in SECTION_OF:
            assert SECTION_OF[row["told"]] == row["queue_section"], row
    _agree(fixture, "every state")


@pytest.mark.parametrize("size", (1, 3, 7))
def test_live_consecutive_pages_hold_every_listed_change_in_the_queues_order(watcher_repair_inventory, size):
    """Read a page after another to the end, unsorted: the order one read of the whole section has, also where a page
    ends between tracks of one artist and title that stand in several states."""
    from music_app.services.edits_queue_flat_pages import _LOOSE_SQL
    from music_app.services.musicbrainz_loose_track_edits_postgres import loose_params

    fixture = watcher_repair_inventory
    _in_every_state(fixture, copies=2)
    # Every four tracks after another share their names: one name stands in several states, and across a page's edge.
    _run(fixture, f"update {_CHANGES} set sort_title = 'copper tide ' || track_id / 4, flat_artist = 'copper tide',"
                  " flat_title = 'song ' || track_id / 4")
    edits, listed = _edits(fixture), 0
    for section in ("review", "applied"):
        expected = [(row["sort_title"], row["track_id"]) for row in _run(
            fixture, f"select sort_title, track_id from {_CHANGES} where queue_section = %s and leaves_at > %s"
                     " order by sort_title, track_id", (section, NOW))]
        listed += len(expected)
        read, after, more = [], None, True
        while more:
            rows, more = edits.page(section=section, after=after, limit=size, now=NOW)
            assert len(rows) == size or not more
            read += [(row["sort_title"], row["track_id"]) for row in rows]
            after = read[-1]
        assert read == expected, section
    assert listed == 48

    expected = [row["track_id"] for row in _run(
        fixture, f"select track_id from {_CHANGES} where leaves_at > %s"
                 " order by flat_artist, flat_title, ('loose-track:' || track_id::text) collate \"C\"", (NOW,))]
    read, place = [], ("", "", "")
    while True:
        # The page's reader sorts these with the albums by the same place, so a page is compared by its places.
        rows = sorted(_run(fixture, _LOOSE_SQL, {
            "now": NOW, "limit": size, "after_artist": place[0], "after_title": place[1], "after_key": place[2],
            **loose_params(None)}), key=lambda row: (row["flat_artist"], row["flat_title"], f"loose-track:{row['track_id']}"))
        if not rows:
            break
        read += [row["track_id"] for row in rows]
        place = (rows[-1]["flat_artist"], rows[-1]["flat_title"], f"loose-track:{rows[-1]['track_id']}")
    assert read == expected


def _reads_of(plan, table):
    """Every node of the plan that reads the table."""
    found = [plan] if plan.get("Relation Name") == table else []
    return found + [node for part in plan.get("Plans", []) for node in _reads_of(part, table)]


def test_live_a_page_and_the_writers_list_read_each_tracks_match_by_its_key(watcher_repair_inventory):
    """However many tracks the planner expects: with nested loops priced out of the plan, a match is still read for
    its own track alone, never all of the library's."""
    from music_app.services.edits_queue_flat_pages import _LOOSE_SQL
    from music_app.services.musicbrainz_loose_track_edits_postgres import _DUE_SQL, _PAGE_SQL, loose_params

    fixture = watcher_repair_inventory
    _seeded(fixture, *["review"] * 6)
    params = {"now": NOW, "limit": 50, "section": "review", "after_title": None, "after_track": None, **loose_params(None)}
    statements = {
        "grouped page": (_PAGE_SQL, params),
        "flat page": (_LOOSE_SQL, {**params, "after_artist": "", "after_title": "", "after_key": ""}),
        "writer's list": (_DUE_SQL, {"after": 0, "limit": 50, "may_write": True, "track_ids": None, "fields": None,
                                     "put_backs_only": False})}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("set local enable_nestloop = off")
        connection.execute("set local enable_seqscan = off")
        for name, (statement, values) in statements.items():
            (answer,) = connection.execute("explain (format json) " + statement, values).fetchall()
            reads = _reads_of(next(iter(answer.values()))[0]["Plan"], "local_track_musicbrainz_matches")
            assert reads, name
            assert all("track_id =" in node.get("Index Cond", "") for node in reads), (name, reads)


def _approval(tracks):
    picked = [_picked(track) for track in tracks]
    return {"decision": "approved", "from_states": ["pending"], "account_id": None, "now": NOW,
            "track_ids": [row["track_id"] for row in picked],
            **{f"{name}s": [row[name] for row in picked] for name in ("field", "current_value", "proposed_value")}}


def test_live_only_the_statement_that_counts_itself_passes_the_trigger(watcher_repair_inventory):
    from music_app.services.loose_track_states import write_many
    from music_app.services.musicbrainz_loose_track_edits_postgres import _DECIDE_ONE_SQL, _DECIDE_PICKED_SQL

    fixture = watcher_repair_inventory
    tracks = _seeded(fixture, *["review"] * 12)
    many, later, forgotten, left_off = (tracks[at:at + 3] for at in range(0, 12, 3))

    told = _ledger_rows(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert write_many(connection, _DECIDE_PICKED_SQL, _approval(many))["written"] == 3
    assert _ledger_rows(fixture) == told + 2, "three changes: one row for the state they left, one for the new one"
    _agree(fixture, "many at once")

    # An ordinary write later in the same transaction is counted by the trigger again.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        write_many(connection, _DECIDE_PICKED_SQL, _approval(later[:2]))
        connection.execute(_DECIDE_ONE_SQL, _approval(later[2:]))
    _agree(fixture, "an ordinary decision after it")

    # The statement run without its setting counts nothing itself: the trigger does.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(_DECIDE_PICKED_SQL, _approval(forgotten)).fetchone()["written"] == 3
    _agree(fixture, "the setting forgotten")

    # An aborted transaction leaves the totals as they were, and its connection without the setting.
    before = _agree(fixture, "before the aborted one")
    connection = isolatedPostgres._connect(fixture.setup_url)
    try:
        connection.execute("select set_config('album_haven.loose_counts', 'statement', true)")
        assert connection.execute(_DECIDE_PICKED_SQL, _approval(left_off)).fetchone()["written"] == 3
        with pytest.raises(Exception, match="division by zero"):
            connection.execute("select 1 / 0")
        connection.rollback()
        assert _agree(fixture, "the aborted one") == before
        for track in left_off:
            connection.execute(_DECIDE_ONE_SQL, _approval([track]))
        connection.commit()
    finally:
        connection.close()
    after = _agree(fixture, "the connection's next transaction")
    assert after["state_approved infinity"] == 12 and "state_pending infinity" not in after


def test_live_a_save_and_a_decision_of_many_that_meet_both_end(watcher_repair_inventory):
    """The save drops the track's later field and then stores the earlier one, while the decision takes both: in one
    order for all, the decision waits for the save, and neither for the other."""
    from music_app.services import musicbrainz_loose_tracks_postgres as jobs

    fixture = watcher_repair_inventory
    (track,) = _seeded(fixture, "review")
    _run(fixture, f"delete from {_CHANGES}")
    for field in ("artist", "title"):
        _also(fixture, track, field, "review", f"old {field}", f"new {field}")
    (library,) = _run(fixture, "select library_id from library.local_tracks where id = %s", (track,))
    params = {"library_id": library["library_id"], "track_id": track, "state": "certain", "artist": "Copper Tide",
              "title": "Harbuor Glass", "album": "", "observed_at": NOW, "fields": ["artist"], "states": ["certain"],
              "current_values": ["old artist"], "proposed_values": ["another artist"]}
    decided = []
    save = isolatedPostgres._connect(fixture.setup_url)
    try:
        save.execute(jobs._DROP_CHANGES_SQL, params)
        decision = threading.Thread(target=lambda: decided.append(_edits(fixture).decide(
            decision="approved", from_states=("pending",), actor_account_id=None, now=NOW,
            picked=[{"track_id": track, "field": field, "current_value": f"old {field}", "proposed_value": f"new {field}"}
                    for field in ("title", "artist")])))
        decision.start()
        decision.join(1.0)
        assert decision.is_alive(), "the decision waits for the save"
        save.execute(jobs._STORE_CHANGES_SQL, params)
        save.commit()
        decision.join(30)
    finally:
        save.close()
    assert decided == [0], "what the save found stands: the decision's two changes are no longer there"
    assert _agree(fixture, "a save and a decision of one track")


def test_live_a_change_undone_while_approve_all_waited_for_it_stays_undone(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    first, second = _seeded(fixture, "review", "review")
    decided = []
    other = isolatedPostgres._connect(fixture.setup_url)
    try:
        other.execute(f"update {_CHANGES} set decision = 'undone', decided_at = %s where track_id = %s", (NOW, first))
        many = threading.Thread(target=lambda: decided.append(_edits(fixture).decide(
            decision="approved", from_states=("pending",), actor_account_id=None, now=NOW,
            picked=[_picked(second), _picked(first)])))
        many.start()
        many.join(1.0)
        assert many.is_alive()
        other.commit()
        many.join(30)
    finally:
        other.close()
    assert decided == [1]
    assert {row["track_id"]: row["decision"] for row in _run(fixture, f"select track_id, decision from {_CHANGES}")} == {
        first: "undone", second: "approved"}
    _agree(fixture, "one undone meanwhile")
