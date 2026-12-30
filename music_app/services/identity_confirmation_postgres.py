"""Checks the password of a signed-in person again before a sensitive action, on their current session."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import re
from typing import Any, Iterator

from music_app.services.auth_audit_postgres import (
    CredentialAuditReason,
    SecurityAuditCategory,
    SecurityAuditOutcome,
)
from music_app.services.auth_passwords import PasswordVerification, verify_password
from music_app.services.auth_credential_attempts_postgres import PostgresCredentialAttempts, shared_verification_capacity
from music_app.services.postgres_connections import leased_connection as _leased_connection
from music_app.services.security_notices import SecurityNoticeKind, queue_security_notice
from music_app.services.sign_in_devices import device_label
from music_app.services.stored_secrets import SecretBox
from music_app.services.two_step_sign_in_postgres import (
    SECRETS_PURPOSE, accept_app_code, authenticator_app_is_on, second_step_is_on, use_recovery_code,
)


_REQUEST_REFERENCE = re.compile(r"[A-Za-z0-9._:-]{1,128}")


class IdentityConfirmationOutcome(str, Enum):
    SUCCESS = "success"
    INVALID = "invalid"
    CODE_INVALID = "code_invalid"
    STALE = "stale"


@dataclass(frozen=True, repr=False, slots=True)
class _Snapshot:
    username: str
    encoded_hash: str
    hash_policy_version: int
    credential_version: int


class PostgresIdentityConfirmationService:
    def __init__(
        self,
        config: Mapping[str, object] | None,
        *,
        connect: Callable[[str], Any] | None = None,
        clock: Callable[[], datetime] | None = None,
        verifier: Callable[..., PasswordVerification] = verify_password,
        audit_repository: Any,
        attempt_guard: Any = None,
        verification_semaphore: Any = None,
    ) -> None:
        payload = config if isinstance(config, Mapping) else {}
        self._database_url = str(
            payload.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""
        ).strip()
        argon2 = payload.get("argon2")
        if not self._database_url or not isinstance(argon2, Mapping):
            raise RuntimeError("Identity confirmation is not configured.")
        policy_version = payload.get("argon2_policy_version")
        if isinstance(policy_version, bool) or not isinstance(policy_version, int) or policy_version < 1:
            raise ValueError("Identity confirmation policy is invalid.")
        if not callable(verifier) or not callable(
            getattr(audit_repository, "append_in_transaction", None)
        ):
            raise TypeError("Identity confirmation provider is invalid.")
        self._argon2 = dict(argon2)
        self._policy_version = policy_version
        self._connect = connect or _connect
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._verifier = verifier
        self._audit = audit_repository
        self._box = SecretBox(payload, SECRETS_PURPOSE)
        self._attempts = attempt_guard if attempt_guard is not None else PostgresCredentialAttempts(
            payload, connect=self._connect, clock=self._clock)
        self._semaphore = verification_semaphore or shared_verification_capacity(payload)

    def confirm(
        self,
        *,
        account_id: object,
        session_id: object,
        password: object,
        code: object = None,
        request_ref: object,
    ) -> IdentityConfirmationOutcome:
        account = _positive_id(account_id)
        session = _positive_id(session_id)
        reference = _request_ref(request_ref)
        now = _aware_utc(self._clock())
        if not isinstance(password, str):
            return IdentityConfirmationOutcome.INVALID
        snapshot = self._snapshot(account)
        if snapshot is None:
            return IdentityConfirmationOutcome.STALE
        reservation = self._attempts.reserve(snapshot.username, known_device=True)
        if reservation is None:
            return IdentityConfirmationOutcome.INVALID
        if not self._semaphore.acquire(blocking=False):
            self._attempts.finalize(reservation, successful=False)
            return IdentityConfirmationOutcome.INVALID
        try:
            try:
                verification = self._verifier(
                    password, snapshot.encoded_hash,
                    stored_policy_version=snapshot.hash_policy_version,
                    argon2=self._argon2, current_policy_version=self._policy_version,
                )
                password_accepted = isinstance(verification, PasswordVerification) and bool(verification.valid)
                accepted = password_accepted and self._code_accepted(account, session, code)
            except BaseException:
                self._attempts.finalize(reservation, successful=False)
                raise
            self._attempts.finalize(reservation, successful=accepted)
        finally:
            self._semaphore.release()
        if not accepted:
            with self._operation() as connection:
                self._append_audit(
                    connection,
                    outcome=SecurityAuditOutcome.INVALID,
                    reason=CredentialAuditReason.IDENTITY_CONFIRMATION_INVALID,
                    account_id=account,
                    request_ref=reference,
                    occurred_at=now,
                )
            return IdentityConfirmationOutcome.CODE_INVALID if password_accepted else IdentityConfirmationOutcome.INVALID
        try:
            with self._operation() as connection:
                locked = connection.execute(
                    """
                    select account.id as account_id, account.is_active,
                           account.disabled_at, credential.encoded_hash,
                           credential.credential_version,
                           session.id as session_id, session.idle_expires_at,
                           session.absolute_expires_at
                    from app.accounts account
                    join app.account_credentials credential
                      on credential.account_id = account.id
                    join app.account_sessions session
                      on session.account_id = account.id and session.id = %s
                     and session.revoked_at is null
                     and session.idle_expires_at > %s
                     and session.absolute_expires_at > %s
                    where account.id = %s
                    for update of account, credential, session
                    """,
                    (session, now, now, account),
                ).fetchall()
                if len(locked) != 1 or not isinstance(locked[0], Mapping):
                    return IdentityConfirmationOutcome.STALE
                row = locked[0]
                now = _aware_utc(self._clock())
                if not (
                    row.get("is_active") is True
                    and row.get("disabled_at") is None
                    and row.get("encoded_hash") == snapshot.encoded_hash
                    and row.get("credential_version") == snapshot.credential_version
                    and row.get("session_id") == session
                    and _aware_utc(row.get("idle_expires_at")) > now
                    and _aware_utc(row.get("absolute_expires_at")) > now
                ):
                    return IdentityConfirmationOutcome.STALE
                connection.execute(
                    """
                    update app.account_sessions
                    set authenticated_at = %s, last_seen_at = %s
                    where id = %s and account_id = %s and revoked_at is null
                    """,
                    (now, now, session, account),
                )
                self._append_audit(
                    connection,
                    outcome=SecurityAuditOutcome.SUCCESS,
                    reason=CredentialAuditReason.IDENTITY_CONFIRMED,
                    account_id=account,
                    request_ref=reference,
                    occurred_at=now,
                )
            return IdentityConfirmationOutcome.SUCCESS
        except Exception:
            raise RuntimeError("Identity confirmation persistence failed.") from None

    def code_needed(self, account_id: int) -> str | None:
        """What the dialog asks for next to the password: a code of the "app", or a "recovery" code of someone who has
        passkeys alone."""
        with self._operation() as connection:
            if authenticator_app_is_on(connection, account_id):
                return "app"
            return "recovery" if second_step_is_on(connection, account_id) else None

    def _code_accepted(self, account_id: int, session_id: int, code: object) -> bool:
        """A recovery code always works too: whoever lost the phone needs one to set up the next."""
        with self._operation() as connection:
            if not second_step_is_on(connection, account_id):
                return True
            now = _aware_utc(self._clock())
            if accept_app_code(connection, self._box, account_id, code, now):
                return True
            if not use_recovery_code(connection, self._box, account_id, code, now):
                return False
            session = connection.execute(
                "select user_agent from app.account_sessions where id = %s", (session_id,)).fetchall()
            queue_security_notice(
                connection, SecurityNoticeKind.RECOVERY_CODE_USED, account_ids=[account_id],
                detail=device_label(session[0]["user_agent"] if session else None), now=now)
            return True

    def _snapshot(self, account_id: int) -> _Snapshot | None:
        with self._operation() as connection:
            rows = connection.execute(
                """
                select account.id as account_id, account.username_normalized, account.is_active,
                       account.disabled_at, credential.encoded_hash,
                       credential.hash_policy_version,
                       credential.credential_version
                from app.accounts account
                join app.account_credentials credential
                  on credential.account_id = account.id
                where account.id = %s
                """,
                (account_id,),
            ).fetchall()
        if len(rows) != 1 or not isinstance(rows[0], Mapping):
            return None
        row = rows[0]
        if row.get("is_active") is not True or row.get("disabled_at") is not None:
            return None
        encoded_hash = row.get("encoded_hash")
        if not isinstance(encoded_hash, str) or not encoded_hash:
            raise RuntimeError
        return _Snapshot(
            username=str(row.get("username_normalized") or ""),
            encoded_hash=encoded_hash,
            hash_policy_version=_positive_id(row.get("hash_policy_version")),
            credential_version=_positive_id(row.get("credential_version")),
        )

    def _append_audit(
        self,
        connection: Any,
        *,
        outcome: SecurityAuditOutcome,
        reason: CredentialAuditReason,
        account_id: int,
        request_ref: str,
        occurred_at: datetime,
    ) -> None:
        self._audit.append_in_transaction(
            connection,
            category=SecurityAuditCategory.CREDENTIAL,
            outcome=outcome,
            reason=reason,
            actor_account_id=account_id,
            target_account_id=account_id,
            request_ref=request_ref,
            occurred_at=occurred_at,
            metadata=None,
        )

    @contextmanager
    def _operation(self) -> Iterator[Any]:
        with self._connect(self._database_url) as connection:
            transaction = getattr(connection, "transaction", None)
            if not callable(transaction):
                raise RuntimeError
            with transaction():
                yield connection


def _positive_id(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("Identity confirmation reference is invalid.")
    return value


def _request_ref(value: object) -> str:
    if not isinstance(value, str) or _REQUEST_REFERENCE.fullmatch(value) is None:
        raise ValueError("Identity confirmation request reference is invalid.")
    return value


def _aware_utc(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise RuntimeError("Identity confirmation clock is invalid.")
    return value.astimezone(timezone.utc)


def _connect(database_url: str):
    return _leased_connection(database_url)
