"""Authenticated, bounded playback references and ownership contracts."""

import asyncio
from contextlib import asynccontextmanager, contextmanager
import logging
from pathlib import Path
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from music_app.routes.access_log_redaction import redact_access_log_paths
from music_app.routes.auth_asgi import _same_origin
from music_app.routes.bounded_json import JSONBodyTooLarge, read_bounded_json_object
from music_app.services.auth_session_csrf import matches_session_csrf
from music_app.services.capability_artwork import read_artwork, scaled_artwork
from music_app.services.lastfm import get_saved_lastfm_session, lastfm_scrobbling_available, scrobble_track
from music_app.services.lastfm_sync_bridge import (
    persist_measured_playback_completion,
    prepare_handoff_completion,
    record_playback_session_complete,
)
from music_app.services.listen_history import (
    append_listen_history_entry,
    is_meaningful_listen_session,
    update_listen_history_entry,
)
from music_app.services.mp3_stream_map import prepare_mp3_stream_maps
from music_app.services.musicbrainz_correction_display import with_corrected_listen_names
from music_app.services.playback_references import PlaybackContractError, PlaybackReferenceService
from music_app.services.playback_claims_postgres import PostgresPlaybackClaims, validate_taker
from music_app.services.playback_handover import GONE
from music_app.services.playback_io import run_playback_io
from music_app.services.playback_session_payloads import normalize_playback_track_payload
from music_app.services.policy_asgi import allowed_actions_for_request, require_action


router = APIRouter()
logger = logging.getLogger(__name__)
_SESSION_COOKIE = "__Host-album_haven_session"
_SCROBBLING_ACTIONS = ("integration.lastfm.now_playing", "integration.lastfm.scrobble")
_SCROBBLE_ACTION = "integration.lastfm.scrobble"
LISTEN_REPLAY_ACTION = "playback.session.complete.replay"
# The Android 13+ media card fills its width with the artwork; larger only costs bytes.
_NOTIFICATION_ARTWORK_EDGE = 768
# Where a slow artwork answer spent its time: waiting for a thread (with the reference service's set-up)
# and finding the cover, then waiting for another, reading, and decoding with scaling. Sending is outside
# the route and not in it.
_ARTWORK_TIMINGS = ("lookup_wait_ms", "lookup_ms", "image_wait_ms", "read_ms", "scale_ms")
# A claim heartbeat every ten seconds, or an artwork answer, is logged only when it is this slow.
_QUIET_STEP_LOG_MS = 1000
# How long Play here waits for the playing client to say anything before it is refused.
HANDOVER_ANSWER_SECONDS = 1.5
# How long a confirmed Play here listens for its own client's disconnect before it hands over.
CLIENT_LEFT_READ_SECONDS = 0.02
# How long a plain press waits for a paused holder's word that nothing of it sounds: its output's drain.
YIELD_ANSWER_SECONDS = 1.5
# How long a renewal, once its claim is renewed, still waits for its Last.fm lookup. A later lookup is not
# said, and the client leaves listen writes to the server's own answer (Sandbox1, 2026-12-08: waiting for it
# made renewals 1.2 s).
SCROBBLING_ANSWER_WAIT_SECONDS = 0.05
ARTWORK_PREFIX = "/playback/artwork/"
# A resume token never expires, and its payload names library files.
redact_access_log_paths(ARTWORK_PREFIX)


def playback_config(request):
    return {**request.app.state.config, **request.app.state.auth_policy_config}


async def playback_call(function, *args, **kwargs):
    """Runs a playback step on playback's own threads and connections (`run_playback_io`), never behind
    the shared thread pool's browse and background work."""
    try:
        return await run_playback_io(function, *args, **kwargs)
    except PlaybackContractError as error:
        headers = {"Retry-After": str(error.retry_after)} if error.retry_after else None
        raise HTTPException(error.status_code, str(error), headers=headers) from None


async def reference_call(request, call):
    """Runs ``call`` on a PlaybackReferenceService built inside the same guarded call, so a
    misconfigured reference key answers 503 instead of escaping as an unhandled error."""
    return await playback_call(lambda: call(PlaybackReferenceService(playback_config(request))))


async def playback_payload(request: Request) -> dict:
    try:
        payload = await read_bounded_json_object(request)
    except JSONBodyTooLarge:
        raise HTTPException(413, "Playback request is too large.") from None
    if not payload or type(payload.get("protocol")) is not int or payload["protocol"] != 1:
        raise HTTPException(400, "Invalid playback request.")
    return payload


@asynccontextmanager
async def timed_playback_step(step: str, *keys: str):
    """Logs one path-free line with the step's answer status, elapsed milliseconds and ``keys``.

    The caller sets each key to a count or flag, never a name or token, in the yielded dict; a key
    left unset logs ``-``, so every line of a step has the same keys. Setting ``quiet`` skips a step
    answered within ``_QUIET_STEP_LOG_MS``, as a claim heartbeat is. A refusal logs its HTTP
    status, any other failure 500.
    """
    fields: dict[str, object] = dict.fromkeys(keys, "-")
    started_at = time.perf_counter()
    status = 500
    try:
        yield fields
        status = 200
    except HTTPException as error:
        status = error.status_code
        raise
    finally:
        elapsed_ms = _ms_since(started_at)
        if not (fields.pop("quiet", False) and elapsed_ms < _QUIET_STEP_LOG_MS):
            extra = "".join(f" {key}={value}" for key, value in fields.items())
            logger.info("Playback %s timing status=%s elapsed_ms=%s%s", step, status, elapsed_ms, extra)


def _ms_since(started_at: float) -> int:
    return round((time.perf_counter() - started_at) * 1000)


@contextmanager
def _timed_part(fields: dict[str, object], key: str):
    """Sets ``key`` to the part's milliseconds, also when it fails."""
    started_at = time.perf_counter()
    try:
        yield
    finally:
        fields[key] = _ms_since(started_at)


@router.post("/playback/refs")
async def playback_refs(request: Request) -> JSONResponse:
    async with timed_playback_step("refs", "tracks", "cue_tracks") as timing:
        payload = await playback_payload(request)
        tracks = payload.get("tracks")
        if not isinstance(tracks, list) or not 1 <= len(tracks) <= 100:
            raise HTTPException(400, "Invalid playback reference batch.")
        timing["tracks"] = len(tracks)
        # A refusal (404) names no track, so the line says whether CUE tracks were asked for.
        timing["cue_tracks"] = sum(isinstance(track, dict) and "cueSegmentRef" in track for track in tracks)
        media: list[Path] = []
        result = await reference_call(request, lambda service: service.issue_batch(
            request.state.current_actor, tracks, on_media=media.append))
    # The queue's tracks are what plays next: their MP3 maps are read now, in the background, so a
    # start or a jump to any of them streams at once instead of scanning the file first. A browser
    # asking only for resume tokens to keep (`prepare: false`) reads nothing.
    if payload.get("prepare") is not False:
        _prepare_streams(media)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


_preparing: set[asyncio.Task[None]] = set()


def _prepare_streams(paths: list[Path]) -> None:
    mp3_paths = [path for path in paths if path.suffix.lower() == ".mp3"]
    if not mp3_paths:
        return

    # The kept maps in one query and the rest scanned and kept in one transaction, off the loop.
    task = asyncio.create_task(asyncio.to_thread(prepare_mp3_stream_maps, mp3_paths))
    _preparing.add(task)
    task.add_done_callback(_preparing.discard)


@router.post("/playback/refs/resume")
async def resume_playback_refs(request: Request) -> JSONResponse:
    """Fresh references for the resume tokens a player persisted instead of references or paths."""
    async with timed_playback_step("refs resume"):
        payload = await playback_payload(request)
        result = await reference_call(request, lambda service: service.exchange_resume_tokens(
            request.state.current_actor, payload.get("tracks"), include_path=payload.get("includePath") is True))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get(ARTWORK_PREFIX + "{resume_token}")
async def playback_artwork(request: Request, resume_token: str) -> Response:
    """A resume token's cover, re-encoded at media-notification size; no path in the URL or any answer."""
    async with timed_playback_step("artwork", *_ARTWORK_TIMINGS) as timing:
        timing["quiet"] = True

        asked_at = time.perf_counter()

        def look_up(service):
            timing["lookup_wait_ms"] = _ms_since(asked_at)
            with _timed_part(timing, "lookup_ms"):
                return service.resolve_artwork(request.state.current_actor, resume_token)

        path = await reference_call(request, look_up)
        found_at = time.perf_counter()

        def draw():
            timing["image_wait_ms"] = _ms_since(found_at)
            with _timed_part(timing, "read_ms"):
                payload = read_artwork(path)
            with _timed_part(timing, "scale_ms"):
                return scaled_artwork(payload, max_edge=_NOTIFICATION_ARTWORK_EDGE, image_format="JPEG")

        image = await run_in_threadpool(draw)
    # The token names a track, not an image revision, so a changed cover shows within the hour.
    return Response(image, media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})


@router.get("/playback/state")
async def playback_state(request: Request, client_id: str = "", include_path: bool = False):
    hub = request.app.state.playback_pcm_registry.handover
    result = await playback_call(PostgresPlaybackClaims(playback_config(request)).get,
        request.state.current_actor, client_id, include_path=include_path, reachable=hub.connected)
    # The answer named a member of this library, so it also names who this device's stored listens
    # belong to; without a reference key nothing can sign it, and no replay could be accepted either.
    actor = request.state.current_actor
    try:
        result["listenOwner"] = await reference_call(
            request, lambda service: service.listen_owner(actor.account_id, actor.current_library_id))
    except HTTPException as unavailable:
        if unavailable.status_code != 503:
            raise
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.put("/playback/state")
async def acquire_playback(request: Request):
    # A first claim gates a start's first sound; a heartbeat renews one already held.
    async with timed_playback_step("claim", "renew", "scrobbling_ms") as timing:
        payload = await playback_payload(request)
        # "paused": a renewal of a holder that keeps its claim through a pause.
        if payload.get("state") not in ("playing", "paused"):
            raise HTTPException(400, "Invalid playback state.")
        if payload.get("confirm") is not None:
            if (payload["confirm"] is not True or payload.get("takeover") is not True or payload["state"] != "playing"
                    or type(payload.get("silencesItself", False)) is not bool
                    or payload.keys() - {"protocol", "state", "clientId", "clientSurface", "takeover", "confirm",
                                         "silencesItself"}):
                raise HTTPException(400, "Invalid playback handover.")
            return await _confirmed_takeover(request, payload)
        renews = payload.get("claimToken") is not None
        timing["renew"] = timing["quiet"] = renews
        claimed = _ClaimedTrack(request, payload)
        claims = PostgresPlaybackClaims(playback_config(request))
        # Beside the renewal, never before or after it: it once added 0.5-0.9 s to every heartbeat.
        lookup = _start_scrobbling_lookup(request) if renews else None

        def acquire(**yielded):
            return playback_call(claimed.acquire, claims, **yielded)

        try:
            result = await acquire()
        except HTTPException as refused:
            # A start refused for a holder (no draining page to wait for) asks it once whether it plays.
            if refused.status_code != 409 or refused.headers or renews or payload.get("handoff") is not None:
                raise
            result = await _start_over_quiet_holder(request, claims, payload.get("clientId"), acquire, refused)
        finally:
            _prepare_streams(claimed.media)
        if not renews:
            _tell_others_claimed(request, payload.get("clientId"))
        scrobbling = await _scrobbling_answer(lookup, timing)
    return JSONResponse({**result, **claimed.reference, **scrobbling}, headers={"Cache-Control": "no-store"})


def _start_scrobbling_lookup(request):
    started_at = time.perf_counter()
    lookup = asyncio.ensure_future(_scrobbling_status(request))
    lookup.started_at = started_at
    # A renewal that fails or answers first leaves it running: its outcome is never left unread.
    lookup.add_done_callback(lambda done: done.cancelled() or done.exception())
    return lookup


async def _scrobbling_answer(lookup, timing):
    """The renewal's `scrobbling` field: its lookup's answer if it is in within a moment of the renewal,
    else nothing (the client then leaves listen writes to the server's own answer)."""
    if lookup is None:
        return {}
    done, _pending = await asyncio.wait({lookup}, timeout=SCROBBLING_ANSWER_WAIT_SECONDS)
    if not done:
        timing["scrobbling_ms"] = "late"
        return {}
    timing["scrobbling_ms"] = round((time.perf_counter() - lookup.started_at) * 1000)
    return lookup.result()


def _tell_others_claimed(request, client_id):
    """The account's other connected clients hear at once that a client took playback."""
    account_id = getattr(request.state.current_actor, "account_id", None)
    if account_id is not None:
        request.app.state.playback_pcm_registry.handover.tell_others(
            account_id, client_id, {"type": "playback-claimed"})


async def _start_over_quiet_holder(request, claims, client_id, acquire, refused):
    """A plain press while another client holds the claim asks that holder over its socket. It starts, over
    that holder's claim only, on the holder's word that nothing of it sounds (given from its output's real
    state, its claim dropped as it says so), or when the holder is gone: no socket, or no word at all in
    time. A holder that plays declines, and the press is refused: Play here takes it over.
    """
    hub = request.app.state.playback_pcm_registry.handover
    observed = await playback_call(claims.holder, request.state.current_actor)
    if observed["client_id"] in (None, client_id) or observed["silent"]:
        raise refused
    holder = (observed["account_id"], observed["library_id"], observed["client_id"])
    taken = False
    try:
        answer = await hub.yielded(*holder, timeout=YIELD_ANSWER_SECONDS)
        # A holder that has just claimed may still be opening its socket: not gone yet.
        if answer == "declined" or (answer == GONE and observed["fresh"]
                                    and not hub.connected(observed["account_id"], observed["client_id"])):
            raise refused
        result = await acquire(yielded_digest=observed["digest"])
        taken = True
        return result
    finally:
        await hub.settled(*holder, taken=taken)


class _ClaimedTrack:
    """The claim's track and what the answer adds to it. A start is one request (the shortened wait): a
    browser without a reference names its song by path, and the same playback-lane call issues its reference
    and takes the claim, so the claim does not read again the file row the issue has just read.
    """

    def __init__(self, request, payload):
        self._request, self._payload = request, payload
        self.track = payload.get("track")
        self.reference: dict[str, str] = {}
        self.media: list[Path] = []
        self._issue_path = isinstance(self.track, dict) and "path" in self.track
        if self._issue_path and (payload.get("clientSurface") != "private_web" or "playbackRef" in self.track):
            raise HTTPException(400, "Invalid playback request.")

    def acquire(self, claims, **yielded):
        """Runs on the playback lane."""
        request, payload = self._request, self._payload
        actor = request.state.current_actor
        if self._issue_path:
            self._issue_path = False
            issued = PlaybackReferenceService(playback_config(request)).issue_batch(
                actor, [{"clientKey": "claim", "path": self.track["path"]}], on_media=self.media.append)
            issued_track = issued["tracks"][0]
            reference = issued_track["playbackRef"]
            named = {key: value for key, value in self.track.items() if key != "path"}
            self.track = {**named, "playbackRef": reference}
            self.reference = {"playbackRef": reference, "referenceExpiresAt": issued["expiresAt"]}
            if "sampleRate" in issued_track:
                self.reference["sampleRate"] = issued_track["sampleRate"]
            # The resume token lets the page save its song at once, not after the queue's token batch
            # (FTC-PLAYER-015). A CUE segment has none.
            if "resumeToken" in issued_track:
                self.reference["resumeToken"] = issued_track["resumeToken"]
        return claims.acquire(actor, client_id=payload.get("clientId"),
            client_surface=payload.get("clientSurface"), track=self.track,
            claim_token=payload.get("claimToken"), handoff=payload.get("handoff"),
            takeover=payload.get("takeover", False), position=payload.get("position"),
            silences_itself=payload.get("silencesItself", False), paused=payload["state"] == "paused",
            reference_issued=bool(self.reference), **yielded)


@asynccontextmanager
async def _client_leave_listener(request):
    """Listens for this request's disconnect from the moment Play here is confirmed, beside the holder's answer.
    Starlette's is_disconnected reads only a message that needs no await at all, and a receive passed through
    the @app.middleware("http") layers takes several loop turns: read only at the check, under load it missed a
    disconnect that had already come (test_a_disconnect_that_came_during_the_ask_is_seen_however_slow_its_read)."""
    listener = asyncio.ensure_future(request.receive())
    try:
        yield listener
    finally:
        if not listener.done():
            listener.cancel()
            # Its cancellation ends inside this request; a cancellation of the request itself still propagates.
            await asyncio.wait({listener})
        if not listener.cancelled():
            listener.exception()  # read: a failed receive is the client's, never this response's


async def _client_left(listener) -> bool:
    """Whether the client already closed this request: what the listener read, or reads within the window."""
    if not listener.done():
        await asyncio.wait({listener}, timeout=CLIENT_LEFT_READ_SECONDS)
    if not listener.done() or listener.cancelled() or listener.exception() is not None:
        return False
    return listener.result().get("type") == "http.disconnect"


async def _confirmed_takeover(request, payload):
    """playback.claim.takeover, confirmed: the holder stops and says what sounds and where. Without its word
    that it is silent the press is refused: nothing starts without an answer."""
    claims, actor = PostgresPlaybackClaims(playback_config(request)), request.state.current_actor
    hub = request.app.state.playback_pcm_registry.handover
    client_id = payload.get("clientId")
    async with timed_playback_step("handover", "confirmed", "ask_ms") as timing, \
            _client_leave_listener(request) as client_leave:
        await playback_call(validate_taker, client_id, payload.get("clientSurface"))
        observed = await playback_call(claims.holder, actor)
        # A pause gives the claim back while the other tab still shows Play here: it is asked all the same.
        # With no claim but a last-played record nobody is asked: its song goes on where it was last heard.
        paused = observed["client_id"] is None and not observed["silent"]
        if paused:
            released = hub.released(observed["account_id"], observed["library_id"])
            if released is None:
                return JSONResponse(await playback_call(claims.get, actor, client_id),
                    headers={"Cache-Control": "no-store"})
            observed = {**observed, "client_id": released[0], "digest": released[1]}
        holder = (observed["account_id"], observed["library_id"], observed["client_id"])
        asked_at = time.perf_counter()
        answer = None
        taken = False
        if observed["client_id"] != client_id and not observed.get("silent"):
            answer = await hub.ask(*holder, accepts=lambda token: claims.holds(observed, token),
                timeout=HANDOVER_ANSWER_SECONDS)
        # A holder that is gone (no socket, no word at all) plays nowhere that can be reached: its song goes on
        # here from its last known place, and it stops once it reaches the server again.
        gone = answer == GONE and not (observed.get("fresh") and not hub.connected(observed["account_id"], observed["client_id"]))
        if answer == GONE:
            answer = None
        timing["ask_ms"] = round((time.perf_counter() - asked_at) * 1000)
        try:
            if paused and not (answer and answer["track"]):
                return JSONResponse(await playback_call(claims.get, actor, client_id),
                    headers={"Cache-Control": "no-store"})
            if answer is None and not gone and not observed.get("silent"):
                raise HTTPException(409, "Playback is active on another client.")
            # A taker that stopped waiting can never play the claim: the holder plays on instead. Hosted
            # FTC-PLAYBACK-TAKEOVER-006 under full CPU load: Play here was read 10.7 s after it was sent, the
            # browser had given up at 10 s, and the late grant silenced the holder for a taker that never sounded.
            if await _client_left(client_leave):
                raise HTTPException(409, "Play here was withdrawn.")
            result = await playback_call(claims.hand_over, actor, client_id=client_id,
                client_surface=payload.get("clientSurface"), observed=observed, answer=answer,
                silences_itself=payload.get("silencesItself", False), gone=gone)
            taken = True
        finally:
            await hub.settled(*holder, taken=taken)
        timing["confirmed"] = result["confirmed"]
        _tell_others_claimed(request, client_id)
        # A client of this same account and library: the one tab the taker may silence in its own browser.
        result = {**result, "previousClientId": observed["client_id"]}
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


async def _scrobbling_status(request):
    """`scrobbling.available`: whether this claim's now-playing and scrobble writes can reach Last.fm.

    Only a renewal says it: a start is answered without waiting for the lookup, which took over half of a
    claim's time (the shortened wait).

    True only when the actor may send both, the Last.fm API is configured and the account holds a
    session; it reveals nothing else. Omitted when it cannot be read, so clients fall back to the
    writes' own `account_scoped_scrobble_unavailable` answer.
    """
    allowed = allowed_actions_for_request(request, _SCROBBLING_ACTIONS)
    if not all(allowed.allows(action) for action in _SCROBBLING_ACTIONS):
        return {"scrobbling": {"available": False}}
    try:
        available = await run_playback_io(lastfm_scrobbling_available, playback_config(request),
            account_id=request.state.current_actor.account_id)
    except Exception as error:
        logger.warning("Last.fm scrobbling availability could not be read for a playback claim (%s).",
            type(error).__name__)
        return {}
    return {"scrobbling": {"available": bool(available)}}


@router.post("/playback/state/handoff")
async def stage_playback_handoff(request: Request):
    payload = await playback_payload(request)
    config = playback_config(request)
    if (not _same_origin(request, config)
            or not matches_session_csrf(
                request.cookies.get(_SESSION_COOKIE), payload.get("csrf_token"), config
            )):
        raise HTTPException(400, "Invalid playback request.")
    handoff = payload.get("handoff")
    if not isinstance(handoff, dict) or set(handoff) != {"id", "token"}:
        raise HTTPException(400, "Invalid playback handoff.")
    if "completion" not in payload:
        raise HTTPException(400, "Invalid playback completion.")
    completion = payload.get("completion")
    if completion is not None:
        if not isinstance(completion, dict):
            raise HTTPException(400, "Invalid playback completion.")
        # Recording the listen is the same write as /playback/session/complete, naming its track the same way.
        await require_action("integration.lastfm.complete")(request)
        completion = await resolve_listen_track(request, completion)
    actor = request.state.current_actor
    try:
        entry, completion_digest = prepare_handoff_completion(
            completion,
            user_timezone="UTC",
            account_id=actor.account_id,
            library_id=actor.current_library_id,
            is_meaningful_listen_session=is_meaningful_listen_session,
        )
    except ValueError as error:
        raise HTTPException(getattr(error, "status_code", 400), str(error)) from None

    # The listen the completion is stored as: its own, or the one it continues.
    stored = {}

    def persist_completion(connection, account_id, library_id):
        stored["listen"] = persist_measured_playback_completion(
            config, entry, account_id=account_id, library_id=library_id, connection=connection,
            append_listen_history_entry=append_listen_history_entry, handoff_id=handoff.get("id"),
        )

    try:
        result = await playback_call(PostgresPlaybackClaims(config).stage_handoff,
            actor, client_id=payload.get("clientId"),
            claim_token=payload.get("claimToken"), handoff_id=handoff.get("id"),
            handoff_token=handoff.get("token"),
            completion_digest=completion_digest,
            persist_completion=persist_completion if entry is not None else None)
    except ValueError as error:
        raise HTTPException(getattr(error, "status_code", 400), "Invalid playback completion.") from None
    if stored.get("listen") is not None and allowed_actions_for_request(request, (_SCROBBLE_ACTION,)).allows(_SCROBBLE_ACTION):
        await _scrobble_staged_completion(config, completion, stored["listen"], actor)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


async def _scrobble_staged_completion(config, completion, entry, actor):
    """Submits a committed handoff listen to Last.fm; the handoff stays staged whatever happens.

    A failure leaves the stored listen marked as not yet scrobbled, for a later retry.
    """
    try:
        lastfm_session = await run_in_threadpool(get_saved_lastfm_session, config, account_id=actor.account_id)
        await run_in_threadpool(
            record_playback_session_complete,
            config,
            completion,
            account_id=actor.account_id,
            library_id=actor.current_library_id,
            lastfm_session=lastfm_session,
            user_timezone="UTC",
            normalize_playback_track_payload=normalize_playback_track_payload,
            is_meaningful_listen_session=is_meaningful_listen_session,
            append_listen_history_entry=append_listen_history_entry,
            update_listen_history_entry=update_listen_history_entry,
            scrobble_track=scrobble_track,
            log_lastfm_scrobble_event=lambda *_args, **_kwargs: None,
            persisted_entry=entry,
        )
    except Exception as error:
        logger.warning("A staged playback handoff's Last.fm submission failed (%s).", type(error).__name__)


@router.delete("/playback/state")
async def release_playback(request: Request):
    payload = await playback_payload(request)
    released = await playback_call(PostgresPlaybackClaims(playback_config(request)).release,
        request.state.current_actor, client_id=payload.get("clientId"), claim_token=payload.get("claimToken"))
    if released:
        request.app.state.playback_pcm_registry.handover.remember_release(**released)
    return JSONResponse({"protocol": 1}, headers={"Cache-Control": "no-store"})


class ListenOwnerMismatch(Exception):
    """An outbox replay names another account or library than the session's: the device keeps it."""


async def require_listen_write_authority(request, payload):
    """The payload to record once its sender may write this listen.

    A live write needs the playback claim. An outbox replay (`replay: true`) needs, instead of any
    claim, the listen owner its device stamped on it, naming this session's account and current
    library; it never takes, renews or affects a claim.
    """
    if payload.get("replay") is not True:
        await require_playback_claim(request, payload)
        return payload
    await require_action(LISTEN_REPLAY_ACTION)(request)
    token = payload.get("listenOwner")
    try:
        await reference_call(request, lambda service: service.require_listen_owner(
            request.state.current_actor, token))
    except HTTPException as refused:
        if refused.status_code == 403:
            raise ListenOwnerMismatch() from None
        raise
    return {key: value for key, value in payload.items() if key not in ("replay", "listenOwner")}


async def require_playback_claim(request, payload):
    await playback_call(PostgresPlaybackClaims(playback_config(request)).require_claim,
        request.state.current_actor, client_id=payload.get("clientId"), claim_token=payload.get("claimToken"))


async def resolve_listen_track(request, payload, *, replay=False):
    """The listen write's track, named as the player shows it (its shown MusicBrainz corrections, so
    Last.fm, the stored listen and the retry queue all carry them; see `_resolve_listen_reference`)."""
    resolved = await _resolve_listen_reference(request, payload, replay=replay)
    library_id = getattr(getattr(request.state, "current_actor", None), "current_library_id", None)
    return await run_in_threadpool(with_corrected_listen_names, playback_config(request), resolved,
                                   library_id=library_id)


async def _resolve_listen_reference(request, payload, *, replay=False):
    """A listen write names its track by the browser's `path` or by a native `playbackRef`, never both;
    a replayed native listen may instead name it by its `resumeToken`, which outlives a reference.

    A physical reference or a token resolves exactly as a PCM open does and becomes the inventory
    path the browser sends for the same track, so the stored listen is identical. A logical (CUE)
    reference becomes the ordinary track ID; the physical CUE image path is never attributed.
    `cover_path` is never stored.
    """
    names = [key for key in ("playbackRef", "resumeToken") if key in payload]
    if not names:
        if "canonical_match" in payload and not payload.get("path") and not payload.get("track_ref"):
            raise HTTPException(400, "Invalid playback request.")
        return payload
    if (len(names) > 1 or "path" in payload or "cover_path" in payload or "canonical_match" in payload
            or (names == ["resumeToken"] and not replay)):
        raise HTTPException(400, "Invalid playback request.")
    await require_action("library.media.read")(request)
    actor = request.state.current_actor
    resolved = {key: value for key, value in payload.items() if key not in names}
    if names == ["resumeToken"]:
        resolved["path"] = await reference_call(request, lambda service: service.resolve_resume_library_path(
            actor, payload["resumeToken"]))
        return resolved
    identity = await reference_call(request, lambda service: service.resolve_listen_identity(
        actor, payload["playbackRef"]))
    if "library_track_id" in identity:
        resolved["canonical_match"] = identity
    else:
        resolved.update(identity)
    return resolved
