"""Albums a release job's requests did not reach (``budget_exhausted``): the artist's next job asks them first.

Every job of an artist has the same number of requests, so a next job that asked in the same order would end at the
same album. Each next job therefore finishes the album it asks first or marks it (``ASKED_FIRST``, a signal of its
stored decision). A marked album takes more than a job: it queues no further job and waits for the usual re-check.
Where a next job finishes none and ``_MOST_TURNS`` albums are marked already, the artist's others wait with them.

An album that holds a release keeps it, and one that holds only a release group keeps that where nothing was found: a
request left out never replaces a match. Its row only says that the next job asks it first (``ASKED_AGAIN``), or that it
had its turn."""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import RELEASE_MATCHER_SCOPES

WAITING = "budget_exhausted"
ASKED_FIRST = "asked_first"
ASKED_AGAIN = "asked_again"
CONTINUES = "album_release_continues"
_MOST_TURNS = 3
# The last matcher version that re-checks albums by a rule of its own: a decision made since still says which of its
# artist's albums wait. One of scope "named" re-checks only the albums its migration queued.
_LAST_SWEEP = max(version for version, scope in RELEASE_MATCHER_SCOPES.items() if scope != "named")


def asked_again_sql(decision: str) -> str:
    """True for a decision (a local_album_musicbrainz_releases alias) the next job asks again at once."""
    return f"""(({decision}.diagnostic = '{WAITING}' or '{ASKED_AGAIN}' = any({decision}.signals))
                 and not '{ASKED_FIRST}' = any({decision}.signals))"""


def stored_state_sql(decision: str) -> str:
    """An album's ``stored_state``: "waiting", "asked_first" or "decided"; null without a decision, or with one
    of a matcher before the last that re-checks by a rule."""
    return f"""case when coalesce({decision}.matcher_version, 0) < {_LAST_SWEEP} then null
                     when {asked_again_sql(decision)} then 'waiting'
                     when '{ASKED_FIRST}' = any({decision}.signals) then '{ASKED_FIRST}' else 'decided' end"""


def waiting_first(context: dict[str, object]) -> dict[str, object]:
    """The job's albums, those still waiting for their first turn before the others."""
    return {**context, "albums": sorted(context.get("albums") or [],
                                        key=lambda album: album.get("stored_state") != "waiting")}


def holds_match(album: dict[str, object], result: dict[str, object]) -> bool:
    """Whether the album's stored match stays where ``result`` was not asked to the end: a release always does, a
    release group unless a release or a group was found."""
    return bool(album.get("stored_release") or album.get("stored_group") and result.get("state") == "unresolved")


def settle_waiting(context: dict[str, object], outcome: dict[str, object], *, continues: bool) -> bool:
    """Marks the albums that had their turn and still wait, and says whether others need the next job. An album holding
    a match (``holds_match``) waits with it (``outcome["kept"]``: album id -> mark) where a request was left out
    (``unfinished``). A job that ``continues`` another leaves an album decided before with its decision where the
    requests ended first, and queues none for an album without one: the job before stored nothing for it (the user
    unlinked it)."""
    albums = {album.get("id"): album for album in context.get("albums") or []}
    stored = {key: album.get("stored_state") for key, album in albums.items()}
    asked = [album for album in outcome.get("albums") or [] if album.get("diagnostic") != "duplicate"]
    waiting, held = [], []
    for album in asked:
        unfinished, holds = album.pop("unfinished", False), holds_match(albums.get(album.get("local_album_id"), {}), album)
        if album.get("diagnostic") == WAITING or unfinished and holds:
            waiting.append(album)
            held += [album] if holds else []
    decided = [album for album in waiting if continues and stored.get(album.get("local_album_id")) == "decided"]
    given_up = continues and len(waiting) == len(asked) and list(stored.values()).count(ASKED_FIRST) >= _MOST_TURNS
    marks = {}
    for album in waiting:
        key = album.get("local_album_id")
        if given_up or album is asked[0] or stored.get(key) == ASKED_FIRST:
            marks[key] = ASKED_FIRST
    outcome["kept"] = {album.get("local_album_id"): marks.get(album.get("local_album_id"), ASKED_AGAIN)
                       for album in held if album not in decided}
    outcome["albums"] = [
        {**album, "signals": [ASKED_FIRST]} if marks.get(album.get("local_album_id")) and album in waiting else album
        for album in outcome.get("albums") or [] if album not in held and album not in decided]
    return any(album.get("local_album_id") not in marks for album in waiting
               if not continues or stored.get(album.get("local_album_id")) == "waiting")
