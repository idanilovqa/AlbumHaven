"""FastAPI dependency boundary for the shared authorization policy."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
import hashlib
from dataclasses import replace
import hmac

from fastapi import HTTPException, Request, status

from music_app.services.capabilities import PHONE_APP_DENIED_ACTIONS
from music_app.services.client_surfaces import client_surface_from_request, request_is_from_phone_app
from music_app.services.local_folder_access import can_open_client_folder
from music_app.services.current_actor_asgi import current_actor_from_request, resolve_current_actor_in_worker
from music_app.services.allowed_actions import AllowedActions
from music_app.services.current_actor import CurrentActor
from music_app.services.policy import PolicyContext, RequestOrigin, ResourceScope
from music_app.services.policy_evaluator import (
    LIBRARY_SHELL_ACTIONS,
    PolicyEvaluationConstraints,
    PolicyEvaluationResult,
    PolicyEvaluator,
)


def require_action(
    action: str,
    *,
    library_id: int | None = None,
    target_account_id: int | None = None,
    resource: ResourceScope | None = None,
    refresh_actor: bool = False,
) -> Callable[[Request], object]:
    """Build an endpoint dependency with stable authentication semantics."""

    async def dependency(request: Request) -> PolicyEvaluationResult:
        actor = await current_actor_from_request(request, refresh=refresh_actor)
        return _authorize(
            request, actor, action,
            library_id=library_id, target_account_id=target_account_id, resource=resource,
        )

    return dependency


def reauthorize_action(request: Request, action: str) -> PolicyEvaluationResult:
    """Resolve the session again and re-check `action`, in the calling worker thread.

    For a route that must deny a session revoked during its own reads: the check
    shares the route's worker instead of taking a hop of its own.
    """

    return _authorize(request, resolve_current_actor_in_worker(request), action)


def _authorize(
    request: Request,
    actor: CurrentActor,
    action: str,
    *,
    library_id: int | None = None,
    target_account_id: int | None = None,
    resource: ResourceScope | None = None,
) -> PolicyEvaluationResult:
    context = PolicyContext.build(
        actor=actor,
        action=action,
        library_id=_library_scope(actor, action, library_id),
        target_account_id=(
            actor.account_id
            if action.startswith("account.self.")
            else target_account_id
        ),
        resource=resource,
        deployment_mode=_deployment_mode(request),
        request_origin=_request_origin(request),
        client_surface_class=client_surface_from_request(request),
    )
    constraint_resolver = getattr(
        request.app.state, "policy_constraint_resolver", None
    )
    constraints = (
        constraint_resolver(context)
        if callable(constraint_resolver)
        else PolicyEvaluationConstraints()
    )
    evaluator = getattr(request.app.state, "policy_evaluator", None)
    if evaluator is None:
        evaluator = PolicyEvaluator()
        request.app.state.policy_evaluator = evaluator
    if not isinstance(evaluator, PolicyEvaluator):
        raise RuntimeError("Policy evaluator configuration is invalid.")
    result = evaluator.evaluate(context, constraints=_narrowed_by_request(request, action, constraints))
    request.state.policy_evaluation = result
    if not actor.is_authenticated:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    if not result.decision.allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Action not permitted.",
        )
    if action == "app.shell.read":
        from music_app.services.capability_ui import project_capability_ui

        request.state.capability_ui = project_capability_ui(request)
    return result


def allowed_actions_for_request(
    request: Request,
    actions: Iterable[str],
    *,
    target_account_id: int | None = None,
) -> AllowedActions:
    """Project UI actions through the same evaluator used by route authority."""

    actor = getattr(request.state, "current_actor", None)
    if actor is None:
        raise RuntimeError("Current actor is unavailable for allowed actions.")
    evaluator = getattr(request.app.state, "policy_evaluator", None)
    if evaluator is None:
        evaluator = PolicyEvaluator()
        request.app.state.policy_evaluator = evaluator
    if not isinstance(evaluator, PolicyEvaluator):
        raise RuntimeError("Policy evaluator configuration is invalid.")
    constraint_resolver = getattr(
        request.app.state, "policy_constraint_resolver", None
    )
    decisions = []
    for action in tuple(actions):
        context = PolicyContext.build(
            actor=actor,
            action=action,
            library_id=_library_scope(actor, action, None),
            target_account_id=target_account_id,
            deployment_mode=_deployment_mode(request),
            request_origin=_request_origin(request),
            client_surface_class=client_surface_from_request(request),
        )
        constraints = (
            constraint_resolver(context)
            if callable(constraint_resolver)
            else PolicyEvaluationConstraints()
        )
        decisions.append(
            evaluator.evaluate(context, constraints=_narrowed_by_request(request, action, constraints)).decision
        )
    return AllowedActions.from_decisions(decisions)


def _narrowed_by_request(
    request: Request, action: str, constraints: PolicyEvaluationConstraints,
) -> PolicyEvaluationConstraints:
    """What only the request can tell: whether this client may open folders, and the phone app from a browser."""
    if action == "library.files.open_location" and not can_open_client_folder(request):
        constraints = replace(constraints, request_origin_allowed=False)
    if action in PHONE_APP_DENIED_ACTIONS and request_is_from_phone_app(request):
        constraints = replace(constraints, client_surface_allowed=False)
    return constraints


def _library_scope(actor, action: str, explicit_library_id: int | None) -> int | None:
    if explicit_library_id is not None:
        return explicit_library_id
    if not (
        action.startswith("library.")
        or action == "catalogue.enrichment.request"
        or action in LIBRARY_SHELL_ACTIONS
        or action.startswith("integration.")
        or action.startswith("playback.")
        or action.startswith("accounts.")
        or action.startswith("capability.")
    ):
        return None
    current_library_id = actor.current_library_id
    if current_library_id is None:
        return None
    if any(
        relationship.library_id == current_library_id
        for relationship in actor.library_relationships
    ):
        return current_library_id
    return None


def _deployment_mode(request: Request) -> str:
    config = getattr(request.app.state, "config", {})
    if not isinstance(config, Mapping):
        return "self_hosted"
    return str(config.get("ALBUM_HAVEN_DEPLOYMENT_MODE") or "self_hosted")


def can_browse_server_folders(request: Request) -> bool:
    """Folder browsing discloses server paths, so only a deployment configured literally as self-hosted allows it."""
    config = getattr(request.app.state, "config", {})
    if not isinstance(config, Mapping) or config.get("ALBUM_HAVEN_DEPLOYMENT_MODE") != "self_hosted":
        return False
    # Without configured browse bases there is nothing the picker may show (UI-7).
    if not config.get("ALBUM_HAVEN_LIBRARY_BROWSE_BASES"):
        return False
    actions = allowed_actions_for_request(
        request, ("library.filesystem.browse", "library.paths.read"),
    ).as_payload()
    return all(actions.get(key) is True for key in ("library.filesystem.browse", "library.paths.read"))


def _request_origin(request: Request) -> RequestOrigin:
    peer = request.client.host if request.client else "unknown"
    config = getattr(request.app.state, "auth_policy_config", {})
    hmac_config = config.get("hmac") if isinstance(config, Mapping) else None
    secret = hmac_config.get("secret") if isinstance(hmac_config, Mapping) else None
    version = hmac_config.get("key_version") if isinstance(hmac_config, Mapping) else None
    if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32:
        raise RuntimeError("Policy request-origin key configuration is invalid.")
    digest = hmac.new(
        secret.encode("utf-8"),
        f"policy-origin\0{peer}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return RequestOrigin("network", f"hmac:v{int(version or 1)}:{digest}")
