import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
import json

from fastapi import FastAPI
import pytest

from music_app.services.admin_members_postgres import (
    AdminMemberSummary,
    AdminMembersRoster,
)
from music_app.services.admin_mail_actions_postgres import AdminMailActionResult
from music_app.services.auth_password_reset_request_postgres import PasswordResetDelivery
from music_app.services.auth_tokens import issue_opaque_token
from music_app.services.current_actor import (
    ActorState,
    CapabilityGrant,
    CurrentActor,
    LibraryRelationship,
)


NOW = datetime(2026, 8, 31, 22, 0, tzinfo=timezone.utc)


class FormInputs(HTMLParser):
    def __init__(self, body, name):
        super().__init__()
        self.name = name
        self.inputs = []
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "input" and attributes.get("name") == self.name:
            self.inputs.append(attributes)


class Service:
    def __init__(self, *, member_library_role="member"):
        self.member_library_role = member_library_role
        self.calls = []
        self.update_calls = []
        self.revoke_calls = []
        self.welcome_calls = []
        self.reset_calls = []

    def load_roster(self, **kwargs):
        self.calls.append(kwargs)
        return AdminMembersRoster(
            library_id=9,
            library_name="Rendref's Library",
            members=(
                AdminMemberSummary(
                    account_id=7,
                    username="Rendref",
                    contact_email="rendref@example.test",
                    is_active=True,
                    is_bootstrap_owner=True,
                    membership_role="owner",
                    capability_keys=(),
                    welcome_status=None,
                    active_session_count=1,
                    last_active_at=NOW,
                    has_credential=True,
                    account_status="Enabled",
                    invitation_delivery_status=None,
                ),
                AdminMemberSummary(
                    account_id=41,
                    username="test.user+1",
                    contact_email="test.user+1@example.test",
                    is_active=True,
                    is_bootstrap_owner=False,
                    membership_role=self.member_library_role,
                    capability_keys=(
                        "library.browse.read",
                        "library.playlists.create",
                    ),
                    welcome_status=None,
                    active_session_count=0,
                    last_active_at=None,
                    has_credential=False,
                    account_status="Pending invitation",
                    invitation_delivery_status="sent",
                ),
                AdminMemberSummary(
                    account_id=42,
                    username="disabled.user",
                    contact_email="disabled.user@example.test",
                    is_active=False,
                    is_bootstrap_owner=False,
                    membership_role="member",
                    capability_keys=("library.browse.read",),
                    welcome_status=None,
                    active_session_count=0,
                    last_active_at=None,
                    has_credential=False,
                    account_status="Disabled",
                    invitation_delivery_status="failed",
                ),
            ),
        )

    def update_account(self, **kwargs):
        self.update_calls.append(kwargs)

    def revoke_sessions(self, **kwargs):
        self.revoke_calls.append(kwargs)

    def queue_welcome(self, **kwargs):
        self.welcome_calls.append(kwargs)
        return AdminMailActionResult(welcome_outbox_id=71)

    def queue_password_reset(self, **kwargs):
        self.reset_calls.append(kwargs)
        return AdminMailActionResult(
            password_reset_delivery=PasswordResetDelivery(
                outbox_id=72,
                account_id=41,
                recipient="listener@example.test",
                raw_token="never-render-this-token",
            )
        )


def _app(actor_override=None, *, invitation_enabled=True, member_library_role="member"):
    from music_app.routes.admin_asgi import router

    app = FastAPI()
    service = Service(member_library_role=member_library_role)
    app.state.admin_members_service = service
    app.state.runtime_asset_version = "admin-runtime-digest"
    app.state.admin_member_mutation_service = service
    app.state.admin_mail_action_service = service
    app.state.welcome_delivery = lambda _outbox_id: None
    app.state.password_reset_delivery = lambda _delivery: None
    app.state.mail_config = {"invitation_enabled": invitation_enabled}
    app.state.auth_policy_config = {
        "hmac": {"secret": "s" * 48, "key_version": 1},
        "trusted_origins": ["https://music.test"],
    }

    @app.middleware("http")
    async def actor(request, call_next):
        request.state.current_actor = actor_override or CurrentActor(
            state=ActorState.ACTIVE,
            account_id=7,
            session_id=11,
            username_display="Rendref",
            authenticated_at=NOW,
            is_bootstrap_owner=True,
            current_library_id=9,
            library_relationships=(LibraryRelationship(9, "owner", True),),
        )
        return await call_next(request)

    app.include_router(router)
    return app, service


async def _get_async(app, path, session):
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": [
                (b"host", b"music.test"),
                (b"cookie", f"__Host-album_haven_session={session}".encode("ascii")),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("music.test", 443),
        },
        receive,
        send,
    )
    start = next(item for item in messages if item["type"] == "http.response.start")
    headers = {
        key.decode("latin-1"): value.decode("latin-1")
        for key, value in start["headers"]
    }
    body = b"".join(
        item.get("body", b"") for item in messages if item["type"] == "http.response.body"
    ).decode("utf-8")
    return start["status"], headers, body


def _get(app, path):
    session = issue_opaque_token(random_bytes=lambda count: bytes(range(count))).raw
    return asyncio.run(_get_async(app, path, session))


@pytest.mark.parametrize("path", ["/admin/members", "/admin/accounts/41"])
@pytest.mark.parametrize("change", ["same", "removed", "added"])
def test_listener_customization_badge_compares_capabilities_without_order(monkeypatch, path, change):
    from music_app.routes import admin_asgi

    defaults = tuple(sorted(admin_asgi._LISTENER_DEFAULTS))
    # Iteration order is not part of a capability set's meaning.
    monkeypatch.setattr(admin_asgi, "_LISTENER_DEFAULTS", tuple(reversed(defaults)))
    capabilities = defaults
    if change == "removed":
        capabilities = defaults[:-1]
    elif change == "added":
        capabilities = defaults + ("library.inventory.manage",)
    app, service = _app()
    roster = service.load_roster()
    member = replace(roster.members[1], capability_keys=capabilities)
    service.load_roster = lambda **_kwargs: replace(roster, members=(member,))

    status, _headers, body = _get(app, path)

    assert status == 200
    if path == "/admin/members":
        assert ("Customized" in body) is (change != "same")
    else:
        retained = FormInputs(body, "additional_capability_keys").inputs
        assert {item["value"] for item in retained if item.get("type") == "hidden"} == set(capabilities)
        assert 'data-capability-assignment' in body


async def _json_request_async(app, method, path, session, payload):
    body = json.dumps(payload).encode("utf-8")
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        messages.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "https",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": [
                (b"host", b"music.test"),
                (b"cookie", f"__Host-album_haven_session={session}".encode("ascii")),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("music.test", 443),
        },
        receive,
        send,
    )
    start = next(item for item in messages if item["type"] == "http.response.start")
    response = b"".join(
        item.get("body", b"") for item in messages if item["type"] == "http.response.body"
    )
    return start["status"], response


def _json_request(app, method, path, payload):
    session = issue_opaque_token(random_bytes=lambda count: bytes(range(count))).raw
    return asyncio.run(_json_request_async(app, method, path, session, payload))


def test_members_roster_renders_operational_state_without_credentials_or_paths():
    app, service = _app()

    status, headers, body = _get(app, "/admin/members")

    assert status == 200
    assert headers["cache-control"] == "no-store, max-age=0"
    assert "Users &amp; access" in body
    assert "test.user+1@example.test" in body
    assert "Pending invitation" in body
    assert "Invitation sent" in body
    assert "Disabled" in body
    assert "encoded_hash" not in body
    assert "root_path" not in body
    assert '/static/js/admin-members.js?v=admin-runtime-digest' in body
    assert '/static/js/settings-navigation.js?v=admin-runtime-digest' in body
    assert service.calls == [{"actor_account_id": 7, "library_id": 9}]


def test_members_add_and_edit_are_in_place_pages_with_back_navigation():
    app, _service = _app()

    new_status, _headers, new_body = _get(app, "/admin/accounts/new")
    edit_status, _headers, edit_body = _get(app, "/admin/accounts/41")

    assert new_status == 200
    assert "Add user" in new_body
    assert "one-time invitation link" in new_body
    assert 'name="send_invitation"' in new_body
    assert 'name="password"' not in new_body
    assert "Back to users" in new_body
    assert "Plus-addressing remains intact." in new_body
    assert '/static/js/admin-members.js?v=admin-runtime-digest' in new_body
    assert '/static/js/settings-navigation.js?v=admin-runtime-digest' in new_body
    assert edit_status == 200
    assert "Edit user" in edit_body
    assert "test.user+1" in edit_body
    assert 'data-capability-assignment' in edit_body
    assert 'name="role_keys"' in edit_body
    assert "Send password reset email" not in edit_body
    assert "Resend welcome email" not in edit_body
    assert "Back to users" in edit_body
    assert '/static/js/admin-members.js?v=admin-runtime-digest' in edit_body
    assert '/static/js/settings-navigation.js?v=admin-runtime-digest' in edit_body
    class FormPlacement(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []
            self.forms = []
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if "data-admin-account-form" in attrs:
                self.forms.append((tag, attrs, list(self.stack)))
            if tag not in {"input", "br", "hr", "img", "meta", "link", "source", "wbr"}:
                self.stack.append((tag, attrs))
        def handle_endtag(self, tag):
            for index in range(len(self.stack) - 1, -1, -1):
                if self.stack[index][0] == tag:
                    del self.stack[index:]
                    break
    placement = FormPlacement()
    placement.feed(edit_body)
    assert len(placement.forms) == 1
    form_tag, form_attrs, ancestors = placement.forms[0]
    assert form_tag == "form"
    assert form_attrs.get("role") != "dialog"
    assert not any(attrs.get("role") == "dialog" or attrs.get("aria-modal") == "true"
                   for _tag, attrs in ancestors)
    assert '"accounts.manage": true' in edit_body
    assert '"accounts.membership.manage": true' in edit_body
    assert '"accounts.capabilities.manage": true' in edit_body


def test_owner_role_projects_all_inherited_permissions_and_submittable_values():
    from music_app.services.admin_account_creation import MANAGED_CAPABILITY_KEYS

    app, service = _app()

    status, _headers, body = _get(app, "/admin/accounts/7")

    assert status == 200
    assert not FormInputs(body, "role_keys").inputs
    assert not FormInputs(body, "additional_capability_keys").inputs
    assert "Owner · Full access" in body
    assert "These inherited permissions cannot be changed individually." in body
    assert "Individual permissions below override" not in body
    inputs = FormInputs(body, "capability_keys").inputs
    switches = [item for item in inputs if item.get("type") == "checkbox"]
    inherited_values = [item for item in inputs if item.get("type") == "hidden"]
    expected_keys = set(MANAGED_CAPABILITY_KEYS)
    assert not switches
    assert len(inherited_values) == len(expected_keys)
    assert {item["value"] for item in inherited_values} == expected_keys
    assert all("disabled" not in item for item in inherited_values)

    update_status, _response = _json_request(
        app, "PATCH", "/admin/accounts/7",
        {
            "is_active": True,
            "current_library_access": True,
            "capability_keys": [item["value"] for item in inherited_values],
            "confirm_disable": False,
            "confirm_remove_access": False,
        },
    )
    assert update_status == 200
    assert set(service.update_calls[0]["capability_keys"]) == expected_keys


@pytest.mark.parametrize("path", ["/admin/accounts/41", "/admin/accounts/new"])
def test_nonowner_editor_exposes_roles_and_preserves_explicit_legacy_grants(path):
    from music_app.services.capability_assignments import CAPABILITY_LABELS

    app, _service = _app()
    status, _headers, body = _get(app, path)
    assert status == 200
    roles = FormInputs(body, "role_keys").inputs
    assert {item["value"] for item in roles} == {"viewer", "listener", "musician", "owner", "admin"}
    assert all(item["type"] == "checkbox" and "disabled" not in item for item in roles)
    assert {item["value"] for item in roles if "checked" in item} == (
        {"listener"} if path.endswith("/new") else set()
    )
    assert not FormInputs(body, "capability_keys").inputs
    inputs = FormInputs(body, "additional_capability_keys").inputs
    switches = [item for item in inputs if item["type"] == "checkbox"]
    hidden = [item for item in inputs if item["type"] == "hidden"]
    assert {item["value"] for item in switches} == set(CAPABILITY_LABELS)
    if path.endswith("/new"):
        assert not hidden
        checked = [item for item in switches if "checked" in item]
        assert {item["value"] for item in checked} == {"capability.view", "capability.play"}
        assert all("disabled" in item for item in checked)
    else:
        assert {item["value"] for item in hidden} == {"library.browse.read", "library.playlists.create"}
        assert {item["value"] for item in inputs if "disabled" in item} == {"capability.move"}
        assert not any("checked" in item for item in switches)


@pytest.mark.parametrize("membership_only", [False, True])
def test_owner_library_access_is_protected_and_submittable(membership_only):
    limited = CurrentActor(
        state=ActorState.ACTIVE,
        account_id=8,
        session_id=12,
        username_display="membership.admin",
        authenticated_at=NOW,
        current_library_id=9,
        library_relationships=(LibraryRelationship(9, "member", False),),
        capability_grants=(
            CapabilityGrant("accounts.read", "library", 9),
            CapabilityGrant("accounts.membership.manage", "library", 9),
        ),
    )
    app, _service = _app(limited if membership_only else None)

    status, _headers, body = _get(app, "/admin/accounts/7")

    assert status == 200
    inputs = FormInputs(body, "current_library_access").inputs
    switches = [item for item in inputs if item.get("type") == "checkbox"]
    values = [item for item in inputs if item.get("type") == "hidden"]
    if membership_only:
        assert not inputs
        assert 'data-admin-action=' not in body
        assert "Save changes" not in body
        return
    assert len(switches) == 1
    assert "checked" in switches[0]
    assert "disabled" in switches[0]
    assert len(values) == 1
    assert values[0]["value"] == "on"
    assert "disabled" not in values[0]


@pytest.mark.parametrize("membership_role", ["member", None])
def test_nonowner_library_access_remains_editable_without_hidden_override(membership_role):
    app, _service = _app(member_library_role=membership_role)

    status, _headers, body = _get(app, "/admin/accounts/41")

    assert status == 200
    inputs = FormInputs(body, "current_library_access").inputs
    assert len(inputs) == 1
    assert inputs[0]["type"] == "checkbox"
    assert "disabled" not in inputs[0]
    assert ("checked" in inputs[0]) is bool(membership_role)


def test_roster_renders_invitation_menu_only_for_server_eligible_pending_account():
    app, _service = _app()

    status, _headers, body = _get(app, "/admin/members")

    assert status == 200
    assert 'data-admin-roster' in body
    assert 'data-member-menu-trigger="41"' in body
    assert 'aria-haspopup="menu"' in body
    assert 'aria-expanded="false"' in body
    assert 'role="menu"' in body
    assert 'data-copy-invitation="41"' in body
    assert 'data-send-invitation="41"' in body
    assert 'data-copy-invitation="7"' not in body
    assert 'data-copy-invitation="42"' not in body
    assert 'data-send-invitation="7"' not in body
    assert 'data-send-invitation="42"' not in body
    assert 'data-invitation-copy-fallback' in body
    assert 'data-roster-reauth-panel' not in body
    assert '/static/js/admin-members.js' in body


def test_roster_hides_send_invitation_when_email_is_disabled_but_keeps_copy():
    app, _service = _app(invitation_enabled=False)

    status, _headers, body = _get(app, "/admin/members")

    assert status == 200
    assert 'data-copy-invitation="41"' in body
    assert 'data-send-invitation="41"' not in body


def test_members_controls_follow_server_derived_allowed_actions():
    limited = CurrentActor(
        state=ActorState.ACTIVE,
        account_id=8,
        session_id=12,
        username_display="limited.admin",
        authenticated_at=NOW,
        is_bootstrap_owner=False,
        current_library_id=9,
        library_relationships=(LibraryRelationship(9, "member", False),),
        capability_grants=(CapabilityGrant("accounts.read", "library", 9),),
    )
    app, _service = _app(limited)

    status, _headers, body = _get(app, "/admin/accounts/41")
    roster_status, _headers, roster_body = _get(app, "/admin/members")

    assert status == 200
    assert roster_status == 200
    assert '"accounts.read": true' in body
    assert 'data-admin-action="reset"' not in body
    assert 'data-admin-action="welcome"' not in body
    assert 'data-admin-action="revoke"' not in body
    assert "Save changes" not in body
    assert 'data-copy-invitation="41"' not in roster_body
    assert 'data-send-invitation="41"' not in roster_body
    assert 'data-member-menu-trigger="41"' not in roster_body
    assert 'href="/admin/accounts/41"' not in roster_body

    update_status, update_body = _json_request(
        app,
        "PATCH",
        "/admin/accounts/41",
        {
            "is_active": True,
            "current_library_access": True,
            "capability_keys": ["library.browse.read"],
            "confirm_disable": False,
            "confirm_remove_access": False,
        },
    )
    assert update_status == 403
    assert update_body == b'{"detail":"Action not permitted."}'
    assert _service.update_calls == []


def _administrator(account_id):
    return CurrentActor(
        state=ActorState.ACTIVE, account_id=account_id, session_id=12, username_display="delegated.admin",
        authenticated_at=NOW, is_bootstrap_owner=False, current_library_id=9,
        library_relationships=(LibraryRelationship(9, "member", False),),
        capability_grants=(CapabilityGrant("capability.admin", "library", 9),),
    )


@pytest.mark.parametrize(("actor", "offered"), [
    (_administrator(8), False),
    (_administrator(41), True),  # Their own account.
    (None, True),  # The owner.
])
def test_only_the_owner_is_offered_changes_to_another_administrator(actor, offered):
    app, service = _app(actor)
    load = service.load_roster

    def with_an_administrator(**kwargs):
        roster = load(**kwargs)
        return replace(roster, members=tuple(
            replace(member, is_administrator=member.account_id == 41, two_step_on=True) for member in roster.members))

    service.load_roster = with_an_administrator
    status, _headers, body = _get(app, "/admin/accounts/41")
    roster_status, _headers, roster = _get(app, "/admin/members")

    assert (status, roster_status) == (200, 200)
    for control in ("Save changes", 'data-admin-action="revoke"', 'data-admin-action="reset-two-step"', "Account settings"):
        assert (control in body) is offered, control
    assert ("Only the owner can change an administrator's account." in unescape(body)) is not offered
    for control in ('data-copy-invitation="41"', 'data-send-invitation="41"', 'href="/admin/accounts/41"'):
        assert (control in roster) is offered, control
    assert 'href="/admin/accounts/42"' in roster, "Other people's accounts stay as they were."


def test_member_update_and_session_revoke_use_bounded_confirmed_contracts():
    app, service = _app()
    update_payload = {
        "is_active": False,
        "current_library_access": True,
        "capability_keys": ["library.browse.read"],
        "confirm_disable": True,
        "confirm_remove_access": False,
    }

    update_status, update_body = _json_request(
        app, "PATCH", "/admin/accounts/41", update_payload
    )
    revoke_status, revoke_body = _json_request(
        app, "POST", "/admin/accounts/41/sessions/revoke", {"confirmed": True}
    )

    assert update_status == 200
    assert update_body == b'{"updated":true}'
    assert service.update_calls[0]["actor_account_id"] == 7
    assert service.update_calls[0]["target_account_id"] == 41
    assert service.update_calls[0]["is_active"] is False
    assert revoke_status == 200
    assert revoke_body == b'{"revoked":true}'
    assert service.revoke_calls[0]["target_account_id"] == 41
    assert service.revoke_calls[0]["confirmed"] is True


@pytest.mark.parametrize(("method", "path", "payload"), [
    ("PATCH", "/admin/accounts/41", {"is_active": True, "current_library_access": True, "capability_keys": ["capability.view"],
                                     "confirm_disable": False, "confirm_remove_access": False}),
    ("POST", "/admin/accounts/41/password-reset", {}),
])
def test_a_change_that_gives_access_says_the_page_must_ask_for_a_confirmation(method, path, payload):
    from music_app.services.identity_confirmation import IdentityConfirmationRequired

    app, service = _app()

    def refuse(**_kwargs):
        raise IdentityConfirmationRequired()

    service.update_account = service.queue_password_reset = refuse
    status, body = _json_request(app, method, path, payload)
    assert (status, json.loads(body)["confirm_identity"]) == (403, True)


def test_an_administrator_reads_why_a_permission_was_refused():
    from music_app.services.admin_authority import GrantBeyondOwnAccess

    app, service = _app()

    def refuse(**_kwargs):
        raise GrantBeyondOwnAccess("An administrator can only give permissions they have.")

    service.update_account = refuse
    status, body = _json_request(app, "PATCH", "/admin/accounts/41", {
        "is_active": True, "current_library_access": True, "capability_keys": ["capability.delete"],
        "confirm_disable": False, "confirm_remove_access": False})
    assert (status, json.loads(body)) == (403, {"detail": "An administrator can only give permissions they have."})


def test_admin_mail_routes_return_ambiguous_secret_free_responses():
    app, service = _app()

    welcome_status, welcome_body = _json_request(
        app, "POST", "/admin/accounts/41/welcome", {}
    )
    reset_status, reset_body = _json_request(
        app, "POST", "/admin/accounts/41/password-reset", {}
    )

    assert welcome_status == 202
    assert reset_status == 202
    assert welcome_body == b'{"accepted":true}'
    assert reset_body == b'{"accepted":true}'
    assert b"71" not in welcome_body
    assert b"72" not in reset_body
    assert b"listener@example.test" not in reset_body
    assert b"never-render-this-token" not in reset_body
    assert service.welcome_calls[0]["actor_account_id"] == 7
    assert service.welcome_calls[0]["target_account_id"] == 41
    assert service.reset_calls[0]["target_account_id"] == 41


@pytest.mark.parametrize("action", ["welcome", "password-reset"])
@pytest.mark.parametrize("failure", [RuntimeError, ValueError])
def test_admin_mail_initialization_errors_are_service_unavailable(monkeypatch, action, failure):
    from music_app.routes import admin_asgi

    app, service = _app()
    del app.state.admin_mail_action_service

    def unavailable(_config):
        raise failure("private mail configuration detail")

    monkeypatch.setattr(admin_asgi, "PostgresAdminMailActionService", unavailable)
    status, body = _json_request(app, "POST", f"/admin/accounts/41/{action}", {})

    assert status == 503
    assert body == b'{"detail":"Mail action is temporarily unavailable."}'
    assert service.welcome_calls == service.reset_calls == []
    assert not hasattr(app.state, "admin_mail_action_service")


@pytest.mark.parametrize("action,method", [("welcome", "queue_welcome"), ("password-reset", "queue_password_reset")])
def test_admin_mail_action_validation_still_returns_client_error(action, method):
    app, service = _app()

    def invalid(**_kwargs):
        raise ValueError("private validation detail")

    setattr(service, method, invalid)
    status, body = _json_request(app, "POST", f"/admin/accounts/41/{action}", {})
    assert status == 400
    assert body == b'{"detail":"Mail action was invalid."}'


@pytest.mark.parametrize("account_id,field_label", [(7, "Capabilities"), (41, "Roles")])
def test_role_guidance_is_a_static_description_with_separate_live_status(account_id, field_label):
    app, _service = _app()
    status, _headers, body = _get(app, f"/admin/accounts/{account_id}")
    assert status == 200
    class Nodes(HTMLParser):
        def __init__(self):
            super().__init__()
            self.nodes = []
            self.fieldsets = []
            self.in_legend = False
        def handle_starttag(self, tag, attrs):
            attributes = dict(attrs)
            self.nodes.append((tag, attributes))
            if tag == "fieldset":
                self.fieldsets.append({"attrs": attributes, "legend": ""})
            if tag == "legend":
                self.in_legend = True
        def handle_endtag(self, tag):
            if tag == "legend":
                self.in_legend = False
        def handle_data(self, data):
            if self.in_legend:
                self.fieldsets[-1]["legend"] += data
    parsed = Nodes()
    parsed.feed(body)
    guidance = [attrs for tag, attrs in parsed.nodes if attrs.get("id") == "admin-role-description"]
    assert len(guidance) == 1
    assert guidance[0]["role"] == "note"
    assert "aria-live" not in guidance[0]
    described_fields = [field for field in parsed.fieldsets
                        if field["attrs"].get("aria-describedby") == "admin-role-description"]
    assert len(described_fields) == 1
    assert described_fields[0]["legend"].strip() == field_label
    assert "permission-fieldset" in described_fields[0]["attrs"]["class"].split()
    statuses = [attrs for _tag, attrs in parsed.nodes if "data-admin-form-status" in attrs]
    assert len(statuses) == 1
    assert statuses[0]["role"] == "status"
    assert "hidden" in statuses[0]
