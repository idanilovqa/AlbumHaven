"""Which rating stays when an Edit Tags save joins albums.

A save joins albums when it leaves an album with no tracks, all of them going to one album (``joined_albums``).
Only albums that end with the save are asked about: those emptied into a new album, or into a stored one that
holds no songs. Songs renamed onto an album that holds songs of its own change no rating: that album keeps its
own, and their album's row is kept, empty, with its rating, for the songs to come back to.
When this account rates the joined albums differently, the save asks which rating to keep before any file is
written (``check``, the same 409 and dialog as Combine). The choice is written inside the structural save's own
transaction, before any track moves or album retires (``hold_in_transaction``), once this account's ratings are
held and found unchanged: every joined album takes the chosen rating, so the join carries it, and the emptied
albums' rows go with them, with no "Rating dropped" for this account. A rating changed in between writes no
choice, and the join carries ratings as it always has (the destination keeps its own). A file write is never
undone for a rating: once the files are written the save completes, and a catch-up that finishes the join
instead writes no choice either.

A save that also types an Album Rating asks nothing: the typed rating is the choice (provenance ``user``), written
the same way, so the join drops nothing; the save task then writes it last on the albums the tracks end in
(edit_tags_album_rating). Ratings stay in the app; the files' rating tags are never rewritten.
"""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from types import SimpleNamespace

from music_app.services.library_roots import library_folder_line
from music_app.services.log_history_postgres import APPEND_CTE, append_params
from music_app.services.edit_tags_album_rating import USER_PROVENANCE
from music_app.services.rating_choice import (
    CHOSEN_PROVENANCE, RatingChoiceService, _WRITE_CHOSEN_SQL, _rating, ratings_replaced_history_entry,
)

_HELD_SQL = """
    select id, album_key, rating, provenance from app.album_ratings
    where account_id = %(account_id)s and library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
"""
# A question needs two ratings in one join, and a join is the album the tracks go to plus albums the save leaves
# empty. So it needs an album this account rates whose every file is edited and, where the save's destinations
# are known, another album it rates differently among the edited ones and those destinations (found as the save
# finds them: by album key, or by folded title, 0269). One statement ends any other save.
_MAY_ASK_SQL = """
    with edited as materialized (
      select tracks.library_id, tracks.album_id, count(*) as files
      from library.local_track_files files
      join library.local_tracks tracks on tracks.id = files.track_id
      where files.private_path = any(%(paths)s::text[]) and files.scan_cache_stale is false
      group by tracks.library_id, tracks.album_id
    )
    select 1 as found
    from edited
    join library.local_albums albums on albums.id = edited.album_id
    join app.album_ratings ratings on ratings.account_id = %(account_id)s
      and ratings.library_id = edited.library_id and ratings.album_key = albums.album_key
      and ratings.rating is not null
    where edited.files >= (
      select count(*) from library.local_tracks tracks
      join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
      where tracks.library_id = edited.library_id and tracks.album_id = edited.album_id)
      and (%(destination_keys)s::text[] is null or exists (
        select 1 from (
          select other.album_key from edited beside
            cross join lateral (
              select stored.album_key from library.local_albums stored where stored.id = beside.album_id offset 0) other
          union all
          select unnest(%(destination_keys)s::text[])
          union all
          select titled.album_key from unnest(%(destination_titles)s::text[]) destination(title)
            cross join lateral (
              select stored.album_key from library.local_albums stored
              where stored.library_id = edited.library_id
                and library.duplicate_identity_text(stored.title)
                  = library.duplicate_identity_text(destination.title)
              offset 0) titled
        ) involved
        cross join lateral (
          select 1 from app.album_ratings held
          where held.account_id = %(account_id)s and held.library_id = edited.library_id
            and held.album_key = involved.album_key and held.rating <> ratings.rating
          offset 0) differing))
    limit 1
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
# This account's ratings of the joined albums, and of their discs, held for the rest of the save's transaction.
_LOCKED_SQL = """
    select id, album_key, rating, provenance from app.album_ratings
    where account_id = %(account_id)s and library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
    order by id for update
"""
_DISCS_SQL = """
    select id, album_key, disc_key, rating, provenance from app.album_disc_ratings
    where account_id = %(account_id)s and library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
    order by id for update
"""
# Only disc rows that exist take the kept rating: the join carries an emptied album's disc row to an album without
# one, and the app may not delete disc rows, so nothing is added that a put-back would have to remove.
_WRITE_DISC_SQL = """
    update app.album_disc_ratings set rating = %(rating)s, provenance = %(provenance)s, updated_at = now()
    where account_id = %(account_id)s and library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
      and disc_key = %(disc_key)s and rating is distinct from %(rating)s
"""


def save_may_ask(config: Mapping[str, object], *, account_id: int, paths,
                 destinations: Sequence[tuple[str, str]] | None = None) -> bool:
    """Whether a save of these files can leave an album this account rates with no tracks and, given the save's
    ``destinations`` (album key, title), join it to one rated differently. Without that no join holds
    two ratings, so ``check`` would ask nothing; most saves end here, in one statement."""
    from music_app.services.postgres_connections import pooled_connection

    with pooled_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()) as connection:
        return connection.execute(
            _MAY_ASK_SQL, {"account_id": int(account_id), "paths": sorted(paths),
                           "destination_keys": None if destinations is None else [key for key, _title in destinations],
                           "destination_titles": [title for _key, title in destinations or ()]},
        ).fetchone() is not None


class EditTagsRatingChoice:
    def __init__(self, config: Mapping[str, object], *, connect=None, roots: Sequence[Mapping[str, object]] = ()):
        from music_app.services.postgres_connections import pooled_connection

        self._rule = RatingChoiceService(config)
        self._url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or pooled_connection
        self._roots = tuple(roots)

    def check(self, *, account_id: int, previous_entries, updated_entries, changed_fields,
              choice: object, typed_ratings: Mapping[str, int | None] | None = None) -> dict[str, object] | None:
        """What ``hold_in_transaction`` needs, or None when the save joins no albums
        this account rates differently. Raises RatingChoiceRequired for the first such join ``choice`` (one
        {copy_ref, ratings_ref} or a list of them) does not answer for exactly these ratings, unless the save types
        the rating of one of its moved tracks (``typed_ratings``, by path), which answers it. Read-only; bounded
        by the edited albums."""
        typed_ratings = dict(typed_ratings or {})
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
                if join.get("onto_stored") and int((read.get(keys[0]) or {}).get("tracks") or 0):
                    # Songs renamed onto an album that holds songs of its own bring it nothing: it keeps its
                    # rating, and theirs stays with their album, kept for them (empty_local_album_retirement).
                    # So there is nothing to choose, and a typed rating goes to the album the songs end in.
                    continue
                copies = [self._copy(key, read.get(key) or {}, rating_of.get(key)) for key in keys]
                typed = [typed_ratings[path] for path in join["moved_paths"] if path in typed_ratings]
                if typed:
                    rating, chosen_key, provenance = typed[0], keys[0], USER_PROVENANCE
                else:
                    chosen = self._rule.chosen_copy(library_id=library_id, album_key=keys[0], copies=copies,
                                                    choice=choice)
                    rating, chosen_key, provenance = _rating(chosen["rating"]), chosen["ref"], CHOSEN_PROVENANCE
                planned.append({
                    "album_keys": keys, "title": join["title"] or copies[0]["album"], "chosen_key": chosen_key,
                    "provenance": provenance,
                    "emptied_keys": list(join["emptied_keys"]), "moved_paths": list(join["moved_paths"]),
                    "rating": rating, "held": _held(held),
                    "held_discs": _held(connection.execute(_DISCS_SQL.replace(" for update", ""), parameters)),
                    "replaced": [{"album": copy["album"], "rating": copy["rating"]} for copy in copies
                                 if copy["rating"] not in (None, rating)]})
        return {"account_id": int(account_id), "library_id": library_id, "joins": planned} if planned else None

    def _copy(self, key: str, album: Mapping[str, object], rating: int | None) -> dict[str, object]:
        path = str(album.get("first_path") or "")
        folder = library_folder_line(os.path.dirname(path), self._roots) if path else ""
        return {"ref": key, "rating": rating, "album_key": key, "album": album.get("title") or "",
                "artist": album.get("artist") or "", "cover_path": album.get("cover_path"),
                "folder": folder, "tracks": int(album.get("tracks") or 0)}


def _held(rows) -> dict[int, tuple]:
    return {int(row["id"]): (row["album_key"], row.get("disc_key"), _rating(row["rating"]), row["provenance"])
            for row in rows}


def _disc_winners(join, discs) -> list[tuple[str, int, list[dict[str, object]]]]:
    """Each disc the joined albums rate differently: the chosen album's disc rating stays; a disc it does not rate
    keeps the destination's, or else the first album's that rates it. With the ratings it replaces."""
    rated: dict[str, dict[str, int]] = {}
    for album_key, disc_key, rating, _provenance in discs.values():
        if rating is not None:
            rated.setdefault(str(disc_key), {})[album_key] = rating
    winners = []
    for disc_key, by_album in sorted(rated.items()):
        if len(set(by_album.values())) < 2:
            continue
        keeper = next(key for key in (join["chosen_key"], *join["album_keys"]) if key in by_album)
        kept = by_album[keeper]
        replaced = [{"album": f"{join['title']} disc {disc_key}", "rating": rating}
                    for key, rating in by_album.items() if rating != kept]
        winners.append((disc_key, kept, replaced))
    return winners


def without_unsaved(plan: Mapping[str, object] | None, unsaved_paths) -> dict[str, object] | None:
    """The plan without the joins a partial save no longer makes: one of its moved files kept its old tags, so
    its album keeps that track."""
    unsaved = set(unsaved_paths or ())
    joins = [join for join in (plan or {}).get("joins", ()) if not unsaved.intersection(join["moved_paths"])]
    return {**plan, "joins": joins} if joins else None


def hold_in_transaction(connection, plan: Mapping[str, object]) -> list[dict[str, object] | None]:
    """In the save's transaction right after its inventory lock, before any track moves or album retires (their
    rows cascade away with the albums): this account's ratings of each join and of its discs are held and compared,
    by row, with those the choice was made on. Unchanged: the chosen rating, and each disc's kept rating
    (``_disc_winners``), are written on every joined album with one "Rating chosen" entry, so the join carries
    them and drops nothing of this account's. Changed: nothing is written, and the join carries ratings as it
    always has (the destination keeps its own). Per join, what ``confirm_in_transaction`` needs to put it back, or
    None when nothing was written."""
    written = []
    for join in plan["joins"]:
        base = {"account_id": plan["account_id"], "library_id": plan["library_id"], "album_keys": join["album_keys"]}
        discs = _held(connection.execute(_DISCS_SQL, base))
        if _held(connection.execute(_LOCKED_SQL, base)) != join["held"] or discs != join["held_discs"]:
            written.append(None)
            continue
        winners = _disc_winners(join, discs)
        replaced = [*join["replaced"], *(entry for _disc, _kept, entries in winners for entry in entries)]
        write = {**base, "rating": join["rating"], "provenance": join.get("provenance", CHOSEN_PROVENANCE)}
        entry = append_params(ratings_replaced_history_entry(join["title"], join["rating"], replaced,
                                                             source="edit_tags"),
                              scope=SimpleNamespace(library_id=int(plan["library_id"])))
        connection.execute(f"with {APPEND_CTE}, written as ({_WRITE_CHOSEN_SQL})"
                           " select (select count(*) from logged) as logged", {**write, **entry})
        for disc_key, kept, _entries in winners:
            connection.execute(_WRITE_DISC_SQL, {**write, "disc_key": disc_key, "rating": kept})
        written.append({"discs": discs, "disc_keys": [disc for disc, _kept, _entries in winners],
                        "log_event_id": entry["log_event_id"]})
    return written


_PUT_BACK_SQL = """
    update app.album_ratings ratings set rating = held.rating, provenance = held.provenance
    from jsonb_to_recordset(%(rows)s::jsonb) as held(id bigint, rating smallint, provenance text)
    where ratings.id = held.id
"""
_PUT_BACK_DISCS_SQL = _PUT_BACK_SQL.replace("app.album_ratings", "app.album_disc_ratings")
_ADDED_SQL = """
    delete from app.album_ratings where account_id = %(account_id)s and library_id = %(library_id)s
      and album_key = any(%(album_keys)s::text[]) and provenance = %(provenance)s and not (id = any(%(held)s::bigint[]))
"""


def confirm_in_transaction(connection, plan: Mapping[str, object], written) -> None:
    """Last in the save's transaction: a join that did not happen after all (an album it would empty still holds a
    track, or its moved tracks are not in one album) gets this account's ratings put back as they were held, and
    its "Rating chosen" entry goes. A rating is never left overwritten for a join that was not made."""
    from psycopg.types.json import Jsonb

    for join, record in zip(plan["joins"], written):
        if record is None:
            continue
        base = {"account_id": plan["account_id"], "library_id": plan["library_id"]}
        remaining = connection.execute(
            "select count(*) as n from library.local_albums where library_id = %(library_id)s"
            " and album_key = any(%(keys)s::text[])", {**base, "keys": join["emptied_keys"]}).fetchone()["n"]
        albums = connection.execute(
            """select count(distinct tracks.album_id) as n from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               where tracks.library_id = %(library_id)s and files.private_path = any(%(paths)s::text[])""",
            {**base, "paths": join["moved_paths"]}).fetchone()["n"]
        if remaining == 0 and albums == 1:
            continue
        restore = {**base, "album_keys": join["album_keys"], "provenance": join.get("provenance", CHOSEN_PROVENANCE)}
        for held, sql in ((join["held"], _PUT_BACK_SQL), (record["discs"], _PUT_BACK_DISCS_SQL)):
            connection.execute(sql, {"rows": Jsonb([{"id": row_id, "rating": values[2], "provenance": values[3]}
                                                    for row_id, values in held.items()])})
        connection.execute(_ADDED_SQL, {**restore, "held": sorted(join["held"])})
        connection.execute("delete from ops.log_history_events where library_id = %s and event_id = %s",
                           (int(plan["library_id"]), record["log_event_id"]))
