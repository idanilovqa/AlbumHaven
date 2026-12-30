"""Two-step sign-in: the authenticator app, the recovery codes, and the step between a password and a session. Passkeys,
the other second step, are in passkeys_postgres."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any

from music_app.services.admin_member_mutation_postgres import lock_current_actor_session
from music_app.services.auth_audit_postgres import (
    CredentialAuditReason, LoginAuditReason, SecurityAuditCategory, SecurityAuditOutcome,
)
from music_app.services.auth_credential_attempts_postgres import PostgresCredentialAttempts
from music_app.services.auth_sessions_postgres import IssuedBrowserSession, administrator_sql, second_step_sql
from music_app.services.auth_tokens import hash_opaque_token, issue_opaque_token
from music_app.services.authenticator_codes import (
    accepted_step, is_app_code, new_key, new_recovery_codes, typed_code,
)
from music_app.services.postgres_connections import leased_connection
from music_app.services.second_step_reset import remove_second_step
from music_app.services.security_notices import SecurityNoticeKind, queue_security_notice
from music_app.services.sign_in_devices import device_label
from music_app.services.stored_secrets import SecretBox

SECRETS_PURPOSE = "authenticator-key"
PENDING_SIGN_IN = timedelta(minutes=5)
TRUSTED_DEVICE = timedelta(days=30)
WRONG_CODES = 5
# The key is shown in the set-up dialog, so an old one that was never confirmed is not accepted later.
_SETUP_STAYS_OPEN = timedelta(minutes=15)


class SecondStepRequired(Exception):
    """An administrator's last second step can be replaced, not removed."""

    def __init__(self) -> None:
        super().__init__("Administrator accounts need two-step sign-in. Add another second step before you remove this one.")


class SecondStepOutcome(str, Enum):
    SUCCESS = "success"
    WRONG_CODE = "wrong_code"
    ENDED = "ended"


@dataclass(frozen=True, slots=True)
class SecondStepResult:
    outcome: SecondStepOutcome
    username: str | None = None
    session: IssuedBrowserSession | None = None
    trusted_device: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class Passkey:
    id: int
    name: str
    created_at: datetime
    last_used_at: datetime | None


@dataclass(frozen=True, slots=True)
class TwoStepOverview:
    available: bool
    added_at: datetime | None = None
    recovery_codes_left: int = 0
    passkeys: tuple[Passkey, ...] = ()


@dataclass(frozen=True, slots=True)
class FactorChange:
    """The current session goes on under a new token; the account's other sessions ended."""

    session_token: str = field(repr=False)
    session_ends_at: datetime
    recovery_codes: list[str] = field(default_factory=list, repr=False)


def authenticator_app_is_on(connection, account_id: int) -> bool:
    return bool(connection.execute(
        "select 1 as active from app.auth_totp_factors where account_id = %s and state = 'active'", (account_id,),
    ).fetchall())


def second_step_is_on(connection, account_id: int) -> bool:
    return bool(connection.execute(
        f"select 1 as active from app.accounts a where a.id = %s and {second_step_sql('a.id')}", (account_id,)).fetchall())


def accept_app_code(connection, box: SecretBox, account_id: int, code: object, now: datetime, *,
                    state: str = "active") -> bool:
    """Whether the authenticator app shows this code now. An accepted code is used up."""
    code = typed_code(code)
    rows = connection.execute(
        """
        select sealed_key, last_accepted_step from app.auth_totp_factors
        where account_id = %s and state = %s and (state = 'active' or created_at > %s)
        for update
        """, (account_id, state, now - _SETUP_STAYS_OPEN),
    ).fetchall()
    if not rows or not is_app_code(code):
        return False
    key = box.unseal(rows[0]["sealed_key"], owner=str(account_id))
    step = accepted_step(key, code, now, after=rows[0]["last_accepted_step"])
    if step is None:
        return False
    connection.execute(
        "update app.auth_totp_factors set last_accepted_step = %s where account_id = %s and state = %s",
        (step, account_id, state))
    return True


def use_recovery_code(connection, box: SecretBox, account_id: int, code: object, now: datetime) -> bool:
    return bool(connection.execute(
        """
        update app.auth_recovery_codes set used_at = %s
        where account_id = %s and code_hash = %s and used_at is null returning account_id
        """, (now, account_id, box.digest(typed_code(code), owner=str(account_id))),
    ).fetchall())


def open_pending_sign_in(
    connection, *, account_id: int, credential_version: int, trusted_device: object, now: datetime,
) -> str | None:
    """After a correct password, under the account's lock: the token of the step that now waits for a code, or None when
    the account has no second step or this browser may skip it."""
    if not second_step_is_on(connection, account_id):
        return None
    if _trusted_device_digest(connection, account_id, credential_version, trusted_device, now) is not None:
        return None
    connection.execute(
        "delete from app.auth_pending_sign_ins where account_id = %s and expires_at <= %s", (account_id, now))
    token = issue_opaque_token()
    connection.execute(
        """
        insert into app.auth_pending_sign_ins (token_hash, account_id, credential_version, created_at, expires_at)
        values (%s, %s, %s, %s, %s)
        """,
        (token.digest, account_id, credential_version, now, now + PENDING_SIGN_IN),
    )
    return token.raw


def move_trusted_device(connection, *, account_id: int, trusted_device: object, session_id: int) -> None:
    """Signing out the new session from another device must forget this browser too."""
    digest = _digest(trusted_device)
    if digest is not None:
        connection.execute(
            "update app.auth_trusted_devices set session_id = %s where token_hash = %s and account_id = %s",
            (session_id, digest, account_id))


def _trusted_device_digest(connection, account_id, credential_version, trusted_device, now) -> bytes | None:
    """A password change makes the browser unknown again, and so does ending its session from elsewhere. Signing out on
    the browser itself, a session that ran out, or an older one making room for a newer one, does not."""
    digest = _digest(trusted_device)
    if digest is None:
        return None
    rows = connection.execute(
        """
        select 1 as trusted
        from app.auth_trusted_devices device
        join app.account_sessions session on session.id = device.session_id
        where device.token_hash = %s and device.account_id = %s and device.credential_version = %s
          and device.expires_at > %s
          and (session.revoked_at is null or session.revocation_reason in (
            'logout', 'session_cap', 'idle_expired', 'absolute_expired'))
        """,
        (digest, account_id, credential_version, now),
    ).fetchall()
    return digest if rows else None


def _digest(token: object) -> bytes | None:
    try:
        return hash_opaque_token(token)
    except (TypeError, ValueError):
        return None


class AccountSecondSteps:
    """What the authenticator app and passkeys share: who may change them, and what a change or a sign-in does."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        session_service: Any,
        audit_repository: Any,
        connect: Callable[[str], Any] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        if not self._database_url:
            raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required for two-step sign-in.")
        self._box = SecretBox(config, SECRETS_PURPOSE)
        self._sessions, self._audit = session_service, audit_repository
        self._connect = connect or leased_connection
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    @contextmanager
    def _operation(self) -> Iterator[Any]:
        with self._connect(self._database_url) as connection, connection.transaction():
            yield connection

    def _confirmed(self, connection, account_id: int, session_id: int, *, recently: bool = True) -> datetime:
        connection.execute("select id from app.accounts where id = %s for update", (account_id,))
        return lock_current_actor_session(
            connection, actor_account_id=account_id, actor_session_id=session_id, clock=self._clock,
            require_recent_auth=recently)

    def _replace_recovery_codes(self, connection, account_id: int) -> list[str]:
        codes = new_recovery_codes()
        connection.execute("delete from app.auth_recovery_codes where account_id = %s", (account_id,))
        connection.execute(
            "insert into app.auth_recovery_codes (account_id, code_hash) select %s, unnest(%s::bytea[])",
            (account_id, [self._box.digest(typed_code(code), owner=str(account_id)) for code in codes]))
        return codes

    def _changed(self, connection, account_id, session_id, reason, kind, user_agent, request_ref, now,
                 recovery_codes) -> FactorChange:
        connection.execute("delete from app.auth_trusted_devices where account_id = %s", (account_id,))
        connection.execute("delete from app.auth_pending_sign_ins where account_id = %s", (account_id,))
        connection.execute(
            """
            update app.account_sessions set revoked_at = %s, revocation_reason = 'two_step_change'
            where account_id = %s and id <> %s and revoked_at is null
            """, (now, account_id, session_id))
        token = issue_opaque_token()
        session = connection.execute(
            """
            update app.account_sessions set session_token_hash = %s where id = %s and account_id = %s
            returning absolute_expires_at
            """, (token.digest, session_id, account_id)).fetchall()[0]
        self._record(connection, account_id, reason, request_ref, now)
        self._tell(connection, kind, account_id, user_agent, now)
        return FactorChange(token.raw, session["absolute_expires_at"], recovery_codes)

    def _changed_by_removal(self, connection, account_id, session_id, user_agent, request_ref, now) -> FactorChange:
        """After one second step was removed. Without another one nothing of it stays, the recovery codes included."""
        reason, kind = CredentialAuditReason.TWO_STEP_CHANGED, SecurityNoticeKind.TWO_STEP_CHANGED
        if not second_step_is_on(connection, account_id):
            if connection.execute(
                f"""
                select 1 as required from app.accounts a join app.sign_in_policy policy
                  on policy.administrators_need_second_step_from <= %s
                where a.id = %s and {administrator_sql("a.id")}
                """, (now, account_id)).fetchall():
                raise SecondStepRequired
            remove_second_step(connection, account_id)
            reason, kind = CredentialAuditReason.TWO_STEP_OFF, SecurityNoticeKind.TWO_STEP_OFF
        return self._changed(connection, account_id, session_id, reason, kind, user_agent, request_ref, now, [])

    def _changed_by_adding(self, connection, account_id, session_id, user_agent, request_ref, now, *, first) -> FactorChange:
        """The first second step comes with recovery codes; a later one leaves them as they are."""
        codes = self._replace_recovery_codes(connection, account_id) if first else []
        reason, kind = (
            (CredentialAuditReason.TWO_STEP_ON, SecurityNoticeKind.TWO_STEP_ON) if first
            else (CredentialAuditReason.TWO_STEP_CHANGED, SecurityNoticeKind.TWO_STEP_CHANGED))
        return self._changed(connection, account_id, session_id, reason, kind, user_agent, request_ref, now, codes)

    def _lock_person(self, connection, account_id: int) -> Mapping[str, Any] | None:
        """The account, if it may sign in, locked first as a password sign-in does."""
        rows = connection.execute(
            """
            select account.username_normalized, credential.credential_version
            from app.accounts account join app.account_credentials credential on credential.account_id = account.id
            where account.id = %s and account.is_active and account.disabled_at is null
            for update of account
            """, (account_id,),
        ).fetchall()
        return rows[0] if rows else None

    def _record_sign_in(self, connection, account_id, outcome, reason, request_ref, source_class, now) -> None:
        self._audit.append_in_transaction(
            connection, category=SecurityAuditCategory.LOGIN, outcome=outcome, reason=reason,
            actor_account_id=account_id if outcome is SecurityAuditOutcome.SUCCESS else None,
            target_account_id=account_id, request_ref=request_ref, occurred_at=now,
            metadata=None if source_class is None else {"source_class": source_class})

    def _start_session(self, connection, account_id, reason, *, known, user_agent, request_ref, source_class,
                       now) -> IssuedBrowserSession:
        session = self._sessions.persist_prepared_for_locked_account(
            self._sessions.prepare_session(account_id, user_agent=user_agent), connection)
        self._record_sign_in(connection, account_id, SecurityAuditOutcome.SUCCESS, reason, request_ref, source_class, now)
        if not known:
            self._tell(connection, SecurityNoticeKind.NEW_DEVICE, account_id, user_agent, now)
        return session

    def _record(self, connection, account_id, reason, request_ref, now) -> None:
        self._audit.append_in_transaction(
            connection, category=SecurityAuditCategory.CREDENTIAL, outcome=SecurityAuditOutcome.SUCCESS, reason=reason,
            actor_account_id=account_id, target_account_id=account_id, request_ref=request_ref, occurred_at=now,
            metadata=None)

    def _tell(self, connection, kind, account_id, user_agent, now) -> None:
        queue_security_notice(connection, kind, account_ids=[account_id], detail=device_label(user_agent), now=now)


class PostgresTwoStepSignInService(AccountSecondSteps):
    def __init__(self, config: Mapping[str, object], *, attempt_guard: Any = None, **shared: Any) -> None:
        super().__init__(config, **shared)
        self._attempts = attempt_guard or PostgresCredentialAttempts(config, connect=self._connect, clock=self._clock)

    def finish_sign_in(
        self, pending_token: object, code: object, *, remember: bool, known_device: Callable[[str], bool],
        user_agent: str | None, request_ref: str, source_class: str | None = None,
    ) -> SecondStepResult:
        """The code page. Wrong codes count like wrong passwords, and five of them end this sign-in."""
        digest = _digest(pending_token)
        with self._operation() as connection:
            username = None if digest is None else self._pending_username(connection, digest)
        if username is None:
            return SecondStepResult(SecondStepOutcome.ENDED)
        known = known_device(username)
        reservation = self._attempts.reserve(username, known_device=known)
        if reservation is None:
            return SecondStepResult(SecondStepOutcome.WRONG_CODE)
        result = SecondStepResult(SecondStepOutcome.ENDED)
        try:
            with self._operation() as connection:
                result = self._check_code(
                    connection, digest, typed_code(code), remember=remember, known=known, user_agent=user_agent,
                    request_ref=request_ref, source_class=source_class)
        finally:
            self._attempts.finalize(reservation, successful=result.outcome is SecondStepOutcome.SUCCESS)
        return result

    def waiting_for(self, pending_token: object) -> str | None:
        """What the code page asks for: a code of the "app", or a "passkey" of someone who has no app. None once the
        sign-in is over."""
        digest = _digest(pending_token)
        if digest is None:
            return None
        with self._operation() as connection:
            rows = connection.execute(
                "select account_id from app.auth_pending_sign_ins where token_hash = %s and expires_at > %s",
                (digest, self._clock())).fetchall()
            if not rows:
                return None
            return "app" if authenticator_app_is_on(connection, rows[0]["account_id"]) else "passkey"

    def _pending_username(self, connection, digest: bytes) -> str | None:
        rows = connection.execute(
            """
            select account.username_normalized
            from app.auth_pending_sign_ins pending join app.accounts account on account.id = pending.account_id
            where pending.token_hash = %s and pending.expires_at > %s
            """, (digest, self._clock()),
        ).fetchall()
        return rows[0]["username_normalized"] if rows else None

    def _check_code(self, connection, digest, code, *, remember, known, user_agent, request_ref, source_class):
        ended = SecondStepResult(SecondStepOutcome.ENDED)
        # The account first and the pending sign-in second, the order in which a password sign-in locks them.
        owner = connection.execute(
            "select account_id from app.auth_pending_sign_ins where token_hash = %s", (digest,)).fetchall()
        if not owner:
            return ended
        account_id = owner[0]["account_id"]
        person = self._lock_person(connection, account_id)
        now = self._clock()
        pending = connection.execute(
            """
            select credential_version, wrong_codes from app.auth_pending_sign_ins
            where token_hash = %s and expires_at > %s for update
            """, (digest, now),
        ).fetchall()
        if person is None or not pending or pending[0]["credential_version"] != person["credential_version"]:
            return ended

        used_recovery_code = not is_app_code(code)
        accepted = (use_recovery_code(connection, self._box, account_id, code, now) if used_recovery_code
                    else accept_app_code(connection, self._box, account_id, code, now))
        if not accepted:
            self._record_sign_in(connection, account_id, SecurityAuditOutcome.INVALID, LoginAuditReason.CODE_MISMATCH,
                                 request_ref, source_class, now)
            if pending[0]["wrong_codes"] + 1 >= WRONG_CODES:
                connection.execute("delete from app.auth_pending_sign_ins where token_hash = %s", (digest,))
                return ended
            connection.execute(
                "update app.auth_pending_sign_ins set wrong_codes = wrong_codes + 1 where token_hash = %s", (digest,))
            return SecondStepResult(SecondStepOutcome.WRONG_CODE)

        connection.execute("delete from app.auth_pending_sign_ins where token_hash = %s", (digest,))
        session = self._start_session(
            connection, account_id, LoginAuditReason.VERIFIED, known=known, user_agent=user_agent, request_ref=request_ref,
            source_class=source_class, now=now)
        if used_recovery_code:
            self._tell(connection, SecurityNoticeKind.RECOVERY_CODE_USED, account_id, user_agent, now)
        device = None
        if remember:
            token = issue_opaque_token()
            device = token.raw
            connection.execute(
                "delete from app.auth_trusted_devices where account_id = %s and expires_at <= %s", (account_id, now))
            connection.execute(
                """
                insert into app.auth_trusted_devices (token_hash, account_id, session_id, credential_version, expires_at)
                values (%s, %s, %s, %s, %s)
                """, (token.digest, account_id, session.session_id, person["credential_version"], now + TRUSTED_DEVICE),
            )
        return SecondStepResult(SecondStepOutcome.SUCCESS, person["username_normalized"], session, device)

    def overview(self, account_id: int) -> TwoStepOverview:
        with self._operation() as connection:
            row = connection.execute(
                """
                select (select created_at from app.auth_totp_factors where account_id = %s and state = 'active') as added_at,
                       (select count(*) from app.auth_recovery_codes where account_id = %s and used_at is null) as codes_left
                """, (account_id, account_id),
            ).fetchall()[0]
            passkeys = connection.execute(
                """
                select id, name, created_at, last_used_at from app.auth_passkeys where account_id = %s order by created_at, id
                """, (account_id,)).fetchall()
        return TwoStepOverview(
            self._box.available, row["added_at"], row["codes_left"], tuple(Passkey(**passkey) for passkey in passkeys))

    def begin_setup(self, *, account_id: int, session_id: int) -> str:
        """A new key to add to the authenticator app. The one in use works until the new one is confirmed."""
        if not self._box.available:
            raise RuntimeError("Two-step sign-in needs ALBUM_HAVEN_SECRETS_KEY.")
        key = new_key()
        with self._operation() as connection:
            now = self._confirmed(connection, account_id, session_id)
            connection.execute(
                """
                insert into app.auth_totp_factors (account_id, state, sealed_key, created_at)
                values (%s, 'pending', %s, %s)
                on conflict (account_id, state) do update
                set sealed_key = excluded.sealed_key, created_at = excluded.created_at, last_accepted_step = 0
                """, (account_id, self._box.seal(key, owner=str(account_id)), now),
            )
        return key

    def finish_setup(self, *, account_id: int, session_id: int, code: object, user_agent: str | None,
                     request_ref: str) -> FactorChange | None:
        """Turns the new key on once a code proves the app holds it; None for a wrong code. Beginning asked the person to
        confirm it is them, and only that person has seen the key."""
        with self._operation() as connection:
            now = self._confirmed(connection, account_id, session_id, recently=False)
            if not accept_app_code(connection, self._box, account_id, code, now, state="pending"):
                return None
            first = not second_step_is_on(connection, account_id)
            connection.execute(
                "delete from app.auth_totp_factors where account_id = %s and state = 'active'", (account_id,))
            connection.execute(
                "update app.auth_totp_factors set state = 'active', created_at = %s where account_id = %s and state = 'pending'",
                (now, account_id))
            return self._changed_by_adding(connection, account_id, session_id, user_agent, request_ref, now, first=first)

    def turn_off(self, *, account_id: int, session_id: int, user_agent: str | None, request_ref: str) -> FactorChange:
        """Takes the authenticator app away. Passkeys stay, and with them the second step."""
        with self._operation() as connection:
            now = self._confirmed(connection, account_id, session_id)
            connection.execute("delete from app.auth_totp_factors where account_id = %s", (account_id,))
            return self._changed_by_removal(connection, account_id, session_id, user_agent, request_ref, now)

    def new_recovery_codes(self, *, account_id: int, session_id: int, user_agent: str | None,
                           request_ref: str) -> list[str]:
        """The earlier codes stop working. None are made for an account without a second step."""
        with self._operation() as connection:
            now = self._confirmed(connection, account_id, session_id)
            if not second_step_is_on(connection, account_id):
                return []
            codes = self._replace_recovery_codes(connection, account_id)
            self._record(connection, account_id, CredentialAuditReason.RECOVERY_CODES_REPLACED, request_ref, now)
            self._tell(connection, SecurityNoticeKind.TWO_STEP_CHANGED, account_id, user_agent, now)
        return codes
