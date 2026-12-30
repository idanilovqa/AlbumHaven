"""What the MusicBrainz worker does when the database refuses a row it stores (a rule of the table, a value out of
range, one row twice): that album, song or folder is left out and its job says which rule refused it, and the pass
goes on. A lost connection, a lock or a deadlock says nothing about the data, nor does a missing column or right, which
every job would meet: each is raised as before.

An album left out keeps the release or release group it was matched to; one without a match reads as not looked up to
the end. Both count as asked (``ASKED_FIRST``), so the sweep leaves them until the usual re-check: a week without a
release, 30 days with one, or a matcher version that asks them again."""
from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import datetime

from psycopg import DataError, IntegrityError
from psycopg.errors import CardinalityViolation, ProgramLimitExceeded, RaiseException

from music_app.services.musicbrainz_waiting_albums import ASKED_FIRST, WAITING

# psycopg files the last three elsewhere: one row stored twice by one statement, a value too long for its index, and a
# rule the application's own SQL raises.
REFUSED = (IntegrityError, DataError, CardinalityViolation, ProgramLimitExceeded, RaiseException)
CLASSIFICATION = "data_refused"


def refusal_text(error: Exception) -> str:
    """The error's type and the rule, column or table it names. Never its message: that quotes the values."""
    named = getattr(error, "diag", None)
    rule = named and (named.constraint_name or named.column_name or named.table_name)
    return f"{type(error).__name__}: {rule}" if rule else type(error).__name__


def record_what_is_accepted(repository, *, job_id: int, worker_id: str, outcomes: list[dict[str, object]],
                            holding_release: Iterable[int], observed_at: datetime) -> str | None:
    """Stores the job's outcomes, as one ``record`` where nothing is refused. Else the refused albums are found by
    halves, in transactions that are taken back, and all others are stored together. Returns what was refused."""
    job = {"job_id": job_id, "worker_id": worker_id, "observed_at": observed_at}
    try:
        repository.record(outcomes=outcomes, **job)
        return None
    except REFUSED as error:
        first = error
    album_ids = [album["local_album_id"] for outcome in outcomes for album in outcome.get("albums") or ()
                 if album.get("local_album_id")]
    refused: dict[int, str] = {}

    def find(asked: list[int]) -> None:
        error = repository.refusal(outcomes=_without(outcomes, set(album_ids) - set(asked)), **job)
        if error is None:
            return
        if len(asked) == 1:
            refused[asked[0]] = refusal_text(error)
            return
        half = len(asked) // 2
        find(asked[:half])
        find(asked[half:])

    if album_ids:
        find(album_ids)
    holding = set(holding_release)
    try:
        repository.record(outcomes=_marked(_without(outcomes, set(refused)), refused, holding), **job)
    except REFUSED as error:
        # Refused though each album alone is not, or for what no album names: none of the job's albums is stored.
        refused = {album_id: refused.get(album_id) or refusal_text(error) for album_id in album_ids}
        repository.record(outcomes=_marked([], refused, holding), **job)
    if not refused:  # Only the first attempt was refused: another writer was in between.
        logging.getLogger(__name__).info("MusicBrainz decisions stored at the second attempt (%s).",
                                            refusal_text(first))
        return None
    text = "; ".join(f"album {album_id}: {rule}" for album_id, rule in sorted(refused.items()))
    logging.getLogger(__name__).warning(
        "MusicBrainz decisions of %d of %d albums were refused by the database and left out: %s.",
        len(refused), len(album_ids), text[:1024])
    return text


def _without(outcomes: list[dict[str, object]], left_out: set[int]) -> list[dict[str, object]]:
    """The outcomes without these albums, their joins and the releases and groups that only they name."""
    if not left_out:
        return outcomes
    kept = []
    for outcome in outcomes:
        albums = [album for album in outcome.get("albums") or () if album.get("local_album_id") not in left_out]
        gone = _named(album for album in outcome.get("albums") or () if album.get("local_album_id") in left_out) \
            - _named(albums)
        releases = {mbid: release for mbid, release in (outcome.get("releases") or {}).items() if mbid not in gone}
        gone -= {release.get("release_group_id") for release in releases.values()}
        joins = [join for join in outcome.get("bonus_joins") or ()
                 if not {join.get("bonus_album_id"), join.get("main_album_id")} & left_out]
        kept.append({**outcome, "albums": albums, "releases": releases, "bonus_joins": joins, **{
            key: {mbid: value for mbid, value in outcome[key].items() if mbid not in gone}
            for key in ("release_groups", "group_editions", "group_originals") if outcome.get(key)}})
    return kept


def _named(albums: Iterable[Mapping[str, object]]) -> set[object]:
    return {mbid for album in albums for mbid in (
        album.get("release_group_mbid"), album.get("release_mbid"), album.get("original_release_mbid"),
        (album.get("suggestion") or {}).get("release_group_mbid")) if mbid}


def _marked(outcomes: list[dict[str, object]], refused: Iterable[int], holding: set[int]) -> list[dict[str, object]]:
    """With the refused albums as asked: one holding a match keeps it."""
    if not refused:
        return outcomes
    waiting = [{"local_album_id": album_id, "state": "unresolved", "diagnostic": WAITING, "signals": [ASKED_FIRST]}
               for album_id in refused if album_id not in holding]
    kept = {album_id: ASKED_FIRST for album_id in refused if album_id in holding}
    return [*outcomes, {"albums": waiting, "kept": kept}]
