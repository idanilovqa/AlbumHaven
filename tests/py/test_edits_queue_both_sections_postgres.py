"""An album whose changes of a kind stand in both sections of the Edits Queue is counted once in the kind's heading, on
real isolated PostgreSQL (0986): the stored total follows every decision, and the migration's own statement stores
only that for the albums stored before."""
from __future__ import annotations

import time
from datetime import timedelta
from pathlib import Path

from music_app.services import musicbrainz_corrections_postgres as store
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_queue_page_statement_postgres import _add_queue_albums
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

GROUPS = "library.local_album_musicbrainz_correction_groups"
COUNTS = "library.musicbrainz_correction_group_counts"
MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "postgres" / "0986_count_albums_in_both_sections_once.sql"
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


def _fill(setup_url):
    """0986's own statement for the albums stored before it, at the tests' hour."""
    statement = MIGRATION.read_text(encoding="utf-8")
    statement = statement[statement.index("insert into library.local_album_musicbrainz_correction_groups"):]
    assert statement.count("own.leaves_at > now()") == 1 and statement.rstrip().endswith(";") and statement.count(";") == 1
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(statement.replace("own.leaves_at > now()", "own.leaves_at > %s"), (NOW,))


def _before_the_fill(setup_url):
    """The library as 0986 found it: no album stored as standing in both sections."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(f"delete from {GROUPS} where section = 'both'")


def _totals(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return [tuple(row.values()) for row in connection.execute(
            f"select section, grouping, leaves_at::text, sum(album_count), sum(row_count) from {COUNTS}"
            " group by 1, 2, 3 having sum(row_count) <> 0 or sum(album_count) <> 0 order by 1, 2, 3").fetchall()]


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
    headings = _headings(service)
    assert headings == _standing(setup_url)
    twice = _standing(setup_url, "sum(album_count)")
    assert any(twice[kind] > albums for kind, albums in headings.items()), "the fixture has albums in both sections"
    kind, album = next((row[2], row[0]) for row in _groups(setup_url, "section = 'both'"))

    waiting = [{"album_key": album, **{field: row[field] for field in KEY}}
               for row in repository.album_rows(album_key=album) if row["kind"] == kind and row["state"] == "pending"]
    assert waiting and service.decide_rows(action="undo", section="review", rows=waiting, actor_account_id=None) == len(waiting)

    # Undone while they waited, its changes stay under the waiting ones: the album still stands in both sections.
    assert _groups(setup_url, f"section = 'both' and album_key = '{album}' and grouping = '{kind}'")
    assert _headings(service) == _standing(setup_url)
    # One section alone counts its own albums, whatever stands in the other.
    assert all("in_both" not in group for section in ("review", "applied")
               for group in service.edits_queue(section=section)["kinds"])


def test_an_album_leaves_both_sections_with_the_first_of_the_two(monkeypatch):
    setup_url, repository, service = _queue(monkeypatch, FEW)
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


def test_the_migration_stores_what_a_decision_stores_and_changes_no_other_group(monkeypatch):
    setup_url, _repository, service = _queue(monkeypatch, FEW)
    wanted, headings = _groups(setup_url, "section = 'both'"), _headings(service)
    others, totals = _groups(setup_url, "section <> 'both'"), _totals(setup_url)
    _before_the_fill(setup_url)
    assert wanted and _headings(service) != headings, "as before 0986: such an album is counted twice"

    _fill(setup_url)

    assert _groups(setup_url, "section = 'both'") == wanted and _groups(setup_url, "section <> 'both'") == others
    assert _headings(service) == headings and _totals(setup_url) == totals
    _fill(setup_url)
    assert _groups(setup_url, "section = 'both'") == wanted and _totals(setup_url) == totals, "a second time adds nothing"


def test_the_migrations_statement_on_a_large_queue_is_told_with_its_time(monkeypatch, capsys):
    setup_url, _repository, service = _queue(monkeypatch, MANY)
    _before_the_fill(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        changes = connection.execute(
            "select count(*) as n from library.local_album_musicbrainz_correction_rows").fetchone()["n"]
        connection.execute("analyze")
    started = time.perf_counter()
    _fill(setup_url)
    took = time.perf_counter() - started
    added = len(_groups(setup_url, "section = 'both'"))
    with capsys.disabled():
        print(f"\n[queue-both-sections] {MANY} albums, {changes} changes: the migration's statement took {took:.2f} s;"
              f" {added} groups added", flush=True)
    assert added and _headings(service) == _standing(setup_url)
