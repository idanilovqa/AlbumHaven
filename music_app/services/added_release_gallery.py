"""Albums added with Add to Library as gallery albums: cards without files, for every member of the library.

They take the missing-album route: an added album is a row beside the missing albums' rows, one occurrence in the
stored gallery membership (its `missing_album_key` names `added-release::<release id>`), and a payload hydrated by
key. Its `inventory_status` is `added`, never `missing`. Only the gallery's own reads load these rows; the missing
album lists of Problematic Files never do.

An added album whose album the library holds as files is shown by the want list alone, until it is removed or finished (`_FINISHED_TITLES_SQL`): its membership entry is withheld when the
entry is published, so the counts and the cards agree. Whatever changes one of those two sides publishes the entry
again by key: adding and removing (`publish_added_release`), and a publication of local albums by the same artist
(`added_keys_of_changed_albums`).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from psycopg.types.json import Jsonb

from music_app.services.album_ratings_postgres import valid_tag_rating_sql
from music_app.services.release_identity import artist_identity, release_identity_key

ADDED_RELEASE_KEY_PREFIX = "added-release::"
# The search command that shows a member's own want list: every album they added, released or in the library or not, until it is removed or finished.
WANT_LIST_QUERY = ":want"

_BOOTSTRAP_LIBRARY_SQL = """(
  select libraries.id from app.bootstrap_owners owners
  join library.libraries libraries on libraries.owner_account_id = owners.account_id
   and libraries.name = 'Local Library' and libraries.library_kind = 'local'
  where owners.owner_key = 'local-bootstrap-owner' limit 1)"""

# The library's own spelling of the artist (local_artists_release_key_idx), so an added album stands under the artist
# the library already has.
_ADDED_RELEASES_SQL = """
select added.library_id, {account} as account_id, c.id as added_release_id, c.identity_key, c.artist, c.title,
       c.release_date, c.date_precision, c.release_type, c.track_count, c.length_seconds, c.cover_url <> '' as has_cover,
       same_artist.name as local_artist_name, {titles} as local_titles
from {table} added
join integration.release_catalog c on c.id = added.release_id
left join lateral (
  select min(artists.name) as name, array_agg(artists.id) as ids from library.local_artists artists
  where library.release_artist_key(artists.name) = library.release_artist_key(c.artist)
    and artists.library_id = added.library_id
) same_artist on true
where added.library_id = {library} {only}
order by c.id
"""
# The titles that artist has files of (local_albums_artist_title_idx).
_LOCAL_TITLES_SQL = """array(
  select albums.title from library.local_albums albums
  where albums.artist_id = any(same_artist.ids) and exists (
    select 1 from library.local_tracks tracks
    join library.local_track_files files on files.track_id = tracks.id
    where tracks.album_id = albums.id))"""


# The titles of that artist's albums which the member who wants this one is finished with (owner, 2026-12-29):
# rated, and at least half of the songs played since it was added. Plays and ratings are each member's own. The files'
# rating tag is the library owner's, where the app has no rating row.
_FINISHED_TITLES_SQL = f"""array(
  select albums.title from library.local_albums albums
  join library.libraries home on home.id = albums.library_id
  where albums.artist_id = any(same_artist.ids)
    and coalesce(
      (select ratings.rating is not null from app.album_ratings ratings
       where ratings.account_id = added.account_id and ratings.library_id = home.id
         and ratings.album_key = albums.album_key),
      home.owner_account_id = added.account_id
        and ({valid_tag_rating_sql("albums.metadata -> 'tag_album_rating'")}) is not null)
    and (
      select count(*) > 0 and 2 * count(*) filter (where exists (
          select 1 from integration.listen_history heard
          where heard.track_id = tracks.id and heard.account_id = added.account_id
            and heard.played_at >= added.added_at
            and (heard.measured_listened_seconds is null or heard.measured_listened_seconds > 0)
        ) or exists (
          select 1 from integration.recent_lastfm_plays heard
          where heard.track_id = tracks.id and heard.account_id = added.account_id
            and heard.played_at >= extract(epoch from added.added_at)
        )) >= count(*)
      from library.local_tracks tracks where tracks.album_id = albums.id))"""


def _added_sql(*, titles: str = "null::text[]", only: str = "", wants: bool = False) -> str:
    """The albums the library's gallery shows, or its members' wants."""
    return _ADDED_RELEASES_SQL.format(
        library=_BOOTSTRAP_LIBRARY_SQL, titles=titles, only=only,
        table="library.release_wants" if wants else "library.added_releases",
        account="added.account_id" if wants else "null::bigint")


def is_want_list_query(query: object) -> bool:
    return str(query or "").strip().casefold() == WANT_LIST_QUERY


def added_release_key(release_id: int) -> str:
    return f"{ADDED_RELEASE_KEY_PREFIX}{int(release_id)}"


def added_release_id(album_key: object) -> int | None:
    text = str(album_key or "")
    number = text[len(ADDED_RELEASE_KEY_PREFIX):]
    return int(number) if text.startswith(ADDED_RELEASE_KEY_PREFIX) and number.isdecimal() else None


def split_added_keys(album_keys: Iterable[str]) -> tuple[list[str], list[str]]:
    """(the keys of library albums, the keys of added albums)"""
    keys = list(album_keys)
    return [key for key in keys if added_release_id(key) is None], [key for key in keys if added_release_id(key) is not None]


def held_by_the_library(row: Mapping[str, Any]) -> bool:
    """Whether one of the row's local titles is this very album."""
    return any(release_identity_key(row["artist"], title) == row["identity_key"] for title in row["local_titles"] or ())


def _gallery_row(row: Mapping[str, Any]) -> dict[str, object]:
    """The catalogue's album in the shape of a missing-album row; `added_release_id` tells the two apart."""
    released = row["release_date"].isoformat()
    return {
        "added_release_id": int(row["added_release_id"]),
        "album_key": added_release_key(row["added_release_id"]),
        "album_title": row["title"],
        "artist_name": row["local_artist_name"] or row["artist"],
        "album_release_year": row["release_date"].year,
        # As precise as it is known: "2027", "2027-03" or "2027-03-12".
        "release_date": released[:{"year": 4, "month": 7}.get(row["date_precision"], 10)],
        "release_type": row["release_type"],
        "track_count": row["track_count"],
        "length_seconds": row["length_seconds"],
        "has_cover": row["has_cover"],
        "file_library_root_category": "main_library",
        # The projection takes a file-less album only as a whole; there is no file here to be otherwise.
        "file_scan_cache_stale": True,
    }


def _release_ids(album_keys: Iterable[str]) -> list[int]:
    return sorted({release_id for key in album_keys if (release_id := added_release_id(key)) is not None})


def load_publishable_added_rows(
    connection: Any, album_keys: Iterable[str] | None = None,
) -> list[dict[str, object]]:
    """For a publication: the library's added albums, or those of `album_keys`, without the ones it holds as files."""
    release_ids = None if album_keys is None else _release_ids(album_keys)
    if release_ids == []:
        return []
    rows = connection.execute(
        _added_sql(
            titles=_LOCAL_TITLES_SQL,
            only="" if release_ids is None else "and added.release_id = any(%(release_ids)s::bigint[])"),
        {} if release_ids is None else {"release_ids": release_ids},
    ).fetchall()
    return [_gallery_row(row) for row in rows if not held_by_the_library(row)]


def load_published_added_rows(connection: Any, album_keys: Iterable[str]) -> list[dict[str, object]]:
    """The added albums a stored membership lists. It already withheld the ones the library holds, so a page shows
    exactly what its counts say."""
    release_ids = _release_ids(album_keys)
    if not release_ids:
        return []
    rows = connection.execute(
        _added_sql(only="and added.release_id = any(%(release_ids)s::bigint[])"),
        {"release_ids": release_ids},
    ).fetchall()
    return [_gallery_row(row) for row in rows]


def load_want_list_rows(connection: Any, account_id: int | None) -> list[dict[str, object]]:
    """The albums this member wants and is not finished with, the ones the library holds as files included."""
    if account_id is None:
        return []
    rows = connection.execute(
        _added_sql(titles=_FINISHED_TITLES_SQL, only="and added.account_id = %(account_id)s", wants=True),
        {"account_id": account_id}).fetchall()
    return [_gallery_row(row) for row in rows if not held_by_the_library(row)]


def load_finished_wants(connection: Any) -> list[tuple[int, int, int]]:
    """(library, member, release) of each want whose album its member has listened to and rated."""
    rows = connection.execute(_added_sql(titles=_FINISHED_TITLES_SQL, wants=True)).fetchall()
    return [(int(row["library_id"]), int(row["account_id"]), int(row["added_release_id"]))
            for row in rows if held_by_the_library(row)]


def load_scope_added_rows(connection: Any, *, scope_key: str) -> list[dict[str, object]]:
    """Every added album the scope's stored membership lists, for a search to match: the library's added albums by
    their primary key, each looked up once in the membership by its album key."""
    rows = connection.execute(
        _added_sql(
            only=f"""and exists (select 1 from library.gallery_membership_entries entries
                where entries.library_id = added.library_id and entries.scope_key = %(scope_key)s
                  and entries.album_key = '{ADDED_RELEASE_KEY_PREFIX}' || added.release_id)"""),
        {"scope_key": scope_key},
    ).fetchall()
    return [_gallery_row(row) for row in rows]


def load_artist_added_release_rows(
    connection: Any, *, scope_key: str, artist_ids: Iterable[str],
) -> list[dict[str, object]]:
    """The added albums the scope's stored membership lists under these artists, by its primary key."""
    identities = sorted({artist_id for artist_id in artist_ids if artist_id})
    if not identities:
        return []
    keys = [row["album_key"] for row in connection.execute(
        f"""select distinct entries.album_key from library.gallery_membership_entries entries
            where entries.library_id = {_BOOTSTRAP_LIBRARY_SQL} and entries.scope_key = %(scope_key)s
              and entries.artist_id = any(%(artist_ids)s::text[])
              and starts_with(entries.album_key, '{ADDED_RELEASE_KEY_PREFIX}')""",
        {"scope_key": scope_key, "artist_ids": identities},
    ).fetchall()]
    return load_published_added_rows(connection, keys)


def added_release_album(row: Mapping[str, Any]) -> dict[str, object]:
    release_id = int(row["added_release_id"])
    artist = str(row["artist_name"])
    return {
        "album_id": None,
        "selected_covers_loaded": False,
        "key": row["album_key"],
        "album_ref": row["album_key"],
        "_persisted_album_key": row["album_key"],
        "name": row["album_title"],
        "album_artist": artist,
        "artists": [artist],
        "year": row["album_release_year"],
        "release_date": row["release_date"],
        "edition": "",
        "release_type": str(row["release_type"] or "Album").upper(),
        "cover_path": None,
        "cover_preview_url": f"/home/releases/{release_id}/cover?size=thumb" if row["has_cover"] else "",
        "inventory_status": "added",
        "library_root_category": "main_library",
        "track_count_preview": int(row["track_count"] or 0),
        "total_duration_seconds": int(row["length_seconds"] or 0),
        "can_play": False,
        "tracks": [],
        "open_directory_ref": [],
        "_file_entries": [],
        "playback_available": False,
        "file_actions_available": False,
    }


def added_keys_of_changed_albums(
    connection: Any, context: Mapping[str, object], *, album_ids: Iterable[int], album_keys: Iterable[str],
) -> list[str]:
    """The added albums a change of these local albums can hide, show or move to another spelling of their artist:
    those of the same artists. A removed or renamed album is known by its key alone (`artist::title...`). Reads
    nothing while the library has no added album (`gallery_projection_context` says so)."""
    if not context.get("has_added_releases"):
        return []
    artists = {artist_identity(str(key).split("::", 1)[0]) for key in split_added_keys(album_keys)[0]}
    ids = sorted({int(value) for value in album_ids if value})
    if ids:
        artists.update(artist_identity(row["name"]) for row in connection.execute(
            """select distinct artists.name from library.local_albums albums
               join library.local_artists artists on artists.id = albums.artist_id
               where albums.id = any(%s::bigint[])""", (ids,)).fetchall())
    artists.discard("")
    if not artists:
        return []
    return [added_release_key(row["id"]) for row in connection.execute(
        """select c.id, c.identity_key from library.added_releases added
           join integration.release_catalog c on c.id = added.release_id where added.library_id = %s""",
        (context["library_id"],)).fetchall() if row["identity_key"].partition("|")[0] in artists]


def publish_added_release(connection: Any, config: Mapping[str, object], library_id: int, release_id: int) -> None:
    """In the add's or removal's own transaction: this one album's entry in every published gallery scope, and one
    step of the gallery generation, which open pages follow. Two keyed calls whatever the library's size; the first
    holds the gallery state row, so no other publication moves a header in between (migration 0912)."""
    from music_app.services import gallery_projection_postgres as gallery

    locked = connection.execute(
        "select library.lock_gallery_projection(%s) as generation", (library_id,)).fetchone()
    if not locked or locked["generation"] is None:
        return  # not the library the gallery shows, or its gallery was never prepared
    context = gallery.gallery_projection_context(connection)
    headers = gallery._membership_headers(connection, {**context, "builder_version": gallery.BUILDER_VERSION})
    key = added_release_key(release_id)

    def publish(patches: list[dict[str, object]]) -> list[str]:
        connection.execute(
            "select library.publish_added_release_membership(%s, %s, %s, %s)",
            (library_id, gallery.BUILDER_VERSION, key, Jsonb(patches)),
        )
        return []

    publish_all = gallery._header_membership_publisher(connection, config, context, [key], [], {}, publish=publish)
    if headers:
        publish_all([(header, int(header["source_generation"])) for header in headers])
    else:
        publish([])
