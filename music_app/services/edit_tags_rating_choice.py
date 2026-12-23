"""Which rating stays when an Edit Tags save joins albums.

A save joins albums when it leaves an album with no tracks, all of them going to one album (``joined_albums``).
When this account rates the joined albums differently, the save asks which rating to keep before any file is
written (``check``, the same 409 and dialog as Combine). The choice is written inside the structural save's own
transaction: first, before any album moves or retires (``hold_in_transaction``), after this account's ratings
are held and found unchanged, so the join carries the chosen rating and logs no "Rating dropped" for this
account; last, the joined album holds it and this account's leftover rows go (``finish_in_transaction``). A
rating changed in between writes no choice, and the join carries ratings as it always has (the destination
keeps its own). A file write is never undone for a rating: once the files are written the save completes.

Future tag write: the chosen rating stays in the app; the files' rating tags are not rewritten (one place, here).
"""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from types import SimpleNamespace

from music_app.services.library_roots import library_folder_line
from music_app.services.log_history_postgres import APPEND_CTE, append_params
from music_app.services.rating_choice import (
    CHOSEN_PROVENANCE, RatingChoiceService, _WRITE_CHOSEN_SQL, _rating, ratings_replaced_history_entry,
)

_HELD_SQL = """
    select id, album_key, rating, provenance from app.album_ratings
    where account_id = %(account_id)s and library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
"""
# Each joined album as the dialog names it: title, artist, own cover, track count and one of its files' folders.
_ALBUMS_SQL = """
    select albums.album_key, albums.title, artists.name as artist, albums.cover_path,
      (select count(*) from library.local_tracks tracks where tracks.album_id = albums.id) as tracks,
      (select files.private_path from library.local_tracks tracks
         join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
         where tracks.album_id = albums.id order by files.private_path limit 1) as first_path
    from library.local_albums albums
    left join library.local_artists artists on artists.id = albums.artist_id
    where albums.library_id = %(library_id)s and albums.album_key = any(%(album_keys)s::text[])
"""
# This account's ratings of the joined albums, held for the rest of the save's transaction.
_LOCKED_SQL = """
    select id, rating, provenance from app.album_ratings
    where account_id = %(account_id)s and library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
    order by id for update
"""
# The album the moved tracks are in now, read after the save's writes.
_FINAL_ALBUM_SQL = """
    select distinct albums.album_key from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    join library.local_albums albums on albums.id = tracks.album_id
    where albums.library_id = %(library_id)s and files.private_path = any(%(paths)s::text[])
"""
# This account's rows that still hold the choice on albums that are now the joined one.
_DELETE_RESOLVED_SQL = """
    delete from app.album_ratings
    where account_id = %(account_id)s and library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
      and album_key <> %(final_key)s and provenance = %(provenance)s and rating = %(rating)s
"""


class EditTagsRatingChoice:
    def __init__(self, config: Mapping[str, object], *, connect=None, roots: Sequence[Mapping[str, object]] = ()):
        from music_app.services.postgres_connections import pooled_connection

        self._rule = RatingChoiceService(config)
        self._url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or pooled_connection
        self._roots = tuple(roots)

    def check(self, *, account_id: int, previous_entries, updated_entries, changed_fields,
              choice: object) -> dict[str, object] | None:
        """What ``hold_in_transaction`` and ``finish_in_transaction`` need, or None when the save joins no albums
        this account rates differently. Raises RatingChoiceRequired for the first such join ``choice`` (one
        {copy_ref, ratings_ref} or a list of them) does not answer for exactly these ratings. Read-only; bounded
        by the edited albums."""
        from music_app.services.stray_fold_decision import joined_albums

        with self._connect(self._url) as connection:
            joins = joined_albums(connection, previous_entries=previous_entries, updated_entries=updated_entries,
                                  changed_fields=set(changed_fields))
            if not joins:
                return None
            library_id = int(joins[0]["library_id"])
            planned = []
            for join in joins:
                keys = list(join["album_keys"])
                parameters = {"account_id": int(account_id), "library_id": library_id, "album_keys": keys}
                held = [dict(row) for row in connection.execute(_HELD_SQL, parameters)]
                rating_of = {row["album_key"]: _rating(row["rating"]) for row in held}
                if len(set(rating_of.values()) - {None}) < 2:
                    continue
                read = {row["album_key"]: row for row in connection.execute(_ALBUMS_SQL, parameters)}
                copies = [self._copy(key, read.get(key) or {}, rating_of.get(key)) for key in keys]
                rating = self._rule.decide(library_id=library_id, album_key=keys[0], copies=copies, choice=choice)
                planned.append({
                    "album_keys": keys, "title": join["title"] or copies[0]["album"],
                    "rating": rating, "held": [{**row, "rating": _rating(row["rating"])} for row in held],
                    "track_paths": list(join["track_paths"]),
                    "replaced": [{"album": copy["album"], "rating": copy["rating"]} for copy in copies
                                 if copy["rating"] not in (None, rating)]})
        return {"account_id": int(account_id), "library_id": library_id, "joins": planned} if planned else None

    def _copy(self, key: str, album: Mapping[str, object], rating: int | None) -> dict[str, object]:
        path = str(album.get("first_path") or "")
        folder = library_folder_line(os.path.dirname(path), self._roots) if path else ""
        return {"ref": key, "rating": rating, "album_key": key, "album": album.get("title") or "",
                "artist": album.get("artist") or "", "cover_path": album.get("cover_path"),
                "folder": folder, "tracks": int(album.get("tracks") or 0)}


def hold_in_transaction(connection, plan: Mapping[str, object]) -> list[bool]:
    """First in the save's transaction, before any album moves or retires: this account's ratings of each join
    are held and compared, by row, with those the choice was made on. Unchanged: the chosen rating is written on
    every joined album with its "Rating chosen" entry in the same statement, so the join carries it and drops
    nothing of this account's. Changed: nothing is written and the join carries ratings as it always has. One
    flag per join: whether the choice was written."""
    written = []
    for join in plan["joins"]:
        base = {"account_id": plan["account_id"], "library_id": plan["library_id"], "album_keys": join["album_keys"]}
        held = {int(row["id"]): (row["rating"], row["provenance"]) for row in join["held"]}
        locked = {int(row["id"]): (_rating(row["rating"]), row["provenance"])
                  for row in connection.execute(_LOCKED_SQL, base)}
        if locked != held:
            written.append(False)
            continue
        write = {**base, "rating": join["rating"], "provenance": CHOSEN_PROVENANCE}
        entry = append_params(ratings_replaced_history_entry(join["title"], join["rating"], join["replaced"],
                                                             source="edit_tags"),
                              scope=SimpleNamespace(library_id=int(plan["library_id"])))
        connection.execute(f"with {APPEND_CTE}, written as ({_WRITE_CHOSEN_SQL})"
                           " select (select count(*) from logged) as logged", {**write, **entry})
        written.append(True)
    return written


def finish_in_transaction(connection, plan: Mapping[str, object], written: Sequence[bool]) -> None:
    """Last in the save's transaction: for each join whose choice was written, the joined album holds it and this
    account's rows on the albums that became it go."""
    for join, chosen in zip(plan["joins"], written):
        if not chosen:
            continue
        base = {"account_id": plan["account_id"], "library_id": plan["library_id"]}
        final = connection.execute(_FINAL_ALBUM_SQL, {**base, "paths": join["track_paths"]}).fetchall()
        if len(final) != 1:
            continue
        final_key = final[0]["album_key"]
        connection.execute(_WRITE_CHOSEN_SQL, {**base, "album_keys": [final_key], "rating": join["rating"],
                                               "provenance": CHOSEN_PROVENANCE})
        connection.execute(_DELETE_RESOLVED_SQL, {**base, "album_keys": join["album_keys"], "final_key": final_key,
                                                  "rating": join["rating"], "provenance": CHOSEN_PROVENANCE})
