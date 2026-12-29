"""Evidence only, never merged: which part of 0961 a loose track's decision and save pay for. The stored state, its
indexes and its totals' trigger are taken away and put back in one database, round by round, and each operation is
timed on a kept connection; the bare table is timed twice, which shows the noise."""

from __future__ import annotations

import statistics
import time

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_loose_times_warm_live import _Kept
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _picked
from tests.py.test_musicbrainz_loose_tracks_live import DUE, _seeded, _title

CHANGES = "library.local_track_musicbrainz_corrections"
COUNTS = "library.musicbrainz_correction_state_counts"
INDEXES = ("local_track_musicbrainz_corrections_state_idx", "local_track_musicbrainz_corrections_flat_state_idx",
           "local_track_musicbrainz_corrections_leaving_idx")
ROUNDS, COUNT = 12, 40
# The stored state, which of its indexes, and how its totals follow an update.
PARTS = {
    "bare": (False, (), None),
    "column": (True, (), None),
    "column, Grouped's index": (True, INDEXES[:1], None),
    "column, indexes": (True, INDEXES, None),
    "column, trigger a row": (True, (), "row"),
    "all, trigger a row (now)": (True, INDEXES, "row"),
    "all, one insert a row": (True, INDEXES, "row once"),
    "all, trigger a statement": (True, INDEXES, "statement"),
    "bare again": (False, (), None),
}
_ONCE_A_ROW = f"""
create or replace function library.evidence_count_row() returns trigger language plpgsql security definer
set search_path = pg_catalog as $$
begin
  insert into {COUNTS} (library_id, section, grouping, leaves_at, album_count, row_count)
  values (old.library_id, old.stored_state, 'loose_track', old.leaves_at, -1, -1),
         (new.library_id, new.stored_state, 'loose_track', new.leaves_at, 1, 1);
  return null;
end; $$"""
_ONCE_A_STATEMENT = f"""
create or replace function library.evidence_count_statement() returns trigger language plpgsql security definer
set search_path = pg_catalog as $$
begin
  insert into {COUNTS} (library_id, section, grouping, leaves_at, album_count, row_count)
  select library_id, stored_state, 'loose_track', leaves_at, sum(moved), sum(moved)
  from (select library_id, stored_state, leaves_at, -1 as moved from removed
        union all select library_id, stored_state, leaves_at, 1 from added) changed
  where stored_state <> 'state_gone'
  group by library_id, stored_state, leaves_at having sum(moved) <> 0;
  return null;
end; $$"""
_WHEN = ("when (old.stored_state is distinct from new.stored_state or old.leaves_at is distinct from new.leaves_at)")


class _Table:
    """The loose changes' table with the parts of 0961 a variant names, from the database's own definitions."""

    def __init__(self, setup_url):
        self._url = setup_url
        with isolatedPostgres._connect(setup_url) as connection:
            self._expression = connection.execute(
                "select pg_get_expr(adbin, adrelid) as made from pg_attrdef join pg_attribute"
                " on attrelid = adrelid and attnum = adnum where adrelid = %s::regclass and attname = 'stored_state'",
                (CHANGES,)).fetchone()["made"]
            self._indexes = {name: connection.execute("select pg_get_indexdef(%s::regclass) as made",
                                                      (f"library.{name}",)).fetchone()["made"] for name in INDEXES}
            self._triggers = [row["made"] for row in connection.execute(
                "select pg_get_triggerdef(oid) as made from pg_trigger where tgrelid = %s::regclass and not tgisinternal"
                " and tgname like 'loose_track_correction_states_%%' and tgname not like '%%update' order by tgname",
                (CHANGES,)).fetchall()]
            assert len(self._triggers) == 2
            connection.execute(_ONCE_A_ROW)
            connection.execute(_ONCE_A_STATEMENT)

    def become(self, part, reset):
        column, indexes, counted = PARTS[part]
        with isolatedPostgres._connect(self._url) as connection:
            connection.execute(f"alter table {CHANGES} drop column if exists stored_state cascade")
            # Its statement trigger names no column, so the cascade above leaves it.
            connection.execute(f"drop trigger if exists evidence_states_update on {CHANGES}")
            connection.execute(f"drop index if exists library.{INDEXES[2]}")
            for statement, params in reset:
                connection.execute(statement, params)
            if column:
                connection.execute(f"alter table {CHANGES} add column stored_state text generated always as"
                                   f" ({self._expression}) stored")
            for name in indexes:
                connection.execute(self._indexes[name])
            if counted:
                for made in self._triggers:
                    connection.execute(made)
                changes = {"row": f"for each row {_WHEN} execute function library.count_loose_track_correction_states()",
                           "row once": f"for each row {_WHEN} execute function library.evidence_count_row()",
                           "statement": "referencing old table as removed new table as added for each statement"
                                        " execute function library.evidence_count_statement()"}[counted]
                connection.execute(f"create trigger evidence_states_update after update on {CHANGES} {changes}")
            connection.execute(f"truncate {COUNTS}")
        connection = isolatedPostgres._connect(self._url)
        try:
            connection.autocommit = True
            for table in (CHANGES, "library.local_track_musicbrainz_matches"):
                connection.execute(f"vacuum (full, analyze) {table}")
        finally:
            connection.close()


def _told(capsys, name, rounds, unit):
    lines = []
    for part in list(PARTS)[1:]:
        more = [taken[part] - taken["bare"] for taken in rounds]
        lines.append(f"[loose-parts] {name}: {part} {statistics.median(taken[part] for taken in rounds):.3f} {unit}, less bare"
                     f" {statistics.median(more):+.3f} (sizes' median {statistics.median(map(abs, more)):.3f})")
    with capsys.disabled():
        print(f"\n[loose-parts] {name}: bare {statistics.median(taken['bare'] for taken in rounds):.3f} {unit},"
              f" {len(rounds)} rounds\n" + "\n".join(lines), flush=True)


def _rounds(table, reset, timed):
    names = list(PARTS)
    taken = []
    for number in range(ROUNDS):
        at = number * 2 % len(names)
        seen = {}
        for part in names[at:] + names[:at]:
            table.become(part, reset)
            kept = _Kept()
            try:
                seen[part] = timed(kept)
            finally:
                kept.close()
        taken.append(seen)
    return taken


def _median(taken):
    return statistics.median(taken) * 1000


def test_live_what_a_loose_tracks_decision_pays_for_is_printed(watcher_repair_inventory, capsys):
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    fixture = watcher_repair_inventory
    tracks = _seeded(fixture, *["review"] * 335)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            f"insert into {CHANGES} (library_id, track_id, field, state, current_value, proposed_value, sort_title)"
            f" select titles.library_id, titles.track_id, added.field, 'review', 'old ' || added.field, 'new ' || added.field,"
            f" titles.sort_title from {CHANGES} titles cross join unnest(array['artist', 'year']) as added(field)"
            " where titles.field = 'title'")
        many = [dict(row) for row in connection.execute(
            f"select track_id, field, current_value, proposed_value from {CHANGES} where field <> 'title'").fetchall()]
    decide = dict(decision="approved", from_states=("pending",), actor_account_id=None, now=NOW)

    def timed(kept):
        edits = LooseTrackEdits(fixture.config, connect=kept)
        taken = []
        for track in tracks[:COUNT + 8]:
            started = time.perf_counter()
            assert edits.decide(picked=[_picked(track)], **decide) == 1
            taken.append(time.perf_counter() - started)
        started = time.perf_counter()
        assert edits.decide(picked=many, **decide) == len(many)
        return _median(taken[8:]), (time.perf_counter() - started) * 1000

    rounds = _rounds(_Table(fixture.setup_url),
                     [(f"update {CHANGES} set decision = null, decided_at = null", ())], timed)
    for at, name in enumerate(("one decision", f"{len(many)} decisions in one statement")):
        _told(capsys, name, [{part: values[at] for part, values in taken.items()} for taken in rounds], "ms")


def test_live_what_a_loose_tracks_stored_match_pays_for_is_printed(watcher_repair_inventory, capsys):
    from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

    fixture = watcher_repair_inventory
    tracks = _seeded(fixture, *["review"] * (COUNT + 8))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library = connection.execute("select library_id from library.local_tracks where id = %s", (tracks[0],)).fetchone()
        connection.execute(f"create table library.evidence_first as select library_id, track_id, field, state, current_value,"
                           f" proposed_value, sort_title from {CHANGES}")

    def timed(kept):
        jobs = LooseTrackJobs(fixture.config, connect=kept)
        medians = []
        for _round in range(2):
            taken = []
            for track in tracks:
                change = dict(zip(("field", "current_value", "proposed_value", "state"),
                                  _title(track, f"Harbour Glass {track}!")))
                started = time.perf_counter()
                jobs.store({"library_id": library["library_id"], "track_id": track, "title": f"Harbuor Glass {track}",
                            "artist": "Copper Tide", "album": "", "year": "", "duration_seconds": 200},
                           {"state": "certain"}, [change], reason="matched", observed_at=DUE)
                taken.append(time.perf_counter() - started)
            medians.append(_median(taken[8:]))
        return medians

    rounds = _rounds(_Table(fixture.setup_url), [
        (f"delete from {CHANGES}", ()),
        (f"insert into {CHANGES} (library_id, track_id, field, state, current_value, proposed_value, sort_title)"
         " select * from library.evidence_first", ())], timed)
    for at, name in enumerate(("save, changed match", "save, same match again")):
        _told(capsys, name, [{part: values[at] for part, values in taken.items()} for taken in rounds], "ms")
