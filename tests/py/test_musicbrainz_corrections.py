"""MusicBrainz data corrections and the Edits Queue (Delivery 2, S4), without a database."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from music_app.services.edits_queue_states import choices
from music_app.services.musicbrainz_corrections import (
    MusicBrainzCorrectionService,
    label_rows,
    next_auto_submit_at,
)

NOW = datetime(2026, 11, 16, 10, 20, tzinfo=timezone.utc)


def test_every_field_a_stored_row_may_hold_has_a_label():
    # The fields the database accepts, from the newest migration naming them: a row whose field had no label failed
    # the whole Edits Queue page.
    from pathlib import Path

    named = [found.group(1) for migration in sorted(Path("migrations/postgres").glob("[0-9]*.sql"))
             if (found := re.search(r"correction_rows_field_check check \(field in \(([^)]*)\)",
                                    migration.read_text(encoding="utf-8")))]
    # Later migrations add a field to the list they find (0760's edition, 0955's release).
    fields = [*re.findall(r"'(\w+)'", named[-1]), "edition", "release"]
    assert {"file", "folder", "cue", "cue_replace", "split", "bonus_disc"} <= set(fields)
    labels = {field: label_rows([{"field": field, "kind": "other", "disc_number": 0, "track_number": 0}])[0]["label"]
              for field in fields}
    assert all(label[:1].isupper() for label in labels.values()), labels
    assert (labels["cue"], labels["cue_replace"], labels["bonus_disc"]) == ("CUE sheet", "Replace CUE sheet", "Bonus disc")


def test_a_finished_changes_old_files_reach_the_page_as_words_only():
    from music_app.services.musicbrainz_corrections import _with_old_file

    finished = {"old_files": {"4": {"name": "Low Tide.ape", "state": "in_bin", "reason": None}}}
    assert _with_old_file([finished, {"old_files": None}, {}]) == [
        {"old_file": "“Low Tide.ape” was moved to the Recycle Bin."}, {}, {}]


def test_rows_are_labelled_by_tag_and_name_their_disc_only_when_there_are_several():
    one_disc = label_rows([{"field": "album", "disc_number": 0, "track_number": 0},
                           {"field": "title", "disc_number": 1, "track_number": 3}])
    two_discs = label_rows([{"field": "artist", "disc_number": 1, "track_number": 1},
                            {"field": "title", "disc_number": 2, "track_number": 4}])

    assert [row["label"] for row in one_disc] == ["Album title", "Track 3 title"]
    assert [row["label"] for row in two_discs] == ["Disc 1, track 1 artist", "Disc 2, track 4 title"]


def test_auto_submit_is_due_hourly_from_when_it_was_switched_on_and_never_while_off():
    on = {"auto_submit_bulks": True, "changed_at": NOW}

    assert next_auto_submit_at(on, NOW) == NOW + timedelta(hours=1)
    assert next_auto_submit_at(on, NOW + timedelta(minutes=61)) == NOW + timedelta(hours=2)
    assert next_auto_submit_at({"auto_submit_bulks": False, "changed_at": NOW}, NOW) is None
    assert next_auto_submit_at({"auto_submit_bulks": True, "changed_at": None}, NOW) is None


class Repository:
    def __init__(self):
        self.decisions = []

    def settings(self):
        return {"auto_submit_bulks": True, "changed_at": NOW - timedelta(minutes=30), "newest_row_id": 31}

    def kinds(self, *, sections):
        return {section: [{"kind": "case", "albums": 1, "rows": 2}] for section in sections}, 4

    def album_rows(self, *, album_key):
        # Each row carries the library's Data Corrections setting, read in the same statement.
        return [{**ROW, "album_key": album_key, "kind": "case", "mode": "auto" if "auto" in album_key else "review",
                 "state": "applied", "writes_automatic": album_key.endswith("tags")}]

    def kind_pages(self, **kwargs):
        self.pages = kwargs
        return {kind: {"albums": [{"album_key": "lumor", "rows": []}], "more": False} for kind in kwargs["kinds"]}

    def decide(self, **kwargs):
        self.decisions.append(kwargs)
        return 1

    def start(self, **kwargs):
        self.runs = [*getattr(self, "runs", []), kwargs]
        return {"action": kwargs["action"], "checked_changes": 0, "total_changes": 4300, "completed_at": None,
                "failed": False}


ROW = {"album_key": "a", "field": "title", "disc_number": 1, "track_number": 2, "current_value": "x",
       "proposed_value": "X"}


def test_row_decisions_record_what_they_change_and_from_which_states():
    repository = Repository()
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    service.decide_rows(action="undo", section="applied", rows=[ROW], actor_account_id=7)
    service.decide_rows(action="approve", section="review", rows=[ROW], actor_account_id=7)
    service.decide_rows(action="unapprove", section="review", rows=[ROW], actor_account_id=7)
    service.decide_rows(action="redo", section="applied", rows=[ROW], actor_account_id=7)

    assert [(item["decision"], item["from_states"], item["rows"])
            for item in repository.decisions] == [
        ("undone", ("applied",), [ROW]),
        ("approved", ("pending",), [ROW]),
        (None, ("approved",), [ROW]),
        ("redo", ("undone",), [ROW]),
    ]
    assert all(item["actor_account_id"] == 7 and item["observed_at"] == NOW for item in repository.decisions)


def test_all_of_the_queue_is_one_run_over_the_sections_its_action_is_for():
    repository = Repository()
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    started = service.start_decision_run(action="undo", section=None, actor_account_id=7)
    service.start_decision_run(action="approve", section=None, actor_account_id=7)
    service.start_decision_run(action="undo", section="applied", actor_account_id=7)

    assert started == {"action": "undo", "checked": 0, "total": 4300, "running": True, "failed": False}
    assert [(run["action"], run["sections"]) for run in repository.runs] == [
        ("undo", ["review", "applied"]), ("approve", ["review"]), ("undo", ["applied"])]
    assert all(run["actor_account_id"] == 7 and run["observed_at"] == NOW for run in repository.runs)
    assert repository.decisions == [], "nothing is decided by the request itself"

    service.start_decision_run(action="undo", section=None, actor_account_id=7, seen=(31, NOW), rests=[
        {"section": "review", "kind": "case", "after": ("a title", "album 1"), "before": 2, "changes": 80},
        {"section": "applied", "kind": "loose_track", "after": ("an artist", "loose-track:12"), "before": 1, "changes": 6},
        {"section": "applied", "kind": "spacing", "after": None, "before": 0, "changes": 4}])
    assert {key: repository.runs[-1][key] for key in ("sections", "seen", "rests")} == {
        "sections": ["applied", "review"], "seen": (31, NOW), "rests": [
            {"section": "review", "kind": "case", "after_title": "a title", "after_key": "album 1", "after_track": 0,
             "before": 2, "changes": 80},
            {"section": "applied", "kind": "loose_track", "after_title": "an artist", "after_key": "loose-track:12",
             "after_track": 12, "before": 1, "changes": 6},
            {"section": "applied", "kind": "spacing", "after_title": "", "after_key": "", "after_track": 0,
             "before": 0, "changes": 4}]}


@pytest.mark.parametrize("action,section", [("approve", "applied"), ("unapprove", "applied"),
                                            ("undo", "elsewhere"), ("skip", "review")])
def test_automatic_rows_are_only_undone_and_there_is_no_other_action(action, section):
    repository = Repository()

    with pytest.raises((ValueError, KeyError)):
        MusicBrainzCorrectionService(repository).decide_rows(action=action, section=section, rows=[ROW],
                                                             actor_account_id=7)
    assert repository.decisions == []


def test_the_edits_queue_names_its_next_run_and_what_write_to_files_writes():
    service = MusicBrainzCorrectionService(Repository(), now=lambda: NOW)

    repository = service._repository
    assert service.edits_queue(section="applied") == {"section": "applied", "kinds": [
        {"kind": "case", "albums": 1, "rows": 2}], "write_count": 4,
        "settings": {"auto_submit_bulks": True, "next_run_at": NOW + timedelta(minutes=30)}, "refreshing": None,
        "flat_ready": False,
        "states_ready": False, "choices": choices(automatic=False),
        "measuring": None, "deciding": None, "seen": (31, NOW),
        "pages": {"case": {"albums": [{"album_key": "lumor", "rows": []}], "more": False}}}
    assert repository.pages == {"section": "applied", "kinds": ["case"], "after": None, "limit": 50, "rows": 50}, \
        "a first page ends at about 50 rows"
    assert service.edits_queue(section="applied", collapsed=frozenset({"case"}))["pages"] == {}
    with pytest.raises(ValueError):
        service.edits_queue(section="everything")
    assert service.submit_due_bulk_corrections() == 0


def test_a_page_marks_the_changes_stored_since_the_queue_was_read():
    repository = Repository()
    change = lambda **stored: {"field": "title", "disc_number": 1, "track_number": 1, "kind": "case", **stored}
    repository.kind_pages = lambda **_asked: {"case": {"more": False, "albums": [{"album_key": "lumor", "rows": [
        change(row_id=31), change(row_id=32), change(row_id=None), change(asked_at=NOW),
        change(asked_at=NOW + timedelta(seconds=1))]}]}}
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    read = lambda **seen: [row.get("late") for row in service.edits_queue_page(
        section="review", kind="case", after=None, limit=50, **seen)["albums"][0]["rows"]]

    assert read(seen=(31, NOW)) == [False, True, False, False, True]
    assert read() == [None] * 5


def test_the_one_page_edits_queue_reads_both_sections_waiting_first_and_the_settings_once():
    service = MusicBrainzCorrectionService(Repository(), now=lambda: NOW)

    queue = service.edits_queue_sections(collapsed=frozenset({"case"}))

    assert list(queue["sections"]) == ["review", "applied"]
    assert all(part == {"kinds": [{"kind": "case", "albums": 1, "rows": 2}], "pages": {}} for part in queue["sections"].values())
    assert queue["write_count"] == 4
    assert queue["settings"] == {"auto_submit_bulks": True, "next_run_at": NOW + timedelta(minutes=30)}
    assert list(service.edits_queue_sections()["sections"]["applied"]["pages"]) == ["case"]


def test_an_albums_automatic_changes_say_whether_the_library_writes_them():
    # Display only lists automatic changes; Write in tags queues them for Write to files and the hourly run.
    service = MusicBrainzCorrectionService(Repository(), now=lambda: NOW)

    assert service.get_correction(album_key="auto-display")["writes_automatic"] is False
    assert service.get_correction(album_key="auto-tags")["writes_automatic"] is True
    assert "writes_automatic" not in service.get_correction(album_key="waiting"), \
        "an album with no automatic change names no setting"


def test_tag_edits_refresh_stored_corrections_in_the_background(monkeypatch):
    from music_app.services import (
        library_browse_postgres,
        musicbrainz_corrections_postgres as store,
        problematic_index,
        state,
    )

    scheduled = []
    monkeypatch.setattr(store, "schedule_correction_refresh", lambda url, **_options: scheduled.append(url))
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda repository: None)
    monkeypatch.setattr(library_browse_postgres, "invalidate_postgres_utility_projection_cache", lambda **_: None)
    for name in ("queue_journaled_relation_drain", "invalidate_problematic_albums_payload_cache",
                 "invalidate_utility_rules_payload_cache", "invalidate_postgres_utility_projection_cache"):
        monkeypatch.setattr(state, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(state, "library_browse_postgres_is_effective", lambda config: False)

    # A watcher or tag edit with its track paths, and one without them.
    library_browse_postgres.refresh_postgres_utility_projections_after_edit(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://s4"}, track_paths=["a.flac"])
    state.invalidate_targeted_library_projections(
        {}, {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://s4-other"}, revision=1, affected_album_keys=())
    # Without a database there is nothing to refresh.
    library_browse_postgres.refresh_postgres_utility_projections_after_edit({}, track_paths=["a.flac"])
    state.invalidate_targeted_library_projections({}, {}, revision=2, affected_album_keys=())

    assert scheduled == ["postgresql://s4", "postgresql://s4-other"]


def test_background_refreshes_run_only_where_enabled_and_fold_requests_into_one_more_run(monkeypatch):
    import threading

    from music_app.services import musicbrainz_corrections_postgres as store

    started, release, runs = threading.Event(), threading.Event(), []

    class Repository:
        def __init__(self, config):
            self.url = config["ALBUM_HAVEN_APP_DATABASE_URL"]

        def refresh(self):
            runs.append(self.url)
            started.set()
            release.wait(5)

    monkeypatch.setattr(store, "MusicBrainzCorrectionsPostgresRepository", Repository)
    monkeypatch.setattr(store, "_REFRESH_ENABLED", set())
    monkeypatch.setattr(store, "_REFRESH_RUNNING", {})

    store.schedule_correction_refresh("postgresql://other")
    store.enable_background_correction_refresh("postgresql://s4")
    assert started.wait(5)
    store.schedule_correction_refresh("postgresql://s4")
    store.schedule_correction_refresh("postgresql://s4")
    release.set()
    for _ in range(100):
        if not store._REFRESH_RUNNING:
            break
        threading.Event().wait(0.05)

    assert runs == ["postgresql://s4", "postgresql://s4"]


def test_a_save_hands_its_refresh_to_a_waiting_thread_and_starts_none(monkeypatch):
    """Starting a thread costs the save milliseconds: it waits until the new thread has run."""
    import threading

    from music_app.services import musicbrainz_corrections_postgres as store

    refreshed = []
    monkeypatch.setattr(store, "sleep", lambda _seconds: None)
    monkeypatch.setattr(store.MusicBrainzCorrectionsPostgresRepository, "refresh",
                        lambda self, **_options: refreshed.append(threading.get_ident()) or 0)
    monkeypatch.setattr(store, "_REFRESH_ENABLED", {"postgresql://s4"})
    monkeypatch.setattr(store, "_REFRESH_RUNNING", {})
    started, start = [], threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(self.name) or start(self))

    def saved():
        store.schedule_correction_refresh("postgresql://s4", after_seconds=store.AFTER_SAVE_SECONDS)
        for _ in range(100):
            if not store._REFRESH_RUNNING:
                return
            threading.Event().wait(0.05)

    saved()  # the application's own start does this before the first save
    del started[:]
    saved()
    saved()

    assert started == [], "A save started a thread."
    assert len(refreshed) == 3 and len(set(refreshed)) == 1 and refreshed[0] != threading.get_ident()


def test_a_starts_refresh_waits_for_the_first_pages_then_runs_and_a_saves_never_waits_for_requests(monkeypatch):
    """Started at once, the refresh of a start read the database beside the start's first pages."""
    import threading

    from music_app.services import foreground_requests
    from music_app.services import musicbrainz_corrections_postgres as store

    events, request_done = [], threading.Event()

    def between_requests():
        events.append("waited for requests")
        assert request_done.wait(5)

    def settled():
        for _ in range(100):
            if not store._REFRESH_RUNNING:
                return
            threading.Event().wait(0.05)

    monkeypatch.setattr(store, "sleep", lambda seconds: events.append(("slept", seconds)))
    monkeypatch.setattr(foreground_requests, "wait_between_requests", between_requests)
    monkeypatch.setattr(store.MusicBrainzCorrectionsPostgresRepository, "refresh",
                        lambda self, **_options: events.append("refreshed") or 0)
    monkeypatch.setattr(store, "_REFRESH_ENABLED", set())
    monkeypatch.setattr(store, "_REFRESH_RUNNING", {})
    monkeypatch.setattr(store, "_ON_CHANGE", {})

    store.enable_background_correction_refresh("postgresql://s4", after_seconds=5.0)
    for _ in range(100):
        if "waited for requests" in events:
            break
        threading.Event().wait(0.05)
    assert events == [("slept", 5.0), "waited for requests"], "The refresh ran beside a request in flight."
    # A save during the wait is taken by the same run, which starts once its request has been answered.
    store.schedule_correction_refresh("postgresql://s4", after_seconds=store.AFTER_SAVE_SECONDS)
    request_done.set()
    settled()
    assert events == [("slept", 5.0), "waited for requests", "refreshed"]

    del events[:]
    store.schedule_correction_refresh("postgresql://s4", after_seconds=store.AFTER_SAVE_SECONDS)
    settled()
    assert events == [("slept", store.AFTER_SAVE_SECONDS), "refreshed"]


def test_a_saves_refresh_starts_after_the_save_and_one_run_takes_every_request_made_meanwhile(monkeypatch):
    """Started at once, the refresh ran beside the save that asked for it, and the save's last steps waited for it."""
    import threading

    from music_app.services import library_browse_postgres
    from music_app.services import musicbrainz_corrections_postgres as store

    waits, waiting, go_on, runs = [], threading.Event(), threading.Event(), []

    def sleep(seconds):
        waits.append(seconds)
        waiting.set()
        assert go_on.wait(5)

    monkeypatch.setattr(store, "sleep", sleep)
    monkeypatch.setattr(store.MusicBrainzCorrectionsPostgresRepository, "refresh",
                        lambda self, **_options: runs.append(self._database_url) or 0)
    monkeypatch.setattr(store, "_REFRESH_ENABLED", {"postgresql://s4"})
    monkeypatch.setattr(store, "_REFRESH_RUNNING", {})

    library_browse_postgres.schedule_musicbrainz_correction_refresh("postgresql://s4")
    assert waiting.wait(5)
    library_browse_postgres.schedule_musicbrainz_correction_refresh("postgresql://s4")
    assert runs == [], "The refresh ran while its save was finishing."
    go_on.set()
    for _ in range(100):
        if not store._REFRESH_RUNNING:
            break
        threading.Event().wait(0.05)

    # The second request came during the wait: the run starts the same time after it, not after the first.
    assert waits[0] == store.AFTER_SAVE_SECONDS >= 1 and len(waits) == 2
    assert store.AFTER_SAVE_SECONDS - 0.5 < waits[1] <= store.AFTER_SAVE_SECONDS
    assert runs == ["postgresql://s4"]


def test_a_refresh_waits_from_the_last_request_of_a_save_and_never_without_end(monkeypatch):
    """A save publishes its folders one after another, each asking for the refresh: started the wait after the
    first, it ran beside the later folders' publications."""
    from music_app.services import musicbrainz_corrections_postgres as store

    clock, waits = [100.0], []

    def sleep(seconds):
        waits.append(round(seconds, 3))
        clock[0] += seconds
        if len(waits) <= asks_during_waits:  # the next folder's commit, 0.4 s before this wait ends
            store._REFRESH_ASKED["postgresql://s4"] = (len(waits), clock[0] - 0.4)

    monkeypatch.setattr(store, "sleep", sleep)
    monkeypatch.setattr(store, "monotonic", lambda: clock[0])
    monkeypatch.setattr(store, "_REFRESH_ASKED", {"postgresql://s4": (0, 99.9)})

    asks_during_waits = 0
    store._wait_for_the_last_request("postgresql://s4", store.AFTER_SAVE_SECONDS)
    assert waits == [1.0], "A refresh nobody asked for again waited twice."

    del waits[:]
    asks_during_waits = 3
    store._REFRESH_ASKED["postgresql://s4"] = (0, clock[0])
    store._wait_for_the_last_request("postgresql://s4", store.AFTER_SAVE_SECONDS)
    assert waits == [1.0, 0.6, 0.6, 0.6], "The refresh did not start 1.0 s after the last folder's commit."

    del waits[:]
    asks_during_waits = 1000
    store._REFRESH_ASKED["postgresql://s4"] = (0, clock[0])
    started = clock[0]
    store._wait_for_the_last_request("postgresql://s4", store.AFTER_SAVE_SECONDS)
    assert clock[0] - started <= store.AFTER_SAVE_SECONDS + store.LONGEST_EXTRA_WAIT_SECONDS + 1e-6
    assert len(waits) < 30, "Saves that never stop held the refresh back without end."


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _Connection:
    def __init__(self, rows):
        self.rows, self.queries = rows, []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params):
        self.queries.append(params)
        return _Cursor(self.rows)


def test_cards_get_display_fields_only_where_the_corrected_value_differs():
    from music_app.services.musicbrainz_correction_display import project_correction_display

    connection = _Connection([{"album_key": "a", "corrected_title": "Harvesting", "corrected_album_artist": None},
                              {"album_key": "b", "corrected_title": "Same", "corrected_album_artist": "Band"}])
    payload = {"groups": [{"albums": [{"key": "a", "name": "Harvsting", "album_artist": "Band"},
                                      {"key": "b", "name": "Same", "album_artist": "band"},
                                      {"key": "c", "name": "Other", "album_artist": "Band"}]}]}

    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, payload,
                               connect=lambda _url: connection)

    a, b, c = payload["groups"][0]["albums"]
    assert (a["name"], a["display_title"]) == ("Harvsting", "Harvesting") and "display_artist" not in a
    assert "display_title" not in b and b["display_artist"] == "Band"
    assert set(c) == {"key", "name", "album_artist"}, "an untouched album carries no extra bytes"
    assert connection.queries == [{"album_keys": ["a", "b", "c"]}], "one read per response"


def test_cards_show_the_corrected_year_only_where_it_differs_from_the_shown_year():
    from music_app.services.musicbrainz_correction_display import project_correction_display

    connection = _Connection([{"album_key": "a", "corrected_title": None, "corrected_album_artist": None,
                               "corrected_release_year": 1977},
                              {"album_key": "b", "corrected_title": None, "corrected_album_artist": None,
                               "corrected_release_year": 1994}])
    payload = {"albums": [{"key": "a", "name": "A", "album_artist": "Band", "year": 1994, "display_year": "1994"},
                          {"key": "b", "name": "B", "album_artist": "Band", "year": 1994, "display_year": "1994"}]}

    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, payload,
                               connect=lambda _url: connection)

    a, b = payload["albums"]
    assert (a["year"], a["display_year"]) == (1994, "1977"), "the tag year stays; the shown year is corrected"
    assert b["display_year"] == "1994" and "display_title" not in b


def test_search_matches_the_corrected_values_through_their_own_prefiltered_indexes():
    from music_app.services.library_browse_postgres import _search_preview_sql

    sql = " ".join(_search_preview_sql(use_utf8_prefilter=True).split()).lower()
    migration = (__import__("pathlib").Path(__file__).resolve().parents[2]
                 / "migrations" / "postgres" / "0198_add_musicbrainz_correction_rows_and_decisions.sql").read_text(
        encoding="utf-8").lower()

    for column in ("library.local_albums.corrected_title", "library.local_albums.corrected_album_artist",
                   "library.local_tracks.corrected_title", "library.local_tracks.corrected_artist"):
        assert f"lower(btrim(coalesce({column}, ''))) like lower(%(query_like)s)" in sql
    for column in ("corrected_title", "corrected_artist"):
        assert (f"library.search_utf8_hex( lower(btrim(coalesce(library.local_tracks.{column}, ''))))"
                not in sql)
        assert f"library.search_utf8_hex(lower(btrim(coalesce(library.local_tracks.{column}, ''))))" in sql
        assert f"library.search_utf8_hex(lower(btrim(coalesce({column}, '')))) %i.gin_trgm_ops" in migration
    # Album arms name their column non-null so the planner can use 0254's partial indexes.
    album_migration = " ".join((__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
                                / "0254_add_musicbrainz_corrected_album_search_indexes.sql").read_text(encoding="utf-8").lower().split())
    for column in ("corrected_title", "corrected_album_artist"):
        assert f"(library.local_albums.{column} is not null and lower(btrim(coalesce(library.local_albums.{column}" in sql
        assert f"( (lower(btrim(coalesce({column}, '')))) %i.gin_trgm_ops ) where {column} is not null" in album_migration


class _DataError(Exception):
    sqlstate = "21000"


def _marked_store(monkeypatch, fails, count=5, run_id=None, counted=None):
    from music_app.services import musicbrainz_corrections_postgres as store

    marks = {number: number for number in range(1, count + 1)}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def execute(self, sql, params=None):
            rows = []
            if sql is store._MARKS_SQL:
                after = (params or {}).get("after", 0)
                rows = [{"id": key, "album_id": value, "run_id": run_id} for key, value in sorted(marks.items())
                        if key > after][:params["limit"]]
            elif sql is store._CLEAR_MARKS_SQL:
                for key in params["mark_ids"]:
                    marks.pop(key, None)
            elif sql is store._CHECK_RUNS_SQL and counted is not None:
                counted.append(params["run_ids"])
            elif sql is store._UPKEEP_DUE_SQL:
                rows = [dict.fromkeys(("left_groups", "left_written", "left_loose", "loose_capitals", "search_texts", "flat_order", "states", "state_counts"), False)]
            return type("Result", (), {"fetchall": lambda _self: rows, "fetchone": lambda _self: next(iter(rows), None)})()

    repository = store.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://s4"}, connect=lambda _url: Connection())

    def refresh_albums(_connection, album_ids, _now):
        for album_id in album_ids:
            fails(album_id)
        return len(album_ids), ()

    monkeypatch.setattr(repository, "_refresh_albums", refresh_albums)
    return repository, marks


def test_one_album_that_cannot_be_stored_never_stops_the_others_refresh(monkeypatch, caplog):
    def fails(album_id):
        if album_id == 3:
            raise _DataError("more than one row returned by a subquery used as an expression")

    repository, marks = _marked_store(monkeypatch, fails)

    with caplog.at_level("WARNING"):
        assert repository.refresh() == 4

    assert marks == {3: 3}, "only the failed album waits for the next refresh"
    assert "album 3" in caplog.text and "_DataError" in caplog.text and "21000" in caplog.text


def test_a_database_outage_is_not_retried_album_by_album(monkeypatch):
    attempts = []

    def fails(album_id):
        attempts.append(album_id)
        raise ConnectionError("down")

    repository, marks = _marked_store(monkeypatch, fails)

    with pytest.raises(ConnectionError):
        repository.refresh()
    assert attempts == [1] and len(marks) == 5


def test_a_run_s_progress_is_counted_with_every_batch(monkeypatch):
    from music_app.services import musicbrainz_corrections_postgres as store

    counted = []
    repository, _marks = _marked_store(monkeypatch, lambda _album: None, count=25, run_id=7, counted=counted)

    assert repository.refresh() == 25
    assert [len(runs) for runs in counted] == [store.REFRESH_BATCH_MARKS, store.REFRESH_BATCH_MARKS, 5]
    assert {run for runs in counted for run in runs} == {7}


def test_a_request_waits_for_one_small_batch_of_a_refresh_and_no_other_batch_starts_beside_it(monkeypatch):
    # 500 marked albums at the 22 ms a real comparison takes: whatever the request needs (the corrections lock, the
    # interpreter) is free after the batch it arrived in, well inside the 1000 ms an interactive change may take.
    from music_app.services import foreground_requests
    from music_app.services import musicbrainz_corrections_postgres as store

    seconds_an_album, compared, aside = 0.022, [], []
    request = foreground_requests.foreground_request()

    def album(album_id):
        compared.append(album_id)
        if album_id == 215:  # a request arrives in the middle of the work
            request.__enter__()

    def step_aside():
        if foreground_requests.busy():
            aside.append(len(compared))
            request.__exit__(None, None, None)

    monkeypatch.setattr(store.foreground_requests, "step_aside", step_aside)
    repository, marks = _marked_store(monkeypatch, album, count=500)

    assert repository.refresh() == 500 and not marks and compared == sorted(compared)
    assert len(aside) == 1, "the refresh steps aside at the end of the batch the request arrived in"
    assert (aside[0] - 215 + store.REFRESH_BATCH_MARKS) * seconds_an_album < 0.5


@pytest.mark.parametrize("artist, shown", [("Robin Example", "Robin Example & Casey Example"), ("Guest Singer", "Guest Singer")])
def test_a_listen_of_a_joint_credit_names_the_track_artist_as_the_player_shows_it(artist, shown):
    # The web player sends the track's artist as the album artist too: only the library's tag tells a guest's track.
    from contextlib import nullcontext

    from music_app.services.musicbrainz_correction_display import with_corrected_listen_names

    row = {"tag_album_artist": "Robin Example", "artist_credit": [
        {"name": "Robin Example", "artist_name": "Robin Example", "join_phrase": " & "},
        {"name": "Casey Example", "artist_name": "Casey Example", "join_phrase": ""}]}
    connection = SimpleNamespace(execute=lambda _sql, _params: SimpleNamespace(fetchone=lambda: row))
    sent = with_corrected_listen_names({"ALBUM_HAVEN_APP_DATABASE_URL": "unused"},
                                       {"path": "01.mp3", "artist": artist, "album_artist": artist}, library_id=7,
                                       connect=lambda _url: nullcontext(connection))
    assert sent == {"path": "01.mp3", "artist": shown, "album_artist": "Robin Example & Casey Example"}


def test_an_undo_from_log_history_compares_its_albums_after_the_decision_and_survives_a_failed_comparison(monkeypatch):
    from contextlib import contextmanager, nullcontext

    from music_app.services import musicbrainz_corrections_postgres as store

    steps, told = [], []

    @contextmanager
    def transaction(_connection):
        steps.append("begin")
        yield
        steps.append("commit")

    class Connection:
        def execute(self, sql, params=None):
            if sql == store._UNDO_WRITTEN_SQL:
                steps.append("decide")
                return SimpleNamespace(fetchone=lambda: {"decided": 1, "album_keys": ["harbor"]})
            if sql == store._ALBUM_IDS_SQL:
                assert params == {"library_id": 7, "album_keys": ["harbor"]}
                return SimpleNamespace(fetchall=lambda: [{"id": 41}])
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    def compare(_connection, ids, _now):
        steps.append(("compare", ids))
        if fails:
            raise RuntimeError("deadlock")
        return 1, ("harbor",)

    monkeypatch.setattr(store, "_transaction", transaction)
    repository = store.MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "unused"}, connect=lambda _url: nullcontext(Connection()))
    monkeypatch.setattr(repository, "_store_derived", lambda _connection, _keys: ())
    monkeypatch.setattr(repository, "_refresh_albums", compare)
    monkeypatch.setattr(repository, "_changed", told.append)
    folds = []
    monkeypatch.setattr(store, "schedule_correction_refresh", lambda url, **options: folds.append((url, options)))
    for fails in (False, True):
        steps.clear()
        assert repository.undo_written(library_id=7, rows=[{"album_key": "harbor"}], actor_account_id=3,
                                       observed_at=datetime(2026, 1, 2, tzinfo=timezone.utc)) == 1
        assert steps[:5] == ["begin", "decide", "commit", "begin", ("compare", [41])]
    assert told == [("harbor",), ()]
    # Each decision asks the background for one pass: it folds the states' totals the decision moved.
    assert folds == [("unused", {"after_seconds": store.AFTER_SAVE_SECONDS, "between_requests": True})] * 2


def test_a_page_of_the_corrections_list_after_the_first_reads_no_totals():
    from music_app.services import musicbrainz_corrections_postgres as store

    assert "musicbrainz_correction_group_counts" in store._summary_page_sql()
    assert "musicbrainz_correction_group_counts" not in store._summary_page_sql(counted=False)


def test_a_refresh_steps_aside_outside_its_transaction_and_never_waits_for_long(monkeypatch):
    # A request needing the corrections lock is never waited for while the refresh holds it, and steady traffic only
    # slows the refresh.
    from contextlib import contextmanager

    from music_app.services import foreground_requests
    from music_app.services import musicbrainz_corrections_postgres as store

    held, seen = [], []

    @contextmanager
    def transaction(_connection):
        held.append(True)
        try:
            yield
        finally:
            held.pop()

    monkeypatch.setattr(store, "_transaction", transaction)
    monkeypatch.setattr(foreground_requests, "wait_until_idle", lambda seconds, stop=None: seen.append((seconds, len(held))))
    monkeypatch.setattr(foreground_requests, "busy", lambda: True)
    repository, marks = _marked_store(monkeypatch, lambda _album: None, count=35)

    assert repository.refresh() == 35 and not marks
    assert seen and set(seen) == {(foreground_requests.STEP_ASIDE_MAX_SECONDS, 0)}


def test_a_failed_background_refresh_logs_its_cause(monkeypatch, caplog):
    from music_app.services import musicbrainz_corrections_postgres as store

    class Repository:
        def __init__(self, _config):
            pass

        def refresh(self):
            raise _DataError("more than one row returned by a subquery used as an expression")

    monkeypatch.setattr(store, "MusicBrainzCorrectionsPostgresRepository", Repository)
    monkeypatch.setattr(store, "_REFRESH_RUNNING", {"postgresql://s4": False})

    with caplog.at_level("WARNING"):
        store._refresh_until_settled("postgresql://s4")

    assert "_DataError" in caplog.text and "21000" in caplog.text


# The correct album artist is the release's credited name, not the artist's main name, except for
# spelling-only differences. Every name below is invented.
def _album_artist_rows(tag, *credit):
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    rows = compare_stored_album({
        "title": "Album", "release_title": "Album", "artist_name": tag, "media": [], "tracks": [],
        "artist_credit": [{"name": name, "artist_name": main, "join_phrase": join} for name, main, join in credit],
    })["rows"]
    return [(row["current_value"], row["proposed_value"]) for row in rows if row["field"] == "album_artist"]


@pytest.mark.parametrize("credited,main", [
    ("Fixture Duo", "Fixture Folk Band"), ("Fixture", "Fixture Folk Band"), ("Example", "Example of Testing"),
    ("試験楽団", "Shiken Gakudan"),
])
def test_a_correctly_credited_album_is_never_offered_the_artists_main_name(credited, main):
    assert _album_artist_rows(credited, (credited, main, "")) == []


def test_an_album_tagged_with_the_main_name_shows_the_credited_one_without_a_tag_change():
    # The credited form is shown on the album; the tag keeps the main name, so
    # the artist's albums stay together in the gallery.
    assert _album_artist_rows("Fixture Folk Band", ("Fixture Duo", "Fixture Folk Band", "")) == []


@pytest.mark.parametrize("credited,main", [("EX-AM", "EX/AM"), ("Example Oster Choir", "Example Öster Choir"),
                                           ("Tests N Samples", "Tests N' Samples")])
def test_a_spelling_only_credit_takes_the_artists_main_name(credited, main):
    assert _album_artist_rows(main, (credited, main, "")) == [], "the main name is never respelled as the credit"
    assert _album_artist_rows(credited, (credited, main, "")) == [(credited, main)]


def test_a_joint_credit_keeps_its_names_as_written():
    credit = (("Fixture Duo", "Fixture Folk Band", " & "), ("EX-AM", "EX/AM", ""))

    assert _album_artist_rows("Fixture Duo & EX-AM", *credit) == []


def test_a_credit_without_a_credited_name_proposes_no_album_artist():
    assert _album_artist_rows("Fixture Duo", ("", "Fixture Folk Band", "")) == [], "the main name never stands in for it"


@pytest.mark.parametrize(("tag", "names", "named"), [
    ("Kaede Orihara", None, True),  # found by its name, or chosen by a person
    ("Kaede Orihara", ["\u6298\u539f\u6953", "Orihara, Kaede"], True),  # its sort name
    ("Ka\u0113de Orihara", ["\u6298\u539f\u6953", None, "Kaede Orihara"], True),  # an alias, but for an accent
    ("Kaede Orihara", ["\u6298\u539f\u6953", None, "K. Orihara"], False),
    ("Kaede Orihara", ["Fen Ash", None], False),
])
def test_an_artist_found_by_its_albums_is_the_tags_only_under_one_of_its_names(tag, names, named):
    from music_app.services.musicbrainz_corrections_postgres import _named_artist

    row = {"artist_mbid": "a1", "artist_name": tag, "artist_names": names}
    assert _named_artist(row) == ("a1" if named else None)


def test_a_correction_row_stored_before_the_rule_is_compared_again_and_dropped():
    from music_app.services import musicbrainz_corrections_postgres as store

    stored_rows = [{"field": "album_artist", "current_value": "Fixture Duo", "proposed_value": "Fixture Folk Band"}]
    # The signature covers the tags and release, which did not change, and the rules that compared them.
    rules = f"'rules-{store.COMPARE_RULES_VERSION}'"
    assert rules in store._SIGNATURES_SQL

    class Connection:
        def execute(self, sql, params=None):
            rows = []
            if sql is store._ALBUM_KEYS_SQL:
                rows = [{"album_key": "fixture-album"}]
            elif sql is store._SIGNATURES_SQL:
                rows = [{"album_id": 1, "library_id": 1, "album_key": "fixture-album", "release_mbid": "r",
                         "signature": "current rules", "stored_signature": "older rules"}]
            elif sql is store._COMPARE_SQL:
                rows = [{"album_id": 1, "title": "Fixture Album", "release_title": "Fixture Album",
                         "artist_name": "Fixture Duo", "media": [], "tracks": [],
                         "artist_credit": [{"name": "Fixture Duo", "artist_name": "Fixture Folk Band",
                                            "join_phrase": ""}]}]
            elif sql is store._STORE_ROWS_SQL:
                assert params["album_keys"] == ["fixture-album"]
                stored_rows[:] = json.loads(params["rows"])  # the statement replaces the album's rows
            return type("Result", (), {"fetchall": lambda _self: rows})()

    repository = store.MusicBrainzCorrectionsPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://s4"})

    assert repository._refresh_albums(Connection(), [1], NOW)[0] == 1
    assert stored_rows == []


def test_0282_adds_the_year_field_the_original_year_kind_and_the_corrected_year():
    path = (__import__("pathlib").Path(__file__).resolve().parents[2]
            / "migrations" / "postgres" / "0282_add_musicbrainz_original_year_corrections.sql")
    sql = " ".join(path.read_text(encoding="utf-8").lower().split())
    assert sql.startswith("-- depends on: 0278_add_automatic_musicbrainz_correction_kinds.sql")
    assert "'bonus_disc', 'original_year'))" in sql and "'track_number', 'year'))" in sql
    assert "add column if not exists corrected_release_year integer" in sql
    # A release group match stores its year row with no release.
    assert ("alter table library.local_album_musicbrainz_corrections alter column release_mbid drop not null"
            in sql)
    assert "insert into" not in sql and "update library" not in sql, "additive: no backfill"


def test_a_year_row_is_labelled_as_the_album_year():
    from music_app.services.musicbrainz_corrections import label_rows

    (row,) = label_rows([{"field": "year", "disc_number": 0, "track_number": 0}])
    assert row["label"] == "Year"


def test_a_track_order_row_is_named_by_its_song_title_alone():
    # The numbers have their own columns, so the Tag cell names the song only.
    from music_app.services.musicbrainz_corrections import label_rows

    rows = label_rows([
        {"field": "track_number", "disc_number": 1, "track_number": 2, "kind": "track_order", "track_title": "Low Tide"},
        {"field": "disc_number", "disc_number": 2, "track_number": 1, "kind": "track_order", "track_title": "Sail Out"},
        {"field": "title", "disc_number": 1, "track_number": 3, "kind": "case", "track_title": "quiet room"}])
    assert [row["label"] for row in rows] == ["Low Tide", "Sail Out", "Disc 1, track 3 title"]


def test_0395_only_lets_both_kind_checks_take_track_order():
    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0395_allow_musicbrainz_track_order_kind.sql").read_text(encoding="utf-8")
    assert sql.startswith("-- depends on: 0394_mark_musicbrainz_corrected_values_without_rows.sql")
    code = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--")).lower()
    assert code.count("'track_order'") == 2
    assert not any(word in code for word in ("insert ", "update ", "delete ", "truncate", "drop table"))


def test_0286_only_marks_albums_for_the_refresh_under_rules_version_4():
    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0286_mark_musicbrainz_corrections_for_proposable_values.sql").read_text(encoding="utf-8")
    statements = [line for line in sql.splitlines() if line.strip() and not line.lstrip().startswith("--")]
    assert sql.startswith("-- depends on: 0282_add_musicbrainz_original_year_corrections.sql")
    assert statements[0] == "insert into library.musicbrainz_correction_refresh_marks (album_id)"
    code = "\n".join(statements).lower()
    assert code.count(";") == 1 and not any(word in code for word in ("update ", "delete ", "alter ", "truncate"))
    assert COMPARE_RULES_VERSION >= 4


def test_0390_only_marks_compared_albums_with_tagged_and_untagged_tracks_or_an_undone_change_under_rules_version_5():
    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0390_mark_musicbrainz_corrections_for_untagged_discs.sql").read_text(encoding="utf-8")
    statements = [line for line in sql.splitlines() if line.strip() and not line.lstrip().startswith("--")]
    assert sql.startswith("-- depends on: 0286_mark_musicbrainz_corrections_for_proposable_values.sql")
    assert statements[0] == "insert into library.musicbrainz_correction_refresh_marks (album_id)"
    code = "\n".join(statements).lower()
    assert code.count(";") == 1 and not any(word in code for word in ("update ", "delete ", "alter ", "truncate"))
    assert "coalesce(tracks.disc_number, 0) > 0" in code and "coalesce(tracks.disc_number, 0) = 0" in code
    assert "undone.decision in ('undone', 'skipped')" in code
    assert COMPARE_RULES_VERSION >= 5


def test_0391_only_marks_compared_albums_that_may_hold_a_placeholder_under_rules_version_6():
    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0391_mark_musicbrainz_corrections_for_placeholder_tags.sql").read_text(encoding="utf-8")
    statements = [line for line in sql.splitlines() if line.strip() and not line.lstrip().startswith("--")]
    assert sql.startswith("-- depends on: 0390_mark_musicbrainz_corrections_for_untagged_discs.sql")
    assert statements[0] == "insert into library.musicbrainz_correction_refresh_marks (album_id)"
    code = "\n".join(statements).lower()
    assert code.count(";") == 1 and not any(word in code for word in ("update ", "delete ", "alter ", "truncate"))
    assert "decision.state in ('release', 'release_group')" in code
    assert COMPARE_RULES_VERSION >= 6


def test_0394_only_marks_albums_with_unbacked_shown_values_or_another_script_proposed_under_rules_version_7():
    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0394_mark_musicbrainz_corrected_values_without_rows.sql").read_text(encoding="utf-8")
    statements = [line for line in sql.splitlines() if line.strip() and not line.lstrip().startswith("--")]
    assert sql.startswith("-- depends on: 0393_mark_musicbrainz_labels_for_problematic_index.sql")
    code = "\n".join(statements).lower()
    assert code.count("insert into library.musicbrainz_correction_refresh_marks (album_id)") == 2
    assert code.count(";") == 2 and not any(word in code for word in ("update ", "delete ", "alter ", "truncate"))
    assert COMPARE_RULES_VERSION >= 7


def test_0392_allows_the_write_group_and_marks_only_albums_with_stored_changes():
    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0392_store_musicbrainz_corrections_to_write.sql").read_text(encoding="utf-8")
    code = " ".join(line for line in sql.lower().splitlines() if line.strip() and not line.lstrip().startswith("--"))
    assert sql.startswith("-- depends on: 0391_mark_musicbrainz_corrections_for_placeholder_tags.sql")
    assert code.count(";") == 2 and not any(word in code for word in ("update ", "delete ", "truncate", "drop table"))
    assert "check (section in ('applied', 'review', 'needed', 'write'))" in " ".join(code.split())
    assert "insert into library.musicbrainz_correction_refresh_marks (album_id)" in code
    assert "where stored.correction_count > 0" in code


def test_0407_only_marks_albums_with_rows_rules_version_8_may_change():
    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0407_mark_musicbrainz_corrections_for_rules_version_8.sql").read_text(encoding="utf-8")
    code = " ".join(line for line in sql.lower().splitlines() if line.strip() and not line.lstrip().startswith("--"))
    assert sql.startswith("-- depends on: 0404_compare_discogs_only_albums.sql")
    # Data only: one insert of marks; no row is updated or deleted, no schema changes.
    assert code.count(";") == 1 and not any(word in code for word in (
        "update ", "delete ", "truncate", "alter ", "create ", "drop "))
    assert code.count("insert into library.musicbrainz_correction_refresh_marks (album_id)") == 1
    assert COMPARE_RULES_VERSION >= 8


def test_0489_marks_every_compared_album_once_for_rules_version_12_and_changes_nothing_else():
    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0489_mark_compared_albums_for_rules_version_12.sql").read_text(encoding="utf-8")
    code = " ".join(line for line in sql.lower().splitlines() if line.strip() and not line.lstrip().startswith("--"))
    assert sql.startswith("-- depends on: 0456_add_musicbrainz_correction_refresh_runs.sql")
    assert not any(word in code for word in ("delete ", "truncate", "alter ", "create ", "drop "))
    assert code.count("insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)") == 1
    assert code.count("update ") == 1 and "update library.musicbrainz_correction_refresh_runs" in code
    assert "'rules-12'" in code and COMPARE_RULES_VERSION >= 12


def test_0493_only_inserts_jobs_marks_and_its_run_for_rules_version_13():
    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0493_recheck_albums_for_version_part_and_capital_rules.sql").read_text(encoding="utf-8")
    code = " ".join(line for line in sql.lower().splitlines() if line.strip() and not line.lstrip().startswith("--"))
    assert sql.startswith("-- depends on: 0456_add_musicbrainz_correction_refresh_runs.sql")
    assert not any(word in code for word in ("delete ", "truncate", "alter ", "drop table"))
    assert code.count("create ") == 1 and "create temporary table rechecked_albums on commit drop" in code
    assert code.count("update ") == 1 and "update library.musicbrainz_correction_refresh_runs" in code
    assert "'rules-13'" in code and COMPARE_RULES_VERSION >= 13


def test_0771_only_inserts_marks_and_its_run_for_rules_version_15():
    from music_app.services.musicbrainz_corrections_postgres import COMPARE_RULES_VERSION

    sql = (__import__("pathlib").Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0771_compare_album_titles_of_single_discs_again.sql").read_text(encoding="utf-8")
    code = " ".join(line for line in sql.lower().splitlines() if line.strip() and not line.lstrip().startswith("--"))
    assert not any(word in code for word in ("delete ", "truncate", "alter ", "create ", "drop "))
    assert code.count("insert into") == 2 and code.count("update ") == 1
    assert "'rules-15'" in code and COMPARE_RULES_VERSION >= 15
    assert "not exists" in code, "a library marked once is not marked again"


def test_the_original_year_applies_when_only_the_release_group_is_known():
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    year = {"field": "year", "disc_number": 0, "track_number": 0, "current_value": "2004", "proposed_value": "1998",
            "kind": "original_year", "extra": False}
    row = {"album_key": "ember", "title": "Ember", "artist_name": "Ada North", "proposals": [year], "tracks": []}
    modes = lambda state, **more: [(item["field"], item["mode"]) for item in compare_stored_album(
        {**row, "state": state, **more})["rows"]]
    assert modes("release_group") == [("year", "auto")]
    # A Discogs release found for it, uncertain itself, changes nothing about the group's year. Its other name waits.
    found = {"discogs_release_id": 7, "discogs_title": "Lantern Gate", "discogs_artists": [], "discogs_tracks": []}
    assert dict(modes("release_group", **found)) == {"year": "auto", "album": "review"}
    assert dict(modes(None, **found))["year"] == "review"


def test_the_queue_says_how_far_a_refresh_of_every_compared_album_is_from_the_settings_read():
    repository = Repository()
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)
    assert service.edits_queue_sections()["refreshing"] is None
    assert service.edits_queue(section="applied")["refreshing"] is None

    repository.settings = lambda: {"auto_submit_bulks": False, "changed_at": None,
                                   "refresh_checked": 1240, "refresh_total": 14000}
    assert service.edits_queue_sections()["refreshing"] == {"checked": 1240, "total": 14000}
    assert service.edits_queue(section="review")["refreshing"] == {"checked": 1240, "total": 14000}


def test_a_stored_album_without_a_release_holds_a_rename_row_for_each_track_under_the_old_name():
    from music_app.services.musicbrainz_corrections_postgres import compare_stored_album

    row = {"state": None, "album_key": "ember", "title": "Ember", "artist_name": "Old Name",
           "rename_from": "Old Name", "rename_to": "New Name", "proposals": [], "bonus_discs": [],
           "tracks": [{"track_id": 7, "disc_number": 1, "track_number": 1, "title": "Glow", "artist": "Old Name",
                       "duration_seconds": 0, "folder": "X:/Music/Ember", "root_kind": "main_library"},
                      {"track_id": 8, "disc_number": 1, "track_number": 2, "title": "Ash", "artist": "Guest",
                       "folder": "X:/Inbox/Ember", "root_kind": "new_arrivals"}]}
    for state in (None, "release_group"):
        rows = compare_stored_album({**row, "state": state})["rows"]
        # The rename alone: no broken-file or folder row for an album compared against no release.
        assert [(item["field"], item["disc_number"], item["track_number"], item["current_value"]) for item in rows] == [
            ("album_artist", 0, 0, "Old Name"), ("artist", 1, 1, "Old Name")], state


class _CountedCard(dict):
    """An album card that counts how often its fields are walked."""

    walks = 0

    def items(self):
        _CountedCard.walks += 1
        return super().items()

    def values(self):
        _CountedCard.walks += 1
        return super().values()


class _UnreadList(list):
    def __iter__(self):
        raise AssertionError("a list of songs or tree rows holds no album card and is not read")


def test_a_gallery_response_reads_its_album_cards_alone_wherever_they_are(monkeypatch):
    from music_app.services import musicbrainz_correction_display as display

    def card(key):
        return _CountedCard(key=key, name=key, album_artist="Band", cover={"key": "c", "sizes": [1, 2]})

    primary, family, plain = card("a"), card("b"), card("c")
    connection = _Connection([{"album_key": key, "corrected_title": f"New {key}"} for key in "abc"])
    leases = []
    monkeypatch.setattr(display, "gallery_addition_connection", lambda *args, **kwargs: leases.append((args, kwargs)) or connection)
    monkeypatch.setattr(display, "_connect", lambda _url: pytest.fail("background work's connections are not used"))
    songs = _UnreadList([{"key": "t", "name": "Song", "album_artist": "Band"}])
    payload = {
        "artist_groups": [{"artist": "Band", "albums": [primary]}, {"artist": "Kin", "albums": [family]}],
        "primary_artist_groups": [{"artist": "Band", "albums": [primary]}],
        "family_artist_groups": [{"artist": "Kin", "albums": [family]}],
        "albums": [plain], "query": "band",
        "artists_sidebar": songs, "non_album_tracks": songs, "library_non_album_tracks": songs,
    }
    _CountedCard.walks = 0

    display.project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, payload)

    assert [entry["display_title"] for entry in (primary, family, plain)] == ["New a", "New b", "New c"]
    assert connection.queries == [{"album_keys": ["a", "b", "c"]}], "one read per response"
    assert leases == [(("postgresql://x",), {})], "a connection requests use"
    assert _CountedCard.walks == 0, "a card's own fields are not walked"


def test_a_list_of_albums_offered_as_choices_gets_its_display_fields():
    from music_app.services.musicbrainz_correction_display import project_correction_display

    choices = [{"key": "a", "name": "A", "album_artist": "Band"}, {"key": "b", "name": "B", "album_artist": "Band"}]
    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, choices,
                               connect=lambda _url: _Connection([{"album_key": "b", "corrected_title": "Bee"}]))
    assert "display_title" not in choices[0] and choices[1]["display_title"] == "Bee"


def test_the_edits_queue_opens_with_the_pages_of_its_first_screen_only_and_every_kinds_counts():
    class Queue(Repository):
        counted = {"review": [{"kind": "accents", "albums": 2, "rows": 3}, {"kind": "case", "albums": 40, "rows": 90}],
                   "applied": [{"kind": "accents", "albums": 5, "rows": 9}, {"kind": "case", "albums": 9000, "rows": 40000},
                               {"kind": "spacing", "albums": 700, "rows": 2500},
                               {"kind": "track_title", "albums": 60, "rows": 80}]}

        def __init__(self):
            super().__init__()
            self.read, self.counts_read = [], []

        def kinds(self, *, sections):
            self.counts_read.append(sections)
            return {section: self.counted[section] for section in sections}, 12

        def kind_pages(self, **kwargs):
            self.read.append((kwargs["section"], kwargs["kinds"]))
            return super().kind_pages(**kwargs)

    repository = Queue()
    queue = MusicBrainzCorrectionService(repository, now=lambda: NOW).edits_queue_sections()

    # "accents" has 3 rows waiting: the screen also shows the kind after it. The applied section's own kinds start
    # below that; each is read when it comes into view.
    assert repository.read == [("review", ["accents", "case"]), ("applied", ["accents", "case"])]
    assert repository.counts_read == [("review", "applied")], "both sections' counts in one read"
    assert {section: list(part["pages"]) for section, part in queue["sections"].items()} == {
        "review": ["accents", "case"], "applied": ["accents", "case"]}
    assert {section: part["kinds"] for section, part in queue["sections"].items()} == Queue.counted

    repository.read.clear()
    closed = MusicBrainzCorrectionService(repository, now=lambda: NOW).edits_queue_sections(
        collapsed=frozenset({"accents", "case"}))
    assert repository.read == [("applied", ["spacing"])], "a closed kind is not read; the first open one is"
    assert list(closed["sections"]["review"]["pages"]) == []


@pytest.mark.parametrize("mode", ["inprocess", "worker"])
def test_albums_marked_in_a_workers_process_are_compared_by_web(monkeypatch, mode):
    """Only web compares: a worker's process asks it, so two processes never compare at once."""
    from contextlib import nullcontext

    from music_app import worker
    from music_app.services import musicbrainz_corrections_postgres as store

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://s4"}
    scheduled, sent = [], []
    monkeypatch.setenv("ALBUM_HAVEN_BACKGROUND_MODE", mode)
    monkeypatch.setattr(store, "schedule_correction_refresh", lambda url, **_options: scheduled.append(url))
    monkeypatch.setattr(worker, "connection_factory", lambda _config: lambda: nullcontext("lease"))
    monkeypatch.setattr(worker, "announce_to_web", lambda connection, kind: sent.append((connection, kind)))

    monkeypatch.setattr(store, "_REFRESH_ENABLED", set())
    store.request_correction_refresh(config)
    if mode == "inprocess":
        assert (scheduled, sent) == (["postgresql://s4"], [])
        return
    assert (scheduled, sent) == ([], [("lease", store.COMPARE_ANNOUNCEMENT)])
    store.web_announcements(config)[sent[0][1]]({"kind": sent[0][1]})
    assert scheduled == ["postgresql://s4"]
    monkeypatch.setattr(store, "_REFRESH_ENABLED", {"postgresql://s4"})
    store.request_correction_refresh(config)  # web itself compares and sends nothing
    assert len(scheduled) == 2 and len(sent) == 1

    monkeypatch.setattr(store, "_REFRESH_ENABLED", set())
    monkeypatch.setattr(worker, "announce_to_web", lambda *_arguments: (_ for _ in ()).throw(OSError("gone")))
    store.request_correction_refresh(config)  # the work that marked the albums is done: it never fails for this
