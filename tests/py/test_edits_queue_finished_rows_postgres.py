"""A finished Edits Queue row leaves the queue 7 days after it finished, on real isolated PostgreSQL (0768).

The queue's clock is moved instead of waiting. Nothing is deleted when a row leaves.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from music_app.services import musicbrainz_corrections_postgres as corrections
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_runs_testing import decide_all
from tests.py.test_musicbrainz_corrections_postgres import (
    _corrections,
    _disc_beside_its_main_album,
    _waiting_and_automatic,
    decide_album,
    library_writes_tags,
)
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, _seed
from tests.py.test_musicbrainz_corrections_scale_postgres import SMALL, _add_albums

WEEK = timedelta(days=7)
MINUTE = timedelta(minutes=1)


class _Clock:
    """The one time the queue is read and written at."""

    def __init__(self, monkeypatch):
        self.now: datetime = NOW
        monkeypatch.setattr(corrections, "_utc_now", lambda: self.now)

    def __call__(self) -> datetime:
        return self.now


def _listed(service, section):
    """The section's rows as the page lists them and as its headings count them: always the same."""
    listed, counted = {}, {}
    for group in service.edits_queue(section=section)["kinds"]:
        albums = service.edits_queue_page(section=section, kind=group["kind"], after=None, limit=50)["albums"]
        listed[group["kind"]] = (len(albums), sum(len(album["rows"]) for album in albums))
        counted[group["kind"]] = (group["albums"], group["rows"])
    assert listed == counted, "the headings count exactly the listed rows"
    return listed


def test_an_automatic_change_leaves_seven_days_after_it_was_applied_and_a_new_comparison_does_not_restart_them(
        monkeypatch):
    setup_url, repository, _ids = _corrections(monkeypatch)
    _disc_beside_its_main_album(setup_url)
    library_writes_tags(setup_url, True)
    clock = _Clock(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=clock)
    repository.refresh(observed_at=NOW)
    shown, waiting = _listed(service, "applied"), _listed(service, "review")
    assert shown and waiting == {"album_title": (1, 1), "track_artist_joined": (1, 1)}
    to_write = service.write_count()

    # Three days on the albums are compared again: the changes are the same ones.
    clock.now = NOW + timedelta(days=3)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'recompute'")
        ids = [row["id"] for row in connection.execute("select id from library.local_albums").fetchall()]
    assert repository.refresh(album_ids=ids, observed_at=clock.now) > 0

    clock.now = NOW + WEEK - MINUTE
    assert _listed(service, "applied") == shown, "just under 7 days: still listed"
    clock.now = NOW + WEEK + MINUTE
    assert _listed(service, "applied") == {}, "just over 7 days: gone, with its headings"
    assert _listed(service, "review") == waiting, "a waiting row never leaves by itself"
    assert service.write_count() == to_write, "Write to files still writes them, as after Clear applied"
    assert service.clear_applied(actor_account_id=None) == 0, "and nothing is left to clear"
    assert decide_all(service, action="undo", section="applied") == 0

    # The refresh removes the stored groups that left; the reads stay as they are, and no correction goes.
    repository.refresh(observed_at=clock.now)
    with isolatedPostgres._connect(setup_url) as connection:
        left = connection.execute("select count(*) as groups from library.local_album_musicbrainz_correction_groups"
                                  " where section = 'applied'").fetchone()
        kept = connection.execute("select count(*) as rows from library.local_album_musicbrainz_correction_rows"
                                  " where mode = 'auto'").fetchone()
        totals = connection.execute("select count(*) as rows from library.musicbrainz_correction_group_counts"
                                    " where section = 'applied'").fetchone()
        unfolded = connection.execute("select section, grouping from library.musicbrainz_correction_state_counts"
                                      " group by library_id, section, grouping, leaves_at"
                                      " having count(*) > 1 or sum(row_count) = 0").fetchall()
    assert unfolded == [], "each state's total is one row again"
    assert (left["groups"], totals["rows"]) == (0, 0) and kept["rows"] == 3
    assert (_listed(service, "applied"), _listed(service, "review")) == ({}, waiting)


def _counts(setup_url, album_key):
    """The album's stored groups. The stored totals are always the sum of every album's groups."""
    with isolatedPostgres._connect(setup_url) as connection:
        totals, summed = ([tuple(row.values()) for row in connection.execute(
            f"select section, grouping, sum(album_count)::integer as albums, sum(row_count)::integer as rows from {table}"
            " group by section, grouping having sum(row_count) <> 0 order by section, grouping").fetchall()]
            for table in ("(select * from library.musicbrainz_correction_group_counts union all select id, library_id, section,"
                          " grouping, album_count, row_count, leaves_at from library.musicbrainz_correction_state_counts) counts",
                          "library.local_album_musicbrainz_correction_groups"))
        groups = connection.execute(
            "select section, grouping, row_count from library.local_album_musicbrainz_correction_groups"
            " where album_key = %s", (album_key,)).fetchall()
    assert totals == summed
    return {(row["section"], row["grouping"]): row["row_count"] for row in groups}


@pytest.mark.parametrize("finished", [False, True])
def test_an_album_no_longer_compared_leaves_the_queue_but_for_its_finished_split(monkeypatch, finished):
    setup_url, repository, _ids = _corrections(monkeypatch)
    clock = _Clock(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=clock)
    split = {"one_file_split": (1, 1)} if finished else {}
    if finished:
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(
                "insert into library.replaced_file_changes (library_id, album_key, field, current_value, proposed_value,"
                " kind, run_id, old_files, leaves_at) select library_id, album_key, 'split', 'One.ape', '2',"
                " 'one_file_split', gen_random_uuid(),"
                " '{\"1\": {\"name\": \"One.ape\", \"state\": \"in_bin\", \"reason\": null}}'::jsonb, %s"
                " from library.local_albums where album_key = 'rel-cedar'", (NOW + WEEK,))
    repository.refresh(observed_at=NOW)
    before = _counts(setup_url, "rel-cedar")
    assert {"applied", "review", "needed"} <= {section for section, _grouping in before}
    assert _listed(service, "review") == {"album_title": (1, 1), "track_artist_joined": (1, 1)}
    assert repository.list_summaries()["total"] == 2

    # Its release goes; the album is marked by that change alone.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'")
    repository.refresh(observed_at=NOW)
    assert _counts(setup_url, "rel-cedar") == (
        {("applied", "one_file_split"): 1, ("state_written", "one_file_split"): 1} if finished else {})
    assert _listed(service, "review") == {"album_title": (1, 1)}, "the other album's row still waits"
    assert repository.list_summaries()["total"] == 1
    applied = _listed(service, "applied")
    assert "case" not in applied and applied.items() >= split.items()

    clock.now = NOW + WEEK - MINUTE
    assert _listed(service, "applied").items() >= split.items()
    clock.now = NOW + WEEK + MINUTE
    assert _listed(service, "applied") == {}
    repository.refresh(observed_at=clock.now)
    assert _counts(setup_url, "rel-cedar") == {}


def test_the_queues_counts_belong_to_the_album_alone(monkeypatch):
    setup_url, _repository, _ids = _corrections(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        keys = connection.execute(
            "select pg_get_constraintdef(oid) as key from pg_constraint where contype = 'f'"
            " and conrelid = 'library.local_album_musicbrainz_correction_groups'::regclass").fetchall()
    assert [row["key"] for row in keys] == [
        "FOREIGN KEY (library_id, album_key) REFERENCES library.local_albums(library_id, album_key)"
        " ON UPDATE CASCADE ON DELETE CASCADE NOT VALID"]


def test_an_undone_row_counts_from_its_undo(monkeypatch):
    _setup_url, repository = _waiting_and_automatic(monkeypatch)
    clock = _Clock(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=clock)
    repository.refresh(observed_at=NOW)
    clock.now = NOW + timedelta(days=5)
    assert decide_album(service, "undo", "rel-cedar", "applied") == 1

    clock.now = NOW + WEEK + MINUTE
    assert _listed(service, "applied") == {"case": (1, 1)}, "undone 5 days after it was applied: 5 more days"
    clock.now = NOW + timedelta(days=5) + WEEK - MINUTE
    assert _listed(service, "applied") == {"case": (1, 1)}
    clock.now = NOW + timedelta(days=5) + WEEK + MINUTE
    assert _listed(service, "applied") == {}


def test_a_change_stored_before_its_time_was_recorded_stays_until_it_is_cleared(monkeypatch):
    setup_url, repository = _waiting_and_automatic(monkeypatch)
    clock = _Clock(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=clock)
    repository.refresh(observed_at=NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_correction_rows set applied_at = null")
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'recompute'")
        ids = [row["id"] for row in connection.execute("select id from library.local_albums").fetchall()]
    repository.refresh(album_ids=ids, observed_at=NOW)
    shown = _listed(service, "applied")

    clock.now = NOW + timedelta(days=400)
    repository.refresh(album_ids=ids, observed_at=clock.now)
    assert shown and _listed(service, "applied") == shown, "no time is guessed"
    assert service.clear_applied(actor_account_id=None) > 0
    assert _listed(service, "applied") == {}


def test_an_album_whose_rows_finished_on_different_days_is_counted_once_and_keeps_its_later_row(monkeypatch):
    setup_url, repository = _waiting_and_automatic(monkeypatch)
    clock = _Clock(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=clock)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_tracks set title = 'song 2' where track_key = 'rel-cedar-2'")
    repository.refresh(observed_at=NOW)
    assert _listed(service, "applied")["case"] == (1, 2)
    title = next(row for row in repository.album_rows(album_key="rel-cedar") if row["track_number"] == 2)
    clock.now = NOW + timedelta(days=2)
    assert service.decide_rows(action="undo", section="applied", actor_account_id=None, rows=[
        {name: title[name] for name in ("field", "disc_number", "track_number", "current_value", "proposed_value")}
        | {"album_key": "rel-cedar"}]) == 1

    assert _listed(service, "applied")["case"] == (1, 2), "two leaving times, one album"
    clock.now = NOW + WEEK + MINUTE
    assert _listed(service, "applied")["case"] == (1, 1)
    repository.refresh(observed_at=clock.now)
    assert _listed(service, "applied")["case"] == (1, 1), "removing what left keeps the rest"
    clock.now = NOW + timedelta(days=2) + WEEK + MINUTE
    assert "case" not in _listed(service, "applied")


def test_another_librarys_rows_neither_count_here_nor_keep_or_take_rows_of_this_one(monkeypatch):
    setup_url, repository = _waiting_and_automatic(monkeypatch)
    clock = _Clock(monkeypatch)
    service = MusicBrainzCorrectionService(repository, now=clock)
    repository.refresh(observed_at=NOW)
    shown = _listed(service, "applied")
    with isolatedPostgres._connect(setup_url) as connection:
        # The same album in a second library, applied a day later: its own row, stored group and total.
        other = connection.execute(
            "insert into library.libraries (owner_account_id, name, library_kind)"
            " select owner_account_id, 'Second Library', library_kind from library.libraries"
            " where name = 'Local Library' returning id").fetchone()["id"]
        artist = connection.execute(
            "insert into library.local_artists (library_id, artist_key, name, metadata)"
            " values (%s, 'rel-amber', 'Amberline', '{}'::jsonb) returning id", (other,)).fetchone()["id"]
        connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, %s, 'rel-cedar', 'Amber Cedar', '{}'::jsonb)", (other, artist))
        connection.execute(
            "insert into library.local_album_musicbrainz_corrections (library_id, album_key, signature, source,"
            " correction_count, auto_count, review_count, review_whole, computed_at)"
            " values (%s, 'rel-cedar', 'other', 'musicbrainz', 1, 1, 0, false, %s)", (other, NOW))
        connection.execute(
            "insert into library.local_album_musicbrainz_correction_groups (library_id, album_key, section, grouping,"
            " sort_title, row_count, leaves_at) values (%s, 'rel-cedar', 'applied', 'case', 'amber cedar', 1, %s)",
            (other, NOW + WEEK + timedelta(days=1)))

    def others():
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute(
                "select coalesce(sum(row_count), 0)::integer as rows from library.musicbrainz_correction_group_counts"
                " where library_id = %s", (other,)).fetchone()["rows"]

    assert _listed(service, "applied") == shown and others() == 1
    clock.now = NOW + WEEK + MINUTE
    repository.refresh(observed_at=clock.now)
    assert _listed(service, "applied") == {} and others() == 1, "this library's rows left, the other's stays"
    clock.now += timedelta(days=1)
    repository.refresh(observed_at=clock.now)
    assert others() == 0


def test_the_next_page_and_the_row_jump_pass_over_albums_that_left(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    clock = _Clock(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Scale', %s)", (GROUP, NOW))
    _add_albums(setup_url, 1, SMALL)
    repository = corrections.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    clock.now = NOW + timedelta(days=1)
    # Albums 5 and 9 are undone a day later: the others leave first.
    assert repository.decide(decision="undone", from_states=("applied",), actor_account_id=None, observed_at=clock.now,
                             rows=[{"album_key": f"scale::{n}", "field": "album", "disc_number": 0, "track_number": 0,
                                    "current_value": f"album {n}", "proposed_value": f"Album {n}"} for n in (5, 9)]) == 2
    clock.now = NOW + WEEK + MINUTE

    def page(after=None, through=None):
        found = repository.kind_pages(section="applied", kinds=["case"], after=after, limit=1, rows=50,
                                      through=through)["case"]
        return [album["album_key"] for album in found["albums"]], found["more"], found["reached"]

    assert repository.kinds(sections=("applied",))[0]["applied"] == [{"kind": "case", "albums": 2, "rows": 2}]
    assert page(through="scale::9") == (["scale::5"], True, False)
    assert page(after=("album 5", "scale::5"), through="scale::9") == (["scale::9"], False, True)
    assert page(through="scale::8")[2] is True, "a jump to an album that left does not page on"
