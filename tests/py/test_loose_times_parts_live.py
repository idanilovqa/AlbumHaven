"""Evidence only, never merged: what a loose track's decision and save pay for the stored state as 0961 makes it, and
for a cheaper form: a short stored key, its indexes in the place of the old ones, and totals counted once a row, or
once for a statement of many: by a second trigger, or by that statement itself. The forms change in one database, round by round, and each operation is timed
on a kept connection; the bare table is timed twice, which shows the noise."""

from __future__ import annotations

import contextlib
import statistics
import time

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_loose_times_warm_live import _Kept
from tests.py.test_musicbrainz_loose_track_edits_live import NOW, _picked
from tests.py.test_musicbrainz_loose_tracks_live import DUE, _seeded, _title

CHANGES = "library.local_track_musicbrainz_corrections"
COUNTS = "library.musicbrainz_correction_state_counts"
OLD_INDEXES = ("local_track_musicbrainz_corrections_queue_idx", "local_track_musicbrainz_corrections_flat_idx")
STATE_INDEXES = ("local_track_musicbrainz_corrections_state_idx", "local_track_musicbrainz_corrections_flat_state_idx",
                 "local_track_musicbrainz_corrections_leaving_idx")
ROUNDS, COUNT = 20, 200
# A short stored key of the same columns the stored state is read from: a letter for each.
KEY = ("left(state, 1) || coalesce(left(decision, 1), '-') || case when written_at is null then '-' else 'w' end"
       " || case when write_failed_at is null then '-' else 'f' end"
       " || case when leaves_at = '-infinity' then 'l' else '-' end")
# The indexes that order the queue and Flat, with the key before the order: they take the old ones' place.
KEY_INDEXES = (
    f"create index evidence_key_idx on {CHANGES} (library_id, queue_section, state_key, sort_title, track_id, field)",
    f"create index evidence_flat_key_idx on {CHANGES} (library_id, state_key, flat_artist, flat_title,"
    " (('loose-track:' || track_id::text) collate \"C\"), track_id, leaves_at)")
ONCE = "album_haven.loose_counts"
# What stands in the table beside the bare one, and who counts many decisions once: nobody, the statement, a trigger.
PARTS = {
    "bare": ("", ""),
    "a trigger a row that knows no setting": ("key indexes row plain", ""),
    "key, indexes, a trigger a row": ("key indexes row", "itself"),
    "a trigger a row and one a statement": ("key indexes row statement", "trigger"),
    "bare again": ("", ""),
}
_SECTION = """case
  when substr({key}, 5, 1) = 'l' then case
    when substr({key}, 2, 1) = 'u' or substr({key}, 3, 1) = 'w' then 'state_gone'
    when {key} like 'r-%' then 'state_gone'
    else 'state_left_' || case when substr({key}, 4, 1) = 'f' then 'failed_' else '' end
      || case when substr({key}, 2, 1) = '-' then 'applied' when left({key}, 1) = 'c' then 'chosen' else 'approved' end end
  when substr({key}, 2, 1) = 'u' then 'state_undone'
  when substr({key}, 3, 1) = 'w' then 'state_written'
  when {key} like 'r-%' then 'state_pending'
  else 'state_' || case when substr({key}, 4, 1) = 'f' then 'failed_' else '' end
    || case when substr({key}, 2, 1) = '-' then 'applied' when left({key}, 1) = 'c' then 'chosen' else 'approved' end end"""
_COUNT_A_ROW = f"""
create or replace function library.evidence_count_row() returns trigger language plpgsql security definer
set search_path = pg_catalog as $$
begin
  insert into {COUNTS} (library_id, section, grouping, leaves_at, album_count, row_count)
  select library_id, section, 'loose_track', leaves_at, moved, moved
  from (values (old.library_id, {_SECTION.format(key="old.state_key")}, old.leaves_at, -1),
               (new.library_id, {_SECTION.format(key="new.state_key")}, new.leaves_at, 1))
    as changed(library_id, section, leaves_at, moved)
  where section <> 'state_gone';
  return null;
end; $$"""
_COUNT_A_STATEMENT = f"""
create or replace function library.evidence_count_statement() returns trigger language plpgsql security definer
set search_path = pg_catalog as $$
begin
  insert into {COUNTS} (library_id, section, grouping, leaves_at, album_count, row_count)
  select library_id, section, 'loose_track', leaves_at, sum(moved), sum(moved)
  from (select library_id, {_SECTION.format(key="state_key")} as section, leaves_at, moved
        from (select library_id, state_key, leaves_at, -count(*) as moved from removed group by 1, 2, 3
              union all select library_id, state_key, leaves_at, count(*) from added group by 1, 2, 3) keys) changed
  where section <> 'state_gone'
  group by library_id, section, leaves_at having sum(moved) <> 0;
  return null;
end; $$"""
_MOVED = "(old.state_key is distinct from new.state_key or old.leaves_at is distinct from new.leaves_at)"


class _Table:
    """The loose changes' table with the parts a variant names; what 0961 made, from the database's own definitions."""

    def __init__(self, setup_url):
        self._url = setup_url
        with isolatedPostgres._connect(setup_url) as connection:
            self._expression = connection.execute(
                "select pg_get_expr(adbin, adrelid) as made from pg_attrdef join pg_attribute"
                " on attrelid = adrelid and attnum = adnum where adrelid = %s::regclass and attname = 'stored_state'",
                (CHANGES,)).fetchone()["made"]
            self._indexes = {name: connection.execute("select pg_get_indexdef(%s::regclass) as made",
                                                      (f"library.{name}",)).fetchone()["made"]
                             for name in (*OLD_INDEXES, *STATE_INDEXES)}
            self._triggers = [row["made"] for row in connection.execute(
                "select pg_get_triggerdef(oid) as made from pg_trigger where tgrelid = %s::regclass and not tgisinternal"
                " and tgname like 'loose_track_correction_states_%%' order by tgname", (CHANGES,)).fetchall()]
            assert len(self._triggers) == 3
            connection.execute(_COUNT_A_ROW)
            connection.execute(_COUNT_A_STATEMENT)

    def become(self, part, reset):
        parts = PARTS[part][0].split()
        with isolatedPostgres._connect(self._url) as connection:
            for name in ("evidence_row", "evidence_statement"):
                connection.execute(f"drop trigger if exists {name} on {CHANGES}")
            connection.execute(f"alter table {CHANGES} drop column if exists stored_state cascade,"
                               " drop column if exists state_key cascade")
            for name in (*OLD_INDEXES, *STATE_INDEXES):
                connection.execute(f"drop index if exists library.{name}")
            for statement, params in reset:
                connection.execute(statement, params)
            if "now" in parts:
                connection.execute(f"alter table {CHANGES} add column stored_state text generated always as"
                                   f" ({self._expression}) stored")
                for made in (*(self._indexes[name] for name in STATE_INDEXES), *self._triggers):
                    connection.execute(made)
            if "key" in parts:
                connection.execute(f"alter table {CHANGES} add column state_key text collate \"C\" generated always as"
                                   f" ({KEY}) stored")
            for made in KEY_INDEXES if "indexes" in parts else [self._indexes[name] for name in OLD_INDEXES]:
                connection.execute(made)
            asked = f"current_setting('{ONCE}', true) = 'statement'"
            if "row" in parts:
                connection.execute(f"create trigger evidence_row after update on {CHANGES} for each row"
                                   f" when ({_MOVED}{'' if 'plain' in parts else f' and ({asked}) is not true'})"
                                   " execute function library.evidence_count_row()")
            if "statement" in parts:
                connection.execute(f"create trigger evidence_statement after update on {CHANGES}"
                                   " referencing old table as removed new table as added for each statement"
                                   f" when ({asked}) execute function library.evidence_count_statement()")
            connection.execute(f"truncate {COUNTS}")
        connection = isolatedPostgres._connect(self._url)
        try:
            connection.autocommit = True
            for table in (CHANGES, "library.local_track_musicbrainz_matches"):
                connection.execute(f"vacuum (full, analyze) {table}")
        finally:
            connection.close()

    def counted(self):
        """The totals an update left, by state: what came less what went."""
        with isolatedPostgres._connect(self._url) as connection:
            return {row["section"]: int(row["rows"]) for row in connection.execute(
                f"select section, sum(row_count) as rows from {COUNTS} group by section").fetchall()}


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
                seen[part] = timed(kept, part)
            finally:
                kept.close()
        taken.append(seen)
    return taken


def _joined(edits, connection):
    """The same service inside the transaction ``connection`` already has open."""
    return type(edits)({"ALBUM_HAVEN_APP_DATABASE_URL": "kept"}, connect=lambda _url: contextlib.nullcontext(connection))


# The decision of the picked changes that counts them itself: the rows are locked first, so the key each one leaves is
# the one it has when it is decided, whoever wrote it last.
_COUNTED_ITSELF = """, held as materialized (
      select changes.library_id, changes.track_id, changes.field, changes.state_key, changes.leaves_at
      from active_library, picked, {changes} changes
      where changes.library_id = active_library.library_id and changes.track_id = picked.track_id
        and changes.field = picked.field
        and changes.current_value = picked.current_value and changes.proposed_value = picked.proposed_value
        and changes.leaves_at > %(now)s and {state} = any(%(from_states)s::text[])
      for no key update of changes
    ), decided as (
      {decide}
      from held
      where changes.library_id = held.library_id and changes.track_id = held.track_id and changes.field = held.field
      returning changes.library_id, changes.track_id, changes.state_key, changes.leaves_at,
                held.state_key as key_before, held.leaves_at as leaves_before
    ), counted as (
      insert into {counts} (library_id, section, grouping, leaves_at, album_count, row_count)
      select library_id, section, 'loose_track', leaves_at, sum(moved), sum(moved)
      from (select library_id, {section} as section, leaves_at, moved
            from (select library_id, key_before as state_key, leaves_before as leaves_at, -count(*) as moved
                  from decided group by 1, 2, 3
                  union all select library_id, state_key, leaves_at, count(*) from decided group by 1, 2, 3) keys) changed
      where section <> 'state_gone'
      group by library_id, section, leaves_at having sum(moved) <> 0
    )
    select track_id from decided
"""


@contextlib.contextmanager
def _counting_itself():
    from music_app.services import musicbrainz_loose_track_edits_postgres as edits

    plain = edits._DECIDE_PICKED_SQL
    named = plain[:plain.index(edits._DECIDE)].rstrip()
    edits._DECIDE_PICKED_SQL = named + _COUNTED_ITSELF.format(
        changes=CHANGES, counts=COUNTS, state=edits._STATE_SQL, decide=edits._DECIDE,
        section=_SECTION.format(key="state_key").replace("%", "%%"))
    try:
        yield
    finally:
        edits._DECIDE_PICKED_SQL = plain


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

    def timed(kept, part):
        edits = LooseTrackEdits(fixture.config, connect=kept)
        one = []
        for decided in (decide, {**decide, "decision": "undone", "from_states": ("approved",)}):
            taken = []
            for track in tracks[:COUNT + 8]:
                started = time.perf_counter()
                assert edits.decide(picked=[_picked(track)], **decided) == 1
                taken.append(time.perf_counter() - started)
            one.append(_median(taken[8:]))
        started = time.perf_counter()
        if PARTS[part][1]:
            with kept(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
                connection.execute(f"select set_config('{ONCE}', 'statement', true)")
                with contextlib.ExitStack() as own:
                    if PARTS[part][1] == "itself":
                        own.enter_context(_counting_itself())
                    assert _joined(edits, connection).decide(picked=many, **decide) == len(many)
        else:
            assert edits.decide(picked=many, **decide) == len(many)
        taken_together = (time.perf_counter() - started) * 1000
        if "row" in PARTS[part][0]:
            undone = COUNT + 8
            assert table.counted() == {"state_pending": -undone - len(many), "state_approved": len(many),
                                       "state_undone": undone}, part
        return *one, taken_together

    table = _Table(fixture.setup_url)
    rounds = _rounds(table,
                     [(f"update {CHANGES} set decision = null, decided_at = null, leaves_at = 'infinity'", ())], timed)
    for at, name in enumerate(("one decision", "one undo", f"{len(many)} decisions in one statement")):
        _told(capsys, name, [{part: values[at] for part, values in taken.items()} for taken in rounds], "ms")


def test_live_what_a_loose_tracks_stored_match_pays_for_is_printed(watcher_repair_inventory, capsys):
    from music_app.services.musicbrainz_loose_tracks_postgres import LooseTrackJobs

    fixture = watcher_repair_inventory
    tracks = _seeded(fixture, *["review"] * (COUNT + 8))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        library = connection.execute("select library_id from library.local_tracks where id = %s", (tracks[0],)).fetchone()
        connection.execute(f"create table library.evidence_first as select library_id, track_id, field, state, current_value,"
                           f" proposed_value, sort_title from {CHANGES}")

    def timed(kept, _part):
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
            medians += [_median(taken[8:]), sum(taken) * 1000]
        return medians

    rounds = _rounds(_Table(fixture.setup_url), [
        (f"delete from {CHANGES}", ()),
        (f"insert into {CHANGES} (library_id, track_id, field, state, current_value, proposed_value, sort_title)"
         " select * from library.evidence_first", ())], timed)
    for at, name in enumerate(("save, changed match", f"a run of {len(tracks)} saves, every match changed",
                              "save, same match again", f"a run of {len(tracks)} saves, no match changed")):
        _told(capsys, name, [{part: values[at] for part, values in taken.items()} for taken in rounds], "ms")
