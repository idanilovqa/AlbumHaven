"""Evidence only, never merged: the queue's reads with the page statement of before and of now, in turns on one database,
and an approval of many albums' held changes, which now reads the queue again."""
from __future__ import annotations

import os
import re
import statistics
import time

import pytest

from music_app.services import musicbrainz_corrections_postgres as store
from music_app.services.edits_queue_flat_pages import EditsQueueFlatPages
from music_app.services.musicbrainz_corrections import EDITS_QUEUE_PAGE_ALBUMS, MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.test_edits_queue_page_statement_postgres import KINDS, _add_queue_albums
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")
ALBUMS, TURNS = 5500, 25


def _statement_before():
    """The page statement before the names and the new fields; the tags' title stays, which costs nothing."""
    sql = store._KIND_PAGE_SQL
    first = sql.index("'held', listed.state = 'pending' and listed.held,")
    sql = sql[:first] + sql[sql.index("'old_files', listed.old_files, 'extra'", first):]
    sql, shown = re.subn(r"listed\.state in \('pending', 'approved'\)\s+and \(", "listed.state = 'pending' and (", sql)
    for now, before in (("coalesce(local.corrected_title, local.title) as album_title", "local.title as album_title"),
                        ("coalesce(local.corrected_album_artist, artists.name) as artist_name", "artists.name as artist_name"),
                        ("coalesce(tracks.corrected_title, tracks.title) as title", "tracks.title")):
        assert sql.count(now) == 1, now
        sql = sql.replace(now, before)
    assert shown == 1 and "to_write" not in sql
    return sql


def _told(capsys, name, times):
    with capsys.disabled():
        for label, taken in times.items():
            print(f"[queue-read-times] {name} {label}: median {statistics.median(taken):.1f} ms, lowest {min(taken):.1f},"
                  f" highest {max(taken):.1f}, {len(taken)} times", flush=True)


def _timed(read):
    began = time.perf_counter()
    read()
    return (time.perf_counter() - began) * 1000


@pytest.fixture
def queue(monkeypatch, capsys):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    monkeypatch.setattr(store, "_utc_now", lambda: NOW)
    _add_queue_albums(setup_url, 1, ALBUMS)
    keys = [f"page::{number}" for number in range(1, ALBUMS + 1)]
    with isolatedPostgres._connect(setup_url) as connection:
        for start in range(0, ALBUMS, 250):
            store.recount_albums(connection, keys[start:start + 250])
        changes = connection.execute("select count(*) as n from library.local_album_musicbrainz_correction_rows").fetchone()["n"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("analyze")
    with capsys.disabled():
        print(f"\n[queue-read-times] {ALBUMS} albums, {changes} changes", flush=True)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}
    repository = store.MusicBrainzCorrectionsPostgresRepository(
        config, connect=lambda _url: isolatedPostgres._connect(setup_url), on_change=lambda _keys: None)
    flat = EditsQueueFlatPages(config, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return setup_url, MusicBrainzCorrectionService(repository, flat_pages=flat, now=lambda: NOW)


def test_opening_and_paging(queue, monkeypatch, capsys):
    _setup_url, service = queue
    statements = {"before": _statement_before(), "now": store._KIND_PAGE_SQL}
    page = {"section": "review", "kind": "case", "limit": EDITS_QUEUE_PAGE_ALBUMS}
    first = service.edits_queue_page(**page, after=None)
    after = (first["albums"][-1]["sort_title"], first["albums"][-1]["album_key"])
    flat_after = service.edits_queue_flat_page(after=None, limit=EDITS_QUEUE_PAGE_ALBUMS)["next"]
    assert first["more"] and flat_after
    reads = {"opening": service.edits_queue_sections, "a kind's next page": lambda: service.edits_queue_page(**page, after=after),
             "the Flat view's next page": lambda: service.edits_queue_flat_page(after=flat_after, limit=EDITS_QUEUE_PAGE_ALBUMS)}
    for name, read in reads.items():
        times = {"before": [], "now": []}
        # The first turn is not measured.
        for turn in range(-1, TURNS):
            for label in ("before", "now") if turn % 2 else ("now", "before"):
                monkeypatch.setattr(store, "_KIND_PAGE_SQL", statements[label])
                taken = _timed(read)
                if turn >= 0:
                    times[label].append(taken)
        _told(capsys, name, times)


@pytest.mark.parametrize("albums", [5, 50, 500])
def test_an_approval_of_many_albums_held_changes(queue, capsys, albums):
    """Before, the rows changed with the decision's answer, the counts followed; now they change with the whole read."""
    setup_url, service = queue
    with isolatedPostgres._connect(setup_url) as connection:
        rows = [dict(row) for row in connection.execute(
            "select distinct on (album_key) library_id, album_key, field, disc_number, track_number, current_value, proposed_value"
            " from library.local_album_musicbrainz_correction_rows where mode = 'auto' and field = 'title' and album_key in"
            " (select 'page::' || n from generate_series(1, 5500) n where n %% 9 <> 0)"
            " order by album_key, id limit %s", (albums,)).fetchall()]
    assert len(rows) == albums
    keys = [row["album_key"] for row in rows]
    picked = [{key: value for key, value in row.items() if key != "library_id"} for row in rows]
    times = {"the decision": [], "the counts alone (before)": [], "the whole queue (now)": []}
    for turn in range(-1, 9):
        with isolatedPostgres._connect(setup_url) as connection:
            for row in rows:
                connection.execute(
                    "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field, disc_number,"
                    " track_number, current_value, proposed_value, decision, decided_at) values (%(library_id)s, %(album_key)s,"
                    " %(field)s, %(disc_number)s, %(track_number)s, %(current_value)s, %(proposed_value)s, 'held', %(now)s)"
                    " on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)"
                    " do update set decision = 'held'", {**row, "now": NOW})
            store.recount_albums(connection, keys)
        decided = []
        taken = {"the decision": _timed(lambda: decided.append(service.decide_rows(
            action="approve", section="review", rows=picked, actor_account_id=None)))}
        assert decided == [albums]
        taken["the counts alone (before)"] = _timed(lambda: service.edits_queue_sections(collapsed=frozenset({*KINDS, "whole_album"})))
        taken["the whole queue (now)"] = _timed(service.edits_queue_sections)
        if turn >= 0:
            for label, value in taken.items():
                times[label].append(value)
    _told(capsys, f"{albums} albums' changes approved at once,", times)
