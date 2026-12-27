"""Request-scoped actor resolution from durable session and policy state."""

from __future__ import annotations

from music_app.services.postgres_connections import pooled_connection as _connect

from collections.abc import Callable, Mapping
from time import perf_counter
from typing import Any

from music_app.services import playback_timing
from music_app.services.auth_sessions_postgres import (
    PostgresAuthSessionService,
    ResolvedBrowserSession,
    second_step_sql,
)
from music_app.services.current_actor import (
    ActorState,
    CapabilityGrant,
    CurrentActor,
    LibraryRelationship,
)



_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"


class PostgresCurrentActorResolver:
    """Resolve one safe actor snapshot after the session authority succeeds."""

    def __init__(
        self,
        config: Mapping[str, object] | None,
        *,
        session_service: Any | None = None,
        connect: Callable[[str], Any] | None = None,
    ) -> None:
        payload = config if isinstance(config, Mapping) else {}
        self._database_url = str(payload.get(_DATABASE_URL_KEY) or "").strip()
        if not self._database_url:
            raise RuntimeError(
                "ALBUM_HAVEN_APP_DATABASE_URL is required for actor resolution."
            )
        self._sessions = (
            session_service
            if session_service is not None
            else PostgresAuthSessionService(payload)
        )
        self._connect = connect or _connect
        self._offers_second_step = bool(payload.get("ALBUM_HAVEN_SECRETS_KEY"))

    def resolve(self, raw_session_token: object) -> CurrentActor:
        started_at = perf_counter()
        with self._connect(self._database_url) as connection:
            # The pool's wait, or a new connection when it has none to lend.
            started_at = playback_timing.mark_step("refresh_checkout_ms", started_at)
            transaction = getattr(connection, "transaction", None)
            if not callable(transaction):
                raise RuntimeError("Current actor resolution requires transaction support.")
            with transaction():
                session = self._sessions.resolve_session(
                    raw_session_token,
                    connection=connection,
                )
            # The session read and, when its activity is stamped, the row lock, update and commit.
            started_at = playback_timing.mark_step("refresh_session_ms", started_at)
            if session is None:
                return CurrentActor.anonymous()
            if not isinstance(session, ResolvedBrowserSession):
                raise RuntimeError("Current actor session context is invalid.")
            actor = self._actor(
                connection, session.account_id, session.session_id, session.authenticated_at, session.idle_expires_at,
            )
            playback_timing.mark_step("refresh_actor_ms", started_at)
        if actor is None:
            raise RuntimeError("Current actor context is invalid.")
        return actor

    def resolve_account(self, account_id: int) -> CurrentActor:
        """The actor a cookie-less link names: that account's current standing, without a session."""
        with self._connect(self._database_url) as connection:
            actor = self._actor(connection, account_id)
        return actor or CurrentActor.anonymous()

    def _actor(
        self, connection, expected_account_id, session_id=None, authenticated_at=None, session_expires_at=None,
    ) -> CurrentActor | None:
        rows = connection.execute(
            f"""
            select app.accounts.id as account_id,
                   app.accounts.username_display,
                   app.accounts.display_name,
                   app.accounts.is_active,
                   app.accounts.disabled_at,
                   exists (
                     select 1
                     from app.bootstrap_owners
                     where app.bootstrap_owners.account_id = app.accounts.id
                       and app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                   ) as is_bootstrap_owner,
                   (
                     select library.libraries.id
                     from app.bootstrap_owners as runtime_owner
                     join library.libraries
                       on library.libraries.owner_account_id = runtime_owner.account_id
                     where runtime_owner.owner_key = 'local-bootstrap-owner'
                       and library.libraries.library_kind = 'local'
                     order by library.libraries.id
                     limit 1
                   ) as current_library_id,
                   coalesce((
                     select jsonb_agg(
                       jsonb_build_object(
                         'library_id', library.library_memberships.library_id,
                         'membership_role', library.library_memberships.membership_role,
                         'is_primary_owner',
                           library.libraries.owner_account_id = app.accounts.id
                       ) order by library.library_memberships.library_id
                     )
                     from library.library_memberships
                     join library.libraries
                       on library.libraries.id =
                          library.library_memberships.library_id
                     where library.library_memberships.account_id = app.accounts.id
                   ), '[]'::jsonb) as library_relationships,
                   coalesce((
                     select jsonb_agg(
                       jsonb_build_object(
                         'capability_key', app.capabilities.capability_key,
                         'scope_kind', app.capabilities.scope_kind,
                         'scope_id', app.capabilities.scope_id
                       ) order by app.capabilities.capability_key,
                                  app.capabilities.scope_kind,
                                  app.capabilities.scope_id nulls first
                     )
                     from app.capabilities
                     where app.capabilities.account_id = app.accounts.id
                       and app.capabilities.revoked_at is null
                   ), '[]'::jsonb) as capability_grants,
                   (
                     select administrators_need_second_step_from from app.sign_in_policy
                     where not {second_step_sql("app.accounts.id")}
                   ) as second_step_due_at
            from app.accounts
            where app.accounts.id = %s
            """,
            (expected_account_id,),
        ).fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise RuntimeError("Current actor context is invalid.")
        payload = _mapping(rows[0])
        account_id = _positive_integer(payload.get("account_id"), "account id")
        if account_id != expected_account_id:
            raise RuntimeError("Current actor context is invalid.")
        if payload.get("is_active") is not True or payload.get("disabled_at") is not None:
            return CurrentActor(
                state=ActorState.INACTIVE,
                account_id=account_id,
                session_id=session_id,
                username_display=_required_text(
                    payload.get("username_display"), "username"
                ),
                display_name=_required_text(payload.get("display_name"), "display name"),
                authenticated_at=authenticated_at,
            )
        relationships = _library_relationships(payload.get("library_relationships"))
        current_library_id = _positive_integer(
            payload.get("current_library_id"), "current library id"
        )
        if not any(
            item.library_id == current_library_id for item in relationships
        ):
            if payload.get("is_bootstrap_owner") is True:
                raise RuntimeError("Current actor current library context is invalid.")
            current_library_id = None
        is_bootstrap_owner = payload.get("is_bootstrap_owner") is True
        grants = _capability_grants(payload.get("capability_grants"))
        is_administrator = is_bootstrap_owner or any(grant.capability_key == "capability.admin" for grant in grants)
        return CurrentActor(
            state=ActorState.ACTIVE,
            account_id=account_id,
            session_id=session_id,
            username_display=_required_text(payload.get("username_display"), "username"),
            display_name=_required_text(payload.get("display_name"), "display name"),
            authenticated_at=authenticated_at,
            session_expires_at=session_expires_at,
            is_bootstrap_owner=is_bootstrap_owner,
            current_library_id=current_library_id,
            library_relationships=relationships,
            capability_grants=grants,
            second_step_due_at=(
                payload.get("second_step_due_at") if is_administrator and self._offers_second_step else None),
        )


def _library_relationships(value: object) -> tuple[LibraryRelationship, ...]:
    if not isinstance(value, list):
        raise RuntimeError("Current actor library context is invalid.")
    relationships = []
    for item in value:
        row = _mapping(item)
        primary = row.get("is_primary_owner")
        if not isinstance(primary, bool):
            raise RuntimeError("Current actor library context is invalid.")
        relationships.append(
            LibraryRelationship(
                library_id=_positive_integer(row.get("library_id"), "library id"),
                membership_role=_required_text(row.get("membership_role"), "role"),
                is_primary_owner=primary,
            )
        )
    return tuple(sorted(relationships, key=lambda item: item.library_id))


def _capability_grants(value: object) -> tuple[CapabilityGrant, ...]:
    if not isinstance(value, list):
        raise RuntimeError("Current actor capability context is invalid.")
    grants = []
    for item in value:
        row = _mapping(item)
        scope_value = row.get("scope_id")
        grants.append(
            CapabilityGrant(
                capability_key=_required_text(
                    row.get("capability_key"), "capability key"
                ),
                scope_kind=_required_text(row.get("scope_kind"), "scope kind"),
                scope_id=(
                    None
                    if scope_value is None
                    else _positive_integer(scope_value, "scope id")
                ),
            )
        )
    return tuple(
        sorted(
            grants,
            key=lambda item: (
                item.capability_key,
                item.scope_kind,
                item.scope_id is not None,
                item.scope_id or 0,
            ),
        )
    )


def _mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise RuntimeError("Current actor context is invalid.")
    return value


def _positive_integer(value: object, field: str) -> int:
    if isinstance(value, bool):
        raise RuntimeError(f"Current actor {field} is invalid.")
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise RuntimeError(f"Current actor {field} is invalid.") from None
    if parsed < 1:
        raise RuntimeError(f"Current actor {field} is invalid.")
    return parsed


def _required_text(value: object, field: str) -> str:
    text = str(value or "").strip()
    if not text or "\r" in text or "\n" in text:
        raise RuntimeError(f"Current actor {field} is invalid.")
    return text
