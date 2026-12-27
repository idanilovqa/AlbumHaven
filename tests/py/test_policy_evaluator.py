from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.current_actor import (
    ActorState,
    CapabilityGrant,
    CurrentActor,
    LibraryRelationship,
)
from music_app.services.policy import PolicyContext, RequestOrigin
from music_app.services.policy_evaluator import (
    PolicyEvaluationConstraints,
    PolicyEvaluator,
)


def _actor(*, bootstrap=False, grants=(), state=ActorState.ACTIVE):
    return CurrentActor(
        state=state,
        account_id=7 if state is not ActorState.ANONYMOUS else None,
        session_id=11 if state is not ActorState.ANONYMOUS else None,
        username_display="Rendref" if state is not ActorState.ANONYMOUS else None,
        authenticated_at=datetime(2026, 8, 31, tzinfo=timezone.utc)
        if state is not ActorState.ANONYMOUS
        else None,
        is_bootstrap_owner=bootstrap,
        library_relationships=(LibraryRelationship(23, "member", bootstrap),)
        if state is ActorState.ACTIVE
        else (),
        capability_grants=tuple(grants),
    )


def _context(actor, action="library.read", *, library_id=23, surface="private_web"):
    return PolicyContext.build(
        actor=actor,
        action=action,
        library_id=library_id,
        deployment_mode="self_hosted",
        request_origin=RequestOrigin("network", "privacy-key"),
        client_surface_class=surface,
    )


@pytest.mark.parametrize(
    ("actor", "reason"),
    [
        (CurrentActor.anonymous(), "authentication_required"),
        (_actor(state=ActorState.INACTIVE), "actor_inactive"),
    ],
)
def test_anonymous_and_inactive_actors_fail_closed(actor, reason):
    result = PolicyEvaluator().evaluate(_context(actor))

    assert result.decision.allowed is False
    assert result.decision.reason_code == reason
    assert result.audit.actor_class == actor.state.value


def test_bootstrap_owner_receives_explicit_allow_and_audit_reason():
    result = PolicyEvaluator().evaluate(_context(_actor(bootstrap=True), "system.admin"))

    assert result.decision.allowed is True
    assert result.decision.reason_code == "bootstrap_owner"
    assert result.audit.reason_code == "bootstrap_owner"
    assert result.audit.bootstrap_owner is True


def test_system_admin_is_never_available_as_an_ordinary_grant():
    actor = _actor(grants=(CapabilityGrant("system.admin", "global", None),))

    result = PolicyEvaluator().evaluate(_context(actor, "system.admin"))

    assert result.decision.allowed is False
    assert result.decision.reason_code == "bootstrap_only"


@pytest.mark.parametrize(
    "action",
    [
        "system.preview_storage.read",
        "system.preview_storage.manage",
        "system.preview_storage.cancel",
        "system.preview_storage.retry",
        "system.library_watch_recovery.read",
        "system.library_watch_recovery.manage",
        "system.android_sandbox_rebuild",
    ],
)
def test_preview_storage_actions_are_bootstrap_owner_only(action):
    evaluator = PolicyEvaluator()
    granted_actor = _actor(grants=(CapabilityGrant(action, "global", None),))

    assert evaluator.evaluate(_context(_actor(bootstrap=True), action)).decision.allowed
    denied = evaluator.evaluate(_context(granted_actor, action))
    assert denied.decision.allowed is False
    assert denied.decision.reason_code == "bootstrap_only"


@pytest.mark.parametrize(
    ("surface", "allowed"),
    [
        ("private_web", True),
        ("desktop", True),
        ("cloud_web", False),
        ("mobile", False),
        ("tv", False),
        ("node", False),
    ],
)
def test_preview_storage_actions_obey_the_approved_client_matrix(surface, allowed):
    for action in ("system.preview_storage.read", "system.library_watch_recovery.manage"):
        result = PolicyEvaluator().evaluate(
            _context(_actor(bootstrap=True), action, surface=surface)
        )

        assert result.decision.allowed is allowed, action
    if not allowed:
        assert result.decision.reason_code == "client_surface_denied"


@pytest.mark.parametrize("action", ["app.shell.read", "app.bootstrap.read", "app.status.read"])
def test_library_browse_grant_allows_only_same_library_shell_reads(action):
    actor = _actor(grants=(CapabilityGrant("library.browse.read", "library", 23),))
    evaluator = PolicyEvaluator()

    assert evaluator.evaluate(_context(actor, action, library_id=23)).decision.allowed
    assert not evaluator.evaluate(_context(actor, action, library_id=24)).decision.allowed
    assert not evaluator.evaluate(_context(actor, action, library_id=None)).decision.allowed
    assert not evaluator.evaluate(_context(actor, "accounts.read")).decision.allowed


def test_active_session_can_log_itself_out_without_an_administrator_grant():
    evaluator = PolicyEvaluator()
    result = evaluator.evaluate(_context(_actor(), "auth.session.logout"))
    assert result.decision.allowed
    assert result.decision.reason_code == "session_self_service"
    assert not evaluator.evaluate(_context(_actor(), "accounts.sessions.revoke")).decision.allowed
    assert not evaluator.evaluate(_context(CurrentActor.anonymous(), "auth.session.logout")).decision.allowed
    assert not evaluator.evaluate(_context(_actor(state=ActorState.INACTIVE), "auth.session.logout")).decision.allowed
    assert not evaluator.evaluate(
        _context(_actor(), "auth.session.logout"),
        constraints=PolicyEvaluationConstraints(request_origin_allowed=False),
    ).decision.allowed


def test_active_actor_has_only_their_own_inherent_profile_actions():
    actor = _actor()
    own = PolicyContext.build(
        actor=actor,
        action="account.self.password.change",
        target_account_id=7,
        deployment_mode="self_hosted",
        request_origin=RequestOrigin("network", "privacy-key"),
        client_surface_class="private_web",
    )
    other = PolicyContext.build(
        actor=actor,
        action="account.self.password.change",
        target_account_id=8,
        deployment_mode="self_hosted",
        request_origin=RequestOrigin("network", "privacy-key"),
        client_surface_class="private_web",
    )

    assert PolicyEvaluator().evaluate(own).decision.reason_code == "account_self_service"
    assert PolicyEvaluator().evaluate(other).decision.allowed is False


@pytest.mark.parametrize(
    ("grant", "library_id", "allowed"),
    [
        (CapabilityGrant("library.read", "global", None), 99, True),
        (CapabilityGrant("library.read", "library", 23), 23, True),
        (CapabilityGrant("library.read", "library", 24), 23, False),
        (CapabilityGrant("library.write", "library", 23), 23, False),
    ],
)
def test_explicit_grants_require_matching_action_and_scope(grant, library_id, allowed):
    result = PolicyEvaluator().evaluate(
        _context(_actor(grants=(grant,)), library_id=library_id)
    )

    assert result.decision.allowed is allowed


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("deployment_allowed", "deployment_denied"),
        ("client_surface_allowed", "client_surface_denied"),
        ("request_origin_allowed", "request_origin_denied"),
    ],
)
def test_constraints_can_only_narrow_existing_authority(field, reason):
    constraints = PolicyEvaluationConstraints(**{field: False})
    actor = _actor(grants=(CapabilityGrant("library.read", "global", None),))

    result = PolicyEvaluator().evaluate(_context(actor), constraints=constraints)

    assert result.decision.allowed is False
    assert result.decision.reason_code == reason


def test_constraints_never_create_authority_and_audit_redacts_origin_key():
    result = PolicyEvaluator().evaluate(
        _context(_actor()), constraints=PolicyEvaluationConstraints()
    )

    assert result.decision.allowed is False
    assert result.decision.reason_code == "capability_required"
    assert result.audit.client_surface_class == "private_web"
    assert result.audit.request_origin_type == "network"
    assert "privacy-key" not in repr(result.audit)
    assert "privacy-key" not in repr(result)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"deployment_allowed": 1},
        {"client_surface_allowed": None},
        {"request_origin_allowed": "yes"},
    ],
)
def test_constraint_contract_rejects_non_boolean_values(kwargs):
    with pytest.raises(ValueError, match="constraints"):
        PolicyEvaluationConstraints(**kwargs)


@pytest.mark.parametrize("bootstrap", [True, False])
def test_an_administrator_who_must_add_a_second_step_can_only_add_it_or_log_out(bootstrap):
    grants = [] if bootstrap else [CapabilityGrant("capability.admin", "library", 23), CapabilityGrant("library.read", "library", 23)]
    now = datetime.now(timezone.utc)

    def decision(action, due_at):
        actor = replace(_actor(bootstrap=bootstrap, grants=grants), second_step_due_at=due_at)
        return PolicyEvaluator().evaluate(replace(_context(actor, action), target_account_id=7)).decision

    for action in ("library.read", "account.self.read", "account.self.password.change", "account.self.downloads", "app.access"):
        assert decision(action, now).reason_code == "second_step_required"
        assert decision(action, now + timedelta(days=1)) == decision(action, None), "until the date nothing is refused"
    for action in ("account.self.authenticator.replace", "account.self.passkeys.manage", "account.self.identity.confirm",
                   "account.self.recovery_codes.rotate", "auth.session.logout"):
        assert decision(action, now).allowed
