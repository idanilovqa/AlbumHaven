"""Administrator-owned managed-account creation coordinator."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import unicodedata

from music_app.services.auth_config import normalize_email_address
from music_app.services.auth_invitation_models import (
    InvitationDelivery,
    validated_issued_invitation_token,
)
from music_app.services.auth_tokens import issue_opaque_token, normalize_login_identifier
from music_app.services.current_actor import CurrentActor


from music_app.services.admin_authority import is_library_administrator
from music_app.services.capability_assignments import ASSIGNABLE_CAPABILITY_KEYS, LEGACY_CAPABILITY_KEYS, build_assignment, refuse_preset_only_grants

# Retained public catalogue for the existing 18-switch legacy form.
MANAGED_CAPABILITY_KEYS = LEGACY_CAPABILITY_KEYS


@dataclass(frozen=True, slots=True)
class CreatedAccount:
    account_id: int
    invitation_delivery: InvitationDelivery | None


class AdminAccountCreationService:
    def __init__(
        self,
        *,
        repository,
        invitation_token_seconds: int,
        token_issuer=issue_opaque_token,
        clock=None,
    ) -> None:
        self._repository = repository
        self._invitation_token_seconds = invitation_token_seconds
        self._token_issuer = token_issuer
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def create_account(
        self,
        *,
        actor: CurrentActor,
        username: object,
        contact_email: object,
        capability_keys: Iterable[object],
        send_invitation: object,
        request_ref: str,
        role_keys: object = None,
    ) -> CreatedAccount:
        library_id = _authorized_library(actor)
        username_display, username_normalized = _username(username)
        email_display, email_normalized = _email(contact_email)
        assignment = (build_assignment(role_keys, capability_keys)
                      if role_keys is not None else None)
        capabilities = assignment.effective_keys if assignment else _capabilities(capability_keys)
        if not isinstance(send_invitation, bool):
            raise ValueError("Managed account invitation choice is invalid.")
        invitation = (
            validated_issued_invitation_token(self._token_issuer)
            if send_invitation
            else None
        )
        now = self._clock().astimezone(timezone.utc)
        result = self._repository.create_account(
            actor_account_id=actor.account_id,
            actor_session_id=actor.session_id,
            library_id=library_id,
            username_display=username_display,
            username_normalized=username_normalized,
            contact_email=email_display,
            contact_email_normalized=email_normalized,
            capability_keys=capabilities,
            invitation=invitation,
            invitation_expires_at=(
                now + timedelta(seconds=self._invitation_token_seconds)
                if invitation is not None
                else None
            ),
            created_at=now,
            request_ref=request_ref,
            **({"assignment": assignment} if assignment is not None else {}),
        )
        if not isinstance(result, CreatedAccount):
            raise RuntimeError("Managed account persistence failed.")
        return result


def _authorized_library(actor: object) -> int:
    if (
        not isinstance(actor, CurrentActor)
        or not actor.is_authenticated
        or actor.account_id is None
        or isinstance(actor.session_id, bool)
        or not isinstance(actor.session_id, int)
        or actor.session_id < 1
        or actor.current_library_id is None
        or not any(
            item.library_id == actor.current_library_id
            for item in actor.library_relationships
        )
    ):
        raise PermissionError("Administrator account creation is not permitted.")
    if not is_library_administrator(actor, actor.current_library_id):
        raise PermissionError("Administrator account creation is not permitted.")
    return actor.current_library_id


def _username(value: object) -> tuple[str, str]:
    if not isinstance(value, str):
        raise ValueError("Managed account username is invalid.")
    display = unicodedata.normalize("NFC", value.strip())
    try:
        normalized = normalize_login_identifier(display)
    except ValueError:
        raise ValueError("Managed account username is invalid.") from None
    return display, normalized


def _email(value: object) -> tuple[str, str]:
    if not isinstance(value, str):
        raise ValueError("Managed account contact email is invalid.")
    display = unicodedata.normalize("NFC", value.strip())
    try:
        normalized = normalize_email_address(display, "contact email")
    except ValueError:
        raise ValueError("Managed account contact email is invalid.") from None
    return display, normalized


def _capabilities(values: Iterable[object], *, role_keys: tuple[str, ...] = ()) -> tuple[str, ...]:
    """The capability keys, valid and sorted. ``role_keys`` are the roles chosen with them: a capability that comes
    only with a role is refused without it, and held with it."""
    try:
        received = tuple(values)
    except TypeError:
        raise ValueError("Managed account capabilities are invalid.") from None
    if (
        not received
        or any(not isinstance(item, str) for item in received)
        or len(set(received)) != len(received)
        or any(item not in ASSIGNABLE_CAPABILITY_KEYS for item in received)
    ):
        raise ValueError("Managed account capabilities are invalid.")
    refuse_preset_only_grants(role_keys, received)
    return tuple(sorted(received))
