"""A user's physical collection and want list: exact Discogs editions, owned by one account.

Every write names the account it belongs to; nothing here can change another account's rows. The lists are not
tied to local files (see migration 0800).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from music_app.services.physical_collection_discogs import album_match_key
from music_app.services.postgres_connections import pooled_connection as _connect

PAGE_SIZE = 60
MOST_ALBUM_KEYS = 100
MOST_SCANS, MOST_SCAN_EDITIONS = 200, 50
_SCAN_FIELDS = ("release_id", "master_id", "artist", "title", "year", "country", "format", "label", "catalog_number", "thumbnail_url")
MEDIA_CONDITIONS = ("", "M", "NM", "VG+", "VG", "G+", "G", "F", "P")
SLEEVE_CONDITIONS = MEDIA_CONDITIONS + ("generic", "not_graded", "no_cover")
_EDITION_COLUMNS = """e.discogs_release_id as release_id, e.artist, e.title, e.release_year as year, e.country, e.format,
  e.label, e.catalog_number, e.thumbnail_url, e.cover_url, e.album_match_key"""

_INSERT_EDITION = """insert into app.physical_editions(discogs_release_id, discogs_master_id, artist, title, album_match_key, release_year,
                 country, format, label, catalog_number, barcode, thumbnail_url, cover_url)
               values (%(release_id)s, %(master_id)s, %(artist)s, %(title)s, %(album_match_key)s, %(year)s, %(country)s, %(format)s,
                 %(label)s, %(catalog_number)s, %(barcode)s, %(thumbnail_url)s, %(cover_url)s)"""


class AlreadyOwned(Exception):
    """The account already holds a copy of this edition and did not ask for a second one."""


class FolderExists(Exception):
    """Another folder of the account has this name."""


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
                  cursor: tuple[str, int] | None = None, folder: int | None = None) -> dict[str, object]:
        """One page of a list, newest first. Notes leave the server only for the owner. `folder`: 0 is no folder, None is all."""
        owner = _id(owner_account_id)
        table, key = ("app.physical_wants", "c.discogs_release_id") if wants else ("app.physical_copies", "c.id")
        where, params = ["c.account_id = %(owner)s"], {"owner": owner, "limit": PAGE_SIZE + 1}
        text = " ".join(str(search or "").split())[:200]
        if text:
            where.append("(e.artist ilike %(q)s or e.title ilike %(q)s or e.label ilike %(q)s or e.catalog_number ilike %(q)s)")
            params["q"] = _like(text)
        if folder is not None and not wants:
            where.append("c.folder_id is null" if folder == 0 else "c.folder_id = %(folder)s")
            params["folder"] = folder
        if cursor:
            where.append(f"(c.added_at, {key}) < (%(after_time)s::timestamptz, %(after_id)s)")
            params.update(after_time=cursor[0], after_id=cursor[1])
        copy_columns = "null::bigint as copy_id, '' as media, '' as sleeve, 0 as rating, '' as notes, null::bigint as folder_id" if wants else \
            "c.id as copy_id, c.media_condition as media, c.sleeve_condition as sleeve, c.rating, c.notes, c.folder_id"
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
                                                 "catalog_number", "thumbnail_url", "cover_url", "media", "sleeve", "rating", "folder_id")}
            item["notes"] = row["notes"] if own else ""
            item["added_at"] = row["added_at"].isoformat()
            item["album"] = albums.get(row["album_match_key"])
            items.append(item)
        last = rows[PAGE_SIZE - 1] if len(rows) > PAGE_SIZE else None
        return {"total": total, "items": items,
                "next_cursor": f"{last['added_at'].isoformat()}|{last['cursor_id']}" if last else None}

    def folders(self, *, owner_account_id: int) -> list[dict[str, object]]:
        """The owner's folders by name, each with its number of records. Counted through the folder index."""
        with self._connection() as connection:
            return connection.execute(
                """select f.id, f.name, (select count(*) from app.physical_copies c where c.account_id = f.account_id and c.folder_id = f.id) as records
                   from app.physical_folders f where f.account_id = %s order by lower(f.name) limit 500""", (_id(owner_account_id),)).fetchall()

    def create_folder(self, *, account_id: int, name: str) -> int:
        """The id of the account's folder of this name, made when it is new. Names differ by more than letter case."""
        with self._connection() as connection, connection.transaction():
            connection.execute(
                "insert into app.physical_folders(account_id, name) values (%s, %s) on conflict (account_id, lower(name)) do nothing",
                (_id(account_id), name))
            return connection.execute(
                "select id from app.physical_folders where account_id = %s and lower(name) = lower(%s)", (_id(account_id), name)).fetchone()["id"]

    def rename_folder(self, *, account_id: int, folder_id: int, name: str) -> bool:
        """False when the account has no such folder. FolderExists when another of its folders has the name."""
        owner = _id(account_id)
        try:
            with self._connection() as connection, connection.transaction():
                row = connection.execute(
                    "update app.physical_folders set name = %s where id = %s and account_id = %s and name <> %s returning discogs_folder_id",
                    (name, _id(folder_id), owner, name)).fetchone()
                if row is None:
                    return connection.execute(
                        "select 1 as found from app.physical_folders where id = %s and account_id = %s", (_id(folder_id), owner)).fetchone() is not None
                # A folder Discogs does not have yet is made there under its new name.
                if row["discogs_folder_id"] is not None:
                    self._queue(connection, owner, "rename_folder", None, None, {"folder_id": row["discogs_folder_id"], "name": name})
        except UniqueViolation:
            raise FolderExists() from None
        return True

    def delete_folder(self, *, account_id: int, folder_id: int) -> bool:
        """Its records stay in the collection, in no folder."""
        owner = _id(account_id)
        with self._connection() as connection, connection.transaction():
            connection.execute("update app.physical_copies set folder_id = null where account_id = %s and folder_id = %s", (owner, _id(folder_id)))
            row = connection.execute(
                "delete from app.physical_folders where id = %s and account_id = %s returning discogs_folder_id", (_id(folder_id), owner)).fetchone()
            if row and row["discogs_folder_id"] is not None:
                self._queue(connection, owner, "delete_folder", None, None, {"folder_id": row["discogs_folder_id"]})
        return row is not None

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

    def owned_match_keys(self, *, account_id: int, match_keys: list[str]) -> set[str]:
        """Which of these albums (by match key) have an owned edition. One keyed read, whatever the collection's size."""
        keys = list(dict.fromkeys(match_keys))[:MOST_ALBUM_KEYS]
        if not keys:
            return set()
        with self._connection() as connection:
            owned = connection.execute(
                """select distinct e.album_match_key from app.physical_copies c
                   join app.physical_editions e on e.discogs_release_id = c.discogs_release_id
                   where c.account_id = %s and e.album_match_key = any(%s::text[])""",
                (_id(account_id), keys),
            ).fetchall()
        return {row["album_match_key"] for row in owned}

    def owned_editions(self, *, account_id: int, match_key: str) -> list[dict[str, object]]:
        """The editions of one album (by match key) the account owns, newest first. One keyed read."""
        with self._connection() as connection:
            rows = connection.execute(
                f"""select {_EDITION_COLUMNS}, max(c.added_at) as added_at
                    from app.physical_copies c join app.physical_editions e on e.discogs_release_id = c.discogs_release_id
                    where c.account_id = %s and e.album_match_key = %s
                    group by e.discogs_release_id order by added_at desc limit 50""",
                (_id(account_id), str(match_key)),
            ).fetchall()
        return [{name: row[name] for name in ("release_id", "artist", "title", "year", "country", "format", "label",
                                              "catalog_number", "thumbnail_url")} for row in rows]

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
    def _save_edition(connection, edition: Mapping[str, object] | None, *, keep_existing: bool = False) -> None:
        """`keep_existing`: a list entry from Discogs has fewer facts than a looked-up edition, so it never replaces one."""
        if edition is None:
            return
        connection.execute(
            (_INSERT_EDITION + " on conflict (discogs_release_id) do nothing") if keep_existing else _INSERT_EDITION + """
               on conflict (discogs_release_id) do update set discogs_master_id = excluded.discogs_master_id, artist = excluded.artist,
                 title = excluded.title, album_match_key = excluded.album_match_key, release_year = excluded.release_year,
                 country = excluded.country, format = excluded.format, label = excluded.label,
                 catalog_number = excluded.catalog_number, barcode = excluded.barcode, thumbnail_url = excluded.thumbnail_url, cover_url = excluded.cover_url,
                 fetched_at = now()""",
            dict(edition),
        )

    @staticmethod
    def _queue(connection, owner: int, action: str, release_id: int | None, copy_id: int | None = None, payload: Mapping[str, object] | None = None) -> None:
        """Queues the change for Discogs in the caller's transaction, when the account is connected."""
        connection.execute(
            """insert into integration.discogs_outbox(account_id, action, release_id, copy_id, payload)
               select %(owner)s, %(action)s, %(release)s::bigint, %(copy)s::bigint, %(payload)s
               where exists (select 1 from integration.discogs_accounts where account_id = %(owner)s and state = 'connected')""",
            {"owner": owner, "action": action, "release": release_id, "copy": copy_id, "payload": Jsonb(dict(payload or {}))})

    def add_copy(self, *, account_id: int, release_id: int, edition: Mapping[str, object] | None, second_copy: bool,
                 folder_id: int | None = None) -> dict[str, object]:
        """Adds one copy and takes the edition off the want list. `edition` is None when its facts are already stored.
        A folder that is not the account's own counts as no folder."""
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
                """insert into app.physical_copies(account_id, discogs_release_id, folder_id)
                   values (%s, %s, (select id from app.physical_folders where id = %s and account_id = %s)) returning id""",
                (owner, release, folder_id, owner)).fetchone()
            wanted = connection.execute(
                "delete from app.physical_wants where account_id = %s and discogs_release_id = %s returning 1 as found", (owner, release)).fetchone()
            self._queue(connection, owner, "add_copy", release, row["id"])
            if wanted:
                self._queue(connection, owner, "remove_want", release)
        return {"copy_id": row["id"], "release_id": release}

    def update_copy(self, *, account_id: int, copy_id: int, media: str, sleeve: str, notes: str, folder: int | None = None,
                    rating: int | None = None) -> bool:
        """`folder`: None leaves the folder as it is, 0 takes the copy out of its folder, an id moves it there.
        `rating`: None leaves it as it is, 0 is not rated, 1 to 5 are stars."""
        owner = _id(account_id)
        with self._connection() as connection, connection.transaction():
            before = connection.execute(
                "select folder_id, rating from app.physical_copies where id = %s and account_id = %s for update", (_id(copy_id), owner)).fetchone()
            if before is None:
                return False
            target = before["folder_id"]
            if folder is not None:
                target = connection.execute(
                    "select id from app.physical_folders where id = %s and account_id = %s", (folder, owner)).fetchone() if folder else None
                target = target["id"] if target else None
            row = connection.execute(
                """update app.physical_copies set media_condition = %s, sleeve_condition = %s, notes = %s, folder_id = %s, rating = %s, updated_at = now()
                   where id = %s and account_id = %s returning discogs_release_id as release_id""",
                (media, sleeve, notes, target, before["rating"] if rating is None else rating, _id(copy_id), owner),
            ).fetchone()
            self._queue(connection, owner, "update_copy", row["release_id"], copy_id)
            if rating is not None and rating != before["rating"]:
                self._queue(connection, owner, "rate_copy", row["release_id"], copy_id)
            if target != before["folder_id"]:
                self._queue(connection, owner, "move_copy", row["release_id"], copy_id)
            return True

    def remove_copy(self, *, account_id: int, copy_id: int) -> bool:
        with self._connection() as connection, connection.transaction():
            return self._remove(connection, _id(account_id), copy_id)

    def _remove(self, connection, owner: int, copy_id: int) -> bool:
        row = connection.execute(
            """delete from app.physical_copies where id = %s and account_id = %s
               returning discogs_release_id as release_id, discogs_instance_id as instance_id, discogs_folder_id as folder_id""",
            (_id(copy_id), owner)).fetchone()
        # A copy Discogs never received leaves nothing to remove there; its own waiting add finds the copy gone.
        if row and row["instance_id"] is not None:
            self._queue(connection, owner, "remove_copy", row["release_id"], None,
                        {"instance_id": row["instance_id"], "folder_id": row["folder_id"] or 1})
        return row is not None

    def replace_edition(self, *, account_id: int, copy_id: int, release_id: int, edition: Mapping[str, object] | None) -> int | None:
        """Another edition in the place of one copy, with its grades, rating, notes and folder. To Discogs it is one record
        added and one removed, so it is a new copy here too. The new copy's id, or None when the copy is not the account's."""
        owner, release = _id(account_id), _id(release_id)
        with self._connection() as connection, connection.transaction():
            self._save_edition(connection, edition)
            row = connection.execute(
                """insert into app.physical_copies(account_id, discogs_release_id, media_condition, sleeve_condition, rating, notes, folder_id)
                   select account_id, %s, media_condition, sleeve_condition, rating, notes, folder_id from app.physical_copies where id = %s and account_id = %s
                   returning id""", (release, _id(copy_id), owner)).fetchone()
            if row is None:
                return None
            self._queue(connection, owner, "add_copy", release, row["id"])
            self._remove(connection, owner, copy_id)
        return row["id"]

    def scans(self, *, account_id: int) -> list[dict[str, object]]:
        """The scanned list, newest first, each entry with what the account already owns of it."""
        owner = _id(account_id)
        with self._connection() as connection:
            rows = connection.execute(
                "select id, kind, query, searched, editions from app.physical_scans where account_id = %s order by scanned_at desc, id desc limit %s",
                (owner, MOST_SCANS)).fetchall()
            return self._with_owned(connection, owner, rows)

    def save_scan(self, *, account_id: int, kind: str, query: str, editions: list[dict[str, object]] | None) -> dict[str, object]:
        """Puts a scan on top of the list. `editions`: what Discogs found, or None when it did not answer; an entry
        scanned again keeps what an earlier answer found."""
        owner = _id(account_id)
        found = [{**{name: row.get(name) for name in _SCAN_FIELDS}, "album_match_key": album_match_key(row.get("artist"), row.get("title"))}
                 for row in (editions or [])[:MOST_SCAN_EDITIONS]]
        with self._connection() as connection:
            row = connection.execute(
                """insert into app.physical_scans as scans (account_id, kind, query, searched, editions) values (%(owner)s, %(kind)s, %(query)s, %(searched)s, %(found)s)
                   on conflict (account_id, lower(query)) do update set scanned_at = now(), kind = excluded.kind,
                     searched = scans.searched or excluded.searched, editions = case when excluded.searched then excluded.editions else scans.editions end
                   returning id, kind, query, searched, editions""",
                {"owner": owner, "kind": kind, "query": query, "searched": editions is not None, "found": Jsonb(found)}).fetchone()
            return self._with_owned(connection, owner, [row])[0]

    def remove_scan(self, *, account_id: int, scan_id: int) -> bool:
        with self._connection() as connection:
            return connection.execute(
                "delete from app.physical_scans where id = %s and account_id = %s returning id", (_id(scan_id), _id(account_id))).fetchone() is not None

    @staticmethod
    def _with_owned(connection, owner: int, rows) -> list[dict[str, object]]:
        """Each scan with a mark on the editions owned and wanted, and `yours`: the owned editions of the same album."""
        editions = [edition for row in rows for edition in row["editions"]]
        releases = sorted({edition["release_id"] for edition in editions})
        owned = connection.execute(
            f"""select c.id as copy_id, {_EDITION_COLUMNS} from app.physical_copies c join app.physical_editions e on e.discogs_release_id = c.discogs_release_id
                where c.account_id = %s and (c.discogs_release_id = any(%s::bigint[]) or e.album_match_key = any(%s::text[])) order by c.added_at desc, c.id desc""",
            (owner, releases, sorted({edition["album_match_key"] for edition in editions}))).fetchall() if editions else []
        wanted = {row["discogs_release_id"] for row in connection.execute(
            "select discogs_release_id from app.physical_wants where account_id = %s and discogs_release_id = any(%s::bigint[])",
            (owner, releases)).fetchall()} if editions else set()
        held = {row["release_id"] for row in owned}
        scans = []
        for row in rows:
            albums = {edition["album_match_key"] for edition in row["editions"]}
            scans.append({
                "id": row["id"], "kind": row["kind"], "query": row["query"], "searched": row["searched"],
                "editions": [{**{name: edition[name] for name in _SCAN_FIELDS}, "owned": edition["release_id"] in held, "wanted": edition["release_id"] in wanted}
                             for edition in row["editions"]],
                "yours": [{name: copy[name] for name in ("copy_id", *(field for field in _SCAN_FIELDS if field != "master_id"))}
                          for copy in owned if copy["album_match_key"] in albums]})
        return scans

    def add_want(self, *, account_id: int, release_id: int, edition: Mapping[str, object] | None) -> None:
        with self._connection() as connection, connection.transaction():
            self._save_edition(connection, edition)
            connection.execute(
                "insert into app.physical_wants(account_id, discogs_release_id) values (%s, %s) on conflict do nothing",
                (_id(account_id), _id(release_id)))
            self._queue(connection, account_id, "add_want", release_id)

    def remove_want(self, *, account_id: int, release_id: int) -> None:
        with self._connection() as connection, connection.transaction():
            connection.execute("delete from app.physical_wants where account_id = %s and discogs_release_id = %s", (_id(account_id), _id(release_id)))
            self._queue(connection, account_id, "remove_want", release_id)
