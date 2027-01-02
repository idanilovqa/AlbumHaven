"""Bounded-interaction contracts for stored data corrections at library scale (D2 S4).

The real routes, service, repository and background loop run against a connection that charges
each statement the albums its SQL can reach: the albums, keys or page it is bound to, otherwise
every album of the library. A nullable bind ("%(album_ids)s is null or ...") binds nothing: its
generic plan reads the whole library. tests/py/test_musicbrainz_corrections_scale_postgres.py
proves the same bounds with the rows real PostgreSQL reads.
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import nullcontext
from unittest import mock
from urllib.parse import quote

from music_app.routes.musicbrainz_correction_decisions_asgi import EditsQueueDecisionRunner
from music_app.services import edits_queue_flat_order, edits_queue_states, loose_track_states, musicbrainz_rules_refresh
from music_app.services import musicbrainz_corrections_postgres as corrections, musicbrainz_corrections_search as corrections_search
from music_app.services.edits_queue_flat_pages import EditsQueueFlatPages
from music_app.services.musicbrainz_correction_decision_runs import RUN_ALBUMS, MusicBrainzCorrectionDecisionRuns
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.in_process_route_proofs import in_process_proof
from tests.py.test_musicbrainz_corrections_asgi import app
from tests.py.test_musicbrainz_enrichment_asgi import actor_with
from tests.py.test_musicbrainz_lookup_asgi import request

URL = "postgresql://contract/corrections"
CHANGED = 1
TRIGGER_BURST = 1000
KINDS = 11

# Tables that hold a row per album, track or correction of the library.
_LIBRARY_SIZED = re.compile(
    r"library\.local_albums\b|library\.local_tracks\b|library\.local_album_musicbrainz_releases\b"
    r"|library\.local_album_musicbrainz_corrections\b|library\.local_album_musicbrainz_correction_rows\b"
    r"|library\.local_album_musicbrainz_correction_decisions\b|library\.local_album_musicbrainz_correction_groups\b"
)

# What a refresh asks of the one-time fill: a library without its run, and a run still open.
_FILL_RUN_READS = {" ".join(statement.split()).lower()
                   for statement in (corrections_search._COUNT_FILLS_SQL, corrections_search._OPEN_RUN_SQL,
                                     edits_queue_flat_order._COUNT_FILLS_SQL, edits_queue_flat_order._OPEN_RUN_SQL,
                                     corrections._active_library_cte() + edits_queue_states._COUNT_FILL_SQL,
                                     corrections._active_library_cte() + edits_queue_states._BATCH_SQL,
                                     musicbrainz_rules_refresh._ANY_DUE_SQL)}
_UPKEEP_DUE_SQL = " ".join(corrections._UPKEEP_DUE_SQL.split()).lower()


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _Library:
    """A library of ``albums`` albums of which ``changed`` changed since the last refresh."""

    def __init__(self, albums: int, counts: OperationCounts, *, changed: int = CHANGED):
        self.albums, self.counts, self.pending, self.in_kind = albums, counts, changed, changed
        self.loose_track_id = None  # where a run stands in the loose tracks; None while it decides albums
        self.rests = None  # the kinds a selection's run covers past their last page read; None for all of the queue

    def connect(self, _url):
        self.counts.pool_leases += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def transaction(self):
        self.counts.transactions += 1
        return self

    def _reached(self, sql: str, params: dict) -> int:
        if "changes.track_id > %(after)s" in sql:
            return params["limit"] * 4  # a run's next loose tracks with their changes, by the table's primary key
        if "%(after_artist)s" in sql:
            # The Flat view's page (0950): the next and the moved albums, or the next loose tracks, each by its index.
            return params["limit"] * (4 if "track_id" in sql else 2)
        if "groups.album_key = %(through)s" in sql:
            return 1  # whether the album stands after the page, by the groups' primary key
        if not _LIBRARY_SIZED.search(sql):
            return 0
        for value in params.values():
            if isinstance(value, str) and value.startswith("[{"):
                return len(json.loads(value))
        for name in ("album_ids", "album_keys", "album_key"):
            value = params.get(name)
            if value is None or f"%({name})s" not in sql:
                continue
            if re.search(rf"%\({name}\)s(::\w+(\[\])?)? is null", sql):
                continue
            return 1 if isinstance(value, str) else len(value)
        if (_LIBRARY_SIZED.findall(sql) == ["library.local_album_musicbrainz_correction_rows"]
                and "correction_rows newest order by newest.id desc limit 1" in sql):
            return 1  # the settings' newest change, by the end of the rows' primary key (0198)
        if "leaves_at <= %(now)s" in sql and "limit %(limit)s" in sql:
            return min(params["limit"], self.in_kind)  # the groups that left the queue, by their index (0768)
        if "search_text like %(word0)s" in sql and "limit %(limit)s" in sql:
            # A search's found changes, of the queue and of the finished file changes, by the text's index (0774).
            return 2 * params["limit"]
        paged = isinstance(params.get("limit"), int) and "limit %(limit)s" in sql
        keyset = "> (%(after_title)s, %(after_key)s)" in sql
        if paged and keyset:
            # One page per kind of an unnested list, each by the page index.
            return params["limit"] * (len(params["kinds"]) if "%(kinds)s" in sql else 1)
        tables = set(_LIBRARY_SIZED.findall(sql))
        if (paged and "offset %(offset)s" in sql
                and tables == {"library.local_album_musicbrainz_correction_groups"}):
            return params["offset"] + params["limit"]  # an index walk, no table of summaries
        if "insert into library.musicbrainz_correction_decision_runs" in sql:
            return 1  # the newest change's id, by the primary key's end
        if "groups.album_key > %(cursor)s" in sql:
            return params["limit"]  # a run's next albums, by the groups' primary key
        if ", queued as (" in sql:
            return self.in_kind  # the queued albums of one section, by the page index
        return self.albums

    def pipeline(self):
        return nullcontext()

    @property
    def connection(self):
        return self

    def cursor(self, **_options):
        return self

    def execute(self, sql, params=None):
        sql, params = " ".join(str(sql).split()).lower(), params or {}
        self.counts.sql_statements += 1
        assert set(re.findall(r"%\((\w+)\)s", sql)) <= set(params) and not (params and re.search(r"%(?![(%])", sql)), \
            f"psycopg would refuse it: {sql[:200]}"
        if sql in _FILL_RUN_READS:
            return _Result([])  # the library's one-time fill is complete (0774, 0950): its run's row by key, no other
        if sql == _UPKEEP_DUE_SQL:
            # Every fill is complete and no group has left; the decisions since the last refresh moved totals.
            return _Result([{"left_groups": False, "left_written": False, "left_loose": False,
                             "loose_capitals": False, "search_texts": False,
                             "flat_order": False, "states": False, "state_counts": True}])
        self.counts.candidate_rows += self._reached(sql, params)
        if "%(after_artist)s" in sql:
            return _Result([] if "track_id" in sql else [
                {"origin": "next", "flat_artist": "Amberline", "flat_title": "Album", "album_key": f"album-{n:05d}",
                 "row_count": 1, "moved_at": None} for n in range(min(params["limit"], self.albums))])
        if "from library.tag_edit_intents" in sql:
            return _Result([])  # no finished save waits with an answer about its songs' artists, by their own index
        if "%(artist)s, %(title)s, %(key)s" in sql:
            return _Result([])  # whether an album stands after the page, by the groups' key
        if sql.startswith("with") and "picked_key" in sql and "from held" in sql:
            return _Result([])  # no album was renamed while its decision waited for it
        if "musicbrainz_correction_refresh_marks" in sql:
            if sql.startswith("select"):
                found, self.pending = self.pending, 0
                return _Result([{"id": n + 1, "album_id": n + 1} for n in range(found)])
            return _Result([])
        if "insert into library.musicbrainz_correction_decision_runs" in sql:
            return _Result([{"action": "approve", "checked_changes": 0, "total_changes": self.albums,
                             "completed_at": None, "failed": False}])
        if "for update of run" in sql:
            return _Result([{"id": 1, "library_id": 1, "action": "approve", "sections": ["review"], "account_id": None,
                             "last_row_id": 9, "cursor_album_key": "", "loose_track_id": self.loose_track_id,
                             "rests": self.rests, "states": None, "states_left": [], "kinds": None, "started_at": None}])
        if "changes.track_id > %(after)s" in sql:
            limit = params["limit"]
            return _Result([{"tracks": limit, "written": limit * 4, "decided": limit * 4, "last_track_id": limit,
                             "busy": None}])  # no one else has one of its folders
        if "groups.album_key > %(cursor)s" in sql:
            return _Result([{"album_key": f"album-{n}", "changes": 1} for n in range(min(params["limit"], self.albums))])
        if ("musicbrainz_correction_group_counts" in sql or "musicbrainz_correction_state_counts" in sql) and "page_key" not in sql:
            # Every kind the Edits Queue groups by holds rows, so it opens with a first page of each.
            return _Result([{"section": section, "state": "state_applied", "left_rows": 0, "kind": f"kind-{number}", "albums": self.albums, "rows": self.albums}
                            for section in ("applied", "write") for number in range(KINDS)])
        if sql.startswith(("select exception.album_key, exception.field",
                           "select album_key, field, disc_number, track_number, current_value, proposed_value, decision")):
            return _Result([])  # the albums keep no change of their own, and none is decided
        # One row that answers every read of this repository for one album.
        return _Result([{
            "ready": True, "automatic": True,
            "album_id": 1, "library_id": 1, "album_key": "album-1", "album_title": "Album 1", "tag_title": "Album 1",
            "title": "Album 1",
            "release_title": "Album 1", "artist_name": None, "year": 1999, "cover_path": None, "sort_title": "album 1",
            "page_key": "album-1", "page_title": "album 1",
            "signature": "new", "stored_signature": "old", "release_mbid": None, "rows": [], "kind": (params.get("kinds") or ["case"])[0],
            "albums": 1, "total": 1, "decided": 1, "decided_changes": 1, "album_keys": ["album-1"], "auto_submit_bulks": False, "section": "applied", "grouping": "case",
            "leaves_at": "infinity", "origin": "rows",
            "changed_at": None, "kept": True, "before_through": False,
            "disc_folders": False,  # no joined disc's folder, as in almost every album: its name is not read
            "folder_year": 1999, "folder_artist": None, "folder_album": "Album 1", "folder_edition": None, "titles": None,
        }])


def _registered(interaction_id: str) -> dict[str, object]:
    entry = _checked_in_entries()[interaction_id]
    return {
        "interaction_id": interaction_id,
        "small": entry["cardinalities"]["small"],
        "large": entry["cardinalities"]["production"],
        "budgets": entry["budgets"],
        "growth": (entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    }


def _route(method: str, path: str, body=None, *, changed: int = CHANGED):
    def run(album_count: int) -> OperationCounts:
        counts = OperationCounts()
        library = _Library(album_count, counts, changed=changed)
        config = {"ALBUM_HAVEN_APP_DATABASE_URL": URL}
        repository = MusicBrainzCorrectionDecisionRuns(config, connect=library.connect, on_change=lambda _keys: None)
        flat_pages = EditsQueueFlatPages(config, connect=library.connect)
        owner = actor_with("library.problems.read", "library.metadata_matches.review")
        status, _payload = request(app(owner, MusicBrainzCorrectionService(repository, flat_pages=flat_pages)),
                                   method, path, json_body=body)
        assert status == (202 if {"all", "rests"} & set(body or {}) else 200)
        return counts

    return run


def test_correction_refresh_contract_reads_only_changed_albums_at_production_album_count(monkeypatch):
    started: list[tuple] = []

    class _CapturedExecutor:
        def submit(self, target, *args):
            started.append((target, args))

    monkeypatch.setattr(corrections, "_REFRESH_EXECUTOR", _CapturedExecutor())
    monkeypatch.setattr(corrections, "_REFRESH_ENABLED", {URL})
    monkeypatch.setattr(corrections, "_REFRESH_RUNNING", {})
    monkeypatch.setattr(corrections, "_ON_CHANGE", {URL: lambda _keys: None})
    failures: list[str] = []
    monkeypatch.setattr(corrections, "_cause", lambda error: failures.append(repr(error)))
    refresh = corrections.MusicBrainzCorrectionsPostgresRepository.refresh

    def run(album_count: int) -> OperationCounts:
        counts = OperationCounts()
        monkeypatch.setattr(corrections, "_connect", _Library(album_count, counts).connect)

        def counted(repository, **options):
            counts.builder_calls += 1
            if counts.builder_calls == 1:
                # More invalidations arrive while the first pass runs.
                for _ in range(TRIGGER_BURST):
                    corrections.schedule_correction_refresh(URL)
            return refresh(repository, **options)

        monkeypatch.setattr(corrections.MusicBrainzCorrectionsPostgresRepository, "refresh", counted)
        started.clear()
        for _ in range(TRIGGER_BURST):
            corrections.schedule_correction_refresh(URL)
        assert len(started) == 1, "a burst starts one background loop"
        target, args = started.pop()
        target(*args)
        assert started == [] and URL not in corrections._REFRESH_RUNNING, "the loop settles and exits"
        assert failures == [], failures
        return counts

    measure_scale_pair(run=run, **_registered("py:services/musicbrainz_corrections_postgres.py#_refresh_until_settled"))


FILTER = "states=state_approved,state_applied&left=state_approved"


def test_edits_queue_contract_reads_stored_totals_at_production_album_count():
    measure_scale_pair(run=_route("GET", "/api/musicbrainz/corrections/edits?section=applied"),
                       **in_process_proof("py:routes/musicbrainz_corrections_asgi.py#get_edits_queue"))


def test_edits_queue_search_contract_reads_only_what_it_found_at_production_album_count():
    measure_scale_pair(run=_route("GET", "/api/musicbrainz/corrections/edits?section=applied&query=harbor%20bells"),
                       **in_process_proof("py:routes/musicbrainz_corrections_asgi.py#get_edits_queue"))


def test_edits_queue_page_contract_reads_one_page_at_production_album_count():
    contract = in_process_proof("py:routes/musicbrainz_corrections_asgi.py#get_edits_queue_page")
    measure_scale_pair(run=_route("GET", "/api/musicbrainz/corrections/edits/case?section=applied&limit=50"), **contract)
    # Read through an album (the queue opened at a row): the same page, the album found by key in the same read.
    measure_scale_pair(run=_route("GET", "/api/musicbrainz/corrections/edits/case?section=applied&limit=50"
                                         "&through=album-9"), **contract)
    measure_scale_pair(run=_route("GET", "/api/musicbrainz/corrections/edits/case?section=applied&limit=50"
                                         f"&{FILTER}"), **contract)


def test_edits_queue_flat_page_contract_reads_one_page_at_production_album_count():
    contract = in_process_proof("py:routes/musicbrainz_corrections_asgi.py#get_edits_queue_flat_page")
    url = "/api/musicbrainz/corrections/flat?limit=50"
    after = quote('["Amberline", "Album", "album-1", "2026-12-27T10:00:00+00:00", ""]')
    for path in (url, f"{url}&after={after}", f"{url}&after={after}&through=album-9"):
        measure_scale_pair(run=_route("GET", path), **contract)
    # Filtered, the same page.
    measure_scale_pair(run=_route("GET", f"{url}&{FILTER}"), **contract)


def test_the_filters_counts_contract_reads_stored_totals_at_production_album_count():
    measure_scale_pair(run=_route("GET", "/api/musicbrainz/corrections/edits/filter"),
                       **in_process_proof("py:routes/musicbrainz_corrections_asgi.py#get_edits_queue_filter"))


PICKED = {"album_key": "album-1", "field": "album", "disc_number": 0, "track_number": 0, "current_value": "album 1",
          "proposed_value": "Album 1"}


def test_decide_rows_contract_touches_only_the_picked_rows_or_records_a_run_at_production_album_count():
    contract = in_process_proof("py:routes/musicbrainz_corrections_asgi.py#decide_rows")
    measure_scale_pair(run=_route("POST", "/api/musicbrainz/corrections/rows/approve",
                                  {"section": "review", "rows": [PICKED]}), **contract)
    measure_scale_pair(run=_route("POST", "/api/musicbrainz/corrections/rows/approve",
                                  {"section": "review", "all": True}), **contract)
    # A selection's unread changes: one run recorded, whatever the kind holds.
    measure_scale_pair(run=_route("POST", "/api/musicbrainz/corrections/rows/approve", {
        "rests": [{"section": "review", "kind": "case", "after": '["album 1", "album-1"]', "before": 2, "changes": 84998}],
        "seen": '[9, "2026-12-27T10:00:00+00:00"]'}), **contract)


def test_edits_queue_decisions_contract_reaches_one_batch_of_albums_at_production_album_count():
    class OneBatch(MusicBrainzCorrectionDecisionRuns):
        def decide_next(self, *, observed_at):
            more, decided, undone_by = super().decide_next(observed_at=observed_at)
            assert more, "a full batch has more after it"
            return False, decided, undone_by

    def run(album_count: int, loose_track_id: int | None = None, rests: list | None = None) -> OperationCounts:
        counts = OperationCounts()
        library = _Library(album_count, counts)
        library.loose_track_id, library.rests = loose_track_id, rests
        runs = OneBatch({"ALBUM_HAVEN_APP_DATABASE_URL": URL}, connect=library.connect, on_change=lambda _keys: None)
        # The savepoint sent with a batch, which psycopg sets on its own connection alone.
        with mock.patch.object(loose_track_states, "Transaction", lambda connection: connection.transaction()):
            asyncio.run(EditsQueueDecisionRunner(runs).decide_open_run())
        return counts

    contract = _registered("py:routes/musicbrainz_correction_decisions_asgi.py#EditsQueueDecisionRunner._run")
    assert contract["small"] == RUN_ALBUMS
    measure_scale_pair(run=run, **contract)
    measure_scale_pair(run=lambda count: run(count, loose_track_id=0), **contract)
    # A selection's unread changes go by the same batches.
    measure_scale_pair(run=lambda count: run(count, rests=[{
        "section": "review", "kind": "case", "after_title": "album 1", "after_key": "album-1", "after_track": 0,
        "before": 2, "changes": 84998, "seen_at": "2026-12-27T10:00:00+00:00"}]), **contract)


def test_clear_applied_contract_reaches_only_the_applied_sections_albums_at_production_album_count():
    measure_scale_pair(run=_route("POST", "/api/musicbrainz/corrections/clear-applied"),
                       **in_process_proof("py:routes/musicbrainz_corrections_asgi.py#clear_applied"))


def test_correction_albums_contract_reads_one_page_and_the_stored_total_at_production_album_count():
    measure_scale_pair(run=_route("GET", "/api/musicbrainz/corrections/albums?limit=50"),
                       **in_process_proof("py:routes/musicbrainz_corrections_asgi.py#list_correction_albums"))


def test_problematic_files_correction_labels_read_only_the_listed_albums_at_production_album_count():
    # The projection behind GET /utilities/problematic-files: the route's own contract counts its
    # list builds; this one counts what labelling a list reaches in the stored corrections.
    from types import SimpleNamespace

    from music_app.routes.musicbrainz_corrections_asgi import project_correction_problems_into_problematic_files

    def reached(album_count: int) -> int:
        counts = OperationCounts()
        repository = corrections.MusicBrainzCorrectionsPostgresRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": URL}, connect=_Library(album_count, counts).connect)
        actor = SimpleNamespace(account_id=7, current_library_id=1,
                                library_relationships=(SimpleNamespace(library_id=1, is_primary_owner=True),))
        service = MusicBrainzCorrectionService(repository)
        page = SimpleNamespace(state=SimpleNamespace(current_actor=actor),
                               app=SimpleNamespace(state=SimpleNamespace(musicbrainz_correction_service=service, config={})))
        payload = {"items": [{"key": f"album-{number}"} for number in range(28)]}
        project_correction_problems_into_problematic_files(page, payload)
        assert "musicbrainz_correction_album_count" in payload
        return counts.candidate_rows

    small, production = reached(10), reached(15000)
    assert small == production <= 28, (small, production)
