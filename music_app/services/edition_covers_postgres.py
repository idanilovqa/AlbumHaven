"""PostgreSQL authority for second covers (migration 0703): the albums whose editions are still to be looked at, the
editions' pictures, and the approval of the paid part. What was said about two pictures, and the album itself, are read
and kept as for cover judgments. Every statement names one album or reads the waiting ones through their index."""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from music_app.services import (
    cover_check_approval, discogs_album_editions_postgres, discogs_artist_identity_postgres,
    musicbrainz_album_discogs_lookup_postgres, musicbrainz_discogs_fallback_postgres)
from music_app.services.cover_check_approval import EDITION_COVERS
from music_app.services.cover_judgment import Outcome
from music_app.services.cover_judgment_cost import edition_cost
from music_app.services.cover_judgment_postgres import _ALBUM, _LEASE_FOR, CoverJudgmentPostgresRepository, _url
from music_app.services.postgres_connections import pooled_connection

_DISCOGS_JOBS = (discogs_album_editions_postgres.JOB_KIND, discogs_artist_identity_postgres.JOB_KIND,
                 musicbrainz_album_discogs_lookup_postgres.JOB_KIND, musicbrainz_discogs_fallback_postgres.JOB_KIND)

_CLAIM_SQL = """
    with due as (
      select checks.album_id from library.album_edition_checks checks
      where checks.state = 'waiting' and checks.next_attempt_at <= %(now)s and checks.pictures_done = %(pictures_done)s
        and (not checks.pictures_done or exists (select 1 from app.edition_cover_settings where enabled))
        and (checks.lease_expires_at is null or checks.lease_expires_at <= %(now)s)
      order by checks.next_attempt_at, checks.album_id
      limit 1 for update skip locked
    )
    update library.album_edition_checks checks
    set lease_owner = %(worker_id)s, lease_expires_at = %(lease_expires_at)s, requeued = false, attempt_count = checks.attempt_count + 1
    from due where checks.album_id = due.album_id
    returning checks.album_id, checks.attempt_count, checks.pictures_done as by_id_done
"""
_MINE = "where album_id = %(album_id)s and lease_owner = %(worker_id)s"
_FINISH_SQL = f"""
    update library.album_edition_checks
    set state = case when requeued then 'waiting' else %(state)s end, reason = %(reason)s, checked_at = %(now)s,
        pictures_done = false, open_pictures = 0, attempt_count = 0, next_attempt_at = %(now)s,
        lease_owner = null, lease_expires_at = null, requeued = false
    {_MINE}
"""
_RELEASE_SQL = f"""
    update library.album_edition_checks
    set lease_owner = null, lease_expires_at = null, requeued = false,
        pictures_done = (pictures_done or %(by_id_done)s) and not requeued,
        next_attempt_at = case when requeued then %(now)s else %(at)s end,
        attempt_count = case when requeued or %(by_id_done)s then 0 when %(counted)s then attempt_count else attempt_count - 1 end
    {_MINE}
"""
_SAVE_PICTURE_SQL = """
    insert into library.album_edition_pictures (
      library_id, album_key, url, thumbnail_url, source, found_by, year, edition, album_url, signature, problem)
    values (%(library_id)s, %(album_key)s, %(url)s, %(thumbnail_url)s, %(source)s, %(found_by)s, %(year)s, %(edition)s,
            %(album_url)s, %(signature)s, %(problem)s)
    on conflict (library_id, album_key, md5(url)) do update
    set found_by = excluded.found_by, year = excluded.year, edition = excluded.edition, album_url = excluded.album_url
"""


class EditionCoverPostgresRepository(CoverJudgmentPostgresRepository):
    _scope = EDITION_COVERS

    def claim(self, *, worker_id: str, now: datetime, judging: bool, fetching: bool = True) -> dict[str, object] | None:
        params = {"worker_id": worker_id, "now": now, "lease_expires_at": now + _LEASE_FOR}
        with self._connect(self._database_url) as connection, connection.transaction():
            for pictures_done, wanted in ((True, judging), (False, fetching)):
                row = connection.execute(_CLAIM_SQL, {**params, "pictures_done": pictures_done}).fetchone() if wanted else None
                if row:
                    return {**row, "worker_id": worker_id}
        return None

    def finish(self, entry: Mapping[str, object], outcome: Outcome, *, now: datetime) -> None:
        self._write(_FINISH_SQL, {"album_id": entry["album_id"], "worker_id": entry["worker_id"], "state": outcome.state,
                                  "reason": outcome.reason, "now": now})

    def put_back(self, entry: Mapping[str, object], *, at: datetime, now: datetime, counted: bool = False,
                 by_id_done: bool = False) -> None:
        self._write(_RELEASE_SQL, {"album_id": entry["album_id"], "worker_id": entry["worker_id"], "at": at, "now": now,
                                   "counted": counted, "by_id_done": by_id_done})

    def save_open(self, entry: Mapping[str, object], count: int) -> None:
        """How many pictures are to be asked about."""
        self._write(f"update library.album_edition_checks set open_pictures = %(count)s {_MINE}",
                    {"album_id": entry["album_id"], "worker_id": entry["worker_id"], "count": count})

    def save_main(self, entry: Mapping[str, object], album: Mapping[str, object], main: Mapping[str, object] | None) -> None:
        """The album's main cover (0718), or that none is certain. Not where the album was matched to another release
        meanwhile: its editions are looked at anew. An album without a cover waited for this: its look comes now."""
        self._write(f"update library.album_edition_checks set main_cover = %(main)s::jsonb, main_looked_for = %(group)s {_MINE} and not requeued",
                    {"album_id": entry["album_id"], "worker_id": entry["worker_id"], "group": str(album["release_group_mbid"]),
                     "main": json.dumps(main) if main else None})
        # On its own: a match locks these two rows in the other order.
        self._write("""update library.album_cover_states states
                       set next_attempt_at = least(states.next_attempt_at, now()), requeued = states.lease_owner is not null
                       from library.album_edition_checks checks, library.local_albums albums
                       where states.album_id = %(album_id)s and states.state = 'waiting' and not states.by_id_done
                         and checks.album_id = states.album_id and checks.main_looked_for = %(group)s
                         and albums.id = states.album_id and nullif(albums.cover_path, '') is null""",
                    {"album_id": entry["album_id"], "group": str(album["release_group_mbid"])})

    def discogs_is_matching(self, album: Mapping[str, object]) -> bool:
        """Whether matching still asks Discogs about any album or artist of the library."""
        return bool(self._rows("select 1 from ops.metadata_enrichment_jobs where library_id = %(library_id)s"
                               " and job_kind = any(%(kinds)s) and state in ('queued', 'leased') limit 1",
                               {"library_id": album["library_id"], "kinds": list(_DISCOGS_JOBS)}))

    def save_edition_picture(self, album: Mapping[str, object], picture: Mapping[str, object]) -> None:
        self._write(_SAVE_PICTURE_SQL, {**picture, "library_id": album["library_id"], "album_key": album["album_key"]})

    def doubt_cover(self, album: Mapping[str, object], reason: str, *, now: datetime) -> None:
        """Tells it where any doubtful cover is told (0702). Only for one that was not checked: what a look at the cover itself
        said stays."""
        self._write("update library.album_cover_states set state = 'not_sure', nothing_against = false, reason = %(reason)s, checked_at = %(now)s"
                    " where album_id = %(album_id)s and state = 'not_checked'", {"album_id": album["album_id"], "reason": reason, "now": now})

    @staticmethod
    def mark_added(album: Mapping[str, object], urls: Sequence[str], *, connection: Any, kept: str) -> None:
        """In the transaction that saves the covers, so that neither is kept without the other: which of them the album
        had (``kept``, the one Undo keeps alone), and that these pictures were added (none is added a second time)."""
        connection.execute("update library.album_edition_checks set kept_selection_id = %(kept)s where album_id = %(album_id)s",
                           {"kept": kept, "album_id": album["album_id"]})
        connection.execute(f"update library.album_edition_pictures set added_at = now() where {_ALBUM} and url = any(%(urls)s)",
                           {"library_id": album["library_id"], "album_key": album["album_key"], "urls": list(urls)})


def edition_cover_settings(config: Mapping[str, object]) -> dict[str, object]:
    """The switch and its approval, the albums whose editions are still being read, and those with different pictures
    to ask about, with what that is expected to cost and what turning the switch on approves."""
    with pooled_connection(_url(config)) as connection:
        enabled = connection.execute("select enabled from app.edition_cover_settings").fetchone()
        waiting = {row["pictures_done"]: row for row in connection.execute("""
            select pictures_done, count(*) as albums, sum(open_pictures) as pictures
            from library.album_edition_checks where state = 'waiting' group by pictures_done""")}
        approval = cover_check_approval.approval_of(connection, EDITION_COVERS)
    albums, pictures = (waiting[True]["albums"], waiting[True]["pictures"]) if True in waiting else (0, 0)
    expected = edition_cost(int(pictures))
    return {"enabled": bool(enabled and enabled["enabled"]), "albums": albums, "pictures": int(pictures),
            "being_read": waiting[False]["albums"] if False in waiting else 0, "expected_usd": round(float(expected), 2),
            "approval": approval, "offer": {"albums": albums, "cost_limit_usd": max(1, math.ceil(expected * Decimal("1.5")))}}


def approve_edition_covers(config: Mapping[str, object], *, albums: int, cost_limit_usd: Decimal) -> None:
    with pooled_connection(_url(config)) as connection, connection.transaction():
        cover_check_approval.approve(connection, albums=albums, cost_limit_usd=cost_limit_usd, scope=EDITION_COVERS)


def stop_edition_covers(config: Mapping[str, object]) -> None:
    with pooled_connection(_url(config)) as connection, connection.transaction():
        cover_check_approval.stop(connection, scope=EDITION_COVERS)
