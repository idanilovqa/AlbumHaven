"""Albums a release job's requests did not reach (``budget_exhausted``): the artist's next job asks them first.

Every job of an artist has the same number of requests, so a next job that asked in the same order would end at the
same album. Each next job therefore finishes the album it asks first or marks it (``ASKED_FIRST``, a signal of its
stored decision). A marked album takes more than a job: it queues no further job and waits for the usual re-check.
Where a next job finishes none and ``_MOST_TURNS`` albums are marked already, the artist's others wait with them."""
from __future__ import annotations

from music_app.services.musicbrainz_release_identity import RELEASE_MATCHER_VERSION

WAITING = "budget_exhausted"
ASKED_FIRST = "asked_first"
CONTINUES = "album_release_continues"
_MOST_TURNS = 3


def asked_again_sql(decision: str) -> str:
    """True for a decision (a local_album_musicbrainz_releases alias) the next job asks again at once."""
    return f"({decision}.diagnostic = '{WAITING}' and not '{ASKED_FIRST}' = any({decision}.signals))"


def stored_state_sql(decision: str) -> str:
    """An album's ``stored_state``: "waiting", "asked_first" or "decided"; null without a decision of this matcher."""
    return f"""case when {decision}.matcher_version is distinct from {int(RELEASE_MATCHER_VERSION)} then null
                     when {asked_again_sql(decision)} then 'waiting'
                     when {decision}.diagnostic = '{WAITING}' then '{ASKED_FIRST}' else 'decided' end"""


def waiting_first(context: dict[str, object]) -> dict[str, object]:
    """The job's albums, those still waiting for their first turn before the others."""
    return {**context, "albums": sorted(context.get("albums") or [],
                                        key=lambda album: album.get("stored_state") != "waiting")}


def settle_waiting(context: dict[str, object], outcome: dict[str, object], *, continues: bool) -> bool:
    """Marks the albums that had their turn and still wait, and says whether others need the next job. A job that
    ``continues`` another leaves an album decided before with its decision where the requests ended first, and queues
    none for an album without one: the job before stored nothing for it (the user unlinked it)."""
    stored = {album.get("id"): album.get("stored_state") for album in context.get("albums") or []}
    asked = [album for album in outcome.get("albums") or [] if album.get("diagnostic") != "duplicate"]
    waiting = [album for album in asked if album.get("diagnostic") == WAITING]
    if continues:
        kept = [album for album in waiting if stored.get(album.get("local_album_id")) == "decided"]
        outcome["albums"] = [album for album in outcome["albums"] if album not in kept]
    given_up = continues and len(waiting) == len(asked) and list(stored.values()).count(ASKED_FIRST) >= _MOST_TURNS
    for album in waiting:
        if given_up or album is asked[0] or stored.get(album.get("local_album_id")) == ASKED_FIRST:
            album["signals"] = [ASKED_FIRST]
    return any(ASKED_FIRST not in (album.get("signals") or ()) for album in waiting
               if not continues or stored.get(album.get("local_album_id")) == "waiting")
