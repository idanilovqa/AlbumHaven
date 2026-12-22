"""U6.3a (owner, 2026-12-04): a scan never rebuilds relations inline; a failed start-up readiness is run again by its
own owner, in the background, a bounded number of times, with the wait in the relations step and the failure shown
meanwhile."""
from __future__ import annotations

import threading

import pytest

from music_app.services import relation_startup_retry
from music_app.services.relation_projection_postgres import RelationReconciliationRequired
from music_app.services.state import request_relation_catch_up_for_state

CONFIG = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://startup-retry-test"}


@pytest.fixture
def owner_factory():
    owners = []

    def create(rebuild, *, delays=(0.0, 0.0, 0.0)):
        state: dict[str, object] = {}
        owner = relation_startup_retry.StartupRelationRetry(CONFIG, state, rebuild=rebuild, delays=delays)
        owners.append(owner)
        return owner, state

    yield create
    for owner in owners:
        owner.stop()


def _finish(owner):
    owner._thread.join(10)
    assert not owner._thread.is_alive()


def test_the_retry_reruns_the_start_up_build_until_it_succeeds_and_clears_its_notice(owner_factory):
    seen = []

    def rebuild(stop):
        # Each attempt starts from the wait shown in the relations step, with the failure still visible.
        seen.append({key: state[key] for key in (
            "relations_in_progress", "relations_phase", "relation_projection_rebuild_reason", "last_error")})
        if len(seen) < 2:
            raise RuntimeError("database not ready")

    owner, state = owner_factory(rebuild)
    assert relation_startup_retry.request_startup_relation_retry(CONFIG)
    _finish(owner)
    assert seen == [
        {"relations_in_progress": True, "relations_phase": "Retrying artist relations in 0 s (attempt 1 of 3)",
         "relation_projection_rebuild_reason": "startup_rebuild_retrying",
         "last_error": "Library relationships could not be prepared; retrying in 0 s (attempt 1 of 3)."},
        {"relations_in_progress": True, "relations_phase": "Retrying artist relations in 0 s (attempt 2 of 3)",
         "relation_projection_rebuild_reason": "startup_rebuild_retrying",
         "last_error": "Library relationships could not be prepared (database not ready); "
                       "retrying in 0 s (attempt 2 of 3)."},
    ]
    assert state["last_error"] is None
    # A later failure may run a new round.
    assert owner.request()
    _finish(owner)


def test_the_retries_are_bounded_and_the_failure_stays_shown_afterwards(owner_factory):
    calls, notices = [], []

    def rebuild(stop):
        calls.append(stop)
        notices.append(state["last_error"])
        raise RuntimeError("down")

    owner, state = owner_factory(rebuild)
    state["last_error"] = "Relation projection startup rebuild failed: permission denied"
    assert owner.request()
    _finish(owner)
    assert len(calls) == 3
    # Each wait names the failure it follows: start-up readiness's own, then the previous attempt's.
    assert notices == [
        "Library relationships could not be prepared (Relation projection startup rebuild failed: permission denied); "
        "retrying in 0 s (attempt 1 of 3).",
        "Library relationships could not be prepared (down); retrying in 0 s (attempt 2 of 3).",
        "Library relationships could not be prepared (down); retrying in 0 s (attempt 3 of 3).",
    ]
    assert state["relations_in_progress"] is False
    assert state["relation_projection_rebuild_reason"] == "startup_rebuild_failed"
    assert state["last_error"] == (
        "Library relationships could not be prepared after 3 attempts (down); a Full Rescan prepares them.")
    assert not owner.request(), "spent: nothing reruns it automatically"
    assert len(calls) == 3


def test_the_notice_names_start_up_readinesss_failure_after_a_scan_cleared_last_error(owner_factory):
    # FTC-RELATIONS-RETRY-001 (run 47701826282): the scan that hands the relations over clears last_error first.
    notices = []

    def rebuild(stop):
        notices.append(state["last_error"])

    owner, state = owner_factory(rebuild, delays=(0.0,))
    state.update({"last_error": None, "relation_projection_failure": "permission denied for table entries"})
    assert owner.request()
    _finish(owner)
    assert notices == [
        "Library relationships could not be prepared (permission denied for table entries); retrying in 0 s (attempt 1 of 1)."]


def test_a_handoff_to_reconciliation_ends_the_round(owner_factory):
    calls = []

    def rebuild(stop):
        calls.append(stop)
        raise RelationReconciliationRequired("journal")

    owner, state = owner_factory(rebuild)
    assert owner.request()
    _finish(owner)
    assert len(calls) == 1 and state["relation_projection_rebuild_reason"] == "startup_rebuild_retrying"


def test_one_round_at_a_time_and_shutdown_cancels_the_wait(owner_factory):
    calls = []
    owner, state = owner_factory(calls.append, delays=(60.0,))
    assert owner.request()
    assert owner.request(), "joins the running round"
    owner.stop(timeout=5)
    assert not owner._thread.is_alive()
    assert calls == [] and not owner.request()


def test_no_owner_means_nothing_runs():
    assert not relation_startup_retry.request_startup_relation_retry({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://none"})


@pytest.mark.parametrize(("reason", "retry_runs", "handed_to"), [
    ("reconciliation_required", False, "reconciliation"),
    ("reconciliation_retrying", False, "reconciliation"),
    ("startup_rebuild_failed", True, "startup_retry"),
    ("startup_rebuild_failed", False, "none"),
    ("startup_rebuild_retrying", False, "startup"),
    ("not_checked", False, "startup"),
    ("needs_initialization", True, "startup_retry"),
    ("needs_initialization", False, "none"),
])
def test_a_scan_hands_stale_relations_to_their_owner_by_cause(monkeypatch, reason, retry_runs, handed_to):
    from music_app.services import relation_reconciliation

    requested = []
    monkeypatch.setattr(relation_reconciliation, "request_relation_reconciliation",
                        lambda config: requested.append("reconciliation"))
    monkeypatch.setattr(relation_startup_retry, "request_startup_relation_retry",
                        lambda config: requested.append("startup_retry") or retry_runs)
    state = {"relation_projection_rebuild_reason": reason}
    assert request_relation_catch_up_for_state(state, CONFIG) == handed_to
    assert state["relation_scan_handed_to"] == handed_to
    expected = {"reconciliation": ["reconciliation"], "startup_retry": ["startup_retry"],
                "none": ["startup_retry"], "startup": []}[handed_to]
    assert requested == expected


def test_a_scan_whose_relations_startup_made_current_meanwhile_hands_nothing(monkeypatch):
    """FTC-OPS-016: the scan saw the relations not ready when it started; start-up made them current before its end.
    Nothing is handed, and the status does not say start-up has them."""
    from music_app.services import relation_reconciliation

    requested = []
    monkeypatch.setattr(relation_reconciliation, "request_relation_reconciliation",
                        lambda config: requested.append("reconciliation"))
    monkeypatch.setattr(relation_startup_retry, "request_startup_relation_retry",
                        lambda config: requested.append("startup_retry") or True)
    state = {"relation_projection_rebuild_reason": "healthy", "relation_projection_ready": True}
    assert request_relation_catch_up_for_state(state, CONFIG) == "ready"
    assert state["relation_scan_handed_to"] == "ready"
    assert requested == []
