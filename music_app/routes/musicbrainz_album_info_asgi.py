"""MusicBrainz Info: one album's MusicBrainz release, read, verified and saved from the album menu.

Plain ``def`` routes: the keyed reads, the bounded provider lookups and the one save transaction run in
the threadpool, after the private-route boundary has authorized ``library.album_identity.edit``. Pasted text alone is
read ``async``, for its bounded body, and handed to the threadpool."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from functools import partial
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from music_app.routes.bounded_json import JSONBodyTooLarge, read_bounded_json_object
from music_app.services.album_connected_resources import DISCOGS, MUSICBRAINZ, WEB, ConnectedResources
from music_app.services.album_given_page import (
    ASKING, CLAUDE_OFF, FACTS_ONLY, FAILED, FEW_FIT, FITS, NOT_PUBLIC, NOTHING_PASTED, PASTE_UNREAD, PASTED_TEXTS, SAVED, UNREAD,
    check_pasted_text, check_web_page, without_claude)
from music_app.services.album_pasted_info import PASTE_LIMIT_BYTES
from music_app.services.album_linked_pages import LinkedPages
from music_app.services.album_page_lists_postgres import AlbumPageListStore
from music_app.services.album_page_requests_postgres import AlbumPageRequests
from music_app.services.album_research_check import web_address
from music_app.services.album_research_keys import has_claude_key
from music_app.services.album_research_links import site_of
from music_app.services.album_research_pages import public_address
from music_app.services.album_suggested_matches import SuggestedMatches
from music_app.services.album_web_page import DISCOGS_SITE, AlbumWebPageRepository
from music_app.services.musicbrainz_album_info import artist_line, verify_reference
from music_app.services.musicbrainz_correction_kinds import ARTIST_RENAME_KIND, KINDS
from music_app.services.musicbrainz_enrichment_worker import discogs_client

router = APIRouter(prefix="/api/musicbrainz/albums/identity")

_MAX_KEY = 1024
_MAX_REVISION = 64
# Verifying asks at most five lookups (group, release, its group, editions, the chosen edition).
_DEADLINE_SECONDS = 10.0
# What confirming a tag source approves: changes of tags. A rename of the artist everywhere stays its own decision.
_TAG_KINDS = frozenset(KINDS) - {ARTIST_RENAME_KIND}


@router.get("")
def read_album_identity(request: Request, album_key: str = ""):
    """What the modal opens with, and ``resources``: every source the album is connected to. ``discogs_given``: the Discogs
    release its owner connected last, where there is one; it is read only then. Asks no provider."""
    actor_id = _actor_id(request, album_key)
    info = _guarded(request, "read", lambda: _repository(request).read(album_key=album_key, actor_account_id=actor_id))
    if info is None:
        raise HTTPException(404, "Album was not found.")
    library_id = _context(request, album_key, actor_id)["library_id"]
    album = {"library_id": library_id, "album_key": album_key}
    resources = _guarded(request, "read", lambda: _resources(request).list(**album))
    given = _guarded(request, "read", lambda: _repository(request).given_discogs_release(**album)) if any(
        row["source"] == WEB and site_of(row["url"]) == DISCOGS_SITE for row in resources) else None
    return {**info, "resources": resources, "discogs_given": given}


@router.post("/verify")
def verify_album_identity(request: Request, body: dict):
    """Body ``{"album_key", "reference"}``: what saving it would make of the album. Writes nothing."""
    if set(body) != {"album_key", "reference"} or not isinstance(body["reference"], str):
        raise HTTPException(400, "Invalid MusicBrainz reference request.")
    actor_id = _actor_id(request, body["album_key"])
    context = _context(request, body["album_key"], actor_id)
    verified = _verify(request, body["reference"], context)
    return _answer(verified, context)


@router.get("/web-page")
def read_album_web_page(request: Request, album_key: str = ""):
    """How the album stands with the page its owner gave, ``{state, url, message, fit, connected}``, and ``resources``, every
    source it is connected to (``album_connected_resources``), and ``matches``, the MusicBrainz releases suggested for it,
    each beside its files (``album_suggested_matches``). Keyed reads; asks nobody."""
    context = _context(request, album_key, _actor_id(request, album_key))
    album = {"library_id": context["library_id"], "album_key": album_key}
    return _guarded(request, "read", lambda: {
        **_page_requests(request).link(**album), "resources": _resources(request).list(**album),
        "matches": _suggested(request).list(**album, artist=context["local_artist"], year=context["album"]["year"])})


@router.post("/web-page/paste")
async def paste_album_web_page(request: Request):
    """Body ``{"album_key", "url", "text"}``: text its owner copied from that page (a track list, the page's text or its
    source), read by the app and connected as a page it downloaded would be. ``{"status": "saved"}`` with ``message`` when
    only facts were taken; ``few_fit`` with ``fit``; ``asking`` while Claude reads a text the app found no list in; or
    ``failed`` with ``message``. With ``"confirmed": true`` it is connected as far as it fits. The text is not kept."""
    try:
        body = await read_bounded_json_object(request, max_bytes=PASTE_LIMIT_BYTES + 8_192)
    except JSONBodyTooLarge:
        raise HTTPException(413, "This text is too long: paste up to 2 MB.") from None
    keys = set(body or ())
    confirmed = keys == {"album_key", "url", "text", "confirmed"} and body["confirmed"] is True
    if not (confirmed or keys == {"album_key", "url", "text"}) or not isinstance(body["url"], str) or not isinstance(body["text"], str):
        raise HTTPException(400, "Invalid pasted text request.")
    return await run_in_threadpool(_paste, request, body["album_key"], body["url"], body["text"], confirmed)


def _paste(request: Request, album_key: object, url: str, text: str, confirmed: bool) -> dict[str, object]:
    actor_id = _actor_id(request, album_key)
    context = _context(request, album_key, actor_id)
    album = {"library_id": context["library_id"], "album_key": album_key}
    now = datetime.now(timezone.utc)
    files = _guarded(request, "read", lambda: _web_pages(request).one_copy(**album))
    page = check_pasted_text(url, text, {**context["album"], **files, "artist": context["local_artist"]})
    if page["status"] != "ok":
        raise HTTPException(422, "That is not the address of a web page.")
    held = page.pop("text")
    if page["outcome"] in (FITS, FACTS_ONLY) and not page["unsure"] or confirmed and page["outcome"] == FEW_FIT:
        _guarded(request, "save", lambda: _web_pages(request).choose(**album, page=page, account_id=actor_id, now=now, request_ref=uuid4().hex))
        return {"status": SAVED, "message": page["match_note"] if page["outcome"] == FACTS_ONLY else None}
    return _guarded(request, "save", lambda: _wait_for_page(request, page, album, account_id=actor_id, now=now, pasted=held))


@router.put("/web-page")
def save_album_web_page(request: Request, body: dict):
    """Body ``{"album_key", "url"}``: the album is connected to that page. ``{"status": "saved"}`` when half of its songs are on
    it; else ``few_fit`` with ``fit``, ``asking`` while Claude reads a page our own reader found no list on, or ``failed`` with
    ``message``. With ``"confirmed": true`` the page is connected as far as it is known, and nobody is asked.
    A Discogs address must be a release that Discogs has, also when confirmed; the release is stored with it.
    ``{"album_key", "refuse"}``: the page of that address, which the album shows, is taken off and not proposed again.
    The server reads the page again and trusts nothing the client says about it."""
    keys = set(body)
    refused, confirmed = keys == {"album_key", "refuse"}, keys == {"album_key", "url", "confirmed"} and body["confirmed"] is True
    address = body.get("refuse" if refused else "url")
    if not (refused or confirmed or keys == {"album_key", "url"}) or not isinstance(address, str):
        raise HTTPException(400, "Invalid web page request.")
    album_key = body["album_key"]
    actor_id = _actor_id(request, album_key)
    context = _context(request, album_key, actor_id)
    album = {"library_id": context["library_id"], "album_key": album_key}
    now = datetime.now(timezone.utc)

    def choose(page: dict[str, object], release: dict[str, object] | None = None) -> dict[str, object]:
        _guarded(request, "save", lambda: _web_pages(request).choose(
            **album, page=page, discogs_release=release, refused=refused, account_id=actor_id, now=now, request_ref=uuid4().hex))
        return {"status": SAVED}

    if refused:
        return choose({"url": address})
    url = web_address(address) or address
    on_discogs = site_of(url) == DISCOGS_SITE
    known = _guarded(request, "read", lambda: _page_requests(request).read_page(**album, url=url)) if confirmed and not on_discogs else None
    page = known or _read_web_page(request, address, context, album_key)
    if page["status"] != "ok":
        raise HTTPException(422, "That is not the address of a web page.")
    release = page.pop("discogs_release", None)
    if on_discogs and release is None:
        raise HTTPException(422, page["problem"])
    if confirmed or page["outcome"] == FITS:
        return choose(page, release)
    return _guarded(request, "save", lambda: _wait_for_page(request, page, album, account_id=actor_id, now=now))


def _wait_for_page(request: Request, page: dict[str, object], album: dict[str, object], *, account_id: int, now: datetime,
                   pasted: str | None = None) -> dict[str, object]:
    """What becomes of a page our own reader did not connect. ``pasted``: the text of a paste, which Claude gets in place
    of opening the page, where the app could not make out a list (``unsure``)."""
    requests, few = _page_requests(request), page["outcome"] == FEW_FIT
    message = None if few else page["problem"]
    # A Discogs release was read whole: Claude would find no other list there.
    if page["outcome"] == UNREAD and page["site"] != DISCOGS_SITE if pasted is None else page["unsure"]:
        worker = getattr(request.app.state, "album_research_worker", None)
        message = without_claude(enabled=requests.enabled(), can_ask=worker is not None and has_claude_key(request.app.state.config))
        host_address = getattr(request.app.state, "album_web_page_host_address", None) or public_address
        if message is None and host_address(urlsplit(page["url"]).hostname) is None:
            message = NOT_PUBLIC  # No name of a private network leaves this server.
        if message is None:
            if pasted is not None:  # Before the request, which the worker may take at once.
                PASTED_TEXTS.keep({**album, "url": page["url"]}, pasted)
            if requests.ask_claude(**album, url=page["url"], account_id=account_id, now=now, pasted=pasted is not None):
                worker.wake()
                return {"status": ASKING}
            message = CLAUDE_OFF  # Switched off in this moment.
        if pasted is not None:
            PASTED_TEXTS.take({**album, "url": page["url"]})
            if page["outcome"] == FACTS_ONLY:  # Without Claude the facts are still kept.
                _web_pages(request).choose(**album, page=page, account_id=account_id, now=now, request_ref=uuid4().hex)
                return {"status": SAVED, "message": page["match_note"]}
            message = f"{PASTE_UNREAD if page['problem'] == NOTHING_PASTED else page['problem']} {message.replace('this page', 'this text')}"
    state = FEW_FIT if few else FAILED
    requests.keep(**album, url=page["url"], state=state, message=message, page=page if few else None, account_id=account_id, now=now)
    return {"status": state, "message": message, "fit": page["fit"] if few else None}


@router.get("/web-page/tag-source")
def read_album_tag_source(request: Request, album_key: str = "", source: str = "", reference: str = ""):
    """What choosing that resource as the source of the album's tags would mean: ``{can, reason, fit}``, with ``fit`` as a
    page's (how many songs agree, which differ). Writes nothing."""
    return {name: value for name, value in _tag_source(request, album_key, source, reference, _actor_id(request, album_key)).items()
            if name in ("can", "reason", "fit")}


@router.put("/web-page/tag-source")
def save_album_tag_source(request: Request, body: dict):
    """Body ``{"album_key", "source", "reference"}``: the album's tags are corrected from that resource, by the choice of the
    person who confirmed it. Its corrections are worked out at once, against the files' own tags, and the changes of tags
    among them are approved with this; each can be undone. ``{"status": "saved", "approved"}``."""
    if set(body) != {"album_key", "source", "reference"} or not all(isinstance(body[name], str) for name in ("source", "reference")):
        raise HTTPException(400, "Invalid tag source request.")
    album_key = body["album_key"]
    actor_id = _actor_id(request, album_key)
    found = _tag_source(request, album_key, body["source"], body["reference"], actor_id)
    if not found["can"]:
        raise HTTPException(422, found["reason"])
    now = datetime.now(timezone.utc)

    def save() -> int:
        _resources(request).choose(library_id=found["library_id"], album_key=album_key, source=found["source"], reference=found["reference"],
                                   account_id=actor_id, now=now, request_ref=uuid4().hex)
        corrections = _corrections(request)
        corrections.refresh(album_ids=[found["album_id"]], observed_at=now)
        waiting = [{"album_key": album_key, **{name: row[name] for name in ("field", "disc_number", "track_number", "current_value", "proposed_value")}}
                   for row in corrections.album_rows(album_key=album_key) if row["state"] == "pending" and row["kind"] in _TAG_KINDS]
        return corrections.decide(decision="approved", from_states=("pending",), rows=waiting, actor_account_id=actor_id,
                                  observed_at=now) if waiting else 0
    return {"status": SAVED, "approved": _guarded(request, "save", save)}


def _tag_source(request: Request, album_key: object, source: str, reference: str, actor_id: int) -> dict[str, object]:
    if source not in (MUSICBRAINZ, DISCOGS, WEB) or not 0 < len(reference) <= 2048:
        raise HTTPException(400, "Invalid tag source request.")
    context = _context(request, album_key, actor_id)
    album = {"library_id": context["library_id"], "album_key": album_key}

    def read() -> dict[str, object] | None:
        files = _web_pages(request).one_copy(**album)
        return _resources(request).source(**album, source=source, reference=reference,
                                          album={**context["album"], **files, "artist": context["local_artist"]})
    found = _guarded(request, "read", read)
    if found is None:
        raise HTTPException(404, "This album has no such resource.")
    return {**found, "library_id": context["library_id"]}


@router.put("")
def save_album_identity(request: Request, body: dict):
    """Body ``{"album_key", "revision", "reference"}`` or ``{"album_key", "revision", "clear": true}``.
    The server verifies again and trusts no name or credit from the client."""
    keys = set(body)
    clear = keys == {"album_key", "revision", "clear"} and body["clear"] is True
    if not clear and (keys != {"album_key", "revision", "reference"} or not isinstance(body["reference"], str)):
        raise HTTPException(400, "Invalid MusicBrainz Info save.")
    revision = body["revision"]
    if not isinstance(revision, str) or not 0 < len(revision) <= _MAX_REVISION:
        raise HTTPException(400, "Invalid MusicBrainz Info save.")
    album_key = body["album_key"]
    actor_id = _actor_id(request, album_key)
    repository = _repository(request)
    verified = artist = None
    if not clear:
        context = _context(request, album_key, actor_id, with_band=False)  # The save answers no band.
        verified = _verify(request, body["reference"], context)
        if verified.get("status") == "unavailable":
            raise HTTPException(503, "MusicBrainz did not answer, so nothing was saved. Try again shortly.")
        if verified.get("status") != "ok":
            raise HTTPException(422, "That is not a MusicBrainz release or release group.")
        first = next((credit["artist_mbid"] for credit in verified["credits"] if credit.get("artist_mbid")), None)
        if first is None:
            raise HTTPException(422, "MusicBrainz credits no artist for this release.")
        if not _guarded(request, "save", lambda: repository.known_artist(first)):
            artist = _lookup_artist(request, first)
    outcome = _guarded(request, "save", lambda: repository.save(
        album_key=album_key, actor_account_id=actor_id, revision=revision, verified=verified, artist=artist,
        observed_at=datetime.now(timezone.utc), request_ref=uuid4().hex))
    if outcome == "not_found":
        raise HTTPException(404, "Album was not found.")
    if outcome == "changed":
        raise HTTPException(409, "This album changed, so nothing was saved. Open MusicBrainz Info again.")
    if outcome == "saved":
        # The album moves to its labelled gallery entry: its journaled marks (0424) are published by key,
        # off the response path; the gallery is never rebuilt.
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.library_browse_postgres import schedule_musicbrainz_correction_refresh

        queue_journaled_relation_drain(request.app.state.config)
        # The Edits Queue compares the album with its new release, in the background too.
        schedule_musicbrainz_correction_refresh(request.app.state.config.get("ALBUM_HAVEN_APP_DATABASE_URL"))
    return {"status": outcome}


def _actor_id(request: Request, album_key: object) -> int:
    if not isinstance(album_key, str) or not album_key.strip() or len(album_key) > _MAX_KEY:
        raise HTTPException(400, "Invalid album.")
    actor = getattr(request.state, "current_actor", None)
    account_id = getattr(actor, "account_id", None)
    if not isinstance(account_id, int) or account_id <= 0:
        raise HTTPException(403, "Action not permitted.")
    return account_id


def _context(request: Request, album_key: str, actor_id: int, *, with_band: bool = True) -> dict[str, object]:
    context = _guarded(request, "read", lambda: _repository(request).verify_context(
        album_key=album_key, actor_account_id=actor_id, with_band=with_band))
    if context is None:
        raise HTTPException(404, "Album was not found.")
    return context


def _web_pages(request: Request) -> AlbumWebPageRepository:
    return getattr(request.app.state, "album_web_page_repository", None) or AlbumWebPageRepository(request.app.state.config)


def _resources(request: Request) -> ConnectedResources:
    return getattr(request.app.state, "album_connected_resources", None) or ConnectedResources(request.app.state.config)


def _suggested(request: Request) -> SuggestedMatches:
    return getattr(request.app.state, "album_suggested_matches", None) or SuggestedMatches(request.app.state.config)


def _corrections(request: Request):
    corrections = getattr(request.app.state, "album_tag_source_corrections", None)
    if corrections is not None:
        return corrections
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    return MusicBrainzCorrectionsPostgresRepository(request.app.state.config)


def _page_requests(request: Request) -> AlbumPageRequests:
    return getattr(request.app.state, "album_page_requests", None) or AlbumPageRequests(request.app.state.config)


def _read_web_page(request: Request, url: str, context: dict[str, object], album_key: str) -> dict[str, object]:
    reader = getattr(request.app.state, "album_web_page_reader", None) or LinkedPages(
        take_turn=AlbumPageListStore(str(request.app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"])).take_turn).given
    files = _guarded(request, "read", lambda: _web_pages(request).one_copy(library_id=context["library_id"], album_key=album_key))
    return check_web_page(url, {**context["album"], **files, "artist": context["local_artist"]}, read_page=reader,
                          read_discogs=partial(_discogs_release, request))


def _discogs_release(request: Request, number: int) -> tuple[dict[str, object] | None, str | None]:
    client = getattr(request.app.state, "album_discogs_client", None) or discogs_client(request.app.state.config)
    if client is None:
        return None, "This server has no Discogs key, so this release cannot be read."
    try:
        found = client.release(number)
    except Exception:
        found = {"classification": "provider_unavailable"}
    if found["classification"] == "complete":
        return {**found["release"], "release_id": number}, None
    return None, "Discogs has no such release." if found["classification"] == "not_found" else "Discogs did not answer. Try again shortly."


def _verify(request: Request, reference: str, context: dict[str, object]) -> dict[str, object]:
    try:
        return verify_reference(reference, client=_client(request), album=context["album"])
    except Exception:
        _log(request).warning("A MusicBrainz reference could not be verified.")
        return {"status": "unavailable"}


def _answer(verified: dict[str, object], context: dict[str, object]) -> dict[str, object]:
    if verified.get("status") != "ok":
        return {"status": verified["status"], **({"entity": verified["entity"]} if "entity" in verified else {})}
    return {key: verified[key] for key in ("status", "entity", "title", "year", "credits", "tracklist")} | {
        "release_group_mbid": verified["decision"]["release_group_mbid"],
        "release_mbid": verified["decision"]["release_mbid"],
        "artist_line": artist_line(verified["credits"], current=context["current"])}


def _lookup_artist(request: Request, mbid: str) -> dict[str, object]:
    try:
        found = _client(request).lookup_artist(mbid)
    except Exception:
        found = {}
    if found.get("classification") != "matched" or not found.get("artist"):
        raise HTTPException(503, "MusicBrainz did not answer, so nothing was saved. Try again shortly.")
    return found["artist"]


def _guarded(request: Request, step: str, call):
    try:
        return call()
    except HTTPException:
        raise
    except Exception as error:
        # The type only: a database message can quote tags.
        _log(request).warning("MusicBrainz Info could not %s the album (%s).", step, type(error).__name__)
        raise HTTPException(503, "MusicBrainz Info is unavailable. Try again shortly.") from None


def _log(request: Request):
    return getattr(request.app.state, "logger", logging.getLogger(__name__))


def _client(request: Request):
    client = getattr(request.app.state, "musicbrainz_album_info_client", None)
    if client is not None:
        return client
    from music_app.services.musicbrainz_client import MusicBrainzClient
    from music_app.services.musicbrainz_http import get_json

    config = request.app.state.config
    deadline = time.monotonic() + _DEADLINE_SECONDS
    return MusicBrainzClient(
        base_url=str(config.get("MUSICBRAINZ_BASE_URL") or ""),
        user_agent=str(config.get("MUSICBRAINZ_USER_AGENT") or "Album Haven"),
        get_json=partial(get_json, cache_failures=False, timeout=_DEADLINE_SECONDS,
                         should_cancel=lambda: time.monotonic() >= deadline))


def _repository(request: Request):
    repository = getattr(request.app.state, "musicbrainz_album_info_repository", None)
    if repository is not None:
        return repository
    from music_app.services.musicbrainz_album_info_postgres import MusicBrainzAlbumInfoPostgresRepository

    return MusicBrainzAlbumInfoPostgresRepository(request.app.state.config)
