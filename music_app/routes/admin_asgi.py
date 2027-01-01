"""Protected administrator account-management endpoints."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
from inspect import isawaitable
from pathlib import Path
import threading
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool

from music_app.routes.appearance_asgi import load_appearance_context
from music_app.routes.bounded_json import read_bounded_json_object
from music_app.routes.page_rendering import render_page
from music_app.services.admin_account_creation import AdminAccountCreationService
from music_app.services.admin_account_creation_postgres import (
    ManagedAccountIdentityConflict,
    PostgresAdminAccountRepository,
)
from music_app.services.admin_account_invitations_postgres import (
    PostgresAdminAccountInvitationService,
)
from music_app.services.auth_session_csrf import issue_session_csrf
from music_app.services.auth_audit_postgres import PostgresSecurityAuditRepository
from music_app.services.admin_members_postgres import PostgresAdminMembersService
from music_app.services.admin_member_mutation_postgres import (
    DestructiveConfirmationRequired,
    PostgresAdminMemberMutationService,
    RecentAuthenticationRequired,
)
from music_app.services.admin_reauthentication_postgres import (
    AdminReauthenticationOutcome,
    PostgresAdminReauthenticationService,
)
from music_app.services.admin_mail_actions_postgres import (
    PostgresAdminMailActionService,
)
from music_app.services.policy_asgi import allowed_actions_for_request, can_browse_server_folders
from music_app.services.capability_assignments import AssignmentConflict, assignment_editor, member_role_label
from music_app.services.generated_preview_storage import (
    preview_storage_policy_from_mapping,
    validate_custom_root,
)
from music_app.services.generated_preview_relocation import preview_move_failure_reason
from music_app.services.generated_preview_storage_postgres import PreviewStorageConflict
from music_app.services.library_watch_recovery_postgres import LibraryWatchRecoveryRepository
from music_app.services.library_roots import configured_library_root_paths_snapshot
from music_app.template_environment import create_template_environment


router = APIRouter()
_SESSION_COOKIE = "__Host-album_haven_session"
_FALLBACK_TEMPLATES = Jinja2Templates(env=create_template_environment())
_MAX_BODY_BYTES = 16_384
_FIELDS = frozenset(
    {"username", "contact_email", "capability_keys", "send_invitation"}
)

_CAPABILITY_GROUPS = (
    (
        "Library",
        (
            ("library.browse.read", "View library"),
            ("library.media.read", "Play and download files"),
            ("library.problems.read", "Review library problems"),
            ("library.inventory.manage", "Remove missing library inventory"),
            ("library.resources.read", "View library resources"),
        ),
    ),
    (
        "Personal",
        (
            ("library.playlists.create", "Create playlists"),
            ("library.playlists.manage", "Edit own playlists"),
            ("library.playlists.items.manage", "Manage playlist items"),
            ("library.album_tops.create", "Create Album Tops"),
            ("library.album_tops.manage", "Edit own Album Tops"),
            ("library.album_tops.items.manage", "Manage Album Top albums"),
            ("library.track_preferences.manage", "Track preferences"),
            ("library.album_preferences.manage", "Rate albums"),
            ("library.discovery.read", "Discovery and listening views"),
            ("library.loops.read", "View saved loops"),
            ("library.loops.media.read", "Play saved loop media"),
            ("library.opinions.read", "View album opinions"),
            ("integration.lastfm.scrobbles.submit", "Submit pending Last.fm scrobbles"),
            ("integration.lastfm.history.import", "Import Last.fm history and loved songs"),
        ),
    ),
    (
        "Management",
        (
            ("library.rules.read", "View library rules"),
            ("library.logs.read", "View operational logs"),
            ("library.logs.export", "Export operational logs"),
            ("library.virtual_discography.read", "View virtual discography"),
        ),
    ),
)
_LISTENER_DEFAULTS = frozenset(
    {
        "library.browse.read",
        "library.media.read",
        "library.resources.read",
        "library.playlists.create",
        "library.album_tops.create",
        "library.discovery.read",
    }
)
_ADMIN_ACTIONS = (
    "accounts.read",
    "accounts.create",
    "accounts.manage",
    "accounts.membership.manage",
    "accounts.capabilities.manage",
    "accounts.sessions.revoke",
    "accounts.welcome.send",
    "accounts.password_reset.send",
    "accounts.invitation.copy",
    "accounts.invitation.send",
    "accounts.reauthenticate",
    "system.preview_storage.read",
    "system.preview_storage.manage",
    "system.preview_storage.cancel",
    "system.preview_storage.retry",
    "system.library_watch_recovery.read",
    "system.library_watch_recovery.manage",
)

_PREVIEW_STORAGE_ACTIVE_STATES = frozenset({"queued", "running", "cancel_requested"})


@router.get("/admin/server", response_class=HTMLResponse)
async def admin_server(request: Request) -> Response:
    from music_app.services.album_research_keys import KEY_LABELS

    return await _render_admin(
        request,
        "admin-server.html",
        ai_keys=[{"provider": name.split(":")[0], "label": label} for name, label in KEY_LABELS.items()],
        allowed_actions=_allowed_actions(request),
        can_browse_server_folders=_can_browse_server_folders(request),
    )


@router.get("/admin/server/album-research")
def get_album_research_spending(request: Request) -> Response:
    """Whether AI is on and may start runs by itself, each key's spending this month and why it rests, what waits, what each
    run would cost, each switch's first run and the approved runs. Never the key."""
    from music_app.services.ai_first_runs import FirstRuns
    from music_app.services.ai_notices import AiNotices
    from music_app.services.ai_runs import AiRuns, starts_by_itself
    from music_app.services.album_research_keys import KEY_LABELS, MONTHLY_CAP_USD, configured_keys
    from music_app.services.album_research_ledger_postgres import ResearchLedger
    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository
    from music_app.services.album_research_runs import run_plans

    config = _app_config(request)
    try:
        keys = tuple(configured_keys(config).values())
        now = datetime.now(timezone.utc)
        ledger, runs = ResearchLedger(config), AiRuns(config)
        months = ledger.month(keys, now=now) if keys else []
        notices = AiNotices(config).open(None, now=now)
        settings = AlbumResearchPostgresRepository(config).settings()
        plans, enabled, recent, first = run_plans(settings, ledger, config), runs.enabled(), runs.recent(), FirstRuns(config).states()
    except Exception:
        return JSONResponse({"detail": "Album research spending is temporarily unavailable."}, status_code=503)
    shown = {name: settings[name] for name in ("unmatched", "doubtful_matches", "extra_tracks", "second_search", "genres", "genres_checking", "genres_checked",
                                               "genres_waiting", "groups", "free_waiting", "without_lengths", "discogs_matched", "discogs_open", "page_lists")}
    return JSONResponse({**shown, "enabled": enabled, "automatic": starts_by_itself(config), "first_runs": first, "plans": plans, "runs": [{
        "kind": run["kind"], "state": run["state"], "item_limit": run["item_limit"], "items": run["items"], "finished": run["finished"],
        "cost_limit_usd": float(run["cost_limit_usd"]), "used_usd": float(run["used_usd"]), "held_usd": float(run["held_usd"])} for run in recent],
        "notices": [notice["message"] for notice in notices], "cap_usd": float(MONTHLY_CAP_USD), "keys": [{
            "name": KEY_LABELS[f"{key['provider']}:{key['slot']}"], "spent_usd": float(key["spent_usd"]),
            "call_count": key["call_count"], "paused_reason": key["paused_reason"],
            "paused_until": key["paused_until"].isoformat() if key["paused_until"] else None} for key in months]})


@router.get("/admin/server/album-research/steps")
def get_album_research_steps(request: Request) -> Response:
    """What the questions about one album did on the web, by its key: each search with the links it returned, and each
    page with whether it opened. Addresses only."""
    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository

    album_key = request.query_params.get("album_key", "")
    if not 0 < len(album_key) <= 2_048:
        return JSONResponse({"detail": "Name one album by its key."}, status_code=400)
    try:
        steps = AlbumResearchPostgresRepository(_app_config(request)).steps(album_key)
    except Exception:
        return JSONResponse({"detail": "Album research is temporarily unavailable."}, status_code=503)
    return JSONResponse({"steps": [{**step, "asked_at": step["asked_at"].isoformat()} for step in steps]})


@router.put("/admin/server/album-research")
async def update_album_research(request: Request) -> Response:
    """``enabled``: whether AI may be used at all; ``second_search``: whether a stronger model searches again after a first
    look that found no proof; the others: which groups a run covers. Turning a group or AI on schedules the group's first
    run where the server lets runs start by themselves (``ai_first_runs``), and turning it off ends that run."""
    from music_app.services.ai_first_runs import FIRST_KINDS, on_switch
    from music_app.services.ai_runs import AiRuns
    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository
    from music_app.services.album_research_runs import payable_groups

    payload = await _bounded_json_object(request)
    if payload is None or not payload or not payload.keys() <= {"enabled", "unmatched", "doubtful_matches", "extra_tracks", "second_search", "genres"} \
            or "enabled" in payload and len(payload) > 1 or not all(isinstance(value, bool) for value in payload.values()):
        return JSONResponse({"detail": "Album research request was invalid."}, status_code=400)
    config = _app_config(request)
    now, account_id = datetime.now(timezone.utc), request.state.current_actor.account_id

    def save() -> None:
        payable = payable_groups(config)
        before = [statement for name, on in payload.items() if name == "enabled" or name in FIRST_KINDS
                  for statement in on_switch(name, on, config, payable=payable, account_id=account_id, now=now)]
        if "enabled" in payload:
            AiRuns(config).switch(payload["enabled"], before=before)
        else:
            AlbumResearchPostgresRepository(config).save_settings(**payload, before=before)
    try:
        await run_in_threadpool(save)
    except Exception:
        return JSONResponse({"detail": "The album research setting could not be saved."}, status_code=503)
    return JSONResponse(payload)


@router.post("/admin/server/ai-runs")
async def start_ai_run(request: Request) -> Response:
    """Approves one run: its kind, how many albums (or tags) at most, and the most it may cost in USD. A run for albums can
    name the one ``group`` it is about; without it, it covers every switched one."""
    from music_app.services.ai_runs import AiRuns
    from music_app.services.album_research_postgres import GROUPS, AlbumResearchPostgresRepository
    from music_app.services.album_research_runs import ALBUMS, KINDS, least_limit_usd, run_items

    payload = await _bounded_json_object(request)
    group = (payload or {}).get("group")
    kind, items, cost = ((payload or {}).get(name) for name in ("kind", "item_limit", "cost_limit_usd"))
    if payload is None or set(payload) - {"group"} != {"kind", "item_limit", "cost_limit_usd"} or not isinstance(kind, str) or kind not in KINDS \
            or "group" in payload and (kind != ALBUMS or not isinstance(group, str) or group not in GROUPS) \
            or type(items) is not int or type(cost) is not int or not 0 < items <= 100_000 or not 0 < cost <= 10_000:
        return JSONResponse({"detail": "The number of albums and the cost limit must be whole numbers above zero."}, status_code=400)
    config = _app_config(request)
    try:
        least = await run_in_threadpool(least_limit_usd, kind, config)
        if least is None:
            return JSONResponse({"detail": "There is no API key for this run."}, status_code=409)
        if cost < least:
            return JSONResponse({"detail": f"The cost limit must be at least ${least}: one question can cost that much."}, status_code=400)
        started = await run_in_threadpool(
            AiRuns(config).start, kind, item_limit=items, cost_limit_usd=Decimal(cost),
            account_id=request.state.current_actor.account_id, items=run_items(kind, AlbumResearchPostgresRepository(config), group))
    except Exception:
        return JSONResponse({"detail": "The run could not be started."}, status_code=503)
    if started is None:
        return JSONResponse({"detail": "Nothing was started: AI is off, such a run is going on, nothing waits, or this server starts no research by itself."}, status_code=409)
    return JSONResponse(payload)


@router.post("/admin/server/ai-first-runs")
async def start_first_ai_run(request: Request) -> Response:
    """'Start now': the first run of one switch, or what is left of it, starts at the worker's next look."""
    from music_app.services.ai_first_runs import FIRST_KINDS, FirstRuns
    from music_app.services.album_research_runs import payable_groups

    payload = await _bounded_json_object(request)
    group = (payload or {}).get("group")
    if not isinstance(group, str) or group not in FIRST_KINDS or set(payload) != {"group"}:
        return JSONResponse({"detail": "Album research request was invalid."}, status_code=400)
    config, account_id = _app_config(request), request.state.current_actor.account_id
    try:
        started = await run_in_threadpool(lambda: group in payable_groups(config) and FirstRuns(config).start_now(
            group, account_id=account_id, now=datetime.now(timezone.utc)))
    except Exception:
        return JSONResponse({"detail": "The search could not be started."}, status_code=503)
    if not started:
        return JSONResponse({"detail": "Nothing was started: this server starts no research by itself, there is no API key, or the search is off, going on or finished."},
                            status_code=409)
    return JSONResponse(payload)


@router.post("/admin/server/album-research/free-steps")
async def search_free_steps_again(request: Request) -> Response:
    """'Repeat free searches': every album without a match goes through the steps that cost nothing once more."""
    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository

    config = _app_config(request)
    try:
        albums = await run_in_threadpool(lambda: AlbumResearchPostgresRepository(config).search_free_again())
    except Exception:
        return JSONResponse({"detail": "The free searches could not be started again."}, status_code=503)
    return JSONResponse({"albums": albums})


@router.post("/admin/server/album-research/page-lists/try-again")
async def try_page_list_again(request: Request) -> Response:
    """'Try again': a site that stayed left out after its refusals is asked for one page more."""
    from music_app.services.album_page_lists import PAGE_LISTS
    from music_app.services.album_page_lists_postgres import AlbumPageListStore

    payload = await _bounded_json_object(request)
    site = payload.get("site") if isinstance(payload, dict) else None
    if site not in PAGE_LISTS:
        return JSONResponse({"detail": "Name a site whose list is kept here."}, status_code=400)
    database_url = str(_app_config(request)["ALBUM_HAVEN_APP_DATABASE_URL"])
    try:
        tried = await run_in_threadpool(lambda: AlbumPageListStore(database_url).try_again(site))
    except Exception:
        return JSONResponse({"detail": "The site could not be tried again."}, status_code=503)
    return JSONResponse({"site": site, "tried": tried})


@router.post("/admin/server/ai-runs/stop")
async def stop_ai_run(request: Request) -> Response:
    """Ends the running run of one kind: the question being asked is its last."""
    from music_app.services.ai_runs import AiRuns
    from music_app.services.album_research_runs import KINDS

    payload = await _bounded_json_object(request)
    if payload is None or set(payload) != {"kind"} or not isinstance(payload["kind"], str) or payload["kind"] not in KINDS:
        return JSONResponse({"detail": "Album research request was invalid."}, status_code=400)
    try:
        await run_in_threadpool(AiRuns(_app_config(request)).stop, payload["kind"])
    except Exception:
        return JSONResponse({"detail": "The run could not be stopped."}, status_code=503)
    return JSONResponse(payload)


@router.post("/admin/server/ai-notices/seen")
async def see_ai_notice(request: Request) -> Response:
    """This admin was shown the notice's pop-up: no later page shows it again."""
    from music_app.services.ai_notices import AiNotices

    payload = await _bounded_json_object(request)
    key = (payload or {}).get("key")
    if not isinstance(key, str) or not 0 < len(key) <= 64 or set(payload) != {"key"}:
        return JSONResponse({"detail": "AI notice request was invalid."}, status_code=400)
    try:
        await run_in_threadpool(AiNotices(_app_config(request)).mark_seen, key, request.state.current_actor.account_id)
    except Exception:
        return JSONResponse({"detail": "The AI notice could not be saved."}, status_code=503)
    return JSONResponse(payload)


@router.get("/admin/server/cover-checks")
def get_cover_checks(request: Request) -> Response:
    """The switch for paid cover checks, the albums that wait for one, about what they would cost and the most they could,
    and the number of albums and the cost limit that turning it on approves."""
    from music_app.services.cover_check_approval import offered_scope
    from music_app.services.cover_judgment import covers_are_judged
    from music_app.services.cover_judgment_cost import highest_waiting_cost, waiting_cost
    from music_app.services.cover_judgment_postgres import cover_check_settings

    config = _app_config(request)
    try:
        settings = cover_check_settings(config)
    except Exception:
        return JSONResponse({"detail": "The cover check setting is temporarily unavailable."}, status_code=503)
    existing = settings["existing"]
    # One that was asked for may have a cover, which can take more questions than none.
    waiting = settings["missing"], settings["unsettled"] + settings["asked"], existing
    albums, cost_limit = offered_scope(config, *waiting)
    share = existing.wrong_share
    # Each group's part of the expected cost, which they add up to.
    by_group = {"missing": (settings["missing"], 0), "unsettled": (0, settings["unsettled"]), "asked": (0, settings["asked"]),
                "existing": (0, 0, existing)}
    return JSONResponse({**settings, "existing": {**asdict(existing), "wrong_share": None if share is None else float(share)},
                         "available": covers_are_judged(config), "expected_usd": round(float(waiting_cost(*waiting)), 2),
                         "expected_by_group": {name: round(float(waiting_cost(*counts)), 2) for name, counts in by_group.items()},
                         "highest_usd": round(float(highest_waiting_cost(config, *waiting)), 2),
                         "offer": {"albums": albums, "cost_limit_usd": cost_limit}})


@router.put("/admin/server/cover-checks")
async def update_cover_checks(request: Request) -> Response:
    """Turned on only with the number of albums and the cost limit the administrator was shown."""
    from music_app.services.ai_runs import NotApproved
    from music_app.services.cover_judgment_postgres import approve_cover_checks, stop_cover_checks

    refused, scope = _approved_scope(request, await _bounded_json_object(request))
    if refused is not None:
        return refused
    try:
        await run_in_threadpool(approve_cover_checks if scope else stop_cover_checks, _app_config(request), **scope)
    except NotApproved:
        return _ai_is_off()
    except Exception:
        return JSONResponse({"detail": "The cover check setting could not be saved."}, status_code=503)
    return await run_in_threadpool(get_cover_checks, request)


@router.get("/admin/server/title-translations")
def get_title_translations(request: Request) -> Response:
    """Whether titles are being translated by a machine, how many wait, about what they would cost, and the number of
    titles and the cost limit that turning it on approves."""
    from music_app.services.title_translations import TitleTranslations

    try:
        return JSONResponse(TitleTranslations(_app_config(request)).state())
    except Exception:
        return JSONResponse({"detail": "The title translation setting is temporarily unavailable."}, status_code=503)


@router.put("/admin/server/title-translations")
async def update_title_translations(request: Request) -> Response:
    """Turned on only with the number of titles and the cost limit the administrator was shown."""
    from music_app.services.ai_runs import NotApproved
    from music_app.services.album_research_keys import has_claude_key
    from music_app.services.title_translations import MOST_TITLES, TitleTranslations

    payload = await _bounded_json_object(request) or {}
    scope = {name: value for name, value in payload.items() if name != "enabled"}
    approved = set(scope) == {"albums", "cost_limit_usd"} and all(type(value) is int and value > 0 for value in scope.values()) \
        and scope["albums"] <= MOST_TITLES and scope["cost_limit_usd"] <= 10_000
    if not (payload.get("enabled") is True and approved or payload.get("enabled") is False and not scope):
        return JSONResponse({"detail": "Title translation request was invalid."}, status_code=400)
    config = _app_config(request)
    if scope and not has_claude_key(config):
        return JSONResponse({"detail": "Title translations need a Claude key."}, status_code=409)
    titles = TitleTranslations(config)
    try:
        if scope:
            await run_in_threadpool(lambda: titles.approve(**scope, account_id=request.state.current_actor.account_id))
        else:
            await run_in_threadpool(titles.stop)
    except NotApproved:
        return JSONResponse({"detail": "Nothing was started: AI is off, or no title waits."}, status_code=409)
    except Exception:
        return JSONResponse({"detail": "The title translation setting could not be saved."}, status_code=503)
    return await run_in_threadpool(get_title_translations, request)


@router.put("/admin/server/title-translations/languages")
async def update_title_translation_languages(request: Request) -> Response:
    """The languages whose titles are never translated and show no translation: the whole list."""
    from music_app.services.title_translations import TitleTranslations

    payload = await _bounded_json_object(request) or {}
    languages = payload.get("excluded")
    if set(payload) != {"excluded"} or not isinstance(languages, list) or not all(isinstance(code, str) for code in languages):
        return JSONResponse({"detail": "Title language request was invalid."}, status_code=400)
    try:
        await run_in_threadpool(TitleTranslations(_app_config(request)).exclude, languages)
    except ValueError:
        return JSONResponse({"detail": "Title language request was invalid."}, status_code=400)
    except Exception:
        return JSONResponse({"detail": "The languages could not be saved."}, status_code=503)
    return await run_in_threadpool(get_title_translations, request)


def _ai_is_off() -> Response:
    return JSONResponse({"detail": "Nothing was started: AI is off."}, status_code=409)


def _approved_scope(request: Request, payload: dict | None) -> tuple[Response | None, dict[str, int]]:
    """The refusal of a request to start or end paid cover work, or what it approves: nothing for an end."""
    from music_app.services.cover_judgment import covers_are_judged

    scope = {name: value for name, value in (payload or {}).items() if name != "enabled"}
    approved = set(scope) == {"albums", "cost_limit_usd"} and all(
        type(value) is int and 0 < value < 1_000_000 for value in scope.values())
    if payload is None or not (payload.get("enabled") is True and approved or payload.get("enabled") is False and not scope):
        return JSONResponse({"detail": "Cover check request was invalid."}, status_code=400), {}
    if scope and not covers_are_judged(_app_config(request)):
        # A key added later would start paid checks at once.
        return JSONResponse({"detail": "Cover checks need a Claude key and MusicBrainz lookups turned on."}, status_code=409), {}
    return None, scope


@router.get("/admin/server/edition-covers")
def get_edition_covers(request: Request) -> Response:
    """The switch for paid checks of other editions' covers, the albums that have different ones, about what telling
    them apart costs, and the number of albums and the cost limit that turning it on approves."""
    from music_app.services.cover_judgment import covers_are_judged
    from music_app.services.edition_covers_postgres import edition_cover_settings

    config = _app_config(request)
    try:
        settings = edition_cover_settings(config)
    except Exception:
        return JSONResponse({"detail": "The setting for covers of other editions is temporarily unavailable."}, status_code=503)
    return JSONResponse({**settings, "has_key": covers_are_judged(config),
                         "available": covers_are_judged(config) and settings["albums"] > 0})


@router.put("/admin/server/edition-covers")
async def update_edition_covers(request: Request) -> Response:
    """Turned on only with the number of albums and the cost limit the administrator was shown."""
    from music_app.services.ai_runs import NotApproved
    from music_app.services.edition_covers_postgres import approve_edition_covers, stop_edition_covers

    refused, scope = _approved_scope(request, await _bounded_json_object(request))
    if refused is not None:
        return refused
    try:
        await run_in_threadpool(approve_edition_covers if scope else stop_edition_covers, _app_config(request), **scope)
    except NotApproved:
        return _ai_is_off()
    except Exception:
        return JSONResponse({"detail": "The setting for covers of other editions could not be saved."}, status_code=503)
    return await run_in_threadpool(get_edition_covers, request)


@router.get("/admin/server/library-watch-recovery")
async def get_library_watch_recovery(request: Request) -> Response:
    try:
        enabled = await run_in_threadpool(
            _recovery_settings_repository(request).automatic_recovery_enabled
        )
    except Exception:
        return JSONResponse(
            {"detail": "The library watcher setting is temporarily unavailable."},
            status_code=503,
        )
    return await run_in_threadpool(_recovery_settings_response, request, enabled)


@router.put("/admin/server/library-watch-recovery")
async def update_library_watch_recovery(request: Request) -> Response:
    payload = await _bounded_json_object(request)
    if (
        payload is None
        or set(payload) != {"automatic_recovery"}
        or not isinstance(payload.get("automatic_recovery"), bool)
    ):
        return JSONResponse({"detail": "Library watcher request was invalid."}, status_code=400)
    try:
        enabled = await run_in_threadpool(
            _recovery_settings_repository(request).save_automatic_recovery,
            payload["automatic_recovery"],
        )
    except Exception:
        return JSONResponse(
            {"detail": "The library watcher setting could not be saved."},
            status_code=503,
        )
    return await run_in_threadpool(_recovery_settings_response, request, enabled)


def _recovery_settings_repository(request: Request):
    repository = getattr(request.app.state, "library_watch_recovery_repository", None)
    return repository or LibraryWatchRecoveryRepository(_app_config(request))


def _recovery_settings_response(request: Request, enabled: bool) -> JSONResponse:
    supervisor = getattr(request.app.state, "library_watch_supervisor", None)
    if supervisor is not None:
        watcher_status = supervisor.status
    else:
        from music_app.worker import background_mode

        config = _app_config(request)
        if background_mode(config) == "worker":
            from music_app.worker.status import worker_library_watch_status

            watcher_status = worker_library_watch_status(config)  # the worker hosts the watcher (slice 5)
        else:
            watcher_status = "not_supervised"
    return JSONResponse({"automatic_recovery": enabled, "watcher_status": watcher_status})


def _can_browse_server_folders(request: Request) -> bool:
    """The Server path picker uses the same bounded browse contract as Library settings."""
    if _app_config(request).get("ALBUM_HAVEN_DEPLOYMENT_MODE") != "self_hosted":
        return False
    actions = allowed_actions_for_request(
        request, ("library.filesystem.browse", "library.paths.read"),
    ).as_payload()
    return all(actions.get(key) is True for key in ("library.filesystem.browse", "library.paths.read"))


@router.get("/admin/server/preview-storage")
async def get_preview_storage(request: Request) -> Response:
    try:
        state = await run_in_threadpool(_preview_storage_repository(request).load)
    except Exception:
        return JSONResponse(
            {"detail": "Album preview storage is temporarily unavailable."},
            status_code=503,
        )
    # The last album-folder cleanup of a move is kept by the worker that ran it (counts only, no paths).
    worker = getattr(request.app.state, "generated_preview_relocation", None)
    cleanup = getattr(worker, "cleanup_summary", None)
    # A recorded failure needs the library owner only while relocation runs (Retry does nothing otherwise); it stays in
    # the state either way, for diagnostics.
    return _preview_storage_response({
        **state,
        "relocation_enabled": bool(getattr(worker, "running", False)),
        **({"cache_cleanup": dict(cleanup)} if cleanup else {}),
    })


@router.put("/admin/server/preview-storage", status_code=202)
async def update_preview_storage(request: Request) -> Response:
    payload = await _bounded_json_object(request)
    if (
        payload is None
        or set(payload) != {"mode", "path", "expected_revision", "confirmed"}
        or payload.get("mode") not in {"album_folders", "custom"}
        or not isinstance(payload.get("path"), str)
        or type(payload.get("expected_revision")) is not int
        or not isinstance(payload.get("confirmed"), bool)
    ):
        return JSONResponse({"detail": "Preview storage request was invalid."}, status_code=400)
    try:
        repository = _preview_storage_repository(request)
        worker = _preview_storage_worker(request)
    except RuntimeError:
        return JSONResponse(
            {"detail": "Album preview storage is temporarily unavailable."},
            status_code=503,
        )
    try:
        current = await run_in_threadpool(repository.load)
    except Exception:
        return JSONResponse(
            {"detail": "Album preview storage is temporarily unavailable."},
            status_code=503,
        )
    if int(current.get("revision") or 0) != payload["expected_revision"]:
        return JSONResponse(
            {"detail": "Preview storage revision conflict. Reload and try again."},
            status_code=409,
        )
    if str(current.get("operation_state") or "idle") in _PREVIEW_STORAGE_ACTIVE_STATES:
        return JSONResponse(
            {"detail": "A preview relocation is already active."}, status_code=409
        )
    if current.get("requested_mode") is not None:
        return JSONResponse(
            {"detail": "Resume or retry the existing preview relocation before choosing another location."},
            status_code=409,
        )
    mode = str(payload["mode"])
    root = str(payload["path"]).strip() or None if mode == "custom" else None
    if await run_in_threadpool(_same_preview_storage_location, current, mode=mode, root=root):
        return _preview_storage_response(current, unchanged=True)
    if not payload["confirmed"]:
        return JSONResponse(
            {"detail": "Preview relocation confirmation is required."}, status_code=409
        )
    if mode == "custom":
        try:
            root = str(
                await run_in_threadpool(
                    validate_custom_root,
                    payload["path"],
                    await run_in_threadpool(configured_library_root_paths_snapshot, _app_config(request)),
                )
            )
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=400)
        except Exception:
            return JSONResponse(
                {"detail": "Album preview storage validation is temporarily unavailable."},
                status_code=503,
            )
    requested = None
    try:
        requested = await run_in_threadpool(
            repository.request_location,
            mode=mode,
            root=root,
            expected_revision=payload["expected_revision"],
        )
        state = await run_in_threadpool(
            repository.begin_operation,
            operation_id=uuid4().hex,
        )
    except PreviewStorageConflict as exc:
        if requested is not None:
            worker.wake()
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except Exception:
        if requested is not None:
            worker.wake()
        return JSONResponse(
            {"detail": "Album preview relocation could not be started."},
            status_code=503,
        )
    _publish_preview_storage_state(request, state or requested)
    worker.wake()
    return _preview_storage_response(state or requested, status_code=202)


@router.post("/admin/server/preview-storage/cancel", status_code=202)
async def cancel_preview_storage(request: Request) -> Response:
    return await _transition_preview_storage(request, "cancel")


@router.post("/admin/server/preview-storage/retry", status_code=202)
async def retry_preview_storage(request: Request) -> Response:
    return await _transition_preview_storage(request, "retry_failed")


@router.get("/admin/members", response_class=HTMLResponse)
async def members_roster(request: Request) -> Response:
    roster = await _load_roster(request)
    if isinstance(roster, Response):
        return roster
    return await _render_admin(
        request,
        "admin-members.html",
        roster=roster,
        created=request.query_params.get("created") == "1",
        listener_defaults=_LISTENER_DEFAULTS,
        member_role_label=member_role_label,
        allowed_actions=_allowed_actions(request),
        invitation_email_enabled=_invitation_email_enabled(request.app),
    )


@router.get("/admin/accounts/new", response_class=HTMLResponse)
async def new_managed_account(request: Request) -> Response:
    roster = await _load_roster(request)
    if isinstance(roster, Response):
        return roster
    return await _render_admin(
        request,
        "admin-account-detail.html",
        roster=roster,
        member=None,
        capability_groups=_CAPABILITY_GROUPS,
        listener_defaults=_LISTENER_DEFAULTS,
        allowed_actions=_allowed_actions(request),
        invitation_email_enabled=_invitation_email_enabled(request.app),
    )


@router.get("/admin/accounts/{account_id}", response_class=HTMLResponse)
async def edit_managed_account(request: Request, account_id: int) -> Response:
    roster = await _load_roster(request, target_account_id=account_id)
    if isinstance(roster, Response):
        return roster
    member = next((item for item in roster.members if item.account_id == account_id), None)
    if member is None:
        return HTMLResponse("Account was not found.", status_code=404)
    return await _render_admin(
        request,
        "admin-account-detail.html",
        roster=roster,
        member=member,
        capability_groups=_CAPABILITY_GROUPS,
        listener_defaults=_LISTENER_DEFAULTS,
        allowed_actions=_allowed_actions(request, target_account_id=account_id,
            protected_target=member.is_bootstrap_owner),
        invitation_email_enabled=_invitation_email_enabled(request.app),
    )


@router.patch("/admin/accounts/{account_id}")
async def update_managed_account(request: Request, account_id: int) -> Response:
    payload = await _management_payload(request)
    if payload is None:
        return JSONResponse({"detail": "Account update was invalid."}, status_code=400)
    actor = request.state.current_actor
    if actor.account_id is None or actor.current_library_id is None:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    decisions = _allowed_actions(request, target_account_id=account_id)
    if not all(
        decisions.allows(action)
        for action in (
            "accounts.manage",
            "accounts.membership.manage",
            "accounts.capabilities.manage",
        )
    ):
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    try:
        saved = await run_in_threadpool(
            _mutation_service(request).update_account,
            actor_account_id=actor.account_id,
            actor_session_id=actor.session_id,
            actor_authenticated_at=actor.authenticated_at,
            library_id=actor.current_library_id,
            target_account_id=account_id,
            is_active=payload["is_active"],
            current_library_access=payload["current_library_access"],
            capability_keys=payload["capability_keys"],
            confirm_disable=payload["confirm_disable"],
            confirm_remove_access=payload["confirm_remove_access"],
            request_ref=uuid4().hex,
            **({"role_keys": payload["role_keys"], "access_revision": payload["access_revision"]}
               if "role_keys" in payload else {}),
        )
    except AssignmentConflict as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except RecentAuthenticationRequired:
        return JSONResponse({"detail": "Session expired. Sign in again."}, status_code=401)
    except DestructiveConfirmationRequired:
        return JSONResponse({"detail": "Explicit confirmation is required."}, status_code=409)
    except PermissionError:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    except ValueError:
        return JSONResponse({"detail": "Account update was invalid."}, status_code=400)
    except Exception:
        return JSONResponse({"detail": "Account update is temporarily unavailable."}, status_code=503)
    return JSONResponse({"updated": True, **(saved if isinstance(saved, dict) else {})})


@router.post("/admin/accounts/{account_id}/sessions/revoke")
async def revoke_managed_account_sessions(request: Request, account_id: int) -> Response:
    payload = await _confirmed_payload(request)
    if payload is None:
        return JSONResponse({"detail": "Session revocation was invalid."}, status_code=400)
    actor = request.state.current_actor
    if actor.account_id is None or actor.current_library_id is None:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    try:
        await run_in_threadpool(
            _mutation_service(request).revoke_sessions,
            actor_account_id=actor.account_id,
            actor_session_id=actor.session_id,
            actor_authenticated_at=actor.authenticated_at,
            library_id=actor.current_library_id,
            target_account_id=account_id,
            confirmed=payload["confirmed"],
            request_ref=uuid4().hex,
        )
    except RecentAuthenticationRequired:
        return JSONResponse({"detail": "Session expired. Sign in again."}, status_code=401)
    except DestructiveConfirmationRequired:
        return JSONResponse({"detail": "Explicit confirmation is required."}, status_code=409)
    except PermissionError:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    except ValueError:
        return JSONResponse({"detail": "Session revocation was invalid."}, status_code=400)
    except Exception:
        return JSONResponse({"detail": "Session revocation is temporarily unavailable."}, status_code=503)
    return JSONResponse({"revoked": True})


@router.post("/admin/accounts/{account_id}/welcome", status_code=202)
async def resend_managed_account_welcome(
    request: Request, account_id: int, background_tasks: BackgroundTasks
) -> Response:
    if await _empty_payload(request) is None:
        return JSONResponse({"detail": "Mail action was invalid."}, status_code=400)
    outcome = await _queue_mail_action(request, account_id, "welcome")
    if isinstance(outcome, Response):
        return outcome
    if outcome.welcome_outbox_id is not None:
        background_tasks.add_task(
            _deliver_pending_welcome, request.app, outcome.welcome_outbox_id
        )
    return JSONResponse(
        {"accepted": True}, status_code=202, background=background_tasks
    )


@router.post("/admin/accounts/{account_id}/password-reset", status_code=202)
async def send_managed_account_password_reset(
    request: Request, account_id: int, background_tasks: BackgroundTasks
) -> Response:
    if await _empty_payload(request) is None:
        return JSONResponse({"detail": "Mail action was invalid."}, status_code=400)
    outcome = await _queue_mail_action(request, account_id, "password-reset")
    if isinstance(outcome, Response):
        return outcome
    if outcome.password_reset_delivery is not None:
        background_tasks.add_task(
            _deliver_pending_password_reset,
            request.app,
            outcome.password_reset_delivery,
        )
    return JSONResponse(
        {"accepted": True}, status_code=202, background=background_tasks
    )


@router.post("/admin/accounts/{account_id}/invitation/copy")
async def copy_managed_account_invitation(
    request: Request, account_id: int
) -> Response:
    try:
        copied = await run_in_threadpool(
            _invitation_service(request).issue_copy,
            actor_account_id=request.state.current_actor.account_id,
            actor_session_id=request.state.current_actor.session_id,
            actor_authenticated_at=request.state.current_actor.authenticated_at,
            library_id=request.state.current_actor.current_library_id,
            target_account_id=account_id,
            request_ref=uuid4().hex,
        )
    except RecentAuthenticationRequired:
        return JSONResponse(
            {"detail": "Session expired. Sign in again."}, status_code=401
        )
    except PermissionError:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    except Exception:
        return JSONResponse(
            {"detail": "Invitation link is temporarily unavailable."},
            status_code=503,
        )
    return JSONResponse(
        {
            "invitation_url": copied.invitation_url,
            "expires_at": copied.expires_at.isoformat(),
        },
        headers={
            "Cache-Control": "no-store, max-age=0",
            "Referrer-Policy": "no-referrer",
        },
    )


@router.post("/admin/accounts/{account_id}/invitation/send", status_code=202)
async def send_managed_account_invitation(
    request: Request,
    account_id: int,
    background_tasks: BackgroundTasks,
) -> Response:
    try:
        invitation_enabled = _mail_config(request.app).get("invitation_enabled")
    except Exception:
        return JSONResponse(
            {"detail": "Invitation email is temporarily unavailable."},
            status_code=503,
        )
    if invitation_enabled is not True:
        return JSONResponse(
            {"detail": "Invitation email is not configured."}, status_code=409
        )
    try:
        delivery = await run_in_threadpool(
            _invitation_service(request).queue_email,
            actor_account_id=request.state.current_actor.account_id,
            actor_session_id=request.state.current_actor.session_id,
            actor_authenticated_at=request.state.current_actor.authenticated_at,
            library_id=request.state.current_actor.current_library_id,
            target_account_id=account_id,
            request_ref=uuid4().hex,
        )
    except RecentAuthenticationRequired:
        return JSONResponse(
            {"detail": "Session expired. Sign in again."}, status_code=401
        )
    except PermissionError:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    except Exception:
        return JSONResponse(
            {"detail": "Invitation email is temporarily unavailable."},
            status_code=503,
        )
    background_tasks.add_task(
        _deliver_pending_invitation,
        request.app,
        delivery,
    )
    return JSONResponse(
        {"accepted": True}, status_code=202, background=background_tasks
    )


@router.post("/admin/reauthenticate")
async def reauthenticate_administrator(request: Request) -> Response:
    payload = await _password_payload(request)
    if payload is None:
        return JSONResponse({"detail": "Reauthentication failed."}, status_code=400)
    actor = request.state.current_actor
    if actor.account_id is None or actor.session_id is None:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    try:
        outcome = await run_in_threadpool(
            _reauthentication_service(request).reauthenticate,
            account_id=actor.account_id,
            session_id=actor.session_id,
            password=payload["password"],
            request_ref=uuid4().hex,
        )
    except Exception:
        return JSONResponse({"detail": "Reauthentication is temporarily unavailable."}, status_code=503)
    if outcome is AdminReauthenticationOutcome.SUCCESS:
        return JSONResponse({"refreshed": True})
    if outcome is AdminReauthenticationOutcome.INVALID:
        return JSONResponse({"detail": "Reauthentication failed."}, status_code=403)
    return JSONResponse({"detail": "Session changed. Sign in again."}, status_code=409)


@router.post("/admin/accounts", status_code=201)
async def create_managed_account(request: Request, background_tasks: BackgroundTasks):
    payload = await _json_payload(request)
    if payload is None:
        return _invalid()
    if payload["send_invitation"]:
        try:
            invitation_enabled = _mail_config(request.app).get("invitation_enabled")
        except Exception:
            return JSONResponse(
                {"detail": "Invitation email is temporarily unavailable."}, status_code=503
            )
        if invitation_enabled is not True:
            return JSONResponse(
                {"detail": "Invitation email is not configured."}, status_code=409
            )
    try:
        service = _service(request)
        result = await run_in_threadpool(
            service.create_account,
            actor=request.state.current_actor,
            username=payload["username"],
            contact_email=payload["contact_email"],
            capability_keys=payload["capability_keys"],
            send_invitation=payload["send_invitation"],
            request_ref=uuid4().hex,
            **({"role_keys": payload["role_keys"]} if "role_keys" in payload else {}),
        )
    except RecentAuthenticationRequired:
        return JSONResponse({"detail": "Session expired. Sign in again."}, status_code=401)
    except PermissionError:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    except ManagedAccountIdentityConflict:
        return JSONResponse(
            {"detail": "Username or contact email is already in use."},
            status_code=409,
        )
    except ValueError:
        return _invalid()
    except Exception:
        return JSONResponse(
            {"detail": "Account creation is temporarily unavailable."},
            status_code=503,
        )
    if result.invitation_delivery is not None:
        background_tasks.add_task(
            _deliver_pending_invitation,
            request.app,
            result.invitation_delivery,
        )
    return JSONResponse(
        {
            "account_id": result.account_id,
            "pending": True,
            "invitation_queued": result.invitation_delivery is not None,
        },
        status_code=201,
        background=background_tasks,
    )


async def _json_payload(request: Request) -> dict[str, object] | None:
    payload = await _bounded_json_object(request)
    if not isinstance(payload, dict) or set(payload) not in (_FIELDS, _FIELDS | {"role_keys"}):
        return None
    if not all(isinstance(payload[key], str) for key in ("username", "contact_email")):
        return None
    if "role_keys" in payload and not _role_selection(payload["role_keys"]):
        return None
    if not isinstance(payload["send_invitation"], bool):
        return None
    capabilities = payload["capability_keys"]
    if not isinstance(capabilities, list) or any(
        not isinstance(item, str) for item in capabilities
    ):
        return None
    return payload


def _role_selection(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(key, str) for key in value)


async def _management_payload(request: Request) -> dict[str, object] | None:
    payload = await _bounded_json_object(request)
    expected = {
        "is_active",
        "current_library_access",
        "capability_keys",
        "confirm_disable",
        "confirm_remove_access",
    }
    if payload is None or set(payload) not in (expected, expected | {"role_keys", "access_revision"}):
        return None
    if "role_keys" in payload and (
        not _role_selection(payload["role_keys"])
        or not isinstance(payload["access_revision"], str)
        or len(payload["access_revision"]) != 64
    ):
        return None
    if any(
        not isinstance(payload[key], bool)
        for key in (
            "is_active",
            "current_library_access",
            "confirm_disable",
            "confirm_remove_access",
        )
    ):
        return None
    capabilities = payload["capability_keys"]
    if not isinstance(capabilities, list) or any(
        not isinstance(item, str) for item in capabilities
    ):
        return None
    return payload


async def _confirmed_payload(request: Request) -> dict[str, object] | None:
    payload = await _bounded_json_object(request)
    if payload is None or set(payload) != {"confirmed"}:
        return None
    return payload if isinstance(payload["confirmed"], bool) else None


async def _password_payload(request: Request) -> dict[str, object] | None:
    payload = await _bounded_json_object(request)
    if payload is None or set(payload) != {"password"}:
        return None
    return payload if isinstance(payload["password"], str) else None


async def _empty_payload(request: Request) -> dict[str, object] | None:
    payload = await _bounded_json_object(request)
    return payload if payload == {} else None


async def _transition_preview_storage(request: Request, method_name: str) -> Response:
    if await _empty_payload(request) is None:
        return JSONResponse({"detail": "Preview storage request was invalid."}, status_code=400)
    try:
        repository = _preview_storage_repository(request)
        worker = _preview_storage_worker(request)
        current = await run_in_threadpool(repository.load)
        operation_id = str(current.get("operation_id") or "").strip()
        if not operation_id:
            raise PreviewStorageConflict("No preview relocation is available.")
        state = await run_in_threadpool(getattr(repository, method_name), operation_id)
    except PreviewStorageConflict as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    except Exception:
        return JSONResponse(
            {"detail": "Album preview relocation could not be updated."},
            status_code=503,
        )
    _publish_preview_storage_state(request, state)
    worker.wake()
    return _preview_storage_response(state, status_code=202)


def _same_preview_storage_location(
    state: Mapping[str, object], *, mode: str, root: str | None
) -> bool:
    if str(state.get("mode") or "album_folders") != mode:
        return False
    if mode == "album_folders":
        return True
    active_root = str(state.get("active_root") or "").strip()
    return Path(active_root).resolve(strict=False) == Path(str(root)).resolve(strict=False)


def _preview_storage_response(
    state: Mapping[str, object], *, status_code: int = 200, unchanged: bool = False
) -> JSONResponse:
    failures = list(state.get("failure_summary") or [])[:20]
    payload = {
        **dict(state),
        "failure_summary": failures,
        "failure_reason": preview_move_failure_reason(failures[-1].get("error")) if failures else None,
        "suggested_path": str(
            Path.home() / "Documents" / "Album Haven" / "Generated Previews"
        ),
        **({"unchanged": True} if unchanged else {}),
    }
    return JSONResponse(
        jsonable_encoder(payload),
        status_code=status_code,
        headers={"Cache-Control": "no-store, max-age=0"},
    )


def _publish_preview_storage_state(request: Request, state: Mapping[str, object]) -> None:
    policy = preview_storage_policy_from_mapping(state)
    request.app.state.generated_preview_storage_policy = policy
    _app_config(request)["_GENERATED_PREVIEW_STORAGE_POLICY"] = policy


def _preview_storage_repository(request: Request):
    repository = getattr(
        request.app.state, "generated_preview_storage_repository", None
    )
    if repository is None:
        raise RuntimeError("Generated preview storage is unavailable.")
    return repository


def _preview_storage_worker(request: Request):
    worker = getattr(request.app.state, "generated_preview_relocation", None)
    if worker is None:
        raise RuntimeError("Generated preview relocation is unavailable.")
    return worker


def _app_config(request: Request) -> dict[str, object]:
    config = getattr(request.app.state, "config", None)
    if not isinstance(config, dict):
        raise RuntimeError("Application configuration is unavailable.")
    return config


async def _queue_mail_action(request: Request, account_id: int, action: str):
    actor = request.state.current_actor
    if actor.account_id is None or actor.current_library_id is None:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    try:
        service = _mail_action_service(request)
    except Exception:
        return JSONResponse(
            {"detail": "Mail action is temporarily unavailable."}, status_code=503
        )
    try:
        method = service.queue_welcome if action == "welcome" else service.queue_password_reset
        return await run_in_threadpool(
            method,
            actor_account_id=actor.account_id,
            actor_session_id=actor.session_id,
            actor_authenticated_at=actor.authenticated_at,
            library_id=actor.current_library_id,
            target_account_id=account_id,
            request_ref=uuid4().hex,
        )
    except RecentAuthenticationRequired:
        return JSONResponse(
            {"detail": "Session expired. Sign in again."}, status_code=401
        )
    except PermissionError:
        return JSONResponse({"detail": "Action not permitted."}, status_code=403)
    except ValueError:
        return JSONResponse({"detail": "Mail action was invalid."}, status_code=400)
    except Exception:
        return JSONResponse(
            {"detail": "Mail action is temporarily unavailable."}, status_code=503
        )


async def _bounded_json_object(request: Request) -> dict[str, object] | None:
    if request.headers.get("content-type", "").split(";", 1)[0].strip().casefold() != "application/json":
        return None
    try:
        length = int(request.headers.get("content-length", "0"))
    except ValueError:
        return None
    if length < 2 or length > _MAX_BODY_BYTES:
        return None
    try:
        payload = await read_bounded_json_object(request, max_bytes=_MAX_BODY_BYTES)
    except (ValueError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


async def _load_roster(request: Request, *, target_account_id: int | None = None):
    actor = request.state.current_actor
    if actor.account_id is None or actor.current_library_id is None:
        return HTMLResponse("Action not permitted.", status_code=403)
    try:
        return await run_in_threadpool(
            _members_service(request).load_roster,
            actor_account_id=actor.account_id,
            library_id=actor.current_library_id,
            **({"target_account_id": target_account_id} if target_account_id is not None else {}),
        )
    except PermissionError:
        return HTMLResponse("Action not permitted.", status_code=403)
    except Exception:
        return HTMLResponse("Members & Access is temporarily unavailable.", status_code=503)


async def _render_admin(request: Request, template: str, **context) -> Response:
    try:
        csrf_token = issue_session_csrf(
            request.cookies.get(_SESSION_COOKIE), request.app.state.auth_policy_config
        )
    except (TypeError, ValueError):
        return HTMLResponse("Members & Access is temporarily unavailable.", status_code=503)
    if template == "admin-account-detail.html":
        context["access_editor"] = assignment_editor(context.get("member"), context["listener_defaults"])
    templates = getattr(request.app.state, "templates", _FALLBACK_TEMPLATES)
    response = await render_page(
        templates,
        request,
        template,
        {"request": request, "csrf_token": csrf_token,
         "runtime_asset_version": getattr(request.app.state, "runtime_asset_version", ""),
         **await load_appearance_context(request), **context},
    )
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


def _allowed_actions(request: Request, *, target_account_id: int | None = None,
                     protected_target: bool = False):
    actions = (("accounts.read",) if protected_target and not request.state.current_actor.is_bootstrap_owner
               else _ADMIN_ACTIONS)
    return allowed_actions_for_request(
        request, actions, target_account_id=target_account_id
    )


def _members_service(request: Request):
    existing = getattr(request.app.state, "admin_members_service", None)
    if existing is not None:
        return existing
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "admin_members_service", None)
        if existing is None:
            existing = PostgresAdminMembersService(request.app.state.auth_policy_config)
            request.app.state.admin_members_service = existing
    return existing


def _mutation_service(request: Request):
    existing = getattr(request.app.state, "admin_member_mutation_service", None)
    if existing is not None:
        return existing
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "admin_member_mutation_service", None)
        if existing is None:
            existing = PostgresAdminMemberMutationService(
                request.app.state.auth_policy_config
            )
            request.app.state.admin_member_mutation_service = existing
    return existing


def _reauthentication_service(request: Request):
    existing = getattr(request.app.state, "admin_reauthentication_service", None)
    if existing is not None:
        return existing
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "admin_reauthentication_service", None)
        if existing is None:
            existing = PostgresAdminReauthenticationService(
                request.app.state.auth_policy_config,
                audit_repository=PostgresSecurityAuditRepository(),
            )
            request.app.state.admin_reauthentication_service = existing
    return existing


def _mail_action_service(request: Request):
    existing = getattr(request.app.state, "admin_mail_action_service", None)
    if existing is not None:
        return existing
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "admin_mail_action_service", None)
        if existing is None:
            existing = PostgresAdminMailActionService(
                request.app.state.auth_policy_config
            )
            request.app.state.admin_mail_action_service = existing
    return existing


def _invitation_service(request: Request):
    existing = getattr(
        request.app.state, "admin_account_invitation_service", None
    )
    if existing is not None:
        return existing
    auth_config = request.app.state.auth_policy_config
    if not isinstance(auth_config, Mapping):
        raise RuntimeError("Invitation configuration is unavailable.")
    mail_config = _mail_config(request.app)
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(
            request.app.state, "admin_account_invitation_service", None
        )
        if existing is None:
            service_config = dict(auth_config)
            repository_config = getattr(
                request.app.state, "repository_config", None
            )
            if isinstance(repository_config, Mapping):
                database_url = repository_config.get(
                    "ALBUM_HAVEN_APP_DATABASE_URL"
                )
                if database_url:
                    service_config["ALBUM_HAVEN_APP_DATABASE_URL"] = database_url
            service_config["public_base_url"] = (
                mail_config.get("public_base_url")
                or auth_config.get("public_base_url")
            )
            existing = PostgresAdminAccountInvitationService(
                service_config,
                audit_repository=PostgresSecurityAuditRepository(),
            )
            request.app.state.admin_account_invitation_service = existing
    return existing


def _mail_config(app):
    existing = getattr(app.state, "mail_config", None)
    if existing is not None:
        if not isinstance(existing, Mapping):
            raise RuntimeError("Mail configuration is unavailable.")
        return existing
    from config import build_mail_config

    existing = build_mail_config()
    if not isinstance(existing, Mapping):
        raise RuntimeError("Mail configuration is unavailable.")
    app.state.mail_config = existing
    return existing


def _invitation_email_enabled(app) -> bool:
    try:
        return _mail_config(app).get("invitation_enabled") is True
    except Exception:
        return False


def _service(request: Request):
    injected = getattr(request.app.state, "admin_account_creation", None)
    if injected is not None:
        return injected
    existing = getattr(request.app.state, "admin_account_creation_service", None)
    if existing is not None:
        return existing
    lock = getattr(request.app.state, "auth_service_lock", None)
    if lock is None:
        lock = threading.Lock()
        request.app.state.auth_service_lock = lock
    with lock:
        existing = getattr(request.app.state, "admin_account_creation_service", None)
        if existing is not None:
            return existing
        config = request.app.state.auth_policy_config
        repository_config = getattr(
            request.app.state, "repository_config", config
        )
        service = AdminAccountCreationService(
            repository=PostgresAdminAccountRepository(repository_config),
            invitation_token_seconds=config["invitation_token_seconds"],
        )
        request.app.state.admin_account_creation_service = service
        return service


def _invalid():
    return JSONResponse({"detail": "Account request was invalid."}, status_code=400)


async def _deliver_pending_welcome(app, outbox_id: int) -> None:
    try:
        delivery = getattr(app.state, "welcome_delivery", None)
        if callable(delivery):
            result = await run_in_threadpool(delivery, outbox_id)
            if isawaitable(result):
                await result
            return
        from config import build_mail_config
        from music_app.services.auth_mail_outbox_postgres import (
            PostgresWelcomeOutboxService,
            deliver_welcome,
        )

        mail_config = build_mail_config()
        if mail_config.get("welcome_enabled") is not True:
            return
        repository_config = dict(mail_config)
        repository_config["ALBUM_HAVEN_APP_DATABASE_URL"] = app.state.auth_policy_config[
            "ALBUM_HAVEN_APP_DATABASE_URL"
        ]
        await deliver_welcome(
            outbox_id,
            config=mail_config,
            repository=PostgresWelcomeOutboxService(repository_config),
        )
    except Exception:
        # Account activation and the committed retryable outbox row are non-gating.
        return


async def _deliver_pending_invitation(app, delivery) -> None:
    try:
        callback = getattr(app.state, "invitation_delivery", None)
        if callable(callback):
            result = await run_in_threadpool(callback, delivery)
            if isawaitable(result):
                await result
            return
        from config import build_mail_config
        from music_app.services.auth_mail_outbox_postgres import (
            PostgresInvitationOutboxService,
            deliver_invitation,
        )

        mail_config = getattr(app.state, "mail_config", None)
        if not isinstance(mail_config, Mapping):
            mail_config = build_mail_config()
        if mail_config.get("invitation_enabled") is not True:
            return
        repository_config = getattr(app.state, "repository_config", None)
        if not isinstance(repository_config, Mapping):
            repository_config = dict(mail_config)
            repository_config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
                app.state.auth_policy_config["ALBUM_HAVEN_APP_DATABASE_URL"]
            )
        await deliver_invitation(
            delivery,
            config=mail_config,
            repository=PostgresInvitationOutboxService(repository_config),
        )
    except Exception:
        # The committed token and outbox row remain authoritative; delivery is
        # deliberately non-gating and can be retried through the admin flow.
        return


async def _deliver_pending_password_reset(app, delivery) -> None:
    try:
        runner = getattr(app.state, "password_reset_delivery", None)
        if callable(runner):
            result = await run_in_threadpool(runner, delivery)
            if isawaitable(result):
                await result
            return
        from config import build_mail_config
        from music_app.services.auth_mail_outbox_postgres import (
            PostgresPasswordResetOutboxService,
            deliver_password_reset,
        )

        mail_config = build_mail_config()
        if mail_config.get("password_reset_enabled") is not True:
            return
        repository_config = dict(mail_config)
        repository_config["ALBUM_HAVEN_APP_DATABASE_URL"] = (
            app.state.auth_policy_config["ALBUM_HAVEN_APP_DATABASE_URL"]
        )
        await deliver_password_reset(
            delivery,
            config=mail_config,
            repository=PostgresPasswordResetOutboxService(repository_config),
        )
    except Exception:
        # The committed token and outbox row are authoritative; send attempts
        # are deliberately non-gating and ambiguous failures are terminal.
        return
