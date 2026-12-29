"""Album Tops follow the library: a top sorted by year or artist is sorted again when its albums' tags change, and a
top set to load new albums takes those of its artists and their extended families (migration 0793).

A publication of changed albums queues them in its own transaction, only when a top could need them; the worker then
reads by key those albums and the tops they concern.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from music_app.services import saved_lists
from music_app.services.artist_family_links import family_related_artist_ids_sql

FOLLOW_JOB_KIND = "album_tops.follow_library"
# A waiting job holds at most this many albums; with more, every top is looked through once.
_ALBUMS_PER_JOB = 500
# So many newer albums are offered at once.
_NEWER_ALBUMS = 500
# Names that stand for no artist: one compilation in a top never loads every other.
_VARIOUS = ("va", "v.a.", "various artists", "various artist", "various")


# Queues the changed albums (null: any may have changed) with those already waiting, only when a top could need them.
# A publication carries this in the statement that writes its change log, whose parameters it shares.
NOTE_CHANGED_ALBUMS_CTE = f"""
    album_tops_noted as (
      insert into ops.background_jobs (kind, dedupe_key, payload, max_attempts)
      select '{FOLLOW_JOB_KIND}', (%(change_log_library_id)s::bigint)::text,
             jsonb_build_object('library_id', %(change_log_library_id)s::bigint, 'album_ids',
               case when cardinality(%(change_log_ids)s::bigint[]) <= {_ALBUMS_PER_JOB}
                 then to_jsonb(%(change_log_ids)s::bigint[]) end), 5
      where (%(change_log_ids)s::bigint[] is null or cardinality(%(change_log_ids)s::bigint[]) > 0)
        and exists (select 1 from app.saved_lists where library_id = %(change_log_library_id)s
                    and (load_new_albums or album_order in ('year', 'artist')))
      on conflict (kind, dedupe_key) where state in ('queued', 'retry_wait') and dedupe_key is not null
      do update set updated_at = now(), payload = jsonb_set(excluded.payload, '{{album_ids}}', case
        when jsonb_typeof(ops.background_jobs.payload -> 'album_ids') = 'array'
          and jsonb_typeof(excluded.payload -> 'album_ids') = 'array'
          and jsonb_array_length(ops.background_jobs.payload -> 'album_ids')
            + jsonb_array_length(excluded.payload -> 'album_ids') <= {_ALBUMS_PER_JOB}
        then (ops.background_jobs.payload -> 'album_ids') || (excluded.payload -> 'album_ids')
        else 'null'::jsonb end)
      returning 1)"""


def note_changed_albums(connection: Any, library_id: int, album_ids: Iterable[int] | None) -> None:
    """The same in a statement of its own, for a change that writes no change log."""
    connection.execute(f"with {NOTE_CHANGED_ALBUMS_CTE} select 1", {
        "change_log_library_id": library_id,
        "change_log_ids": None if album_ids is None else sorted({int(value) for value in album_ids} - {0})})


def run_follow_job(context) -> None:
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD

    payload: Mapping[str, Any] = context.job.payload
    with leased_connection(str(context.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""),
                           workload=DATABASE_WORKLOAD) as connection:
        library_id, album_ids = int(payload["library_id"]), payload.get("album_ids")
        for saved in concerned_tops(connection, library_id, album_ids):
            context.checkpoint()
            follow_library(connection, saved["id"], album_ids)
            connection.commit()


def concerned_tops(connection: Any, library_id: int, album_ids: list[int] | None) -> list[dict[str, Any]]:
    """The tops that load new albums, and the sorted ones that hold a changed album."""
    return connection.execute(
        """select id from app.saved_lists where library_id = %(library)s and load_new_albums
           union
           select lists.id from app.saved_lists lists
           where lists.library_id = %(library)s and lists.album_order in ('year', 'artist')
             and (%(albums)s::bigint[] is null or lists.id in (
               select items.list_id from library.local_tracks tracks
               join app.saved_list_items items on items.track_id = tracks.id
               where tracks.album_id = any(%(albums)s::bigint[])))
           order by id""", {"library": library_id, "albums": album_ids}).fetchall()


def follow_library(connection: Any, list_id: int, album_ids: list[int] | None) -> int:
    """Brings one top up to date with the changed albums; how many albums were loaded. The caller commits."""
    saved = connection.execute(
        """select id, ref::text, account_id, library_id, kind, album_order, load_new_albums, loads_since
           from app.saved_lists where id = %s for update""", (list_id,)).fetchone()
    if saved is None:
        return 0
    loaded = _load_new_albums(connection, saved, album_ids) if saved["load_new_albums"] else 0
    if not loaded and saved["album_order"] in (saved_lists.YEAR, saved_lists.ARTIST) \
            and saved_lists.place_albums(connection, saved["id"], saved["album_order"]):
        saved_lists.note_reordered(connection, saved)
    return loaded


def newer_albums(connection: Any, saved: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The library's albums by a top's artists that came out after the artist's newest album in it: what turning the
    loading of new albums on offers to add. Each once, however many copies the library has; none its owner left out."""
    return [dict(row) for row in connection.execute(
        f"""with held as (
              select albums.artist_id, max(albums.release_year) as newest
              from app.saved_list_items items join library.local_tracks tracks on tracks.id = items.track_id
              join library.local_albums albums on albums.id = tracks.album_id
              join library.local_artists artists on artists.id = albums.artist_id
              where items.list_id = %(list)s and lower(btrim(artists.name)) <> all(%(various)s)
              group by albums.artist_id)
            select distinct on (albums.release_year, artists.id, lower(albums.title)) albums.id, albums.title,
                   artists.name as artist, albums.release_year as year, albums.cover_path, {saved_lists.SORT_KEYS}
            from held join library.local_albums albums on albums.artist_id = held.artist_id
            join library.local_artists artists on artists.id = albums.artist_id
            where albums.release_year > held.newest and albums.library_id = %(library)s
              and {saved_lists.PLAYABLE_ALBUM}
              and not exists (select 1 from app.saved_list_left_out left_out where left_out.list_id = %(list)s
                and left_out.artist = lower(artists.name) and left_out.album = lower(albums.title))
            order by albums.release_year, artists.id, lower(albums.title), albums.id limit {_NEWER_ALBUMS}""",
        {"list": saved["id"], "library": saved["library_id"], "various": list(_VARIOUS)})]


def _load_new_albums(connection: Any, saved: Mapping[str, Any], album_ids: list[int] | None) -> int:
    parameters = {"list": saved["id"], "library": saved["library_id"], "since": saved["loads_since"],
                  "albums": album_ids, "various": list(_VARIOUS)}
    # Most changes are edits of known albums: the top's artists are read only for a new one.
    if album_ids is not None and connection.execute(
            """select 1 from library.local_albums where id = any(%(albums)s::bigint[]) and library_id = %(library)s
               and first_seen_at > %(since)s limit 1""", parameters).fetchone() is None:
        return 0
    songs = connection.execute(
        f"""with listed as (
              select distinct albums.artist_id from app.saved_list_items items
              join library.local_tracks tracks on tracks.id = items.track_id
              join library.local_albums albums on albums.id = tracks.album_id
              join library.local_artists artists on artists.id = albums.artist_id
              where items.list_id = %(list)s and lower(btrim(artists.name)) <> all(%(various)s)),
            followed as (
              select artist_id from listed
              union
              select related.artist_id from listed
              cross join lateral ({family_related_artist_ids_sql("listed.artist_id")}) related)
            select song.id
            from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
            -- An old album under a new name has a new row but its old songs: it is not new.
            cross join lateral (select min(id) as id, min(first_seen_at) as first_seen_at
                                from library.local_tracks tracks where tracks.album_id = albums.id) song
            where albums.artist_id in (select artist_id from followed) and albums.library_id = %(library)s
              and albums.first_seen_at > %(since)s and song.first_seen_at > %(since)s
              and (%(albums)s::bigint[] is null or albums.id = any(%(albums)s::bigint[]))
              and not exists (select 1 from app.saved_list_left_out left_out where left_out.list_id = %(list)s
                and left_out.artist = lower(artists.name) and left_out.album = lower(albums.title))
            order by albums.release_year nulls last, albums.id""", parameters).fetchall()
    return saved_lists.add_songs(connection, saved, [row["id"] for row in songs]) if songs else 0
