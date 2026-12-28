"""Stored side of a user's Discogs connection: the account row, an unfinished sign-in, the changes waiting to be
sent, and the writes a read of the Discogs lists results in. Every statement is keyed by the account."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from psycopg.types.json import Jsonb

from music_app.services.credential_encryption import decrypt_credential, encrypt_credential
from music_app.services.discogs_account import DiscogsToken
from music_app.services.physical_collection_postgres import PostgresPhysicalCollection, _id
from music_app.services.postgres_connections import pooled_connection as _connect

_REQUEST_MINUTES = 20
_RETRY_MINUTES = (1, 5, 30, 120)


class PostgresDiscogsAccounts:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None):
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or _connect

    def _connection(self):
        if not self._database_url:
            raise RuntimeError("An application database is required for the Discogs account.")
        return self._connect(self._database_url)

    def status(self, *, account_id: int) -> dict[str, object]:
        owner = _id(account_id)
        with self._connection() as connection:
            row = connection.execute(
                """select a.discogs_username, a.state, a.last_sync_at, a.last_error,
                     (select count(*) from integration.discogs_outbox o where o.account_id = a.account_id) as pending
                   from integration.discogs_accounts a where a.account_id = %s""", (owner,)).fetchone()
            counts = connection.execute(
                """select (select count(*) from app.physical_copies where account_id = %(owner)s) as copies,
                          (select count(*) from app.physical_wants where account_id = %(owner)s) as wants""", {"owner": owner}).fetchone()
        state = row["state"] if row else "disconnected"
        return {
            "connected": state in {"connected", "confirm_account"}, "state": state,
            "username": row["discogs_username"] if row and state != "disconnected" else "",
            "pending": row["pending"] if row else 0, "last_error": row["last_error"] if row else "",
            "last_sync_at": row["last_sync_at"].isoformat() if row and row["last_sync_at"] else None,
            "copies": counts["copies"], "wants": counts["wants"],
        }

    # Sign-in.
    def start_request(self, *, account_id: int, request: DiscogsToken, return_origin: str) -> None:
        with self._connection() as connection, connection.transaction():
            connection.execute(
                "delete from integration.discogs_oauth_requests where account_id = %s or created_at < now() - make_interval(mins => %s)",
                (_id(account_id), _REQUEST_MINUTES))
            connection.execute(
                "insert into integration.discogs_oauth_requests(request_token, account_id, request_secret_encrypted, return_origin) values (%s, %s, %s, %s)",
                (request.token, _id(account_id), encrypt_credential(request.secret), return_origin))

    def take_request(self, *, account_id: int, request_token: str) -> tuple[DiscogsToken, str] | None:
        """The started sign-in of this account with this token, removed; None when there is none or it is too old."""
        with self._connection() as connection:
            row = connection.execute(
                """delete from integration.discogs_oauth_requests where request_token = %s and account_id = %s
                   returning request_secret_encrypted, return_origin, created_at > now() - make_interval(mins => %s) as fresh""",
                (request_token, _id(account_id), _REQUEST_MINUTES)).fetchone()
        if row is None or not row["fresh"]:
            return None
        return DiscogsToken(request_token, decrypt_credential(row["request_secret_encrypted"])), row["return_origin"]

    def save_connection(self, *, account_id: int, username: str, access: DiscogsToken) -> str:
        """Stores the approval. Another Discogs account than last time, with records already here, waits for the
        user's word before anything is copied to it; its old copy ids and unsent changes belong to the first account."""
        owner = _id(account_id)
        with self._connection() as connection, connection.transaction():
            before = connection.execute("select discogs_username from integration.discogs_accounts where account_id = %s for update", (owner,)).fetchone()
            other = before is not None and before["discogs_username"].casefold() != username.casefold()
            state = "connected"
            if other:
                connection.execute("delete from integration.discogs_outbox where account_id = %s", (owner,))
                connection.execute(
                    "update app.physical_copies set discogs_instance_id = null, discogs_folder_id = null where account_id = %s and discogs_instance_id is not null", (owner,))
                held = connection.execute(
                    """select exists (select 1 from app.physical_copies where account_id = %(owner)s)
                         or exists (select 1 from app.physical_wants where account_id = %(owner)s) as found""", {"owner": owner}).fetchone()
                state = "confirm_account" if held["found"] else "connected"
            connection.execute(
                """insert into integration.discogs_accounts(account_id, discogs_username, token_encrypted, token_secret_encrypted, state)
                   values (%s, %s, %s, %s, %s)
                   on conflict (account_id) do update set discogs_username = excluded.discogs_username, token_encrypted = excluded.token_encrypted,
                     token_secret_encrypted = excluded.token_secret_encrypted, state = excluded.state, connected_at = now(),
                     last_full_read_at = null, last_sync_at = null, last_error = ''""",
                (owner, username, encrypt_credential(access.token), encrypt_credential(access.secret), state))
        return state

    def confirm_account(self, *, account_id: int) -> bool:
        with self._connection() as connection:
            return connection.execute(
                "update integration.discogs_accounts set state = 'connected' where account_id = %s and state = 'confirm_account' returning account_id",
                (_id(account_id),)).fetchone() is not None

    def disconnect(self, *, account_id: int, state: str = "disconnected") -> None:
        """Forgets the token and the unsent changes; the lists stay. `revoked` when Discogs said the approval is gone."""
        with self._connection() as connection, connection.transaction():
            connection.execute("delete from integration.discogs_outbox where account_id = %s", (_id(account_id),))
            # Folder ids belong to the Discogs account that is leaving; the next connection pairs folders by name.
            connection.execute("update app.physical_folders set discogs_folder_id = null where account_id = %s", (_id(account_id),))
            connection.execute(
                "update integration.discogs_accounts set token_encrypted = '', token_secret_encrypted = '', state = %s where account_id = %s",
                (state, _id(account_id)))

    def credentials(self, *, account_id: int) -> tuple[str, DiscogsToken, bool, bool] | None:
        """Username, token, whether a full read is due (none yet, or the last one is six hours old), and whether none ran yet."""
        with self._connection() as connection:
            row = connection.execute(
                """select discogs_username, token_encrypted, token_secret_encrypted,
                     last_full_read_at is null or last_full_read_at < now() - interval '6 hours' as read_due, last_full_read_at is null as first_read
                   from integration.discogs_accounts where account_id = %s and state = 'connected'""", (_id(account_id),)).fetchone()
        if row is None or not row["token_encrypted"]:
            return None
        return row["discogs_username"], DiscogsToken(decrypt_credential(row["token_encrypted"]), decrypt_credential(row["token_secret_encrypted"])), row["read_due"], row["first_read"]

    def note(self, *, account_id: int, error: str = "", full_read: bool = False) -> None:
        with self._connection() as connection:
            connection.execute(
                """update integration.discogs_accounts set last_error = %s, last_sync_at = case when %s = '' then now() else last_sync_at end,
                     last_full_read_at = case when %s then now() else last_full_read_at end where account_id = %s""",
                (error, error, full_read, _id(account_id)))

    @contextmanager
    def exclusive(self, *, account_id: int) -> Iterator[bool]:
        """Yields True to the one caller that may talk to Discogs for this account now, False to the others."""
        with self._connection() as connection, connection.transaction():
            yield connection.execute(
                "select pg_try_advisory_xact_lock(hashtextextended(%s, 0)) as held", (f"discogs-sync:{_id(account_id)}",)).fetchone()["held"]

    # Changes waiting to be sent.
    def next_change(self, *, account_id: int) -> dict[str, object] | None:
        """The oldest waiting change when it is due, with the copy it is about. An earlier one not yet due holds back the rest."""
        with self._connection() as connection:
            return connection.execute(
                """select o.id, o.action, o.release_id, o.copy_id, o.payload, o.attempts, o.next_try_at <= now() as due,
                     c.id is not null as copy_found, c.discogs_instance_id as instance_id, c.discogs_folder_id as folder_id,
                     c.media_condition as media, c.sleeve_condition as sleeve, c.rating, c.notes,
                     f.id as app_folder_id, f.name as folder_name, f.discogs_folder_id as folder_discogs_id
                   from integration.discogs_outbox o
                   left join app.physical_copies c on c.id = o.copy_id and c.account_id = o.account_id
                   left join app.physical_folders f on f.id = c.folder_id
                   where o.account_id = %s order by o.id limit 1""", (_id(account_id),)).fetchone()

    def finish_change(self, *, change_id: int) -> None:
        with self._connection() as connection:
            connection.execute("delete from integration.discogs_outbox where id = %s", (change_id,))

    def delay_change(self, *, change_id: int, attempts: int, error: str) -> None:
        minutes = _RETRY_MINUTES[min(attempts, len(_RETRY_MINUTES) - 1)]
        with self._connection() as connection:
            connection.execute(
                "update integration.discogs_outbox set attempts = attempts + 1, last_error = %s, next_try_at = now() + make_interval(mins => %s) where id = %s",
                (error, minutes, change_id))

    def link_copy(self, *, account_id: int, copy_id: int, instance_id: int, folder_id: int) -> bool:
        """False when the copy was removed in the app meanwhile."""
        with self._connection() as connection:
            return connection.execute(
                "update app.physical_copies set discogs_instance_id = %s, discogs_folder_id = %s where id = %s and account_id = %s returning id",
                (instance_id, folder_id, copy_id, _id(account_id))).fetchone() is not None

    def link_folder(self, *, account_id: int, folder_id: int, discogs_folder_id: int, name: str) -> bool:
        """`name`: what Discogs calls it. A rename in the app meanwhile is queued; False when it was deleted meanwhile."""
        owner = _id(account_id)
        with self._connection() as connection, connection.transaction():
            row = connection.execute(
                "update app.physical_folders set discogs_folder_id = %s where id = %s and account_id = %s returning name",
                (discogs_folder_id, folder_id, owner)).fetchone()
            if row and row["name"] != name:
                PostgresPhysicalCollection._queue(connection, owner, "rename_folder", None, None, {"folder_id": discogs_folder_id, "name": row["name"]})
        return row is not None

    def uncategorized(self, *, account_id: int, instance_id: int) -> None:
        """Discogs has this copy in folder 1 now. A removal still waiting names the folder too, so it follows."""
        params = {"owner": _id(account_id), "instance": instance_id}
        with self._connection() as connection, connection.transaction():
            connection.execute("update app.physical_copies set discogs_folder_id = 1 where account_id = %(owner)s and discogs_instance_id = %(instance)s", params)
            connection.execute(
                """update integration.discogs_outbox set payload = jsonb_set(payload, '{folder_id}', '1')
                   where account_id = %(owner)s and action = 'remove_copy' and (payload->>'instance_id')::bigint = %(instance)s""", params)

    def linked_instances(self, *, account_id: int, release_id: int) -> set[int]:
        with self._connection() as connection:
            return {row["discogs_instance_id"] for row in connection.execute(
                "select discogs_instance_id from app.physical_copies where account_id = %s and discogs_release_id = %s and discogs_instance_id is not null",
                (_id(account_id), release_id)).fetchall()}

    # A read of the Discogs lists.
    def local_lists(self, *, account_id: int) -> dict[str, object]:
        owner = _id(account_id)
        with self._connection() as connection:
            copies = connection.execute(
                """select c.id, c.discogs_release_id as release_id, c.discogs_instance_id as instance_id, c.media_condition as media,
                     c.sleeve_condition as sleeve, c.rating, c.notes, c.folder_id, f.discogs_folder_id as folder_discogs_id
                   from app.physical_copies c left join app.physical_folders f on f.id = c.folder_id
                   where c.account_id = %s order by c.added_at, c.id""", (owner,)).fetchall()
            wants = connection.execute("select discogs_release_id as release_id from app.physical_wants where account_id = %s", (owner,)).fetchall()
            waiting = connection.execute("select action, release_id, copy_id, payload from integration.discogs_outbox where account_id = %s", (owner,)).fetchall()
            folders = connection.execute(
                """select f.discogs_folder_id as id, f.name,
                     (select count(*) from app.physical_copies c where c.account_id = f.account_id and c.folder_id = f.id) as records
                   from app.physical_folders f where f.account_id = %s and f.discogs_folder_id is not null""", (owner,)).fetchall()
        # `folders`: what Discogs' own folder list should say when nothing changed there; `folder_names` the same by name only.
        return {"copies": copies, "wants": {row["release_id"] for row in wants}, "waiting": waiting,
                "folders": {row["id"]: (row["name"], row["records"]) for row in folders},
                "folder_names": {row["id"]: row["name"] for row in folders}}

    def apply_read(self, *, account_id: int, plan: Mapping[str, list]) -> None:
        """One transaction for everything a read changes, so a failure leaves the lists as they were."""
        owner = _id(account_id)
        with self._connection() as connection, connection.transaction():
            for edition in plan["editions"]:
                PostgresPhysicalCollection._save_edition(connection, edition, keep_existing=True)
            # Folders first, so the copies below can name them by their Discogs id. A folder Discogs renamed keeps
            # its records; one made here under the same name is paired with it; one gone from Discogs is gone here.
            for folder in plan["folders"]:
                params = {"owner": owner, **folder}
                if connection.execute(
                        """update app.physical_folders f set name = %(name)s where account_id = %(owner)s and discogs_folder_id = %(id)s
                             and not exists (select 1 from app.physical_folders other where other.account_id = f.account_id
                                             and other.id <> f.id and lower(other.name) = lower(%(name)s)) returning id""", params).fetchone():
                    continue
                if connection.execute(
                        "select 1 as found from app.physical_folders where account_id = %(owner)s and discogs_folder_id = %(id)s", params).fetchone():
                    continue
                connection.execute(
                    """insert into app.physical_folders(account_id, name, discogs_folder_id) values (%(owner)s, %(name)s, %(id)s)
                       on conflict (account_id, lower(name)) do update set discogs_folder_id = excluded.discogs_folder_id
                       where app.physical_folders.discogs_folder_id is null""", params)
            connection.execute(
                "delete from app.physical_folders where account_id = %s and discogs_folder_id is not null and discogs_folder_id <> all(%s::bigint[])",
                (owner, [folder["id"] for folder in plan["folders"]]))
            for copy in plan["link"]:
                connection.execute(
                    """update app.physical_copies set discogs_instance_id = %(instance_id)s, discogs_folder_id = %(folder_id)s,
                         media_condition = %(media)s, sleeve_condition = %(sleeve)s, rating = %(rating)s, notes = %(notes)s,
                         folder_id = case when %(keep_folder)s then folder_id else
                           (select id from app.physical_folders where account_id = %(owner)s and discogs_folder_id = %(folder_id)s) end
                       where id = %(id)s and account_id = %(owner)s""", {**copy, "owner": owner})
            for copy in plan["insert"]:
                connection.execute(
                    """insert into app.physical_copies(account_id, discogs_release_id, discogs_instance_id, discogs_folder_id,
                         media_condition, sleeve_condition, rating, notes, added_at, folder_id)
                       values (%(owner)s, %(release_id)s, %(instance_id)s, %(folder_id)s, %(media)s, %(sleeve)s, %(rating)s, %(notes)s, coalesce(%(added_at)s::timestamptz, now()),
                         (select id from app.physical_folders where account_id = %(owner)s and discogs_folder_id = %(folder_id)s))
                       on conflict (account_id, discogs_instance_id) where discogs_instance_id is not null do nothing""", {**copy, "owner": owner})
            if plan["delete_copies"]:
                connection.execute("delete from app.physical_copies where account_id = %s and id = any(%s)", (owner, plan["delete_copies"]))
            for release_id in plan["insert_wants"]:
                connection.execute(
                    "insert into app.physical_wants(account_id, discogs_release_id) values (%s, %s) on conflict do nothing", (owner, release_id))
            if plan["delete_wants"]:
                connection.execute("delete from app.physical_wants where account_id = %s and discogs_release_id = any(%s)", (owner, plan["delete_wants"]))
            for action, release_id, copy_id in plan["queue"]:
                connection.execute(
                    "insert into integration.discogs_outbox(account_id, action, release_id, copy_id, payload) values (%s, %s, %s, %s, %s)",
                    (owner, action, release_id, copy_id, Jsonb({})))
