"""Compose and deliver authentication mail without exposing sensitive values."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timezone
from email.message import EmailMessage
from email.utils import formataddr
from html import escape
import ssl
from typing import Any, Callable, Mapping
from urllib.parse import quote, urlencode

from aiosmtplib import SMTP
from aiosmtplib.errors import SMTPRecipientRefused, SMTPRecipientsRefused, SMTPServerDisconnected

from music_app.services.auth_config import normalize_email_address
from music_app.services.auth_invitation_models import (
    INVITATION_URL_PURPOSE,
    InvitationDelivery,
)
from music_app.services.mail_config import build_public_url
from music_app.services.security_notices import SecurityNotice, SecurityNoticeKind


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """A deliberately small, safe-to-log SMTP delivery outcome."""

    delivered: bool
    reason: str


def _reject_line_breaks(value: str, field: str) -> None:
    if "\r" in value or "\n" in value:
        raise ValueError(f"{field} cannot contain line breaks")


def _message_headers(
    message: EmailMessage, *, recipient: str, config: Mapping[str, Any]
) -> None:
    normalized_recipient = normalize_email_address(recipient, "recipient")
    sender = normalize_email_address(str(config["sender_address"]), "sender address")
    sender_name = str(config["sender_name"])
    _reject_line_breaks(sender_name, "sender name")
    message["To"] = normalized_recipient
    message["From"] = formataddr((sender_name, sender))


def _multipart_message(
    *,
    subject: str,
    username: str,
    recipient: str,
    text: str,
    html: str,
    config: Mapping[str, Any],
) -> EmailMessage:
    _reject_line_breaks(username, "username")
    message = EmailMessage()
    _message_headers(message, recipient=recipient, config=config)
    message["Subject"] = subject
    message.set_content(text)
    message.add_alternative(html, subtype="html")
    return message


def compose_welcome_email(
    *, username: str, recipient: str, config: Mapping[str, Any]
) -> EmailMessage:
    """Build the password-free welcome message for an active account."""

    _reject_line_breaks(username, "username")
    login_url = build_public_url(str(config["public_base_url"]), "/login")
    return _multipart_message(
        subject="Welcome to Album Haven",
        username=username,
        recipient=recipient,
        text=(
            f"Welcome to Album Haven, {username}.\n\n"
            f"Sign in at {login_url}\n"
        ),
        html=(
            "<p>Welcome to Album Haven, "
            f"{escape(username)}.</p>"
            f'<p><a href="{escape(login_url, quote=True)}">Sign in to Album Haven</a></p>'
        ),
        config=config,
    )


def compose_password_reset_email(
    *, username: str, recipient: str, token: str, config: Mapping[str, Any]
) -> EmailMessage:
    """Build a purpose-bound password-reset message containing an opaque token."""

    _reject_line_breaks(username, "username")
    _reject_line_breaks(token, "reset token")
    reset_page_url = build_public_url(
        str(config["public_base_url"]), "/reset-password"
    )
    reset_url = reset_page_url + "?" + urlencode(
        {"purpose": "password-reset", "token": token}, quote_via=quote
    )
    return _multipart_message(
        subject="Reset your Album Haven password",
        username=username,
        recipient=recipient,
        text=(
            f"Hello {username},\n\n"
            f"Use this single-use link to reset your Album Haven sign-in: {reset_url}\n"
        ),
        html=(
            f"<p>Hello {escape(username)},</p>"
            f'<p><a href="{escape(reset_url, quote=True)}">Reset your Album Haven sign-in</a></p>'
        ),
        config=config,
    )


def compose_invitation_email(
    *, delivery: InvitationDelivery, config: Mapping[str, Any]
) -> EmailMessage:
    """Build a purpose-bound managed-account invitation message."""

    if not isinstance(delivery, InvitationDelivery):
        raise ValueError("Invitation delivery is invalid.")
    _reject_line_breaks(delivery.username, "username")
    _reject_line_breaks(delivery.raw_token, "invitation token")
    invitation_page_url = build_public_url(
        str(config["public_base_url"]), "/accept-invitation"
    )
    invitation_url = invitation_page_url + "?" + urlencode(
        {
            "purpose": INVITATION_URL_PURPOSE,
            "token": delivery.raw_token,
        },
        quote_via=quote,
    )
    expires_at = delivery.expires_at.isoformat()
    return _multipart_message(
        subject="Accept your Album Haven invitation",
        username=delivery.username,
        recipient=delivery.recipient,
        text=(
            f"Hello {delivery.username},\n\n"
            f"Accept your invitation: {invitation_url}\n"
            f"This link expires at {expires_at}.\n"
        ),
        html=(
            f"<p>Hello {escape(delivery.username)},</p>"
            f'<p><a href="{escape(invitation_url, quote=True)}">'
            "Accept invitation</a></p>"
            f"<p>This link expires at {escape(expires_at)}.</p>"
        ),
        config=config,
    )


_SECURITY_NOTICES = {
    SecurityNoticeKind.NEW_DEVICE: (
        "New sign-in to Album Haven", "Your account was used to sign in on a new device: {detail}.",
        "change your password and sign out that device in My account.",
    ),
    SecurityNoticeKind.PASSWORD_CHANGED: (
        "Your Album Haven password was changed", "The password of your account was changed on this device: {detail}.",
        "reset your password from the sign-in page now.",
    ),
    SecurityNoticeKind.ADMINISTRATOR_CHANGED: (
        "Administrator permissions changed in Album Haven", "The administrator permissions of {detail} were changed.",
        "change your password and check Users & access.",
    ),
    SecurityNoticeKind.TWO_STEP_ON: (
        "Two-step sign-in is on in Album Haven", "Two-step sign-in was turned on for your account on this device: {detail}.",
        "reset your password from the sign-in page and ask an administrator to reset two-step sign-in.",
    ),
    SecurityNoticeKind.TWO_STEP_CHANGED: (
        "Two-step sign-in was changed in Album Haven",
        "The authenticator app, the passkeys or the recovery codes of your account were changed on this device: {detail}.",
        "reset your password from the sign-in page and ask an administrator to reset two-step sign-in.",
    ),
    SecurityNoticeKind.TWO_STEP_OFF: (
        "Two-step sign-in is off in Album Haven", "Two-step sign-in was turned off for your account on this device: {detail}.",
        "reset your password from the sign-in page now, then turn two-step sign-in on again in My account.",
    ),
    SecurityNoticeKind.TWO_STEP_RESET: (
        "Two-step sign-in was reset in Album Haven",
        "Two-step sign-in was removed from your account by {detail}. Your password alone signs you in until you set it up again.",
        "reset your password from the sign-in page now.",
    ),
    SecurityNoticeKind.RECOVERY_CODE_USED: (
        "A recovery code was used in Album Haven", "One of your recovery codes was used on this device: {detail}.",
        "change your password, then replace the authenticator app and the recovery codes in My account.",
    ),
}


def compose_security_notice(
    *, username: str, recipient: str, notice: SecurityNotice, config: Mapping[str, Any]
) -> EmailMessage:
    """Says what happened, when and what to do. It never holds a code, a sign-in link or an address."""

    subject, sentence, advice = _SECURITY_NOTICES[notice.kind]
    happened = sentence.format(detail=notice.detail)
    moment = notice.happened_at.astimezone(timezone.utc)
    when = f"{moment:%B} {moment.day}, {moment:%Y at %H:%M} UTC"
    lines = [f"Hello {username},", happened, f"Time: {when}.",
             "If you expected this, there is nothing to do.", f"If you did not, {advice}"]
    return _multipart_message(
        subject=subject,
        username=username,
        recipient=recipient,
        text="\n\n".join(lines) + "\n",
        html="".join(f"<p>{escape(line)}</p>" for line in lines),
        config=config,
    )


def _has_refusals(send_result: Any) -> bool:
    refusals = send_result[0] if isinstance(send_result, tuple) else send_result
    return isinstance(refusals, Mapping) and bool(refusals)


async def _cleanup_failed_smtp(smtp: Any, command_timeout: int) -> None:
    try:
        await smtp.quit(timeout=command_timeout)
    except Exception:
        pass
    finally:
        smtp.close()


def _failure_result(exc: Exception, *, send_started: bool) -> DeliveryResult:
    if isinstance(exc, (SMTPRecipientRefused, SMTPRecipientsRefused)):
        return DeliveryResult(delivered=False, reason="refused")
    if isinstance(exc, ConnectionRefusedError):
        return DeliveryResult(delivered=False, reason="failed")
    if isinstance(exc, TimeoutError):
        reason = "unknown" if send_started else "timeout"
        return DeliveryResult(delivered=False, reason=reason)
    if send_started and isinstance(exc, (SMTPServerDisconnected, ConnectionResetError)):
        # send_message hides its DATA phase; a lost reply cannot prove rejection.
        return DeliveryResult(delivered=False, reason="unknown")
    return DeliveryResult(delivered=False, reason="failed")


async def send_auth_email(
    message: EmailMessage,
    *,
    config: Mapping[str, Any],
    smtp_factory: Callable[..., Any] = SMTP,
) -> DeliveryResult:
    """Submit one authentication email through a validated SMTP configuration."""

    security = str(config["security"])
    host = str(config["host"])
    if security not in {"tls", "starttls", "plaintext"} or (
        security == "plaintext"
        and host.casefold() not in {"localhost", "127.0.0.1", "::1"}
    ):
        return DeliveryResult(delivered=False, reason="invalid_config")

    command_timeout = config["command_timeout_seconds"]
    smtp_kwargs: dict[str, Any] = {
        "hostname": host,
        "port": config["port"],
        "use_tls": security == "tls",
        "timeout": config["connect_timeout_seconds"],
    }
    if security in {"tls", "starttls"}:
        smtp_kwargs["tls_context"] = ssl.create_default_context()
    if security in {"starttls", "plaintext"}:
        smtp_kwargs["start_tls"] = False

    try:
        smtp = smtp_factory(**smtp_kwargs)
    except Exception as exc:
        return _failure_result(exc, send_started=False)

    send_started = False
    try:
        await smtp.connect()
        if security == "starttls":
            await smtp.starttls(timeout=command_timeout)
        if config.get("username") is not None:
            await smtp.login(
                config["username"], config["password"], timeout=command_timeout
            )
        send_started = True
        send_result = await smtp.send_message(message, timeout=command_timeout)
    except asyncio.CancelledError:
        await _cleanup_failed_smtp(smtp, command_timeout)
        raise
    except Exception as exc:
        await _cleanup_failed_smtp(smtp, command_timeout)
        return _failure_result(exc, send_started=send_started)

    try:
        await smtp.quit(timeout=command_timeout)
    except asyncio.CancelledError:
        smtp.close()
        raise
    except Exception:
        smtp.close()

    if _has_refusals(send_result):
        return DeliveryResult(delivered=False, reason="refused")
    return DeliveryResult(delivered=True, reason="delivered")
