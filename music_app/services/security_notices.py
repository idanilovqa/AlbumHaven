"""Emails that tell a person about a change to how their account is protected."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class SecurityNoticeKind(str, Enum):
    NEW_DEVICE = "new_device"
    PASSWORD_CHANGED = "password_changed"
    ADMINISTRATOR_CHANGED = "administrator_changed"
    TWO_STEP_ON = "two_step_on"
    TWO_STEP_CHANGED = "two_step_changed"
    TWO_STEP_OFF = "two_step_off"
    TWO_STEP_RESET = "two_step_reset"
    RECOVERY_CODE_USED = "recovery_code_used"


@dataclass(frozen=True, slots=True)
class SecurityNotice:
    kind: SecurityNoticeKind
    detail: str
    happened_at: datetime


def queue_security_notice(
    connection, kind: SecurityNoticeKind, *, account_ids: Iterable[int], detail: str, now: datetime,
) -> None:
    """Saved with the event itself, so neither exists without the other. The mail worker sends it."""
    connection.execute(
        """
        insert into app.mail_outbox (account_id, message_category, notice_kind, notice_detail, created_at)
        select id, 'security_notice', %s, %s, %s from app.accounts where id = any(%s)
        """,
        (kind.value, detail, now, sorted(set(account_ids))),
    )


def queue_administrator_notice(connection, *, account_id: int, now: datetime) -> None:
    """To the person whose administrator permissions changed, once they can sign in, and to the owner."""
    connection.execute(
        """
        insert into app.mail_outbox (account_id, message_category, notice_kind, notice_detail, created_at)
        select told.id, 'security_notice', %s, changed.username_display, %s
        from app.accounts changed
        join app.accounts told on told.id = changed.id or told.id in (
          select account_id from app.bootstrap_owners where owner_key = 'local-bootstrap-owner')
        where changed.id = %s
          and exists (select 1 from app.account_credentials where account_id = told.id)
        """,
        (SecurityNoticeKind.ADMINISTRATOR_CHANGED.value, now, account_id),
    )
