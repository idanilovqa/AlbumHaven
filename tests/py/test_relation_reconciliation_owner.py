"""FTC-GALLERY-STARTUP-005Q: the background owner that replays journaled albums so tag edits work again.

It starts only from start-up readiness, retries a failure with backoff, stops for good on a case only the
explicit initialization reconciles, and is cancellable at shutdown.
"""
from __future__ import annotations

import json
import logging
import threading
from types import SimpleNamespace

import pytest

from music_app.services import relation_projection_postgres as relations
from music_app.services.relation_reconciliation import RelationReconciliationOwner


def _owner(outcomes, reconciled, waits):
    outcomes = iter(outcomes)

    def run_once():
        outcome = next(outcomes)
        if isinstance(outcome, BaseException):
            raise outcome
        return True

    owner = RelationReconciliationOwner({}, reconciled=lambda: reconciled.append(True),
                                        logger=logging.getLogger("test"), backoff=(30.0, 60.0))
    owner.run_once = run_once
    owner._stop = SimpleNamespace(is_set=lambda: False, wait=lambda seconds: waits.append(seconds) or False,
                                  set=lambda: None)
    return owner


def test_a_failed_replay_retries_with_backoff_then_readiness_runs_again():
    reconciled, waits, reported = [], [], []
    owner = _owner([RuntimeError("busy"), RuntimeError("busy"), RuntimeError("busy"), {"compatibility_prepared": True}],
                   reconciled, waits)
    owner._failed = reported.append

    owner._run()

    assert waits == [30.0, 60.0, 60.0]
    # Each failure shows outside the log (the app puts it in /status) with its retry time.
    assert len(reported) == 3 and "attempt 3 failed" in reported[-1] and "retrying in 60 s" in reported[-1]
    assert reconciled == [True], "readiness runs again once the journal is replayed"


@pytest.mark.parametrize("message", [
    "Legacy publication is not ready for compatibility preparation.",
    "Legacy publication differs from the frozen legacy source rebuild; journal retained.",
])
def test_a_case_only_initialization_reconciles_is_parked_once_without_retrying(message):
    reconciled, waits, parked, failed = [], [], [], []
    owner = _owner([relations.RelationInitializationRequired(message), {"unreachable": True}], reconciled, waits)
    owner._parked, owner._failed = parked.append, failed.append

    owner._run()

    assert waits == [] and reconciled == [] and failed == [], "no retry and no readiness run"
    assert parked == [message], "parked once, distinct from retrying"


def test_a_pending_write_since_the_legacy_publication_classifies_as_needs_initialization():
    from music_app.services import scoped_relation_projection as scoped

    source = open(scoped.__file__, encoding="utf-8").read()
    marker = "Legacy publication differs from the frozen legacy source rebuild; journal retained."
    statement = source[source.rindex("raise", 0, source.index(marker)):source.index(marker)]
    assert "RelationInitializationRequired" in statement


def test_shutdown_cancels_a_running_replay_and_a_stopped_owner_never_starts():
    started, release = threading.Event(), threading.Event()

    def run_once():
        started.set()
        release.wait(5)
        raise InterruptedError("cancelled")

    owner = RelationReconciliationOwner({}, reconciled=lambda: None, logger=logging.getLogger("test"))
    owner.run_once = run_once
    assert owner.request() is True
    assert owner.request() is False, "one replay per process"
    assert started.wait(5)
    release.set()
    owner.stop(timeout=5)
    assert not owner._thread.is_alive()
    stopped = RelationReconciliationOwner({}, reconciled=lambda: None)
    stopped.run_once = run_once
    stopped.stop()
    assert stopped.request() is False


def test_start_up_readiness_requests_the_replay_only_when_edits_would_refuse(monkeypatch):
    from music_app.services import scoped_relation_projection as scoped
    from music_app.services import state

    requests = []
    reasons_at_request = []
    app = SimpleNamespace(config={}, logger=logging.getLogger("test"), library_state={})
    app.relation_reconciliation = SimpleNamespace(request=lambda: (
        requests.append(True), reasons_at_request.append(app.library_state.get("relation_projection_rebuild_reason"))))
    monkeypatch.setattr(state, "ensure_relation_projection_ready", lambda _config, **_kwargs: relations._projection_result(
        {"artists": ["A"]}, {}, startup_rebuilt=False, reason="healthy", duration_ms=1))
    monkeypatch.setattr(state, "PostgresLibraryBrowseRepository", lambda _config: SimpleNamespace(
        queue_settings_projection_prewarm=lambda: None))

    monkeypatch.setattr(scoped, "relation_reconciliation_due", lambda _config: False)
    state.ensure_runtime_relation_projection_ready(app)
    assert requests == []

    monkeypatch.setattr(scoped, "relation_reconciliation_due", lambda _config: True)
    state.ensure_runtime_relation_projection_ready(app)
    # The owner starts only after start-up wrote its state, so its own status (retrying, parked) is never
    # overwritten by start-up.
    assert requests == [True] and reasons_at_request == ["reconciliation_required"]


def test_a_start_up_refusal_with_no_stored_rows_hands_the_replay_to_the_owner(monkeypatch):
    import pytest

    from music_app.services import state

    def refuse(_config, **_kwargs):
        raise relations.RelationReconciliationRequired("Relation compatibility preparation is required before editing tags.")

    requests = []
    monkeypatch.setattr(state, "ensure_relation_projection_ready", refuse)
    app = SimpleNamespace(config={}, library_state={}, logger=logging.getLogger("test"),
                          relation_reconciliation=SimpleNamespace(request=lambda: requests.append(True)))

    with pytest.raises(relations.RelationReconciliationRequired):
        state.ensure_runtime_relation_projection_ready(app)

    assert requests == [True]
    assert app.library_state["relation_projection_rebuild_reason"] == "reconciliation_required"
    assert "before editing tags" in app.library_state["last_error"]


def test_a_library_change_during_start_up_readiness_hands_the_journal_to_the_owner(monkeypatch):
    """Another writer's commit refuses the batch being replayed. Nothing is wrong with the library and nobody has to
    do anything, so the status shows no error."""
    from music_app.services import scoped_relation_projection as scoped
    from music_app.services import state
    from music_app.services.gallery_projection_postgres import GalleryPublicationConflict

    def conflict(_config, **_kwargs):
        raise GalleryPublicationConflict("Library sources changed during scoped publication; retry reconciliation.")

    requests = []
    monkeypatch.setattr(state, "ensure_relation_projection_ready", conflict)
    monkeypatch.setattr(scoped, "relation_reconciliation_plan", lambda _config: {"action": "replay"})
    app = SimpleNamespace(config={}, library_state={}, logger=logging.getLogger("test"),
                          relation_reconciliation=SimpleNamespace(request=lambda: requests.append(True)))

    with pytest.raises(relations.RelationReconciliationRequired):
        state.ensure_runtime_relation_projection_ready(app)

    assert requests == [True]
    assert app.library_state["relation_projection_rebuild_reason"] == "reconciliation_required"
    assert not app.library_state.get("last_error") and "relation_projection_failure" not in app.library_state


def test_a_library_change_never_turns_start_ups_own_proof_into_the_whole_library_backfill(monkeypatch):
    """A library-wide change waits: start-up proves it itself, and the owner would run the backfill for it. So
    start-up's own bounded retry proves it again."""
    from music_app.services import scoped_relation_projection as scoped
    from music_app.services import state
    from music_app.services.gallery_projection_postgres import GalleryPublicationConflict

    def conflict(_config, **_kwargs):
        raise GalleryPublicationConflict("Library sources changed")

    requests = []
    monkeypatch.setattr(state, "ensure_relation_projection_ready", conflict)
    monkeypatch.setattr(scoped, "relation_reconciliation_plan", lambda _config: {"action": "backfill"})
    app = SimpleNamespace(config={}, library_state={}, logger=logging.getLogger("test"),
                          relation_reconciliation=SimpleNamespace(request=lambda: requests.append("backfill")),
                          relation_startup_retry=SimpleNamespace(request=lambda: requests.append("start-up again")))

    with pytest.raises(GalleryPublicationConflict):
        state.ensure_runtime_relation_projection_ready(app)

    assert requests == ["start-up again"]


def test_a_library_change_during_the_queued_drain_hands_the_journal_to_the_owner(monkeypatch):
    from music_app.services import gallery_projection_postgres, relation_reconciliation, scoped_relation_projection

    def conflict(_config, **_kwargs):
        raise gallery_projection_postgres.GalleryPublicationConflict("Library sources changed")

    requests = []
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready", conflict)
    monkeypatch.setattr(relation_reconciliation, "request_relation_reconciliation", requests.append)

    assert gallery_projection_postgres.drain_journaled_relations({"made": "up"})["reconciliation_requested"]
    assert requests == [{"made": "up"}]


def test_a_library_change_whose_waiting_work_cannot_be_read_is_kept_as_start_ups_failure(monkeypatch):
    """The next scan hands a recorded failure to start-up's own retry; without it nothing would run again."""
    from music_app.services import scoped_relation_projection as scoped
    from music_app.services import state
    from music_app.services.gallery_projection_postgres import GalleryPublicationConflict

    def conflict(_config, **_kwargs):
        raise GalleryPublicationConflict("Library sources changed")

    def unreadable(_config):
        raise OSError("no connection")

    monkeypatch.setattr(state, "ensure_relation_projection_ready", conflict)
    monkeypatch.setattr(scoped, "relation_reconciliation_plan", unreadable)
    app = SimpleNamespace(config={}, library_state={}, logger=logging.getLogger("test"))

    with pytest.raises(OSError):
        state.ensure_runtime_relation_projection_ready(app)

    assert app.library_state["relation_projection_rebuild_reason"] == "startup_rebuild_failed"
    assert app.library_state["relation_projection_failure"] == "Library sources changed"


def test_a_library_change_while_readiness_runs_again_is_replayed_too_after_a_wait():
    """Readiness cannot hand it to this owner then: the owner is running."""
    from music_app.services.gallery_projection_postgres import GalleryPublicationConflict

    readiness, waits = [], []
    owner = _owner([True, True], None, waits)

    def reconciled():
        readiness.append(True)
        if len(readiness) == 1:
            raise relations.RelationReconciliationRequired("Library sources changed") from GalleryPublicationConflict()

    owner._reconciled = reconciled
    owner._run()
    assert readiness == [True, True] and waits == [30.0]


@pytest.mark.parametrize(("outcomes", "entries", "expected_waits"), [
    ([True, RuntimeError("busy"), True], ["failed", "recovered"], [30.0, 30.0]),
    ([RuntimeError("busy"), True, RuntimeError("busy"), True], ["failed", "recovered"] * 2, [30.0, 30.0, 30.0]),
], ids=["a failure after the library change", "a failure before it and one after it"])
def test_a_library_change_during_readiness_hides_no_failure_from_the_log_history(outcomes, entries, expected_waits):
    """One entry for each failing streak and one when it works again; a library change is no failure."""
    from music_app.services.gallery_projection_postgres import GalleryPublicationConflict

    readiness, waits, history, reported = [], [], [], []
    owner = _owner(outcomes, None, waits)

    def reconciled():
        readiness.append(True)
        if len(readiness) == 1:
            raise relations.RelationReconciliationRequired("Library sources changed") from GalleryPublicationConflict()

    owner._reconciled, owner._failed = reconciled, reported.append
    owner._history = lambda event, _message: history.append(event)
    owner._run()

    assert history == entries
    assert all("attempt 1 failed" in message for message in reported) and len(reported) == entries.count("failed")
    assert waits == expected_waits


def test_readiness_refused_for_another_reason_is_not_asked_again_for_ever():
    """No stored relation rows to serve: asking again reads the same and changes nothing."""
    readiness, waits = [], []
    owner = _owner([True, True], None, waits)

    def reconciled():
        readiness.append(True)
        raise relations.RelationReconciliationRequired("No stored relation rows")

    owner._reconciled = reconciled
    owner._stop.is_set = lambda: bool(waits)  # a wait already fails the test: never repeat for ever here
    with pytest.raises(relations.RelationReconciliationRequired):
        owner._run()
    assert readiness == [True] and waits == []


def test_a_parked_owner_is_never_requested_again_in_this_process():
    """No loop once parked: neither a later save's hand-over nor a readiness check runs it again."""
    from music_app.services import relation_reconciliation

    runs = []

    def run_once():
        runs.append(True)
        raise relations.RelationInitializationRequired(
            "Legacy publication differs from the frozen legacy source rebuild; journal retained.")

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://parked-owner"}
    owner = RelationReconciliationOwner(config, reconciled=lambda: None, logger=logging.getLogger("test"))
    owner.run_once = run_once
    try:
        assert owner.request() is True
        owner._thread.join(5)
        assert relation_reconciliation.request_relation_reconciliation(config) is False
        assert owner.request() is False
        assert runs == [True]
    finally:
        owner.stop()
    # A restart builds a new owner, which may park again (once).
    restarted = RelationReconciliationOwner(config, reconciled=lambda: None, logger=logging.getLogger("test"))
    restarted.run_once = run_once
    try:
        assert restarted.request() is True
        restarted._thread.join(5)
        assert runs == [True, True]
    finally:
        restarted.stop()


def test_current_evidence_replays_the_journal_by_key_and_never_runs_the_backfill(monkeypatch):
    from music_app.services import scoped_relation_projection as scoped

    replays = []
    monkeypatch.setattr(scoped, "relation_reconciliation_plan", lambda _config: {"action": "replay"})
    monkeypatch.setattr(scoped, "ensure_pending_relation_projection_ready",
                        lambda _config, **kwargs: replays.append(kwargs["keyed_only"]))
    monkeypatch.setattr(scoped, "run_relation_compatibility_backfill",
                        lambda *_args, **_kwargs: pytest.fail("current evidence never runs the backfill"))

    assert RelationReconciliationOwner({}, reconciled=lambda: None).run_once()
    assert replays == [True], "the job's replay refuses rather than prove the legacy contract itself"


def test_a_failed_backfill_parks_without_a_backoff_retry(monkeypatch):
    from music_app.services import scoped_relation_projection as scoped

    evidence = {"source_fingerprint": "f", "publication_xid": "1"}
    backfills, waits, parked = [], [], []
    monkeypatch.setattr(scoped, "relation_reconciliation_plan",
                        lambda _config: {"action": "backfill", "evidence": evidence, "attempted": None})

    def backfill(_config, seen, **kwargs):
        backfills.append((seen, kwargs["attempted"]))
        raise relations.RelationInitializationRequired("The compatibility backfill failed (RuntimeError: x).")

    monkeypatch.setattr(scoped, "run_relation_compatibility_backfill", backfill)
    owner = RelationReconciliationOwner({}, reconciled=lambda: pytest.fail("not reconciled"), parked=parked.append,
                                        failed=lambda _message: pytest.fail("a backfill is never retried"),
                                        logger=logging.getLogger("test"))
    owner._stop = SimpleNamespace(is_set=lambda: False, wait=lambda seconds: waits.append(seconds) or False,
                                  set=lambda: None)

    owner._run()

    assert backfills == [(evidence, None)] and waits == []
    assert parked == ["The compatibility backfill failed (RuntimeError: x)."]


def test_a_backfill_already_recorded_for_the_state_parks_without_work_and_a_cancel_forgets_it(monkeypatch):
    from music_app.services import scoped_relation_projection as scoped

    evidence = {"source_fingerprint": "f", "publication_xid": "1"}
    monkeypatch.setattr(scoped, "prepare_relation_compatibility",
                        lambda *_args, **_kwargs: pytest.fail("an attempted state never prepares again"))
    with pytest.raises(relations.RelationInitializationRequired, match="already ran.*differs"):
        scoped.run_relation_compatibility_backfill(
            {}, evidence, attempted={**evidence, "status": "parked", "error": "Legacy publication differs"})

    records, forgotten, reported = [], [], []
    monkeypatch.setattr(scoped, "_record_compatibility_backfill",
                        lambda _config, _connect, _evidence, **kwargs: records.append(kwargs["status"]) or True)
    monkeypatch.setattr(scoped, "_forget_compatibility_backfill",
                        lambda _config, _connect, seen: forgotten.append(seen))

    def cancelled(_config, *, progress, **_kwargs):
        progress("Building current relations")
        raise InterruptedError("cancelled")

    monkeypatch.setattr(scoped, "prepare_relation_compatibility", cancelled)
    with pytest.raises(InterruptedError):
        scoped.run_relation_compatibility_backfill({}, evidence, progress=reported.append)
    assert records == ["running"] and forgotten == [evidence], "a shutdown leaves the state to the next start"
    assert [update["state"] for update in reported] == ["running", "cancelled"]


# Owner decision (c): a background catch-up that keeps failing writes one Log History entry for the streak, a
# recovery entry when it works again, and an owner-only retry starts it again (UI pending owner approval).
def _recording_owner(outcomes, waits, history):
    owner = _owner(outcomes, [], waits)
    owner._history = lambda event, message: history.append((event, message))
    return owner


def test_a_failing_catch_up_writes_one_history_entry_per_streak_and_one_when_it_recovers():
    waits, history = [], []
    owner = _recording_owner([RuntimeError("database unavailable"), RuntimeError("database unavailable"),
                              RuntimeError("database unavailable"), True], waits, history)

    owner._run()

    assert [event for event, _ in history] == ["failed", "recovered"]
    assert "RuntimeError" in history[0][1] and "database unavailable" in history[0][1]


def test_a_catch_up_that_succeeds_first_time_writes_no_history():
    history = []
    owner = _recording_owner([True], [], history)

    owner._run()

    assert history == []


def test_a_parked_catch_up_writes_history_and_an_owner_retry_runs_it_again(monkeypatch):
    from music_app.services import scoped_relation_projection as scoped

    history, forgotten = [], []
    owner = _recording_owner([relations.RelationInitializationRequired("The compatibility backfill failed (x)."),
                              True], [], history)
    owner._run()
    assert history == [("parked", "The compatibility backfill failed (x).")]
    assert owner.request() is False, "parked: nothing re-runs it on its own"

    monkeypatch.setattr(scoped, "forget_compatibility_backfill_attempt", lambda config: forgotten.append(config))
    started = []
    monkeypatch.setattr(owner, "request", lambda: started.append(True) or True)

    assert owner.retry() is True
    assert forgotten == [owner._config], "the retry may run the backfill again for the same state"
    assert started == [True] and owner._parked_reason is None
    owner._run()
    assert [event for event, _ in history] == ["parked", "recovered"]


def test_an_owner_retry_never_starts_a_second_run_while_one_is_running():
    owner = RelationReconciliationOwner({}, reconciled=lambda: None, logger=logging.getLogger("test"))
    owner._thread = SimpleNamespace(is_alive=lambda: True)

    assert owner.retry() is False


def test_the_history_writer_records_catch_up_events_in_log_history(monkeypatch):
    from music_app.services import relation_reconciliation

    written = []
    scope = object()
    monkeypatch.setattr(relation_reconciliation, "resolve_media_host_history_scope", lambda _config: scope)
    monkeypatch.setattr(relation_reconciliation, "log_app_event", lambda config, logger, action, **fields: written.append(
        (action, fields)))
    write = relation_reconciliation.history_writer({"ALBUM_HAVEN_APP_DATABASE_URL": "x"}, logging.getLogger("test"))

    write("failed", "RuntimeError: database unavailable")
    write("recovered", "")

    (failed_action, failed), (recovered_action, recovered) = written
    assert failed_action == "Relation catch-up failed" and recovered_action == "Relation catch-up recovered"
    assert failed["history"] is True and failed["history_scope"] is scope
    assert failed["level"] == "error" and failed["retryable"] is True
    assert failed["event_type"] == "relation_catch_up" and failed["error"] == "RuntimeError: database unavailable"
    assert recovered["level"] == "success" and recovered["event_type"] == "relation_catch_up"


def test_relation_retry_is_an_owner_only_capability_on_its_own_route():
    from music_app.services.capabilities import ROLE_PRESETS, capability_keys_for_roles
    from music_app.services.private_route_boundary import _PRIVATE_ROUTE_ACTIONS

    assert _PRIVATE_ROUTE_ACTIONS[("POST", "/library/relations/retry")] == "library.relations.retry"
    assert "library.relations.retry" in ROLE_PRESETS["owner"]
    for role in ("viewer", "listener", "musician", "admin"):
        assert "library.relations.retry" not in capability_keys_for_roles([role])


def test_the_relation_retry_route_starts_the_owners_retry():
    import asyncio

    from music_app.routes import web_asgi

    calls = []
    owner = SimpleNamespace(retry=lambda: calls.append(True) or True)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(relation_reconciliation=owner)))

    response = asyncio.run(web_asgi.retry_relation_catch_up(request))

    assert calls == [True]
    assert json.loads(response.body) == {"ok": True, "started": True}


def test_the_retry_control_is_hidden_from_anyone_without_the_relation_retry_capability():
    from music_app.services.capability_ui import ACTION_SELECTORS

    assert ACTION_SELECTORS["library.relations.retry"] == ("[data-retry-relation-catch-up]",)


def test_the_log_history_page_projects_the_relation_retry_grant():
    """The page's entries learn whether this actor may retry (the Retry button reads it)."""
    from music_app.routes import api_read_asgi_routes

    source = open(api_read_asgi_routes.__file__, encoding="utf-8").read()
    start = source.index('@router.get("/utilities/log-history")')
    assert "'library.relations.retry'" in source[start:source.index("@router.post('/utilities/log-history/export')")]


# Owner (11-28): the automatic artist-relations setup reports through the status fields the Library status page's
# "Refresh artist relations" step already shows (relations_in_progress, relations_processed / relations_total).
def test_the_relations_setup_reports_through_the_existing_relations_status_fields():
    from music_app.services.relation_reconciliation import RELATIONS_SETUP_SOURCE, relations_status_fields

    running = {"state": "running", "phase": "Building legacy relations", "step": 3, "steps": 6, "elapsed_ms": 3570}
    assert relations_status_fields(running) == {
        "relations_in_progress": True, "relations_phase": "Building legacy relations",
        "relations_processed": 2, "relations_total": 6, "relations_source": RELATIONS_SETUP_SOURCE,
    }
    assert relations_status_fields({"state": "completed", "phase": "Done", "step": 6, "steps": 6}) == {
        "relations_in_progress": False, "relations_phase": "Idle",
        "relations_processed": 6, "relations_total": 6, "relations_source": RELATIONS_SETUP_SOURCE,
    }
    for state in ("parked", "cancelled"):
        fields = relations_status_fields({"state": state, "phase": "Building current relations"})
        assert fields["relations_in_progress"] is False and fields["relations_phase"] == "Idle"


def test_the_app_wires_the_setup_progress_into_the_library_status():
    import music_app

    source = open(music_app.__file__, encoding="utf-8").read()
    assert "progress=lambda update: runtime.library_state.update(relations_status_fields(update))" in source
