"""Cover credits (MusicBrainz Delivery 2): a track whose recording is a cover of a work shows the band of the
work's original recording after its title, "(Ironvale cover)".

As an idle step of the album-release worker: a keyed batch of decisions waiting for their track recordings
(decisions made before 0762, or whose release or pairing changed since), one read per release of its recordings
and the works they cover, logging how many still wait; then a batch of covered works whose original band is
unknown, one bounded browse per work; last, on a mirror, some more pages of one work that has too many
recordings for that browse. Nothing here reads the whole library."""
from __future__ import annotations

import logging
import time
from datetime import datetime

from music_app.services.musicbrainz_release_identity import credit_text, display_track_recordings

_LOG = logging.getLogger(__name__)


def store_cover_credits(repository, client, *, observed_at: datetime) -> dict[str, object]:
    """One idle pass; ``processed`` is false when there was nothing to do or MusicBrainz did not answer."""
    batch = repository.track_recordings_batch()
    if batch["albums"]:
        return _store_track_recordings(repository, client, batch, observed_at)
    _PROGRESS.pop(getattr(repository, "database_url", ""), None)
    result = _store_work_originals(repository, client, observed_at)
    if not result["processed"]:
        result = _read_undetermined_works_again(repository, observed_at)
    return result if result["processed"] else _read_a_large_work_further(repository, client, observed_at)


# The first pass's last batch in this process, by library database; gone once a batch finds no album.
_PROGRESS: dict[str, dict[str, int]] = {}
# The library databases whose first pass a worker-mode web process saw end: it runs once, so /status asks no more.
_BACKFILL_ENDED: set[str] = set()


def backfill_progress(config) -> dict[str, int] | None:
    """The running first pass's ``done`` and ``total`` albums, for /status; None when none runs. This process's
    memory, as the other one-time passes report; in worker mode, where the pass runs elsewhere, its one keyed row."""
    from music_app.worker import web_runs_background

    database = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
    if web_runs_background(config):
        progress = _PROGRESS.get(database)
        return dict(progress) if progress else None
    from music_app.services.musicbrainz_release_identity_postgres import MusicBrainzReleaseIdentityPostgresRepository

    if not database or database in _BACKFILL_ENDED:
        return None
    row = MusicBrainzReleaseIdentityPostgresRepository(config).cover_credit_backfill()
    if row and row["completed"]:
        _BACKFILL_ENDED.add(database)
        return None
    return {"done": int(row["done"]), "total": int(row["total"])} if row else None


def _store_track_recordings(repository, client, batch: dict[str, object], observed_at: datetime) -> dict[str, object]:
    releases: dict[str, dict[str, object] | None] = {}
    rows = []
    for album in batch["albums"]:
        mbid = album["release_mbid"]
        if mbid not in releases:
            found = client.lookup_release_recording_works(mbid)
            classification = found.get("classification")
            if classification not in {"complete", "not_found"}:
                break
            # A release MusicBrainz no longer has pairs no recording; the album waits no more.
            releases[mbid] = found.get("release") if classification == "complete" else None
        release = releases[mbid]
        rows.append({"library_id": album["library_id"], "album_key": album["album_key"], "release_mbid": mbid,
                     "track_recordings": display_track_recordings(album.get("tracks") or [], release,
                                                                  pairing=album.get("track_pairing") or [])
                     if release else []})
    if not rows:
        return {"processed": False, "state": "idle"}
    repository.store_track_recordings(albums=rows, releases=[release for release in releases.values() if release],
                                      observed_at=observed_at)
    waiting = max(0, int(batch["waiting"]) - len(rows))
    total = int(batch.get("total") or 0)
    if waiting and (database := getattr(repository, "database_url", "")):
        _PROGRESS[database] = {"done": max(0, total - waiting), "total": total}
    _LOG.info("Cover credits: track recordings stored for %d albums, %d of the first pass left.", len(rows), waiting)
    return {"processed": True, "state": "succeeded", "cover_credits": {"stored": len(rows), "waiting": waiting}}


def _store_work_originals(repository, client, observed_at: datetime) -> dict[str, object]:
    works = []
    for work in repository.claim_work_originals(now=observed_at):
        found = client.work_original_artist(work)
        if found.get("classification") != "complete":
            # The claimed works left rest a day; this pass ends.
            break
        works.append(_work_row(work, found))
    if not works:
        return {"processed": False, "state": "idle"}
    repository.store_work_originals(works=works, observed_at=observed_at)
    _LOG.info("Cover credits: original bands looked up for %d covered works.", len(works))
    return {"processed": True, "state": "succeeded", "cover_credits": {"works": len(works)}}


def _work_row(work: str, found: dict[str, object]) -> dict[str, object]:
    credit = credit_text(found.get("original_artist_credit") or []) if found["state"] == "found" else ""
    return {"work_mbid": work, "state": "found" if credit else "undetermined",
            "original_recording_mbid": found.get("original_recording_mbid") if credit else None,
            "original_artist_credit": credit[:1024] or None,
            # A band whose credit reads as nothing is no band either.
            "undetermined_way": None if credit else found.get("way") or "no_credit"}


def _read_a_large_work_further(repository, client, observed_at: datetime) -> dict[str, object]:
    """With nothing else waiting, on a configured mirror: the next pages of one work that has too many recordings
    for one look-up (0998). Its progress is stored with it, so the next pass goes on from its page; it ends with
    its band, or with the reason none is named. musicbrainz.org is never read further."""
    if not getattr(client, "reads_mirror", False):
        return {"processed": False, "state": "idle"}
    claimed = repository.claim_work_recording_browse(now=observed_at)
    if not claimed:
        return {"processed": False, "state": "idle"}
    work = claimed["work_mbid"]
    started = time.monotonic()
    found = client.work_original_artist_further(work, claimed.get("progress"))
    seconds = time.monotonic() - started
    answered = found.get("classification") == "complete"
    if answered and found["state"] != "reading":
        repository.end_work_recording_browse(work=_work_row(work, found), observed_at=observed_at)
        _LOG.info("Cover credits: a covered work with many recordings was read to its end, the last pages in"
                  " %.1f s.", seconds)
        return {"processed": True, "state": "succeeded", "cover_credits": {"works": 1}}
    if found.get("progress"):
        repository.store_work_recording_browse(work_mbid=work, progress=found["progress"], rests=not answered,
                                               observed_at=observed_at)
    if not answered:
        # The mirror did not answer: the work keeps its claim and the pages it has.
        return {"processed": False, "state": "idle"}
    pages = int(found["progress"]["page"])
    # How long a pass of pages takes the mirror, for whoever times it.
    _LOG.info("Cover credits: a covered work with many recordings is read to page %d (%d recordings), this pass"
              " in %.1f s.", pages, int(found["progress"].get("seen") or 0), seconds)
    return {"processed": True, "state": "succeeded", "cover_credits": {"work_pages": pages}}


def _read_undetermined_works_again(repository, observed_at: datetime) -> dict[str, object]:
    """With nothing else waiting: the next batch of the one-time pass over the undetermined works (0996), which
    makes them wait for their band again. It runs only while its marker row says so; its progress is reported as
    the first pass's is."""
    progress = repository.reread_undetermined_works(now=observed_at)
    database = getattr(repository, "database_url", "")
    if not progress or progress["completed"]:
        _PROGRESS.pop(database, None)
        return {"processed": False, "state": "idle"}
    if database:
        _PROGRESS[database] = {"done": int(progress["done"]), "total": int(progress["total"])}
    _LOG.info("Cover credits: %d of %d undetermined works wait for their original band again.",
              progress["done"], progress["total"])
    return {"processed": True, "state": "succeeded",
            "cover_credits": {"reread": int(progress["done"]), "total": int(progress["total"])}}
