"""Which rating stays when an Edit Tags save joins albums.

A save joins albums when it leaves an album with no tracks, all of them going to one album (``joined_albums``).
When this account rates the joined albums differently, the save asks which rating to keep before any file is
written (``check``, the same 409 and dialog as Combine). The choice is written inside the structural save's own
transaction (``apply_in_transaction``), after this account's ratings are held and found unchanged; a rating
changed in between writes no choice, and the join carries ratings as it always has (the destination keeps its
own). A file write is never undone for a rating: once the files are written the save completes.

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
# The album the moved tracks are in now, read inside the save's transaction after its writes.
_FINAL_ALBUM_SQL = """
    select distinct albums.album_key, albums.title from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    join library.local_albums albums on albums.id = tracks.album_id
    where albums.library_id = %(library_id)s and files.private_path = any(%(paths)s::text[])
"""
_LOCKED_SQL = """
    select id, album_key, rating, provenance from app.album_ratings
    where account_id = %(account_id)s and library_id = %(library_id)s
      and (id = any(%(ids)s::bigint[]) or album_key = %(final_key)s)
    order by id for update
"""
# This account's rows on the albums that are now the joined one: the choice resolved them, so the join drops
# nothing of theirs.
_DELETE_RESOLVED_SQL = """
    delete from app.album_ratings
    where account_id = %(account_id)s and library_id = %(library_id)s and id = any(%(ids)s::bigint[])
      and album_key <> %(final_key)s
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
        """What ``apply_in_transaction`` needs, or None when the save joins no albums this account rates
        differently. Raises RatingChoiceRequired for the first such join ``choice`` (one {copy_ref, ratings_ref}
        or a list of them) does not answer for exactly these ratings. Read-only; bounded by the edited albums."""
        from music_app.services.stray_fold_decision import joined_albums

        choices = [choice] if isinstance(choice, Mapping) else [c for c in choice or () if isinstance(c, Mapping)]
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
                answer = next((c for c in choices if c.get("ratings_ref") == self._rule._ref(library_id, keys[0], copies)),
                              None)
                rating = self._rule.decide(library_id=library_id, album_key=keys[0], copies=copies, choice=answer)
                planned.append({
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


def apply_in_transaction(connection, plan: Mapping[str, object] | None) -> list[str]:
    """The choice inside the save's transaction, as its last work: this account's ratings of each join are held
    and compared with those the choice was made on; a row on the joined album that equals one of them (carried
    there by the join) is unchanged. Unchanged: the chosen rating is written on the joined album, this account's
    rows on the albums it joined go, and "Rating chosen" is logged in the same statement. Otherwise nothing is
    written. One outcome per join: "chosen" or "changed"."""
    if not plan:
        return []
    outcomes = []
    for join in plan["joins"]:
        base = {"account_id": plan["account_id"], "library_id": plan["library_id"]}
        final = connection.execute(_FINAL_ALBUM_SQL, {**base, "paths": join["track_paths"]}).fetchall()
        if len(final) != 1:
            outcomes.append("changed")
            continue
        final_key, title = final[0]["album_key"], final[0]["title"]
        held = {int(row["id"]): (row["rating"], row["provenance"]) for row in join["held"]}
        locked = {int(row["id"]): (_rating(row["rating"]), row["provenance"]) for row in connection.execute(
            _LOCKED_SQL, {**base, "ids": sorted(held), "final_key": final_key})}
        unchanged = all(locked.get(row_id) == values for row_id, values in held.items()) and all(
            values in held.values() for row_id, values in locked.items() if row_id not in held)
        if not unchanged:
            outcomes.append("changed")
            continue
        write = {**base, "album_keys": [final_key], "rating": join["rating"], "provenance": CHOSEN_PROVENANCE}
        if join["replaced"]:
            entry = append_params(ratings_replaced_history_entry(title, join["rating"], join["replaced"],
                                                                 source="edit_tags"),
                                  scope=SimpleNamespace(library_id=int(plan["library_id"])))
            connection.execute(f"with {APPEND_CTE}, written as ({_WRITE_CHOSEN_SQL})"
                               " select (select count(*) from logged) as logged", {**write, **entry})
        else:
            connection.execute(_WRITE_CHOSEN_SQL, write)
        connection.execute(_DELETE_RESOLVED_SQL, {**base, "ids": sorted(held), "final_key": final_key})
        outcomes.append("chosen")
    return outcomes
