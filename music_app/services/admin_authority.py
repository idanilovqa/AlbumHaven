"""Shared administrator authority for the existing managed-account services."""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.auth_sessions_postgres import administrator_sql
from music_app.services.capabilities import CAPABILITY_ACTIONS, ROLE_PRESETS, effective_capability_keys
from music_app.services.current_actor import CapabilityGrant, CurrentActor

# Fixed SQL aliases, never request input. Callers check active actor state and
# acquire account locks before evaluating this predicate for a mutation.
# Named Owner is deliberately not an alternative to capability.admin.
ADMIN_LIBRARY_AUTHORITY_SQL = """
(
  exists (
    select 1 from app.bootstrap_owners bootstrap_authority
    where bootstrap_authority.account_id = actor.id
      and bootstrap_authority.owner_key = 'local-bootstrap-owner'
      and locked_library.owner_account_id = actor.id
  )
  or (
    exists (
      select 1 from library.library_memberships admin_membership
      where admin_membership.account_id = actor.id
        and admin_membership.library_id = locked_library.id
    )
    and exists (
      select 1 from app.capabilities admin_grant
      where admin_grant.account_id = actor.id
        and admin_grant.capability_key = 'capability.admin'
        and admin_grant.revoked_at is null
        and ((admin_grant.scope_kind = 'library' and admin_grant.scope_id = locked_library.id)
          or (admin_grant.scope_kind = 'global' and admin_grant.scope_id is null))
    )
  )
)
"""

# Only the owner changes the owner's or an administrator's account; an administrator can still change their own.
ADMIN_TARGET_PROTECTION_SQL = f"""
(
  target.id = actor.id
  or not {administrator_sql("target.id")}
  or exists (select 1 from app.bootstrap_owners protected_actor
             where protected_actor.account_id = actor.id
               and protected_actor.owner_key = 'local-bootstrap-owner')
)
"""


class GrantBeyondOwnAccess(PermissionError):
    """An administrator tried to hand out a permission they do not hold."""


def refuse_grants_beyond_own_access(connection, *, actor_account_id: int, library_id: int,
                                    added_keys: Iterable[str]) -> None:
    """An administrator can hand out plain listening and what they hold in this library, so a delegated one can
    neither raise their own access nor get it through another account. The bootstrap owner holds everything."""
    added = set(added_keys)
    if not added:
        return
    rows = connection.execute(
        """
        select exists (select 1 from app.bootstrap_owners
                       where account_id = %s and owner_key = 'local-bootstrap-owner') as holds_everything,
               coalesce((select array_agg(capability_key) from app.capabilities
                         where account_id = %s and revoked_at is null
                           and ((scope_kind = 'library' and scope_id = %s)
                             or (scope_kind = 'global' and scope_id is null))), array[]::text[]) as capability_keys
        """, (actor_account_id, actor_account_id, library_id),
    ).fetchall()
    if len(rows) != 1 or not isinstance(rows[0], Mapping):
        raise RuntimeError("Administrator access could not be read.")
    if rows[0]["holds_everything"] is True:
        return
    held = set(effective_capability_keys(ROLE_PRESETS["listener"] | set(rows[0]["capability_keys"])))
    # A stored key may also be one single action that a held capability includes.
    held.update(*(actions for name, actions in CAPABILITY_ACTIONS.items() if f"capability.{name}" in held))
    if added - held:
        raise GrantBeyondOwnAccess("An administrator can only give permissions they have.")


def is_library_administrator(actor: CurrentActor, library_id: int) -> bool:
    if not actor.is_authenticated or not any(
        relationship.library_id == library_id for relationship in actor.library_relationships
    ):
        return False
    return actor.is_bootstrap_owner or any(
        isinstance(grant, CapabilityGrant) and grant.capability_key == "capability.admin"
        and ((grant.scope_kind == "library" and grant.scope_id == library_id)
             or (grant.scope_kind == "global" and grant.scope_id is None))
        for grant in actor.capability_grants
    )


def lock_admin_accounts(connection, actor_account_id: int, target_account_id: int) -> None:
    # Complete any wait before starting the statement that checks live grants.
    # All managed-account capability writes use these same ordered row locks.
    connection.execute(
        """
        with locked_accounts as (
          select id from app.accounts where id in (%s, %s) order by id for update
        ) select id from locked_accounts
        """, (actor_account_id, target_account_id),
    ).fetchall()
