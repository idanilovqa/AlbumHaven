"""Account mutations must enforce the same library scope as the roster."""

from datetime import datetime, timedelta, timezone

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_auth_locking_live import auth_lock_inventory
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip


@pytest.mark.parametrize("operation", ["disable", "grant", "revoke"])
def test_live_admin_rejects_unrelated_account_mutations(monkeypatch, operation):
    from music_app.services.admin_member_mutation_postgres import PostgresAdminMemberMutationService
    from music_app.services.admin_members_postgres import PostgresAdminMembersService
    from music_app.services.auth_sessions_postgres import PostgresAuthSessionService

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}
    now = datetime.now(timezone.utc)
    try:
        isolatedPostgres.reset_application_tables(setup_url)
        isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
        with isolatedPostgres._connect(setup_url) as connection:
            authority = connection.execute("""
                select owner.account_id, library.id as library_id
                from app.bootstrap_owners owner
                join library.libraries library on library.owner_account_id = owner.account_id
                where owner.owner_key = 'local-bootstrap-owner' and library.library_kind = 'local'
            """).fetchone()
            target_id = connection.execute("""
                insert into app.accounts (display_name, account_kind, username_display,
                    username_normalized, contact_email, contact_email_normalized)
                values ('Unrelated', 'managed_user', 'scope-unrelated', 'scope-unrelated',
                    'scope-unrelated@example.test', 'scope-unrelated@example.test') returning id
            """).fetchone()["id"]
            connection.execute("""
                insert into app.capabilities (account_id, capability_key, scope_kind, scope_id, revoked_at)
                values (%s, 'library.browse.read', 'library', %s, %s)
            """, (target_id, authority["library_id"] + 100000, now))
        sessions = PostgresAuthSessionService(config, clock=lambda: now)
        actor_session = sessions.issue_session(authority["account_id"])
        sessions.issue_session(target_id)
        roster = PostgresAdminMembersService(config, clock=lambda: now).load_roster(
            actor_account_id=authority["account_id"], library_id=authority["library_id"],
        )
        assert target_id not in {member.account_id for member in roster.members}

        def snapshot():
            # Table/column names are fixed test constants, never request input.
            with isolatedPostgres._connect(setup_url) as connection:
                return [connection.execute(
                    f"select to_jsonb(row) as value from {table} row where {column} = %s order by to_jsonb(row)::text",
                    (target_id,),
                ).fetchall() for table, column in [
                    ("app.accounts", "id"), ("app.account_sessions", "account_id"),
                    ("app.capabilities", "account_id"), ("library.library_memberships", "account_id"),
                    ("app.security_audit_events", "target_account_id"),
                ]]

        before = snapshot()
        service = PostgresAdminMemberMutationService(config, clock=lambda: now)
        arguments = dict(actor_account_id=authority["account_id"],
            actor_session_id=actor_session.session_id, actor_authenticated_at=now,
            library_id=authority["library_id"], target_account_id=target_id,
            request_ref="unrelated-account-rejected")
        with pytest.raises(PermissionError, match="not permitted"):
            if operation == "revoke":
                service.revoke_sessions(**arguments, confirmed=True)
            else:
                service.update_account(**arguments, is_active=operation != "disable",
                    current_library_access=operation == "grant",
                    capability_keys=("library.browse.read",) if operation == "grant" else (),
                    confirm_disable=True, confirm_remove_access=True)
        assert snapshot() == before
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def test_live_only_the_owner_changes_another_administrator(auth_lock_inventory):
    from music_app.services.admin_account_invitations_postgres import PostgresAdminAccountInvitationService
    from music_app.services.admin_mail_actions_postgres import PostgresAdminMailActionService
    from music_app.services.admin_member_mutation_postgres import PostgresAdminMemberMutationService
    from music_app.services.admin_members_postgres import PostgresAdminMembersService
    from music_app.services.auth_audit_postgres import PostgresSecurityAuditRepository
    from music_app.services.auth_sessions_postgres import PostgresAuthSessionService

    fixture = auth_lock_inventory
    config = {**fixture.config, "hmac": {"secret": "h" * 40, "key_version": 1}, "reset_token_seconds": 1800,
              "throttles": {kind: {"limit": 9, "window_seconds": 900} for kind in ("welcome_account", "reset_account")}}
    clock = {"clock": lambda: fixture.now + timedelta(seconds=1)}
    sessions = PostgresAuthSessionService(config, **clock)

    def execute(sql, *params):
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            cursor = connection.execute(sql, params)
            return cursor.fetchall() if cursor.description else []

    def person(name, *grants):
        account_id = execute(
            """insert into app.accounts (display_name, account_kind, username_display, username_normalized,
                 contact_email, contact_email_normalized) values (%s, 'managed_user', %s, %s, %s, %s) returning id""",
            name, name, name, f"{name}@example.test", f"{name}@example.test")[0]["id"]
        execute("insert into library.library_memberships (library_id, account_id, membership_role) values (%s, %s, 'member')",
                fixture.library_id, account_id)
        for key, kind, scope in grants:
            execute("insert into app.capabilities (account_id, capability_key, scope_kind, scope_id) values (%s, %s, %s, %s)",
                    account_id, key, kind, scope)
        return account_id

    def credential(account_id):
        execute("""insert into app.account_credentials (account_id, encoded_hash, hash_policy_version, credential_version)
                   values (%s, '$argon2id$made-up', 1, 1)""", account_id)

    here = ("capability.admin", "library", fixture.library_id)
    administrator = person("first.admin", here)
    # Administrators of this library, of the whole server and of another library; one has not accepted the invitation.
    others = [person("second.admin", here), person("server.admin", ("capability.admin", "global", None)),
              person("elsewhere.admin", ("capability.admin", "library", fixture.library_id + 100000))]
    invited = person("invited.admin", here)
    member, invited_member = person("plain.member"), person("invited.member")
    for account_id in (administrator, *others, member):
        credential(account_id)

    accounts = PostgresAdminMemberMutationService(config, **clock)
    mail = PostgresAdminMailActionService(config, **clock)
    invitations = PostgresAdminAccountInvitationService(config, audit_repository=PostgresSecurityAuditRepository(), **clock)

    def actions(actor_id):
        actor = {"actor_account_id": actor_id, "actor_session_id": sessions.issue_session(actor_id).session_id,
                 "library_id": fixture.library_id, "request_ref": "administrators"}
        dated = {**actor, "actor_authenticated_at": fixture.now}
        return {
            "sign out everywhere": lambda target: accounts.revoke_sessions(**dated, target_account_id=target, confirmed=True),
            "password reset": lambda target: mail.queue_password_reset(**dated, target_account_id=target),
            "two-step reset": lambda target: accounts.reset_two_step(**actor, target_account_id=target),
            "permissions": lambda target: accounts.update_account(
                **dated, target_account_id=target, is_active=True, current_library_access=True,
                capability_keys=("capability.view", "capability.admin"), confirm_disable=False, confirm_remove_access=False),
        }, {
            "invitation link": lambda target: invitations.issue_copy(**dated, target_account_id=target),
            "invitation email": lambda target: invitations.queue_email(**dated, target_account_id=target),
        }

    def state(account_id):
        return [execute(f"select to_jsonb(row) as value from {table} row where {column} = %s order by to_jsonb(row)::text", account_id)
                for table, column in [
                    ("app.accounts", "id"), ("app.account_sessions", "account_id"), ("app.capabilities", "account_id"),
                    ("app.account_invitation_tokens", "account_id"), ("app.password_reset_tokens", "account_id"),
                    ("app.mail_outbox", "account_id"), ("app.security_audit_events", "target_account_id")]]

    for account_id in others:
        sessions.issue_session(account_id)
    before = {account_id: state(account_id) for account_id in (*others, invited)}
    with_password, by_invitation = actions(administrator)
    for targets, tried in ((others, with_password), ([invited], by_invitation)):
        for target in targets:
            for name, action in tried.items():
                with pytest.raises(PermissionError, match="not permitted"):
                    action(target)
                assert state(target) == before[target], name

    # Everyone else as before, their own account, and the owner for administrators.
    with_password["sign out everywhere"](member)
    with_password["password reset"](member)
    by_invitation["invitation link"](invited_member)
    with_password["password reset"](administrator)
    with_password, by_invitation = actions(fixture.owner_id)
    for target in others:
        with_password["password reset"](target)
        with_password["two-step reset"](target)
        with_password["sign out everywhere"](target)
    with_password["permissions"](others[0])
    by_invitation["invitation link"](invited)

    roster = PostgresAdminMembersService(config, **clock).load_roster(
        actor_account_id=administrator, library_id=fixture.library_id).members
    assert {item.account_id for item in roster if item.is_administrator} == {
        fixture.owner_id, administrator, *others, invited}
