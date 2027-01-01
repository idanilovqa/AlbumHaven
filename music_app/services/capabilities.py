"""User-facing capabilities and reusable presets over existing action authority.

Presets are assignment conveniences, not roles trusted from a request/session.
Persist their returned keys through the existing app.capabilities repository.
Unmapped actions retain their existing explicit-grant policy; adding a route does
not silently add it to an ordinary user's preset.
"""

from __future__ import annotations

from collections.abc import Iterable
from types import MappingProxyType


CAPABILITY_ACTIONS = MappingProxyType({
    "view": frozenset({
        # Everyone who sees the library prepares edits for MusicBrainz, each under their own account there.
        "library.musicbrainz_contributions.manage",
        "app.shell.read", "app.bootstrap.read", "app.status.read",
        "library.browse.read", "library.artwork.read",
        "library.virtual_discography.read", "library.virtual_discography.create",
    }),
    "play": frozenset({
        "library.media.read", "integration.lastfm.now_playing",
        "integration.lastfm.scrobble", "integration.lastfm.complete",
        "playback.session.complete.replay",
    }),
    "edit": frozenset({"library.files.edit_tags"}),
    "change_covers": frozenset({
        "library.covers.remote.read", "library.covers.lookup",
        "library.covers.lookup.cancel", "library.covers.fetch",
        "library.covers.fetch.cancel", "library.covers.write",
        "library.covers.upload", "library.covers.link",
        "library.covers.tasks.read", "library.covers.tasks.manage",
    }),
    "delete": frozenset({"library.inventory.manage", "library.covers.delete"}),
    "admin": frozenset({
        "accounts.read", "accounts.create", "accounts.manage",
        "accounts.membership.manage", "accounts.capabilities.manage",
        "accounts.sessions.revoke", "accounts.welcome.send",
        "accounts.password_reset.send", "accounts.invitation.copy",
        "accounts.invitation.send", "accounts.reauthenticate",
    }),
    "create_loop": frozenset({"library.loops.create"}),
    "practice": frozenset({
        "library.loops.read", "library.loops.media.read", "library.loops.preview",
    }),
    "repair": frozenset({
        "library.problems.read", "library.files.repair",
        "library.rules.read", "library.rules.manage", "library.versions.manage",
        "library.logs.read", "library.logs.export",
    }),
    "move": frozenset({"library.files.move", "library.albums.move"}),
})
CAPABILITY_KEYS = frozenset(f"capability.{key}" for key in CAPABILITY_ACTIONS)
UNAVAILABLE_CAPABILITIES = MappingProxyType({})
# Actions refused to everyone, owners included, though their capability is available: the older album move tool
# (Move to Library or Hoard) is not complete.
UNAVAILABLE_ACTIONS = MappingProxyType({
    "library.albums.move": "Not implemented. Moving music is unavailable.",
})
# Capabilities that come only with a role preset, each with what its switch says: no member is given one by a
# grant of its own, so a save that sets one outside its role is refused (capability_assignments).
PRESET_ONLY_CAPABILITIES = MappingProxyType({
    "capability.move": ("owner", "Move music comes with the Owner role only.", "Comes with the Owner role only."),
})
# Stored pre-merge Rules grants still work; new assignments use one canonical key.
CAPABILITY_ALIASES = MappingProxyType({"capability.rules": "capability.repair"})
# Complete prerequisites, shared by assignment expansion and durable-grant lookup.
CAPABILITY_PREREQUISITES = MappingProxyType({
    key: frozenset({"capability.view", "capability.play"} if key in {
        "capability.edit", "capability.delete",
    } else {"capability.view"})
    for key in CAPABILITY_KEYS - {"capability.view", "capability.admin"}
})


def normalize_capability_keys(keys: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({CAPABILITY_ALIASES.get(key, key) for key in keys}))


def effective_capability_keys(keys: Iterable[str]) -> tuple[str, ...]:
    """Expand coarse prerequisites without changing recorded explicit choices."""
    explicit = normalize_capability_keys(keys)
    return tuple(sorted(set(explicit).union(
        *(CAPABILITY_PREREQUISITES.get(key, ()) for key in explicit)
    )))

# Owner includes every existing library feature, but account administration is
# separately assignable. These finite extras await a more granular user-facing
# mapping; they must not accidentally become part of Listener or Musician.
_OWNER_ADDITIONAL_ACTIONS = frozenset({
    "catalogue.enrichment.request", "library.metadata_matches.review",
    "integration.settings.read", "integration.foobar.read", "integration.foobar.manage",
    "integration.lastfm.manage", "integration.lastfm.scrobbles.submit", "integration.lastfm.history.import",
    "integration.local_playlists.analyze", "integration.local_playlists.import",
    "library.discovery.read", "library.discovery.lookup",
    "library.discovery.preferences.manage", "library.opinions.read",
    "library.resources.read", "library.files.open_location",
    "library.filesystem.browse", "library.logs.read", "library.logs.export",
    "library.loops.delete", "library.loops.reorder", "library.notes.manage",
    "library.playlists.create", "library.playlists.manage",
    "library.playlists.items.manage", "library.playlists.cover.manage",
    "library.playlists.settings.manage", "library.playlists.access.manage",
    "library.album_tops.create", "library.album_tops.manage", "library.album_tops.items.manage",
    "library.refresh", "library.refresh.cancel", "library.relations.retry",
    "library.refresh.read", "library.settings.read", "library.settings.manage",
    "library.tasks.read", "library.track_preferences.manage", "library.album_preferences.manage",
})
ROLE_PRESETS = MappingProxyType({
    "viewer": frozenset({"capability.view"}),
    "listener": frozenset({"capability.view", "capability.play"}),
    "musician": frozenset({
        "capability.view", "capability.play", "capability.create_loop",
        "capability.practice",
    }),
    "owner": (CAPABILITY_KEYS - {"capability.admin"}) | _OWNER_ADDITIONAL_ACTIONS,
    "admin": frozenset({"capability.view", "capability.admin"}),
})

# Compatibility for fine-grained grants assigned before the artwork/custom-cover
# split. These aliases never expand audio authority from a browse-only grant.
# Album identity is no key of its own: the match-review grant carries it, and its
# policy also admits administrators, unlike that key's routes.
ACTION_GRANT_ALIASES = MappingProxyType({
    "library.album_identity.edit": frozenset({"library.metadata_matches.review"}),
    # Likewise an artist's custom sections and album types: the library's owner and its administrators edit them.
    "library.artist_subsections.manage": frozenset({"library.metadata_matches.review", "capability.admin"}),
    "library.musicbrainz_contributions.manage": frozenset({"library.browse.read"}),
    "library.artwork.read": frozenset({"library.media.read", "library.browse.read"}),
    "library.covers.upload": frozenset({"library.covers.write"}),
    "library.covers.link": frozenset({"library.covers.write"}),
    "library.covers.delete": frozenset({"library.covers.write"}),
})


def capability_keys_for_roles(roles: Iterable[str]) -> tuple[str, ...]:
    """Resolve complete presets for a validated, server-authorized assignment."""
    if isinstance(roles, (str, bytes)):
        raise ValueError("Roles must be a collection of preset keys.")
    try:
        requested = tuple(roles)
    except TypeError:
        raise ValueError("Roles must be a collection of preset keys.") from None
    if not requested or any(not isinstance(role, str) or role not in ROLE_PRESETS for role in requested):
        raise ValueError("Unknown or empty role preset selection.")
    return effective_capability_keys(set().union(*(ROLE_PRESETS[role] for role in requested)))


def grant_keys_for_action(action: str) -> frozenset[str]:
    """Alternative durable grants for an action; scope is still checked separately."""
    action = CAPABILITY_ALIASES.get(action, action)
    keys = {action, *ACTION_GRANT_ALIASES.get(action, ())}
    keys.update(
        f"capability.{name}"
        for name, actions in CAPABILITY_ACTIONS.items()
        if action in actions
    )
    if action in {"app.shell.read", "app.bootstrap.read", "app.status.read"}:
        keys.add("library.browse.read")
    if action == "library.tasks.read":
        keys.update({"capability.edit", "capability.repair", "capability.move"})
    keys.update(key for key, prerequisites in CAPABILITY_PREREQUISITES.items()
                if prerequisites & keys)
    keys.update(old for old, canonical in CAPABILITY_ALIASES.items() if canonical in keys)
    return frozenset(keys)


def role_grants_required_for_action(action: str) -> frozenset[str]:
    """Every grant of the role an action comes with alone, or none: a grant of the action's own, stored for a
    member without that role, authorizes nothing."""
    names = action_capabilities(action)
    return frozenset().union(*(
        effective_capability_keys(ROLE_PRESETS[role])
        for key, (role, _refusal, _reason) in PRESET_ONLY_CAPABILITIES.items()
        if key.removeprefix("capability.") in names))


def action_capabilities(action: str) -> frozenset[str]:
    """Classify actions for client ceilings, including direct coarse-key queries."""
    action = CAPABILITY_ALIASES.get(action, action)
    names = {name for name, actions in CAPABILITY_ACTIONS.items() if action in actions}
    if action == "system.admin":
        names.add("admin")
    if action in CAPABILITY_KEYS:
        names.add(action.removeprefix("capability."))
    # Loop lifecycle writes are not part of Practice-only authority. Their
    # preset assignment remains explicit pending the loop-management decision.
    if action in {"library.loops.delete", "library.loops.reorder"}:
        names.add("create_loop")
    return frozenset(names)


TV_DENIED_COVER_ACTIONS = frozenset({
    "library.covers.write", "library.covers.upload", "library.covers.link",
    "library.covers.delete", "library.covers.fetch", "library.covers.fetch.cancel",
})

# Refused to the phone app's page and allowed in a phone's browser. Both are the "mobile" surface, so the request
# decides (policy_asgi).
PHONE_APP_DENIED_ACTIONS = frozenset({"library.artist_subsections.manage"})


def client_allows_action(action: str, surface: str, *, administrator: bool) -> bool:
    """Availability and client limits narrow durable authority, including owners."""
    if action.startswith(("system.preview_storage.", "system.library_watch_recovery.")):
        return administrator and surface in {"private_web", "desktop"}
    capabilities = action_capabilities(action)
    if action in UNAVAILABLE_ACTIONS or any(f"capability.{name}" in UNAVAILABLE_CAPABILITIES for name in capabilities):
        return False
    if surface in {"mobile", "tv"} and capabilities & {"edit", "delete", "create_loop", "move"}:
        return False
    if surface == "tv" and capabilities & {"practice", "admin"}:
        return False
    # Owner 2026-11-17: covers are never edited on TV. Looking them up stays available.
    if surface == "tv" and action in TV_DENIED_COVER_ACTIONS:
        return False
    if surface == "tv" and action == "library.album_identity.edit":
        return False
    # The section editor is the web page's, in a phone's browser too; a TV shows its layout without editing it,
    # and so does the phone app (PHONE_APP_DENIED_ACTIONS).
    if surface == "tv" and action == "library.artist_subsections.manage":
        return False
    # MusicBrainz's own pages open beside the web page's values.
    if surface in {"mobile", "tv"} and action == "library.musicbrainz_contributions.manage":
        return False
    # Moving files is the owner preset's alone, on the web and the desktop alike; editing on the web needs administrator.
    if surface in {"private_web", "cloud_web"} and "edit" in capabilities and not administrator:
        return False
    return True
