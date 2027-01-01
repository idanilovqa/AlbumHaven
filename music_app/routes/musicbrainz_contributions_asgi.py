"""Preparing edits for MusicBrainz (Delivery 8): the list, one item's draft with its evidence, and what the user did.

The private-route boundary authorizes ``library.musicbrainz_contributions.manage``, which everyone who sees the library
has, before any route runs. What a user did is read and written for their own account only. Nothing here sends anything
to MusicBrainz: the user's browser opens its page, and the user submits there.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from music_app.services.capability_ui import is_current_library_owner
from music_app.services.musicbrainz_contributions import RELATIONSHIP_KIND, build_draft
from music_app.services.musicbrainz_contributions_postgres import (
    KINDS,
    MOST_COUNTED,
    STATES,
    VIEWS,
    MusicBrainzContributionsPostgresRepository,
)
from music_app.services.musicbrainz_seeding import page_url
from music_app.services.policy_asgi import allowed_actions_for_request

router = APIRouter(prefix="/api/contributions")

_MAX_ID = 2 ** 63 - 1
_MAX_FIELDS = 2000
_ITEM_FIELDS = ("id", "kind", "title", "artist", "state", "state_at", "view", "returned_mbid")


@router.get("")
def list_contributions(request: Request, view: str = "open", kind: str | None = None,
                       after_title: str | None = None, after_id: int | None = None, q: str = "", q_kinds: str = ""):
    """``{"items", "next", "counts", "filling"}``: ``next`` is the ``after_title`` and ``after_id`` of the following
    page, None on the last; ``kind`` the kinds to show, comma separated, none for all; ``counts`` the tab's kinds with how many each has ("1001" is more than 1000), on the first
    page only; ``filling`` is ``{done, total}`` while the list is first being filled, else None. ``q`` is the search
    box's text and ``q_kinds`` the kinds, comma separated, whose names it is part of; rows and counts follow both."""
    found_kinds = [name for name in q_kinds.split(",") if name]
    if len(q) > 200 or len(found_kinds) > len(KINDS) or not set(found_kinds) <= set(KINDS):
        raise HTTPException(400, "Invalid contributions request.")
    kinds = [name for name in (kind or "").split(",") if name]
    if view not in VIEWS or len(kinds) > len(KINDS) or not set(kinds) <= set(KINDS) or (after_title is None) != (after_id is None) \
            or (after_id is not None and not 0 < after_id <= _MAX_ID) or len(after_title or "") > 600:
        raise HTTPException(400, "Invalid contributions request.")
    page = _guarded(request, lambda repository: repository.page(
        account_id=_account(request), view=view, kinds=kinds, search=q, search_kinds=found_kinds,
        after=(after_title, after_id) if after_id is not None else None))
    return {"items": [_item(item) for item in page["items"]], "next": page["next"], "counts": page["counts"],
            "filling": page["filling"], "most_counted": MOST_COUNTED}


@router.get("/about")
def contributions_about(request: Request, album_key: str | None = None, local_artist_id: int | None = None):
    """What one album or artist of Problematic Files could contribute; exactly one of them is named."""
    named = {name: value for name, value in (("album_key", album_key), ("local_artist_id", local_artist_id)) if value}
    if len(named) != 1 or not 0 < (local_artist_id or 1) <= _MAX_ID:
        raise HTTPException(400, "Name one album or artist.")
    (by, value), = named.items()
    return {"items": [_item(item) for item in _guarded(request, lambda repository: repository.about(
        account_id=_account(request), by=by, value=value))]}


@router.get("/relationships/{pair}")
def read_relationship(request: Request, pair: str):
    """A membership MusicBrainz lacks with its ``draft``; ``pair`` is "<band>:<member>", their Discogs ids. Its entry in
    Problematic Files is the library owner's alone, and so is this."""
    named = re.fullmatch(r"([1-9][0-9]{0,17}):([1-9][0-9]{0,17})", pair, re.ASCII)
    if not named or not is_current_library_owner(request.state.current_actor):
        raise _gone()
    found = _guarded(request, lambda repository: repository.relationship(int(named[1]), int(named[2])))
    if found is None:
        raise _gone()
    return {"id": pair, "kind": RELATIONSHIP_KIND, "title": found["band_name"], "artist": "", "chosen_fields": None,
            "draft": build_draft(RELATIONSHIP_KIND, found)}


@router.get("/{item_id}/returned/{return_key}")
def contribution_returned(request: Request, item_id: int, return_key: str, release_mbid: str = ""):
    """Where MusicBrainz's release editor sends the browser after the user submitted the prepared release there
    (its ``redirect_uri``, with ``release_mbid`` added). The MBID is stored, and the album looked up for a user who may
    start lookups; the browser goes on to the new release on MusicBrainz. The key is the one this user's review made for
    that opening: with a used or replaced key nothing is stored, and the browser still goes on to the release it came
    from."""
    key, mbid = _uuid(return_key), _uuid(release_mbid)
    if not key or not mbid:
        raise HTTPException(400, "This is not a return from MusicBrainz's release editor.")
    _guarded(request, lambda repository: repository.save_returned(
        item_id=_id(item_id), return_key=key, release_mbid=mbid, account_id=_account(request),
        may_look_up=_may_look_up(request), observed_at=datetime.now(timezone.utc)))
    return RedirectResponse(page_url("release", mbid), status_code=303)


@router.get("/{item_id}")
def read_contribution(request: Request, item_id: int):
    """The item with its ``draft`` (``musicbrainz_contributions``) and the fields left on in the last review."""
    def read(repository):
        found = repository.load(account_id=_account(request), item_id=_id(item_id))
        return found and {**_item(found[0]), "chosen_fields": found[0]["chosen_fields"],
                          "year": (found[1].get("album") or {}).get("year"),
                          "draft": build_draft(found[0]["kind"], found[1])}

    item = _guarded(request, read)
    if item is None:
        raise _gone()
    return item


@router.put("/{item_id}/state")
def set_contribution_state(request: Request, item_id: int, body: dict):
    """Body ``{"state", "fields"?, "return_key"?}``: "prepared", "opened", "submitted" (the user's word),
    or "new" to take that back. ``fields`` are the keys left on in the review; ``return_key`` is the
    UUID in the return address an opened release form was given."""
    state, fields, return_key = body.get("state"), body.get("fields"), body.get("return_key")
    if (not set(body) <= {"state", "fields", "return_key"} or not isinstance(state, str) or state not in STATES
            or return_key is not None and not (state == "opened" and isinstance(return_key, str) and _uuid(return_key))
            or fields is not None and not (isinstance(fields, list) and len(fields) <= _MAX_FIELDS and all(
                isinstance(key, str) and 0 < len(key) <= 2100 for key in fields))):
        raise HTTPException(400, "Invalid contribution state.")
    item = _guarded(request, lambda repository: repository.save_state(
        item_id=_id(item_id), state=state, fields=fields, account_id=_account(request),
        may_look_up=state == "submitted" and _may_look_up(request),
        observed_at=datetime.now(timezone.utc), return_key=_uuid(return_key) if return_key else None))
    if item is None:
        raise _gone()
    return _item(item)


def _item(item) -> dict[str, object]:
    return {field: item.get(field) for field in _ITEM_FIELDS}


def _account(request: Request) -> int:
    return request.state.current_actor.account_id


def _may_look_up(request: Request) -> bool:
    """Whether the user may start the lookups that can change what the library is matched to."""
    action = "catalogue.enrichment.request"
    return action in allowed_actions_for_request(request, [action]).keys


def _uuid(value: str) -> str | None:
    """The UUID in its one written form, None for anything else."""
    try:
        found = str(uuid.UUID(value))
    except (ValueError, AttributeError, TypeError):
        return None
    return found if found == value else None


def _id(value: int) -> int:
    if not 0 < value <= _MAX_ID:
        raise _gone()
    return value


def _gone() -> HTTPException:
    return HTTPException(404, "This is no longer something to contribute. MusicBrainz may have it by now.")


def _guarded(request: Request, call):
    repository = getattr(request.app.state, "musicbrainz_contributions_repository", None) \
        or MusicBrainzContributionsPostgresRepository(request.app.state.config)
    try:
        return call(repository)
    except HTTPException:
        raise
    except Exception as error:
        # The type only: a database message can quote tags.
        getattr(request.app.state, "logger", logging.getLogger(__name__)).warning(
            "Contributions are unavailable (%s).", type(error).__name__)
        raise HTTPException(503, "The MusicBrainz editor is unavailable. Try again shortly.") from None
