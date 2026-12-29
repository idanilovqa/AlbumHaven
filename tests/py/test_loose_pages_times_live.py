"""Evidence only, never merged: the unfiltered queue's and Flat's pages of loose tracks, read by the old order indexes
and by the ones with the short stored key before the order (test_loose_times_parts_live), a range for each key."""

from __future__ import annotations

import itertools
import statistics
import time

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_loose_times_parts_live import _Table
from tests.py.test_musicbrainz_loose_track_edits_live import NOW
from tests.py.test_musicbrainz_loose_tracks_live import _seeded

CHANGES = "library.local_track_musicbrainz_corrections"
TRACKS, ROUNDS, READS, LIMIT = 6000, 10, 30, 51
FORMS = {"before": "bare", "now": "key, indexes, a trigger a row", "before again": "bare"}


def _section(key):
    return "applied" if key[0] == "c" or key[1] == "u" or key[2] == "w" else "review"


# Every key of a change the queue can list, and those that hold one.
KEYS = ["".join(letters) + "-" for letters in itertools.product("cr", "-au", "-w", "-f")]


def _keyed(order, after, section):
    columns = ("changes.library_id", *order, "changes.track_id")
    places = [str(place) for place in range(1, len(columns) + 1)]
    return f"""
      select found.* from active_library
      cross join unnest(%(keys)s::text[]) as wanted(key)
      cross join lateral (
        select {", ".join(columns)}
        from {CHANGES} changes
        where changes.library_id = active_library.library_id and changes.state_key = wanted.key
          {"and changes.queue_section = %(section)s" if section else ""} and changes.leaves_at > %(now)s and {after}
        group by {", ".join(columns)}
        order by {", ".join(columns[1:])}
        limit %(limit)s
      ) found
      group by {", ".join(places)}
      order by {", ".join(places[1:])}
      limit %(limit)s"""


def _fill(setup_url):
    """Loose tracks with one change or two, most applied, in every state, a third of them long gone from the queue."""
    with isolatedPostgres._connect(setup_url) as connection:
        params = {"tracks": TRACKS, "now": NOW}
        connection.execute(
            "insert into library.local_tracks (library_id, artist_id, track_key, title, disc_number, track_number, metadata)"
            " select first.library_id, first.artist_id, 'pages::' || n, 'Song ' || n, 1, 1, '{}'::jsonb"
            " from (select library_id, artist_id from library.local_tracks order by id limit 1) first"
            " cross join generate_series(1, %(tracks)s::int) n", params)
        connection.execute(
            "insert into library.local_track_musicbrainz_matches (library_id, track_id, state, reason, compared_title,"
            " compared_artist, compared_album, compared_seconds, matcher_version, observed_at)"
            " select library_id, id, 'certain', 'matched', title, 'Copper Tide', '', 200, 1, %(now)s"
            " from library.local_tracks where track_key like 'pages::%%'", params)
        connection.execute(
            f"insert into {CHANGES} (library_id, track_id, field, state, current_value, proposed_value, sort_title,"
            " flat_artist, flat_title, decision, written_at, write_failed_at, leaves_at)"
            " select tracks.library_id, tracks.id, field, case when share < 70 then 'certain' else 'review' end,"
            "        'old ' || field, 'new ' || field, 'artist ' || lpad((tracks.id %% 300)::text, 3, '0') || ' ' || tracks.title,"
            "        'artist ' || lpad((tracks.id %% 300)::text, 3, '0'), tracks.title,"
            "        case when share %% 20 = 3 then 'undone' when share between 80 and 90 or share between 10 and 14 then 'approved' end,"
            "        case when share between 40 and 55 then %(now)s::timestamptz end,"
            "        case when share in (12, 30, 84) then %(now)s::timestamptz end,"
            "        case when tracks.id %% 3 = 0 and (share < 70 or share %% 20 = 3) then '-infinity'::timestamptz else 'infinity' end"
            " from library.local_tracks tracks"
            " cross join lateral (values ('title'), ('artist')) as changed(field)"
            " cross join lateral (select (tracks.id * 37 + length(field)) %% 100 as share) place"
            " where tracks.track_key like 'pages::%%' and (field = 'title' or tracks.id %% 4 = 0)", params)


def test_live_the_unfiltered_pages_by_the_key_are_timed_beside_the_old_ones(watcher_repair_inventory, capsys):
    from music_app.services import edits_queue_flat_pages as flat
    from music_app.services import musicbrainz_loose_track_edits_postgres as edits

    fixture = watcher_repair_inventory
    _seeded(fixture, "review")
    _fill(fixture.setup_url)
    table = _Table(fixture.setup_url)

    def plain(statement):
        assert statement.count(edits._LISTED_NOW) == 1
        return statement.replace(edits._LISTED_NOW, "changes.leaves_at > %(now)s")

    grouped = {"bare": plain(edits._PAGE_SQL),
               "key": plain(edits._page_sql(_keyed(("changes.sort_title",), edits._PAGE_AFTER, True)))}
    order = {"bare": plain(flat._LOOSE_SQL),
             "key": plain(flat._loose_sql(_keyed(flat._LOOSE_ORDER, flat._LOOSE_AFTER, False)))}
    base = {"now": NOW, "limit": LIMIT, **edits._NO_FILTER}
    reads = {}
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for section in ("review", "applied"):
            keys = [key for key in KEYS if _section(key) == section]
            places = connection.execute(
                f"select sort_title, track_id from {CHANGES} where queue_section = %s and leaves_at > %s"
                " group by 1, 2 order by 1, 2", (section, NOW)).fetchall()
            for name, after in (("first page", None), ("a page in the middle", places[len(places) // 2])):
                reads[f"queue, {section}, {name}"] = (grouped, {
                    **base, "section": section, "keys": keys, "after_title": after and after["sort_title"],
                    "after_track": after["track_id"] if after else 0})
        places = connection.execute(
            f"select flat_artist, flat_title, 'loose-track:' || track_id as key from {CHANGES} where leaves_at > %s"
            " and flat_artist is not null order by flat_artist, flat_title limit 1 offset 2000", (NOW,)).fetchall()
        for name, after in (("first page", {"flat_artist": "", "flat_title": "", "key": ""}),
                            ("a page in the middle", places[0])):
            reads[f"Flat, {name}"] = (order, {**base, "keys": KEYS, "after_artist": after["flat_artist"],
                                              "after_title": after["flat_title"], "after_key": after["key"]})

    rounds, listed, plans = [], {}, {}
    for number in range(ROUNDS):
        seen = {}
        names = list(FORMS)
        for form in names[number % 3:] + names[:number % 3]:
            table.become(FORMS[form], ())
            with isolatedPostgres._connect(fixture.setup_url) as connection:
                for name, (statements, params) in reads.items():
                    statement = statements["key" if form == "now" else "bare"]
                    taken = []
                    for _read in range(READS + 8):
                        started = time.perf_counter()
                        rows = connection.execute(statement, params).fetchall()
                        taken.append((time.perf_counter() - started) * 1000)
                    seen[name, form] = statistics.median(taken[8:])
                    found = [(row["track_id"], str(sorted(map(str, row["changes"])))) for row in rows]
                    assert found and listed.setdefault(name, sorted(found)) == sorted(found), (name, form)
                    if number == 0 and form != "before again":
                        plan = connection.execute("explain (analyze, buffers, format json) " + statement, params).fetchone()
                        plans[name, form] = next(iter(plan.values()))[0]["Plan"]["Shared Hit Blocks"]
        rounds.append(seen)
    lines = []
    for name in reads:
        more = [seen[name, "now"] - seen[name, "before"] for seen in rounds]
        noise = [abs(seen[name, "before again"] - seen[name, "before"]) for seen in rounds]
        verdict = "passes" if statistics.median(more) <= statistics.median(noise) else "FAILS"
        lines.append(f"[loose-pages] {name} {verdict}: before {statistics.median(seen[name, 'before'] for seen in rounds):.3f},"
                     f" now {statistics.median(seen[name, 'now'] for seen in rounds):.3f} ms, more {statistics.median(more):+.3f},"
                     f" noise {statistics.median(noise):.3f}; blocks {plans[name, 'before']} and {plans[name, 'now']}")
    with capsys.disabled():
        print(f"\n[loose-pages] {TRACKS} loose tracks, {ROUNDS} rounds\n" + "\n".join(lines), flush=True)
