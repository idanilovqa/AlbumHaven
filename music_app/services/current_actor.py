"""Domain types for one request-scoped authenticated actor."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum


class ActorState(str, Enum):
    ANONYMOUS = "anonymous"
    ACTIVE = "active"
    INACTIVE = "inactive"


@dataclass(frozen=True, slots=True)
class LibraryRelationship:
    library_id: int
    membership_role: str
    is_primary_owner: bool


@dataclass(frozen=True, slots=True)
class CapabilityGrant:
    capability_key: str
    scope_kind: str
    scope_id: int | None


@dataclass(frozen=True, slots=True)
class CurrentActor:
    state: ActorState
    account_id: int | None = None
    session_id: int | None = None
    username_display: str | None = None
    display_name: str | None = None
    authenticated_at: datetime | None = None
    session_expires_at: datetime | None = None
    is_bootstrap_owner: bool = False
    current_library_id: int | None = None
    library_relationships: tuple[LibraryRelationship, ...] = ()
    capability_grants: tuple[CapabilityGrant, ...] = ()
    # From when this account needs a second step it does not have yet. None for everyone else.
    second_step_due_at: datetime | None = None

    @property
    def must_add_second_step(self) -> bool:
        return self.second_step_due_at is not None and self.second_step_due_at <= datetime.now(timezone.utc)

    @property
    def is_authenticated(self) -> bool:
        return self.state is ActorState.ACTIVE

    @classmethod
    def anonymous(cls) -> CurrentActor:
        return cls(state=ActorState.ANONYMOUS)
