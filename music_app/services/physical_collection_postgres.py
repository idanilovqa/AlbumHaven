"""A user's physical collection and want list: exact Discogs editions, owned by one account.

Every write names the account it belongs to; nothing here can change another account's rows. The lists are not
tied to local files (see migration 0800).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from music_app.services.physical_collection_discogs import album_match_key
from music_app.services.postgres_connections import pooled_connection as _connect

PAGE_SIZE = 60
MOST_ALBUM_KEYS = 300
MEDIA_CONDITIONS = ("", "M", "NM", "VG+", "VG", "G+", "G", "F", "P")
SLEEVE_CONDITIONS = MEDIA_CONDITIONS + ("generic", "not_graded", "no_cover")
_EDITION_COLUMNS = """e.discogs_release_id as release_id, e.artist, e.title, e.release_year as year, e.country, e.format,
  e.label, e.catalog_number, e.thumbnail_url, e.album_match_key"""


class AlreadyOwned(Exception):
    """The account already holds a copy of this edition and did not ask for a second one."""


def _id(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("A positive id is required.")
    return value


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class PostgresPhysicalCollection:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None):
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect

    def _connection(self):
        if not self._database_url:
            raise RuntimeError("An application database is required for the physical collection.")
        return self._connect(self._database_url)

    def members(self, *, account_id: int, library_id: int | None) -> list[dict[str, object]]:
        """The viewer, then the other active members of the viewer's library."""
        viewer = _id(account_id)
        with self._connection() as connection:
            rows = connection.execute(
                """select a.id as account_id, a.display_name
                   from app.accounts a
                   where a.is_active is true and a.disabled_at is null
                     and (a.id = %(viewer)s or (%(library)s::bigint is not null and exists (
                       select 1 from library.library_memberships theirs
                       join library.library_memberships mine on mine.library_id = theirs.library_id
                       where theirs.account_id = a.id and mine.account_id = %(viewer)s and theirs.library_id = %(library)s)))
                   order by (a.id <> %(viewer)s), lower(a.display_name), a.id
                   limit 200""",
                {"viewer": viewer, "library": library_id},
            ).fetchall()
        return [{"account_id": row["account_id"], "display_name": row["display_name"], "is_self": row["account_id"] == viewer} for row in rows]

    def load_page(self, *, owner_account_id: int, wants: bool, own: bool, library_id: int | None, search: str = "",
                  cursor: tuple[str, int] | None = None) -> dict[str, object]:
        """One page of a list, newest first. Notes leave the server only for the owner."""
        owner = _id(owner_account_id)
        table, key = ("app.physical_wants", "c.discogs_release_id") if wants else ("app.physical_copies", "c.id")
        where, params = ["c.account_id = %(owner)s"], {"owner": owner, "limit": PAGE_SIZE + 1}
        text = " ".join(str(search or "").split())[:200]
        if text:
            where.append("(e.artist ilike %(q)s or e.title ilike %(q)s or e.label ilike %(q)s or e.catalog_number ilike %(q)s)")
            params["q"] = _like(text)
        if cursor:
            where.append(f"(c.added_at, {key}) < (%(after_time)s::timestamptz, %(after_id)s)")
            params.update(after_time=cursor[0], after_id=cursor[1])
        copy_columns = "null::bigint as copy_id, '' as media, '' as sleeve, '' as notes" if wants else \
            "c.id as copy_id, c.media_condition as media, c.sleeve_condition as sleeve, c.notes"
        with self._connection() as connection:
            total = connection.execute(f"select count(*) as total from {table} c where c.account_id = %s", (owner,)).fetchone()["total"]
            rows = connection.execute(
                f"""select {copy_columns}, c.added_at, {key} as cursor_id, {_EDITION_COLUMNS}
                    from {table} c join app.physical_editions e on e.discogs_release_id = c.discogs_release_id
                    where {' and '.join(where)}
                    order by c.added_at desc, {key} desc limit %(limit)s""",
                params,
            ).fetchall()
            albums = self._local_albums(connection, library_id, rows[:PAGE_SIZE])
        items = []
        for row in rows[:PAGE_SIZE]:
            item = {name: row[name] for name in ("copy_id", "release_id", "artist", "title", "year", "country", "format", "label",
                                                 "catalog_number", "thumbnail_url", "media", "sleeve")}
            item["notes"] = row["notes"] if own else ""
            item["added_at"] = row["added_at"].isoformat()
            item["album"] = albums.get(row["album_match_key"])
            items.append(item)
        last = rows[PAGE_SIZE - 1] if len(rows) > PAGE_SIZE else None
        return {"total": total, "items": items,
                "next_cursor": f"{last['added_at'].isoformat()}|{last['cursor_id']}" if last else None}

    @staticmethod
    def _local_albums(connection, library_id: int | None, rows) -> dict[str, dict[str, object]]:
        """The local album of each edition on a page, found by title through the title index, then by match key."""
        wanted = {row["album_match_key"] for row in rows}
        titles = sorted({str(row["title"]).lower() for row in rows})
        if library_id is None or not titles:
            return {}
        found = connection.execute(
            """select la.album_key, la.title, ar.name as artist
               from library.local_albums la join library.local_artists ar on ar.id = la.artist_id
               where la.library_id = %s and lower(la.title) = any(%s::text[])
               order by la.id limit 600""",
            (library_id, titles),
        ).fetchall()
        albums: dict[str, dict[str, object]] = {}
        for album in found:
            match_key = album_match_key(album["artist"], album["title"])
            if match_key in wanted:
                albums.setdefault(match_key, {"album_key": album["album_key"], "title": album["title"], "artist": album["artist"]})
        return albums

    def album_identity(self, *, library_id: int | None, album_key: str) -> dict[str, str] | None:
        if library_id is None:
            return None
        with self._connection() as connection:
            row = connection.execute(
                """select la.title, ar.name as artist from library.local_albums la
                   join library.local_artists ar on ar.id = la.artist_id
                   where la.library_id = %s and la.album_key = %s""",
                (library_id, str(album_key)),
            ).fetchone()
        return {"title": row["title"], "artist": row["artist"]} if row else None

    def owned_album_keys(self, *, account_id: int, library_id: int | None, album_keys: list[str]) -> list[str]:
        """Which of the given local albums have an owned edition. Two keyed reads, whatever the collection's size."""
        owner = _id(account_id)
        keys = list(dict.fromkeys(str(key) for key in album_keys))[:MOST_ALBUM_KEYS]
        if library_id is None or not keys:
            return []
        with self._connection() as connection:
            albums = connection.execute(
                """select la.album_key, la.title, ar.name as artist from library.local_albums la
                   join library.local_artists ar on ar.id = la.artist_id
                   where la.library_id = %s and la.album_key = any(%s::text[])""",
                (library_id, keys),
            ).fetchall()
            by_match_key: dict[str, list[str]] = {}
            for album in albums:
                by_match_key.setdefault(album_match_key(album["artist"], album["title"]), []).append(album["album_key"])
            if not by_match_key:
                return []
            owned = connection.execute(
                """select distinct e.album_match_key from app.physical_copies c
                   join app.physical_editions e on e.discogs_release_id = c.discogs_release_id
                   where c.account_id = %s and e.album_match_key = any(%s::text[])""",
                (owner, list(by_match_key)),
            ).fetchall()
        return sorted(key for row in owned for key in by_match_key[row["album_match_key"]])

    def marks(self, *, account_id: int, release_ids: list[int]) -> dict[str, list[int]]:
        """Which of these editions the account owns and wants."""
        owner, ids = _id(account_id), [int(value) for value in release_ids][:500]
        if not ids:
            return {"owned": [], "wanted": []}
        with self._connection() as connection:
            owned = connection.execute(
                "select distinct discogs_release_id from app.physical_copies where account_id = %s and discogs_release_id = any(%s::bigint[])",
                (owner, ids)).fetchall()
            wanted = connection.execute(
                "select discogs_release_id from app.physical_wants where account_id = %s and discogs_release_id = any(%s::bigint[])",
                (owner, ids)).fetchall()
        return {"owned": sorted(row["discogs_release_id"] for row in owned), "wanted": sorted(row["discogs_release_id"] for row in wanted)}

    def stored_edition(self, release_id: int) -> bool:
        with self._connection() as connection:
            return connection.execute("select 1 as found from app.physical_editions where discogs_release_id = %s", (_id(release_id),)).fetchone() is not None

    @staticmethod
    def _save_edition(connection, edition: Mapping[str, object] | None) -> None:
        if edition is None:
            return
        connection.execute(
            """insert into app.physical_editions(discogs_release_id, discogs_master_id, artist, title, album_match_key, release_year,
                 country, format, label, catalog_number, barcode, thumbnail_url)
               values (%(release_id)s, %(master_id)s, %(artist)s, %(title)s, %(album_match_key)s, %(year)s, %(country)s, %(format)s,
                 %(label)s, %(catalog_number)s, %(barcode)s, %(thumbnail_url)s)
               on conflict (discogs_release_id) do update set discogs_master_id = excluded.discogs_master_id, artist = excluded.artist,
                 title = excluded.title, album_match_key = excluded.album_match_key, release_year = excluded.release_year,
                 country = excluded.country, format = excluded.format, label = excluded.label,
                 catalog_number = excluded.catalog_number, barcode = excluded.barcode, thumbnail_url = excluded.thumbnail_url,
                 fetched_at = now()""",
            dict(edition),
        )

    def add_copy(self, *, account_id: int, release_id: int, edition: Mapping[str, object] | None, second_copy: bool) -> dict[str, object]:
        """Adds one copy and takes the edition off the want list. `edition` is None when its facts are already stored."""
        owner, release = _id(account_id), _id(release_id)
        with self._connection() as connection, connection.transaction():
            self._save_edition(connection, edition)
            # One add at a time per account and edition, so two quick clicks cannot both pass the check below.
            connection.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"physical-copy:{owner}:{release}",))
            held = connection.execute(
                "select 1 as found from app.physical_copies where account_id = %s and discogs_release_id = %s limit 1", (owner, release)).fetchone()
            if held and not second_copy:
                raise AlreadyOwned()
            row = connection.execute(
                "insert into app.physical_copies(account_id, discogs_release_id) values (%s, %s) returning id", (owner, release)).fetchone()
            connection.execute("delete from app.physical_wants where account_id = %s and discogs_release_id = %s", (owner, release))
        return {"copy_id": row["id"], "release_id": release}

    def update_copy(self, *, account_id: int, copy_id: int, media: str, sleeve: str, notes: str) -> bool:
        with self._connection() as connection:
            return connection.execute(
                """update app.physical_copies set media_condition = %s, sleeve_condition = %s, notes = %s, updated_at = now()
                   where id = %s and account_id = %s returning id""",
                (media, sleeve, notes, _id(copy_id), _id(account_id)),
            ).fetchone() is not None

    def remove_copy(self, *, account_id: int, copy_id: int) -> bool:
        with self._connection() as connection:
            return connection.execute(
                "delete from app.physical_copies where id = %s and account_id = %s returning id", (_id(copy_id), _id(account_id))).fetchone() is not None

    def add_want(self, *, account_id: int, release_id: int, edition: Mapping[str, object] | None) -> None:
        with self._connection() as connection, connection.transaction():
            self._save_edition(connection, edition)
            connection.execute(
                "insert into app.physical_wants(account_id, discogs_release_id) values (%s, %s) on conflict do nothing",
                (_id(account_id), _id(release_id)))

    def remove_want(self, *, account_id: int, release_id: int) -> None:
        with self._connection() as connection:
            connection.execute("delete from app.physical_wants where account_id = %s and discogs_release_id = %s", (_id(account_id), _id(release_id)))
