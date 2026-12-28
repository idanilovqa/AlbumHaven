"""Before and after an album's title and edition are one change of the Edits Queue, on real PostgreSQL at 14,500 albums:
a page of the queue, storing the groups with a save, and Undo and Redo, each by turns with the statements before it.
Prints its numbers; asserts correctness, never a time."""
from __future__ import annotations

import json
from statistics import median
from time import perf_counter

from music_app.services import musicbrainz_corrections_postgres as corrections
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_corrections_scale_postgres import _add_albums
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

ALBUMS = 14500
ROWS = "library.local_album_musicbrainz_correction_rows"
TITLES = f", {corrections._TITLE_ROW_SQL}"
ARTISTS = "listed.joined and listed.field in ('album_artist', 'artist')"
AFTER = {name: getattr(corrections, name) for name in ("_STORE_GROUPS_SQL", "_KIND_PAGE_SQL")}
BEFORE = {name: sql.replace(TITLES, "").replace(ARTISTS, "listed.joined") for name, sql in AFTER.items()}
VERSIONS = {"before": BEFORE, "after": AFTER}


def _turns(monkeypatch, work, runs):
    """``work`` by turns with either version's statements, in milliseconds: the median and the longest."""
    taken = {name: [] for name in VERSIONS}
    for turn in range(2 * runs):
        name = "before" if turn % 4 in (0, 3) else "after"
        for constant, sql in VERSIONS[name].items():
            monkeypatch.setattr(corrections, constant, sql)
        started = perf_counter()
        work()
        taken[name].append((perf_counter() - started) * 1000)
    return {name: [round(median(times), 2), round(max(times), 2)] for name, times in taken.items()}


def test_what_joining_a_title_and_its_edition_costs(monkeypatch, capsys):
    report = {}
    try:
        _measure(monkeypatch, report)
    finally:
        with capsys.disabled():
            print("\nTITLE-EDITION " + json.dumps(report))


def _measure(monkeypatch, report):
    assert AFTER["_KIND_PAGE_SQL"].count(TITLES) == 3 and AFTER["_KIND_PAGE_SQL"].count(ARTISTS) == 1
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    repository = corrections.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url),
        on_change=lambda _keys: None)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    _add_albums(setup_url, 1, ALBUMS)
    paired, plain = ([f"scale::{first + number}" for number in range(500)] for first in (1000, 9000))
    joined = [f"scale::{number}" for number in range(100, 7001)]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            f"insert into {ROWS} (library_id, album_key, field, disc_number, track_number, current_value, proposed_value, kind, mode)"
            f" select library_id, album_key, 'edition', 0, 0, '', 'Live', 'edition_suffix', 'auto' from {ROWS}"
            " where field = 'album' and album_key = any(%s)", (joined,))
        connection.execute(f"update {ROWS} set joined_kind = 'case' where field in ('album', 'edition') and album_key = any(%s)",
                           (joined,))
        for first in range(0, len(joined), 500):
            corrections.recount_albums(connection, joined[first:first + 500])
    with isolatedPostgres._connect(setup_url) as connection:
        connection.autocommit = True
        connection.execute("vacuum (analyze)")

    def page(keys):
        with isolatedPostgres._connect(setup_url) as connection:
            rows = connection.execute(corrections._KIND_PAGE_SQL, {"sections": ["applied"], "kinds": ["case"], "now": NOW,
                                                                   "patterns": None, "album_keys": keys}).fetchall()
            assert len(rows) == len(keys)

    def stored(keys):
        with isolatedPostgres._connect(setup_url) as connection:
            corrections.recount_albums(connection, keys)

    change = {"album_key": "scale::1200", "field": "album", "disc_number": 0, "track_number": 0,
              "current_value": "album 1200", "proposed_value": "Album 1200"}

    def undo_and_redo():
        for action in ("undo", "redo"):
            assert service.decide_rows(action=action, section="applied", rows=[change], actor_account_id=None) == 2

    for name, keys in (("title and edition", paired), ("title alone", plain)):
        report[f"page of 50 albums, {name}"] = _turns(monkeypatch, lambda keys=keys: page(keys[:50]), 21)
        report[f"store 1 album, {name}"] = _turns(monkeypatch, lambda keys=keys: stored(keys[:1]), 31)
        report[f"store 500 albums, {name}"] = _turns(monkeypatch, lambda keys=keys: stored(keys), 11)
    report["undo and redo of one album"] = _turns(monkeypatch, undo_and_redo, 21)
    report["edits queue read"] = _turns(monkeypatch, lambda: service.edits_queue_sections(), 15)
    [listed] = [group for group in repository.kinds(section="applied")[0] if group["kind"] == "case"]
    assert listed["rows"] >= 2 * 6900
