"""Taking the second step off an account, for the person, an administrator or the command on the server."""

from __future__ import annotations

from datetime import datetime

from music_app.services.auth_audit_postgres import (
    CredentialAuditReason, PostgresSecurityAuditRepository, SecurityAuditCategory, SecurityAuditOutcome,
)
from music_app.services.security_notices import SecurityNoticeKind, queue_security_notice


def remove_second_step(connection, account_id: int) -> bool:
    """Everything of the account's second step. Whether it was on."""
    removed = connection.execute(
        """
        with app as (delete from app.auth_totp_factors where account_id = %s returning state),
             keys as (delete from app.auth_passkeys where account_id = %s returning 'active' as state)
        select state from app union all select state from keys
        """, (account_id, account_id)).fetchall()
    for table in ("auth_recovery_codes", "auth_pending_sign_ins", "auth_trusted_devices"):
        connection.execute(f"delete from app.{table} where account_id = %s", (account_id,))
    return any(row["state"] == "active" for row in removed)


def reset_second_step(
    connection, account_id: int, *, by: str, actor_account_id: int | None, request_ref: str, now: datetime,
) -> bool:
    """Removes it, signs the account out everywhere and tells the person. Whether it was on."""
    was_on = remove_second_step(connection, account_id)
    connection.execute(
        """
        update app.account_sessions set revoked_at = %s, revocation_reason = 'two_step_reset'
        where account_id = %s and revoked_at is null
        """, (now, account_id))
    PostgresSecurityAuditRepository().append_in_transaction(
        connection, category=SecurityAuditCategory.CREDENTIAL, outcome=SecurityAuditOutcome.SUCCESS,
        reason=CredentialAuditReason.TWO_STEP_RESET, actor_account_id=actor_account_id, target_account_id=account_id,
        request_ref=request_ref, occurred_at=now, metadata=None)
    queue_security_notice(connection, SecurityNoticeKind.TWO_STEP_RESET, account_ids=[account_id], detail=by, now=now)
    return was_on
