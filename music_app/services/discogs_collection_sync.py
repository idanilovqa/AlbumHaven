"""Keeps a user's collection and want list the same in the app and on Discogs.

App to Discogs: each change waits in integration.discogs_outbox and is sent in order. Discogs to app: a read of
both lists, paired with the app's copies. Connecting never removes anything; later reads apply removals only when
the whole read finished, and never a mass removal without the user.
"""
from __future__ import annotations

from collections import defaultdict

from music_app.services.discogs_account import GRADE_CODE, GRADE_TEXT, DiscogsRefused, DiscogsToken, DiscogsUserApi
from music_app.services.discogs_account_postgres import PostgresDiscogsAccounts
from music_app.services.physical_collection_discogs import DiscogsUnavailable, edition_from_basic_information

_MOST_CHANGES_PER_RUN = 40
_MASS_REMOVAL_COUNT, _MASS_REMOVAL_SHARE = 20, 0.25


def send_waiting(accounts: PostgresDiscogsAccounts, api: DiscogsUserApi, *, account_id: int) -> bool:
    """Sends the waiting changes, oldest first. False when another run holds this account or nothing is connected."""
    with accounts.exclusive(account_id=account_id) as mine:
        return mine and _send_waiting(accounts, api, account_id)


def refresh(accounts: PostgresDiscogsAccounts, api: DiscogsUserApi, *, account_id: int) -> dict[str, object]:
    """Sends what waits, then reads Discogs when its lists differ from the app's or the last full read is six hours old."""
    with accounts.exclusive(account_id=account_id) as mine:
        if not mine or not _send_waiting(accounts, api, account_id):
            return {"changed": False}
        username, token, read_due, first_read = accounts.credentials(account_id=account_id)
        try:
            if not read_due and _lists_current(accounts, api, account_id, username, token):
                accounts.note(account_id=account_id)
                return {"changed": False}
            changed = _read(accounts, api, account_id, username, token, first_read)
        except DiscogsRefused as refused:
            _refused(accounts, account_id, refused)
            return {"changed": False}
        except DiscogsUnavailable:
            accounts.note(account_id=account_id, error="unreachable")
            return {"changed": False}
    # What the read queued (a value Discogs lacked) goes out at once.
    send_waiting(accounts, api, account_id=account_id)
    return {"changed": changed}


def _refused(accounts: PostgresDiscogsAccounts, account_id: int, refused: DiscogsRefused) -> None:
    if refused.status == 401:
        accounts.disconnect(account_id=account_id, state="revoked")
    else:
        accounts.note(account_id=account_id, error="refused")


def _send_waiting(accounts: PostgresDiscogsAccounts, api: DiscogsUserApi, account_id: int) -> bool:
    credentials = accounts.credentials(account_id=account_id)
    if credentials is None:
        return False
    username, token = credentials[:2]
    fields: dict[str, int] | None = None
    for _ in range(_MOST_CHANGES_PER_RUN):
        change = accounts.next_change(account_id=account_id)
        if change is None or not change["due"]:
            break
        try:
            if change["action"] in {"add_copy", "update_copy"} and fields is None:
                fields = api.field_ids(token, username)
            _send(accounts, api, account_id, username, token, change, fields or {})
        except DiscogsUnavailable as unavailable:
            accounts.delay_change(change_id=change["id"], attempts=change["attempts"], error=str(unavailable))
            break
        except DiscogsRefused as refused:
            if refused.status == 401:
                accounts.disconnect(account_id=account_id, state="revoked")
                return False
            # Gone on Discogs already (404), or a change Discogs will never take: it leaves the queue either way.
            if refused.status != 404:
                accounts.note(account_id=account_id, error="refused")
        accounts.finish_change(change_id=change["id"])
    return True


def _send(accounts, api: DiscogsUserApi, account_id: int, username: str, token: DiscogsToken, change: dict, fields: dict[str, int]) -> None:
    action, release_id = change["action"], change["release_id"]
    if action == "add_want":
        api.add_want(token, username, release_id)
    elif action == "remove_want":
        api.remove_want(token, username, release_id)
    elif action == "rename_folder":
        api.rename_folder(token, username, change["payload"]["folder_id"], change["payload"]["name"])
    elif action == "delete_folder":
        _delete_folder(accounts, api, account_id, username, token, change["payload"]["folder_id"])
    elif action == "remove_copy":
        api.remove_copy(token, username, folder_id=change["payload"]["folder_id"], release_id=release_id, instance_id=change["payload"]["instance_id"])
    elif change["copy_found"]:
        instance_id, folder_id = change["instance_id"], change["folder_id"]
        if action in {"add_copy", "move_copy"}:
            target = _discogs_folder(accounts, api, account_id, username, token, change)
        if action == "add_copy" and instance_id is None:
            instance_id, folder_id = _add_once(accounts, api, account_id, username, token, change, target), target
            if not accounts.link_copy(account_id=account_id, copy_id=change["copy_id"], instance_id=instance_id, folder_id=folder_id):
                # Removed in the app while this was on its way.
                api.remove_copy(token, username, folder_id=folder_id, release_id=release_id, instance_id=instance_id)
                return
        if instance_id is None:
            return
        if action == "move_copy":
            if target != (folder_id or 1):
                api.move_copy(token, username, folder_id=folder_id or 1, release_id=release_id, instance_id=instance_id, to_folder_id=target)
                accounts.link_copy(account_id=account_id, copy_id=change["copy_id"], instance_id=instance_id, folder_id=target)
            return
        if action == "rate_copy" or (action == "add_copy" and change["rating"]):
            api.rate_copy(token, username, folder_id=folder_id or 1, release_id=release_id, instance_id=instance_id, rating=change["rating"])
        if action == "rate_copy":
            return
        for name, value in (("media", GRADE_TEXT.get(change["media"], "")), ("sleeve", GRADE_TEXT.get(change["sleeve"], "")), ("notes", change["notes"])):
            # A dropdown cannot be emptied through the API, and a new copy has nothing to clear.
            if value or (name == "notes" and action == "update_copy"):
                api.set_field(token, username, folder_id=folder_id, release_id=release_id, instance_id=instance_id, field_id=fields[name], value=value)


def _delete_folder(accounts, api: DiscogsUserApi, account_id: int, username: str, token: DiscogsToken, folder_id: int) -> None:
    """Discogs deletes an empty folder only, so its records go to Uncategorized first. Stopped half way, a retry
    finds the rest."""
    for copy in api.folder_copies(token, username, folder_id):
        api.move_copy(token, username, folder_id=folder_id, release_id=copy["id"], instance_id=copy["instance_id"], to_folder_id=1)
        accounts.uncategorized(account_id=account_id, instance_id=copy["instance_id"])
    api.delete_folder(token, username, folder_id)


def _discogs_folder(accounts, api: DiscogsUserApi, account_id: int, username: str, token: DiscogsToken, change: dict) -> int:
    """The Discogs folder of the copy's app folder: 1 (Uncategorized) for none. A folder made in the app is made on
    Discogs here, unless Discogs already has one of that name."""
    if change["app_folder_id"] is None:
        return 1
    if change["folder_discogs_id"] is not None:
        return change["folder_discogs_id"]
    name = change["folder_name"]
    found = next((folder["id"] for folder in api.folders(token, username) if str(folder["name"]).strip().casefold() == name.casefold()), None)
    folder_id = found if found is not None else api.create_folder(token, username, name)
    if not accounts.link_folder(account_id=account_id, folder_id=change["app_folder_id"], discogs_folder_id=folder_id, name=name):
        # Deleted in the app while this was on its way.
        if found is None:
            api.delete_folder(token, username, folder_id)
        return 1
    return folder_id


def _add_once(accounts, api: DiscogsUserApi, account_id: int, username: str, token: DiscogsToken, change: dict, folder_id: int) -> int:
    """Adding twice makes two copies on Discogs. A retry first looks for the copy an earlier, unanswered try made."""
    if change["attempts"]:
        known = accounts.linked_instances(account_id=account_id, release_id=change["release_id"])
        for copy in api.copies_of(token, username, change["release_id"]):
            if isinstance(copy.get("instance_id"), int) and copy["instance_id"] not in known:
                return copy["instance_id"]
    return api.add_copy(token, username, change["release_id"], folder_id)


def _lists_current(accounts, api: DiscogsUserApi, account_id: int, username: str, token: DiscogsToken) -> bool:
    """Cheap check: the totals and the newest page of copies match what the app holds."""
    local = accounts.local_lists(account_id=account_id)
    page = api.collection_page(token, username)
    linked = {copy["instance_id"] for copy in local["copies"] if copy["instance_id"] is not None}
    total = (page.get("pagination") or {}).get("items")
    newest = {item.get("instance_id") for item in page.get("releases") or [] if isinstance(item, dict)}
    if total != len(local["copies"]) or not newest <= linked:
        return False
    # A record moved, or a folder made, renamed or removed on Discogs shows in its folder list.
    if local["folders"] != {folder["id"]: (" ".join(str(folder["name"]).split())[:100], folder.get("count")) for folder in api.folders(token, username)}:
        return False
    return (api.wants_page(token, username).get("pagination") or {}).get("items") == len(local["wants"])


def _field_values(item: dict, fields: dict[str, int]) -> dict[str, str]:
    by_id = {note.get("field_id"): str(note.get("value") or "") for note in item.get("notes") or [] if isinstance(note, dict)}
    return {"media": GRADE_CODE.get(by_id.get(fields["media"], ""), ""), "sleeve": GRADE_CODE.get(by_id.get(fields["sleeve"], ""), ""),
            "notes": by_id.get(fields["notes"], "")[:2000]}


def _rating(item: dict) -> int:
    rating = item.get("rating")
    return rating if type(rating) is int and 0 <= rating <= 5 else 0


def _read(accounts, api: DiscogsUserApi, account_id: int, username: str, token: DiscogsToken, first_read: bool) -> bool:
    fields = api.field_ids(token, username)
    remote_copies = [item for item in api.collection(token, username) if isinstance(item.get("instance_id"), int) and isinstance(item.get("id"), int)]
    remote_wants = [item for item in api.wants(token, username) if isinstance(item.get("id"), int)]
    remote_folders = [{"id": folder["id"], "name": " ".join(str(folder["name"]).split())[:100]} for folder in api.folders(token, username)]
    local = accounts.local_lists(account_id=account_id)
    waiting = {(row["action"], row["copy_id"] if row["copy_id"] is not None else row["release_id"]) for row in local["waiting"]}
    # The user's own folder changes still on their way win until they are sent.
    renamed = {row["payload"]["folder_id"]: row["payload"]["name"] for row in local["waiting"] if row["action"] == "rename_folder"}
    deleted = {row["payload"]["folder_id"] for row in local["waiting"] if row["action"] == "delete_folder"}
    remote_folders = [{**folder, "name": renamed.get(folder["id"], folder["name"])} for folder in remote_folders if folder["id"] not in deleted]
    plan: dict[str, list] = {"folders": remote_folders, **{key: [] for key in ("editions", "link", "insert", "delete_copies", "insert_wants", "delete_wants", "queue")}}

    by_instance = {copy["instance_id"]: copy for copy in local["copies"] if copy["instance_id"] is not None}
    unlinked: dict[int, list] = defaultdict(list)
    for copy in local["copies"]:
        if copy["instance_id"] is None:
            unlinked[copy["release_id"]].append(copy)
    seen: set[int] = set()
    for item in remote_copies:
        values, rating = _field_values(item, fields), _rating(item)
        copy = by_instance.get(item["instance_id"]) or (unlinked[item["id"]].pop(0) if unlinked[item["id"]] else None)
        if copy is None:
            edition = edition_from_basic_information(item.get("basic_information"))
            if edition is None:
                continue
            plan["editions"].append(edition)
            plan["insert"].append({"release_id": item["id"], "instance_id": item["instance_id"], "folder_id": item.get("folder_id") or 1,
                                   "added_at": item.get("date_added") if isinstance(item.get("date_added"), str) else None, "rating": rating, **values})
            continue
        seen.add(copy["id"])
        if ("update_copy", copy["id"]) in waiting:
            # The user's own change is still on its way: it wins until it is sent.
            values = {name: copy[name] for name in values}
        # Discogs wins, except that a value it lacks is filled from the app.
        merged = {name: values[name] or copy[name] for name in values}
        if merged != values and ("update_copy", copy["id"]) not in waiting:
            plan["queue"].append(("update_copy", item["id"], copy["id"]))
        # The rating: Discogs wins too, except while the user's own is on its way, and one given here before the
        # copies were paired, which is then sent.
        if {("rate_copy", copy["id"]), ("add_copy", copy["id"])} & waiting:
            rating = copy["rating"]
        elif copy["instance_id"] is None and not rating and copy["rating"]:
            rating = copy["rating"]
            plan["queue"].append(("rate_copy", item["id"], copy["id"]))
        # The folder: Discogs wins, except while the user's own move is on its way, and except a folder made here
        # that Discogs has not received yet, which is then sent.
        there = item.get("folder_id") or 1
        moving = bool({("move_copy", copy["id"]), ("add_copy", copy["id"])} & waiting)
        unsent = there == 1 and copy["folder_id"] is not None and copy["folder_discogs_id"] is None
        if unsent and not moving:
            plan["queue"].append(("move_copy", item["id"], copy["id"]))
        keep_folder = moving or unsent
        moved = not keep_folder and (copy["folder_discogs_id"] or 1) != there
        if copy["instance_id"] != item["instance_id"] or moved or rating != copy["rating"] or any(merged[name] != copy[name] for name in merged):
            plan["link"].append({"id": copy["id"], "instance_id": item["instance_id"], "folder_id": there, "keep_folder": keep_folder, "rating": rating, **merged})
    for copy in local["copies"]:
        if copy["id"] in seen:
            continue
        if copy["instance_id"] is None:
            if ("add_copy", copy["id"]) not in waiting:
                plan["queue"].append(("add_copy", copy["release_id"], copy["id"]))
        else:
            plan["delete_copies"].append(copy["id"])

    remote_want_ids = set()
    for item in remote_wants:
        remote_want_ids.add(item["id"])
        if item["id"] not in local["wants"] and ("remove_want", item["id"]) not in waiting:
            edition = edition_from_basic_information(item.get("basic_information"))
            if edition is not None:
                plan["editions"].append(edition)
                plan["insert_wants"].append(item["id"])
    for release_id in local["wants"] - remote_want_ids:
        if ("add_want", release_id) in waiting:
            continue
        # Until the first read ends, an app-only want was never sent; after it, one missing on Discogs was removed there.
        (plan["queue"].append(("add_want", release_id, None)) if first_read else plan["delete_wants"].append(release_id))

    removed = len(plan["delete_copies"])
    if removed > _MASS_REMOVAL_COUNT and removed > _MASS_REMOVAL_SHARE * len(local["copies"]):
        # Too many to take on trust: the records stay and Settings asks.
        plan["delete_copies"], plan["delete_wants"] = [], []
        accounts.apply_read(account_id=account_id, plan=plan)
        accounts.note(account_id=account_id, error="many_removed", full_read=True)
        return True
    accounts.apply_read(account_id=account_id, plan=plan)
    accounts.note(account_id=account_id, full_read=True)
    return any(plan[key] for key in ("link", "insert", "delete_copies", "insert_wants", "delete_wants")) or local["folder_names"] != {
        folder["id"]: folder["name"] for folder in remote_folders}
