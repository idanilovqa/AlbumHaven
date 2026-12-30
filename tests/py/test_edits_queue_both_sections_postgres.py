"""An album whose changes of a kind stand in both sections of the Edits Queue is counted once in the kind's heading, on
real isolated PostgreSQL (0986): the stored total follows every decision, and the one-time fill stores only that."""
from __future__ import annotations

import time
from datetime import timedelta

from music_app.services import edits_queue_both_sections as both_sections
from music_app.services import musicbrainz_corrections_postgres as store
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_queue_page_statement_postgres import _add_queue_albums
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

GROUPS = "library.local_album_musicbrainz_correction_groups"
COUNTS = "library.musicbrainz_correction_group_counts"
RUNS = "library.musicbrainz_correction_refresh_runs"
FEW, MANY = 40, 5500  # MANY hold about 85,000 changes.
KEY = ("field", "disc_number", "track_number", "current_value", "proposed_value")


def _queue(monkeypatch, albums):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    _add_queue_albums(setup_url, 1, albums)
    keys = [f"page::{number}" for number in range(1, albums + 1)]
    with isolatedPostgres._connect(setup_url) as connection:
        for start in range(0, albums, 250):
            store.recount_albums(connection, keys[start:start + 250])
    repository = store.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url),
        on_change=lambda _keys: None)
    return setup_url, repository, MusicBrainzCorrectionService(repository, now=lambda: NOW)


def _fill(setup_url, repository):
    """The fill alone: a refresh would compare the seeded albums anew."""
    with isolatedPostgres._connect(setup_url) as connection:
        repository._fill_both_sections(connection)


def _before_the_fill(setup_url):
    """The library as 0986 found it: no album stored as standing in both sections, and no fill."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(f"delete from {GROUPS} where section = 'both'")
        connection.execute(f"delete from {COUNTS} where section = 'both'")
        connection.execute(f"delete from {RUNS} where reason = %s", (both_sections.FILL_REASON,))


def _headings(service):
    """The albums of each kind as its heading counts them."""
    kinds = {}
    for part in service.edits_queue_sections()["sections"].values():
        for group in part["kinds"]:
            kinds[group["kind"]] = kinds.get(group["kind"], 0) + group["albums"] - group.get("in_both", 0)
    return kinds


def _standing(setup_url, albums="count(distinct album_key)"):
    """The albums of each kind in the queue, told from the groups of its two sections."""
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["grouping"]: row["albums"] for row in connection.execute(
            f"select grouping, {albums}::integer as albums from {GROUPS}"
            " where section in ('review', 'applied') and leaves_at > %s group by grouping", (NOW,)).fetchall()}


def _groups(setup_url, where):
    with isolatedPostgres._connect(setup_url) as connection:
        return [tuple(row.values()) for row in connection.execute(
            "select album_key, section, grouping, sort_title, flat_artist, flat_title, row_count, album_count,"
            f" leaves_at::text as leaves_at, flat_moved_at from {GROUPS} where {where}"
            " order by album_key, section, grouping, leaves_at").fetchall()]


def test_a_heading_counts_an_album_once_and_follows_a_decision_at_once(monkeypatch):
    setup_url, repository, service = _queue(monkeypatch, FEW)
    _fill(setup_url, repository)
    headings = _headings(service)
    assert headings == _standing(setup_url)
    twice = _standing(setup_url, "sum(album_count)")
    assert any(twice[kind] > albums for kind, albums in headings.items()), "the fixture has albums in both sections"
    kind, album = next((row[2], row[0]) for row in _groups(setup_url, "section = 'both'"))

    waiting = [{"album_key": album, **{field: row[field] for field in KEY}}
               for row in repository.album_rows(album_key=album) if row["kind"] == kind and row["state"] == "pending"]
    assert waiting and service.decide_rows(action="undo", section="review", rows=waiting, actor_account_id=None) == len(waiting)

    assert not _groups(setup_url, f"section = 'both' and album_key = '{album}' and grouping = '{kind}'")
    assert _headings(service) == _standing(setup_url)
    # One section alone counts its own albums, whatever stands in the other.
    assert all("in_both" not in group for section in ("review", "applied")
               for group in service.edits_queue(section=section)["kinds"])


def test_an_album_leaves_both_sections_with_the_first_of_the_two(monkeypatch):
    setup_url, repository, service = _queue(monkeypatch, FEW)
    _fill(setup_url, repository)
    leaves = NOW + timedelta(days=2)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_correction_rows set applied_at = %s where mode = 'auto'",
                           (leaves - timedelta(days=7),))
        store.recount_albums(connection, [f"page::{number}" for number in range(1, FEW + 1)])
    assert {row[8] for row in _groups(setup_url, "section = 'both'")} == {
        row[8] for row in _groups(setup_url, "section = 'applied'")} != {"infinity"}
    assert _headings(service) == _standing(setup_url)
    monkeypatch.setattr(store, "_utc_now", lambda: leaves + timedelta(hours=2))
    waiting = service.edits_queue_sections()["sections"]
    assert waiting["applied"]["kinds"] == [] and waiting["review"]["kinds"]


def test_the_fill_stores_what_a_decision_stores_and_changes_no_other_group(monkeypatch):
    setup_url, repository, service = _queue(monkeypatch, FEW)
    _fill(setup_url, repository)
    wanted, headings = _groups(setup_url, "section = 'both'"), _headings(service)
    others = _groups(setup_url, "section <> 'both'")
    ready = service._repository.states_ready()
    _before_the_fill(setup_url)
    twice = _headings(service)
    assert wanted and twice != headings
    monkeypatch.setattr(both_sections, "_FILL_SQL", both_sections._FILL_SQL.replace(
        f"limit {both_sections.FILL_ALBUMS}", "limit 7"))
    seen, open_batch = [], both_sections.fill_batch
    # Between two batches: today's numbers, and the filter as before.
    monkeypatch.setattr(both_sections, "fill_batch", lambda *args, **kwargs: (
        seen.append((_headings(service), service._repository.states_ready())), open_batch(*args, **kwargs))[1])

    _fill(setup_url, repository)

    assert len(seen) > 5 and all(numbers == (twice, ready) for numbers in seen[:-1])
    assert seen[-1] == (headings, ready), "the numbers change once every album is stored"
    assert _groups(setup_url, "section = 'both'") == wanted and _groups(setup_url, "section <> 'both'") == others
    with isolatedPostgres._connect(setup_url) as connection:
        [run] = connection.execute(f"select checked_albums, total_albums from {RUNS} where reason = %s",
                                   (both_sections.FILL_REASON,)).fetchall()
    assert run["checked_albums"] == run["total_albums"] >= FEW


def test_the_fill_of_a_large_queue_is_told_with_its_time(monkeypatch, capsys):
    setup_url, repository, service = _queue(monkeypatch, MANY)
    _before_the_fill(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        changes = connection.execute(
            "select count(*) as n from library.local_album_musicbrainz_correction_rows").fetchone()["n"]
        connection.execute("analyze")
    locked, ended, open_batch = [], [], both_sections.fill_batch
    # What an Approve or an Undo may wait for: from the lock, taken right before a batch, to the end of its transaction,
    # after which the fill steps aside for the next.
    monkeypatch.setattr(both_sections, "fill_batch", lambda *args, **kwargs: (
        locked.append(time.perf_counter()), open_batch(*args, **kwargs))[1])
    monkeypatch.setattr(store.foreground_requests, "step_aside", lambda: ended.append(time.perf_counter()))
    _fill(setup_url, repository)
    ended.append(time.perf_counter())
    took = ended[-1] - ended[0]
    laps = [end - start for start, end in zip(locked, ended[1:], strict=True)]
    added = len(_groups(setup_url, "section = 'both'"))
    with capsys.disabled():
        print(f"\n[queue-both-sections] {MANY} albums, {changes} changes: fill {took:.2f} s in {len(laps)} batches,"
              f" the lock held {max(laps) * 1000:.1f} ms at most; {added} groups added", flush=True)
    assert _headings(service) == _standing(setup_url)
    assert len(laps) <= MANY // both_sections.FILL_ALBUMS + 4
