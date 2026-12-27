"""Passkeys: a fingerprint, face or PIN on the person's own device signs in, or confirms it is them."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import ipaddress
import secrets
from typing import Any
from urllib.parse import urlsplit

import webauthn
from webauthn.helpers import base64url_to_bytes
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria, AuthenticatorTransport, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
    UserVerificationRequirement,
)

from music_app.services.auth_audit_postgres import (
    CredentialAuditReason, LoginAuditReason, SecurityAuditCategory, SecurityAuditOutcome,
)
from music_app.services.auth_sessions_postgres import IssuedBrowserSession
from music_app.services.authenticator_codes import APP_NAME
from music_app.services.sign_in_devices import device_label
from music_app.services.two_step_sign_in_postgres import (
    AccountSecondSteps, FactorChange, move_trusted_device, second_step_is_on,
)

NAME_LENGTH = 60
_MOST_PASSKEYS = 20
_CHALLENGE_STAYS_OPEN = timedelta(minutes=5)
# Where the device says it keeps the passkey. Anything else is named after the device.
_KEPT_BY = {
    "08987058-cadc-4b81-b6e1-30de50dcbe96": "Windows Hello",
    "9ddd1817-af5a-4672-a2b9-3e3dd95000a9": "Windows Hello",
    "6028b017-b1d4-4c02-b4b3-afcdafc96bb2": "Windows Hello",
    "ea9b8d66-4d01-1d21-3ce4-b6b48cb575d4": "Google Password Manager",
    "fbfc3007-154e-4ecc-8c0b-6e020557d7bd": "Apple Passwords",
}


@dataclass(frozen=True, slots=True)
class PasskeySite:
    """The address a passkey belongs to. Browsers use it nowhere else."""

    host: str
    origin: str
    # The Android apps that open this site, as Android names an app in a passkey's answer.
    app_origins: tuple[str, ...] = ()

    @property
    def origins(self) -> list[str]:
        return [self.origin, *self.app_origins]


@dataclass(frozen=True, slots=True)
class PasskeySignIn:
    username: str
    session: IssuedBrowserSession


class TooManyPasskeys(ValueError):
    """The account already holds as many passkeys as it may."""


def passkey_site(address: str, app_origins: tuple[str, ...] = ()) -> PasskeySite | None:
    """None for an IP address: browsers make passkeys only for a host name."""
    parts = urlsplit(address)
    host = parts.hostname or ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return PasskeySite(host, f"{parts.scheme}://{parts.netloc}", app_origins) if host else None
    return None


class PostgresPasskeyService(AccountSecondSteps):
    def begin_adding(self, *, account_id: int, session_id: int, username: str, site: PasskeySite) -> str:
        """What the browser needs to make a passkey, as JSON."""
        with self._operation() as connection:
            now = self._confirmed(connection, account_id, session_id)
            held = self._descriptors(connection, account_id)
            if len(held) >= _MOST_PASSKEYS:
                raise TooManyPasskeys(f"An account can have {_MOST_PASSKEYS} passkeys. Remove one first.")
            return webauthn.options_to_json(webauthn.generate_registration_options(
                rp_id=site.host, rp_name=APP_NAME, user_name=username,
                user_id=self._box.digest("passkey-user", owner=str(account_id)),
                challenge=self._new_challenge(connection, session_id, now),
                authenticator_selection=AuthenticatorSelectionCriteria(
                    resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.REQUIRED),
                exclude_credentials=held))

    def finish_adding(
        self, *, account_id: int, session_id: int, credential: object, site: PasskeySite, user_agent: str | None,
        request_ref: str,
    ) -> FactorChange | None:
        """None when the browser's answer does not fit the question it was asked. Beginning asked the person to confirm
        it is them."""
        with self._operation() as connection:
            now = self._confirmed(connection, account_id, session_id, recently=False)
            challenge = self._take_challenge(connection, session_id, now)
            made = None if challenge is None else _checked(
                webauthn.verify_registration_response, credential=credential, expected_challenge=challenge,
                expected_rp_id=site.host, expected_origin=site.origins, require_user_verification=True)
            if made is None:
                return None
            first = not second_step_is_on(connection, account_id)
            added = connection.execute(
                """
                insert into app.auth_passkeys
                  (account_id, credential_id, public_key, sign_count, transports, name, created_at)
                values (%s, %s, %s, %s, %s, %s, %s)
                on conflict (credential_id) do nothing returning id
                """,
                (account_id, made.credential_id, made.credential_public_key, made.sign_count, _transports(credential),
                 _KEPT_BY.get(made.aaguid) or device_label(user_agent), now)).fetchall()
            if not added:
                return None
            return self._changed_by_adding(connection, account_id, session_id, user_agent, request_ref, now, first=first)

    def rename(self, *, account_id: int, session_id: int, passkey_id: int, name: str) -> None:
        with self._operation() as connection:
            self._confirmed(connection, account_id, session_id)
            connection.execute(
                "update app.auth_passkeys set name = %s where id = %s and account_id = %s", (name, passkey_id, account_id))

    def remove(self, *, account_id: int, session_id: int, passkey_id: int, user_agent: str | None,
               request_ref: str) -> FactorChange | None:
        """None when the account has no such passkey, such as one just removed on another device."""
        with self._operation() as connection:
            now = self._confirmed(connection, account_id, session_id)
            removed = connection.execute(
                "delete from app.auth_passkeys where id = %s and account_id = %s returning id", (passkey_id, account_id),
            ).fetchall()
            return self._changed_by_removal(
                connection, account_id, session_id, user_agent, request_ref, now) if removed else None

    def begin_confirming(self, *, account_id: int, session_id: int, site: PasskeySite) -> str:
        with self._operation() as connection:
            now = self._confirmed(connection, account_id, session_id, recently=False)
            return webauthn.options_to_json(webauthn.generate_authentication_options(
                rp_id=site.host, challenge=self._new_challenge(connection, session_id, now),
                allow_credentials=self._descriptors(connection, account_id),
                user_verification=UserVerificationRequirement.REQUIRED))

    def confirm(self, *, account_id: int, session_id: int, credential: object, site: PasskeySite, request_ref: str) -> bool:
        """"Confirm it's you" with a passkey in place of the password and a code."""
        with self._operation() as connection:
            now = self._confirmed(connection, account_id, session_id, recently=False)
            challenge = self._take_challenge(connection, session_id, now)
            accepted = challenge is not None and self._use(connection, account_id, credential, challenge, site, now)
            if accepted:
                connection.execute(
                    "update app.account_sessions set authenticated_at = %s, last_seen_at = %s where id = %s",
                    (now, now, session_id))
            outcome, reason = (
                (SecurityAuditOutcome.SUCCESS, CredentialAuditReason.IDENTITY_CONFIRMED) if accepted
                else (SecurityAuditOutcome.INVALID, CredentialAuditReason.IDENTITY_CONFIRMATION_INVALID))
            self._audit.append_in_transaction(
                connection, category=SecurityAuditCategory.CREDENTIAL, outcome=outcome, reason=reason,
                actor_account_id=account_id, target_account_id=account_id, request_ref=request_ref, occurred_at=now,
                metadata=None)
            return accepted

    def sign_in(
        self, credential: object, *, challenge: bytes, site: PasskeySite, known_device: Callable[[str], bool],
        trusted_device: object, user_agent: str | None, request_ref: str, source_class: str | None = None,
    ) -> PasskeySignIn | None:
        """The passkey names the account and signs it in alone: the device checked the person already. The caller has used
        up the `challenge`. A password lockout does not stop it, since there is nothing to guess."""
        credential_id = _credential_id(credential)
        if credential_id is None:
            return None
        with self._operation() as connection:
            owner = connection.execute(
                "select account_id from app.auth_passkeys where credential_id = %s", (credential_id,)).fetchall()
            person = self._lock_person(connection, owner[0]["account_id"]) if owner else None
            if person is None:
                return None
            account_id, username, now = owner[0]["account_id"], person["username_normalized"], self._clock()
            if not self._use(connection, account_id, credential, challenge, site, now):
                self._record_sign_in(
                    connection, account_id, SecurityAuditOutcome.INVALID, LoginAuditReason.PASSKEY_MISMATCH, request_ref,
                    source_class, now)
                return None
            session = self._start_session(
                connection, account_id, LoginAuditReason.PASSKEY_VERIFIED, known=known_device(username),
                user_agent=user_agent, request_ref=request_ref, source_class=source_class, now=now)
            move_trusted_device(
                connection, account_id=account_id, trusted_device=trusted_device, session_id=session.session_id)
            return PasskeySignIn(username, session)

    def _use(self, connection, account_id: int, credential: object, challenge: bytes, site: PasskeySite,
             now: datetime) -> bool:
        rows = connection.execute(
            """
            select id, public_key, sign_count from app.auth_passkeys
            where credential_id = %s and account_id = %s for update
            """, (_credential_id(credential), account_id)).fetchall()
        used = _checked(
            webauthn.verify_authentication_response, credential=credential, expected_challenge=challenge,
            expected_rp_id=site.host, expected_origin=site.origins, credential_public_key=bytes(rows[0]["public_key"]),
            credential_current_sign_count=rows[0]["sign_count"], require_user_verification=True) if rows else None
        if used is None:
            return False
        connection.execute(
            "update app.auth_passkeys set sign_count = %s, last_used_at = %s where id = %s",
            (used.new_sign_count, now, rows[0]["id"]))
        return True

    def _descriptors(self, connection, account_id: int) -> list[PublicKeyCredentialDescriptor]:
        rows = connection.execute(
            "select credential_id, transports from app.auth_passkeys where account_id = %s order by id", (account_id,),
        ).fetchall()
        return [PublicKeyCredentialDescriptor(
            id=bytes(row["credential_id"]), transports=[AuthenticatorTransport(way) for way in row["transports"]] or None)
            for row in rows]

    @staticmethod
    def _new_challenge(connection, session_id: int, now: datetime) -> bytes:
        """One open question for each session; asking again replaces it."""
        challenge = secrets.token_bytes(32)
        connection.execute(
            """
            insert into app.auth_passkey_challenges (session_id, challenge, expires_at) values (%s, %s, %s)
            on conflict (session_id) do update set challenge = excluded.challenge, expires_at = excluded.expires_at
            """, (session_id, challenge, now + _CHALLENGE_STAYS_OPEN))
        return challenge

    @staticmethod
    def _take_challenge(connection, session_id: int, now: datetime) -> bytes | None:
        """An answer uses the question up, right or wrong."""
        rows = connection.execute(
            "delete from app.auth_passkey_challenges where session_id = %s returning challenge, expires_at", (session_id,),
        ).fetchall()
        return bytes(rows[0]["challenge"]) if rows and rows[0]["expires_at"] > now else None


def _checked(check: Callable[..., Any], **answer: Any) -> Any:
    """What the browser sent is untrusted and can be malformed in any way, so every failure is a refusal."""
    try:
        return check(**answer)
    except Exception:
        return None


def _credential_id(credential: object) -> bytes | None:
    raw_id = credential.get("rawId") if isinstance(credential, Mapping) else None
    try:
        return base64url_to_bytes(raw_id) if isinstance(raw_id, str) and raw_id else None
    except ValueError:
        return None


def _transports(credential: Mapping[str, Any]) -> list[str]:
    known = {way.value for way in AuthenticatorTransport}
    named = credential["response"].get("transports")
    return sorted({item for item in named if isinstance(item, str)} & known) if isinstance(named, list) else []
