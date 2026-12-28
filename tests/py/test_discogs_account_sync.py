"""The Discogs sign-in requests and the two-way sync rules, without a database or the network."""
from contextlib import contextmanager
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from music_app.services import discogs_collection_sync as sync
from music_app.services.discogs_account import DiscogsRefused, DiscogsToken, DiscogsUserApi
from music_app.services.physical_collection_discogs import DiscogsUnavailable

TOKEN = DiscogsToken("user-token", "user-secret")


def api_with(answers):
    sent = []

    def send(method, url, headers, body):
        sent.append((method, url, headers))
        return answers.pop(0)

    return DiscogsUserApi(consumer_key="app-key", consumer_secret="app-secret", user_agent="AlbumHaven/test",
                          api_base_url="https://api.discogs.example", reserve=lambda: None, send=send), sent


def test_sign_in_requests_are_signed_as_discogs_documents():
    api, sent = api_with([(200, b"oauth_token=req&oauth_token_secret=reqsecret&oauth_callback_confirmed=true"),
                          (200, b"oauth_token=acc&oauth_token_secret=accsecret")])
    request = api.request_token("https://app.example/api/discogs-account/callback")
    access = api.access_token(request, "verifier-1")
    assert (request, access) == (DiscogsToken("req", "reqsecret"), DiscogsToken("acc", "accsecret"))
    first, second = sent[0][2]["Authorization"], sent[1][2]["Authorization"]
    assert sent[0][:2] == ("GET", "https://api.discogs.example/oauth/request_token")
    assert 'oauth_signature="app-secret%26"' in first and 'oauth_signature_method="PLAINTEXT"' in first
    assert 'oauth_callback="https%3A%2F%2Fapp.example%2Fapi%2Fdiscogs-account%2Fcallback"' in first
    assert sent[1][:2] == ("POST", "https://api.discogs.example/oauth/access_token")
    assert 'oauth_signature="app-secret%26reqsecret"' in second and 'oauth_token="req"' in second and 'oauth_verifier="verifier-1"' in second


@pytest.mark.parametrize(("status", "raised"), [(401, DiscogsRefused), (404, DiscogsRefused), (429, DiscogsUnavailable), (503, DiscogsUnavailable)])
def test_a_refusal_and_an_outage_are_told_apart(status, raised):
    api, _ = api_with([(status, b"")])
    with pytest.raises(raised):
        api.add_want(TOKEN, "collector", 42)


def test_collection_reads_every_page_and_field_values_go_in_the_address():
    def page(number):
        return 200, json.dumps({"pagination": {"pages": 2, "items": 3}, "releases": [{"instance_id": number}]}).encode()

    api, sent = api_with([page(1), page(2), (204, b"")])
    assert [item["instance_id"] for item in api.collection(TOKEN, "collector")] == [1, 2]
    api.set_field(TOKEN, "a b", folder_id=1, release_id=9, instance_id=7, field_id=3, value="first press & more")
    assert parse_qs(urlsplit(sent[0][1]).query) == {"page": ["1"], "per_page": ["100"], "sort": ["added"], "sort_order": ["desc"]}
    assert urlsplit(sent[2][1]).path == "/users/a%20b/collection/folders/1/releases/9/instances/7/fields/3"
    assert parse_qs(urlsplit(sent[2][1]).query) == {"value": ["first press & more"]}


class Accounts:
    """The stored side, in memory."""

    def __init__(self, *, copies=(), wants=(), waiting=(), read_due=True, first_read=True, folders=()):
        # `folders`: app folders as {"id", "name", "discogs_id"}.
        self.folders = [dict(folder) for folder in folders]
        self.copies, self.wants, self.waiting = [dict(copy) for copy in copies], set(wants), [dict(row) for row in waiting]
        self.read_due, self.first_read, self.state, self.notes, self.plans, self.delayed = read_due, first_read, "connected", [], [], []

    @contextmanager
    def exclusive(self, *, account_id):
        yield True

    def credentials(self, *, account_id):
        return ("collector", TOKEN, self.read_due, self.first_read) if self.state == "connected" else None

    def disconnect(self, *, account_id, state="disconnected"):
        self.state, self.waiting = state, []

    def note(self, *, account_id, error="", full_read=False):
        self.notes.append((error, full_read))

    def local_lists(self, *, account_id):
        linked = [folder for folder in self.folders if folder["discogs_id"] is not None]
        copies = [{**copy, "folder_discogs_id": next((f["discogs_id"] for f in self.folders if f["id"] == copy["folder_id"]), None)} for copy in self.copies]
        return {"copies": copies, "wants": set(self.wants), "waiting": self.waiting,
                "folders": {f["discogs_id"]: (f["name"], sum(c["folder_id"] == f["id"] for c in self.copies)) for f in linked},
                "folder_names": {f["discogs_id"]: f["name"] for f in linked}}

    def apply_read(self, *, account_id, plan):
        self.plans.append(plan)

    def next_change(self, *, account_id):
        if not self.waiting:
            return None
        row = self.waiting[0]
        copy = next((item for item in self.copies if item["id"] == row.get("copy_id")), None)
        folder = next((item for item in self.folders if copy and item["id"] == copy["folder_id"]), None)
        return {"app_folder_id": folder and folder["id"], "folder_name": folder and folder["name"], "folder_discogs_id": folder and folder["discogs_id"],
                "id": row["id"], "action": row["action"], "release_id": row.get("release_id"), "copy_id": row.get("copy_id"), "payload": row.get("payload", {}),
                "attempts": row.get("attempts", 0), "due": True, "copy_found": copy is not None, "instance_id": copy and copy["instance_id"],
                "folder_id": copy.get("on_discogs_folder", 1) if copy and copy["instance_id"] else None, "media": copy["media"] if copy else "", "sleeve": copy["sleeve"] if copy else "",
                "notes": copy["notes"] if copy else "", "rating": copy["rating"] if copy else 0}

    def finish_change(self, *, change_id):
        self.waiting = [row for row in self.waiting if row["id"] != change_id]

    def delay_change(self, *, change_id, attempts, error):
        self.delayed.append((change_id, error))

    def link_copy(self, *, account_id, copy_id, instance_id, folder_id):
        copy = next((item for item in self.copies if item["id"] == copy_id), None)
        if copy:
            copy["instance_id"], copy["on_discogs_folder"] = instance_id, folder_id
        return copy is not None

    def link_folder(self, *, account_id, folder_id, discogs_folder_id, name):
        folder = next((folder for folder in self.folders if folder["id"] == folder_id), None)
        if folder:
            folder["discogs_id"] = discogs_folder_id
        return folder is not None

    def uncategorized(self, *, account_id, instance_id):
        for copy in self.copies:
            if copy["instance_id"] == instance_id:
                copy["on_discogs_folder"] = 1

    def linked_instances(self, *, account_id, release_id):
        return {copy["instance_id"] for copy in self.copies if copy["release_id"] == release_id and copy["instance_id"] is not None}


class Discogs:
    """A user's lists on Discogs, in memory."""

    def __init__(self, *, copies=(), wants=(), fail=None, folders=None):
        # `folders`: Discogs' own folders as {id: name}.
        self.folder_names = dict(folders or {})
        self.copies, self.want_ids, self.calls, self.fail, self.next_instance = [dict(copy) for copy in copies], list(wants), [], fail, 900

    def _maybe_fail(self, name):
        self.calls.append(name)
        if self.fail and self.fail[0] == name:
            raise self.fail[1]

    def field_ids(self, token, username):
        return {"media": 1, "sleeve": 2, "notes": 3}

    def _item(self, copy):
        return {"instance_id": copy["instance_id"], "id": copy["release_id"], "folder_id": copy.get("folder_id", 1), "rating": copy.get("rating", 0), "date_added": "2026-01-02T03:04:05-08:00",
                "notes": [{"field_id": number, "value": value} for number, value in copy.get("fields", {}).items()],
                "basic_information": {"id": copy["release_id"], "title": "Record", "artists": [{"name": "Band"}]}}

    def collection_page(self, token, username, page=1):
        self._maybe_fail("collection")
        return {"pagination": {"items": len(self.copies), "pages": 1}, "releases": [self._item(copy) for copy in self.copies]}

    def collection(self, token, username):
        return iter(self.collection_page(token, username)["releases"])

    def wants_page(self, token, username, page=1):
        return {"pagination": {"items": len(self.want_ids), "pages": 1},
                "wants": [{"id": number, "basic_information": {"id": number, "title": "Wanted", "artists": [{"name": "Band"}]}} for number in self.want_ids]}

    def wants(self, token, username):
        return iter(self.wants_page(token, username)["wants"])

    def copies_of(self, token, username, release_id):
        self._maybe_fail("copies_of")
        return [self._item(copy) for copy in self.copies if copy["release_id"] == release_id]

    def folders(self, token, username):
        return [{"id": number, "name": name, "count": sum(copy.get("folder_id", 1) == number for copy in self.copies)}
                for number, name in self.folder_names.items()]

    def create_folder(self, token, username, name):
        self._maybe_fail("create_folder")
        number = max([1, *self.folder_names]) + 1
        self.folder_names[number] = name
        return number

    def rename_folder(self, token, username, folder_id, name):
        self._maybe_fail("rename_folder")
        self.folder_names[folder_id] = name

    def delete_folder(self, token, username, folder_id):
        self._maybe_fail("delete_folder")
        assert not any(copy.get("folder_id", 1) == folder_id for copy in self.copies)
        del self.folder_names[folder_id]

    def folder_copies(self, token, username, folder_id):
        return [self._item(copy) for copy in self.copies if copy.get("folder_id", 1) == folder_id]

    def rate_copy(self, token, username, *, folder_id, release_id, instance_id, rating):
        self._maybe_fail("rate_copy")
        copy = next(item for item in self.copies if item["instance_id"] == instance_id)
        assert copy.get("folder_id", 1) == folder_id
        copy["rating"] = rating

    def move_copy(self, token, username, *, folder_id, release_id, instance_id, to_folder_id):
        self._maybe_fail("move_copy")
        copy = next(item for item in self.copies if item["instance_id"] == instance_id)
        assert copy.get("folder_id", 1) == folder_id
        copy["folder_id"] = to_folder_id

    def add_copy(self, token, username, release_id, folder_id=1):
        self._maybe_fail("add_copy")
        self.next_instance += 1
        self.copies.append({"instance_id": self.next_instance, "release_id": release_id, "folder_id": folder_id})
        return self.next_instance

    def set_field(self, token, username, **kwargs):
        self._maybe_fail("set_field")
        self.calls.append(("field", kwargs["field_id"], kwargs["value"]))

    def remove_copy(self, token, username, **kwargs):
        self._maybe_fail("remove_copy")
        self.copies = [copy for copy in self.copies if copy["instance_id"] != kwargs["instance_id"]]

    def add_want(self, token, username, release_id):
        self._maybe_fail("add_want")
        self.want_ids.append(release_id)

    def remove_want(self, token, username, release_id):
        self._maybe_fail("remove_want")


def local(copy_id, release_id, instance_id=None, media="", sleeve="", notes="", folder_id=None, rating=0):
    return {"rating": rating, "id": copy_id, "release_id": release_id, "instance_id": instance_id, "media": media, "sleeve": sleeve, "notes": notes, "folder_id": folder_id}


def test_connecting_copies_both_ways_pairs_same_editions_and_removes_nothing():
    accounts = Accounts(copies=[local(1, 100, media="VG+", notes="mine"), local(2, 200)], wants=[300])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100, "fields": {1: "Near Mint (NM or M-)"}}, {"instance_id": 12, "release_id": 400}], wants=[500])
    assert sync.refresh(accounts, discogs, account_id=5) == {"changed": True}
    plan = accounts.plans[0]
    # Same edition on both sides is one record: Discogs' grade wins, and the note Discogs lacked is sent to it.
    assert plan["link"] == [{"id": 1, "instance_id": 11, "folder_id": 1, "keep_folder": False, "rating": 0, "media": "NM", "sleeve": "", "notes": "mine"}]
    assert ("update_copy", 100, 1) in plan["queue"] and ("add_copy", 200, 2) in plan["queue"] and ("add_want", 300, None) in plan["queue"]
    assert [copy["instance_id"] for copy in plan["insert"]] == [12] and plan["insert_wants"] == [500]
    assert plan["delete_copies"] == [] and plan["delete_wants"] == []


def test_a_later_read_applies_removals_made_on_discogs():
    accounts = Accounts(copies=[local(1, 100, instance_id=11), local(2, 200, instance_id=12)], wants=[300], first_read=False)
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100}])
    sync.refresh(accounts, discogs, account_id=5)
    assert accounts.plans[0]["delete_copies"] == [2] and accounts.plans[0]["delete_wants"] == [300]
    assert accounts.notes[-1] == ("", True)


def test_a_mass_removal_is_not_taken_on_trust():
    accounts = Accounts(copies=[local(number, number, instance_id=number) for number in range(1, 31)], first_read=False)
    sync.refresh(accounts, Discogs(), account_id=5)
    assert accounts.plans[0]["delete_copies"] == [] and accounts.notes[-1] == ("many_removed", True)


def test_nothing_is_read_when_the_lists_match_and_the_last_read_is_recent():
    accounts = Accounts(copies=[local(1, 100, instance_id=11)], read_due=False, first_read=False)
    assert sync.refresh(accounts, Discogs(copies=[{"instance_id": 11, "release_id": 100}]), account_id=5) == {"changed": False}
    assert accounts.plans == []


def test_a_waiting_change_of_the_user_is_not_overwritten_by_the_read():
    accounts = Accounts(copies=[local(1, 100, instance_id=11, media="VG")], first_read=False,
                        waiting=[{"id": 1, "action": "update_copy", "release_id": 100, "copy_id": 1}])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100, "fields": {1: "Mint (M)"}}], fail=("set_field", DiscogsUnavailable("unreachable")))
    sync.refresh(accounts, discogs, account_id=5)
    assert accounts.plans[0]["link"] == [] and accounts.delayed[0] == (1, "unreachable")


def test_an_add_is_sent_once_with_its_grades():
    accounts = Accounts(copies=[local(1, 100, media="VG+", notes="note")], waiting=[{"id": 1, "action": "add_copy", "release_id": 100, "copy_id": 1}])
    discogs = Discogs()
    assert sync.send_waiting(accounts, discogs, account_id=5) is True
    assert accounts.copies[0]["instance_id"] == 901 and accounts.waiting == []
    assert ("field", 1, "Very Good Plus (VG+)") in discogs.calls and ("field", 3, "note") in discogs.calls


def test_a_retried_add_takes_the_copy_an_unanswered_try_made():
    accounts = Accounts(copies=[local(1, 100)], waiting=[{"id": 1, "action": "add_copy", "release_id": 100, "copy_id": 1, "attempts": 1}])
    discogs = Discogs(copies=[{"instance_id": 77, "release_id": 100}])
    sync.send_waiting(accounts, discogs, account_id=5)
    assert accounts.copies[0]["instance_id"] == 77 and "add_copy" not in discogs.calls


def test_an_outage_keeps_the_change_and_a_withdrawn_approval_stops_the_sync():
    waiting = [{"id": 1, "action": "add_want", "release_id": 100}]
    down = Accounts(waiting=waiting)
    sync.send_waiting(down, Discogs(fail=("add_want", DiscogsUnavailable("busy"))), account_id=5)
    assert down.delayed == [(1, "busy")] and len(down.waiting) == 1
    revoked = Accounts(waiting=waiting)
    assert sync.send_waiting(revoked, Discogs(fail=("add_want", DiscogsRefused(401))), account_id=5) is False
    assert revoked.state == "revoked"


def test_a_copy_removed_while_its_add_was_on_the_way_is_removed_on_discogs():
    accounts = Accounts(copies=[local(1, 100)], waiting=[{"id": 1, "action": "add_copy", "release_id": 100, "copy_id": 1}])
    discogs = Discogs()
    accounts.link_copy = lambda **kwargs: False
    sync.send_waiting(accounts, discogs, account_id=5)
    assert discogs.copies == []


def test_folders_and_moves_made_on_discogs_are_read():
    accounts = Accounts(copies=[local(1, 100, instance_id=11), local(2, 200, instance_id=12, folder_id=7)], first_read=False,
                        folders=[{"id": 7, "name": "Vinyl", "discogs_id": 30}], read_due=False)
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100, "folder_id": 31}, {"instance_id": 12, "release_id": 200}],
                      folders={30: "Vinyl LPs", 31: "To sell"})
    assert sync.refresh(accounts, discogs, account_id=5) == {"changed": True}
    plan = accounts.plans[0]
    # The renamed and the new folder are both in the plan; one record moved into "To sell", the other out of its folder.
    assert plan["folders"] == [{"id": 30, "name": "Vinyl LPs"}, {"id": 31, "name": "To sell"}]
    assert [(copy["id"], copy["folder_id"], copy["keep_folder"]) for copy in plan["link"]] == [(1, 31, False), (2, 1, False)]
    assert plan["queue"] == []


def test_a_folder_made_in_the_app_is_made_on_discogs_when_a_record_goes_into_it():
    accounts = Accounts(copies=[local(1, 100, instance_id=11, folder_id=7), local(2, 200, folder_id=7)],
                        folders=[{"id": 7, "name": "Box sets", "discogs_id": None}],
                        waiting=[{"id": 1, "action": "move_copy", "release_id": 100, "copy_id": 1},
                                 {"id": 2, "action": "add_copy", "release_id": 200, "copy_id": 2}])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100}], folders={5: "Other"})
    assert sync.send_waiting(accounts, discogs, account_id=5) is True
    # Made once, then used for the new record too.
    assert discogs.folder_names == {5: "Other", 6: "Box sets"} and discogs.calls.count("create_folder") == 1
    assert accounts.folders[0]["discogs_id"] == 6
    assert [(copy["release_id"], copy["folder_id"]) for copy in discogs.copies] == [(100, 6), (200, 6)]


def test_a_folder_of_the_same_name_on_discogs_is_used_instead_of_a_second_one():
    accounts = Accounts(copies=[local(1, 100, instance_id=11, folder_id=7)], folders=[{"id": 7, "name": "vinyl", "discogs_id": None}],
                        waiting=[{"id": 1, "action": "move_copy", "release_id": 100, "copy_id": 1}])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100}], folders={30: "Vinyl"})
    sync.send_waiting(accounts, discogs, account_id=5)
    assert "create_folder" not in discogs.calls and discogs.copies[0]["folder_id"] == 30 and accounts.folders[0]["discogs_id"] == 30


def test_taking_a_record_out_of_its_folder_moves_it_to_uncategorized():
    accounts = Accounts(copies=[{**local(1, 100, instance_id=11), "on_discogs_folder": 30}], folders=[{"id": 7, "name": "Vinyl", "discogs_id": 30}],
                        waiting=[{"id": 1, "action": "move_copy", "release_id": 100, "copy_id": 1}])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100, "folder_id": 30}], folders={30: "Vinyl"})
    sync.send_waiting(accounts, discogs, account_id=5)
    assert discogs.copies[0]["folder_id"] == 1


def test_a_folder_set_here_before_connecting_is_kept_and_sent():
    accounts = Accounts(copies=[local(1, 100, folder_id=7)], folders=[{"id": 7, "name": "Jazz", "discogs_id": None}])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100}])
    sync.refresh(accounts, discogs, account_id=5)
    plan = accounts.plans[0]
    assert plan["link"][0]["keep_folder"] is True and ("move_copy", 100, 1) in plan["queue"]


def test_a_move_of_the_user_still_on_its_way_is_not_undone_by_the_read():
    accounts = Accounts(copies=[local(1, 100, instance_id=11, folder_id=7)], folders=[{"id": 7, "name": "Vinyl", "discogs_id": 30}], first_read=False,
                        waiting=[{"id": 1, "action": "move_copy", "release_id": 100, "copy_id": 1}])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100}], folders={30: "Vinyl"}, fail=("move_copy", DiscogsUnavailable("busy")))
    sync.refresh(accounts, discogs, account_id=5)
    assert accounts.plans[0]["link"] == [] and accounts.delayed[0] == (1, "busy")


def test_a_folder_renamed_in_the_app_is_renamed_on_discogs_and_the_read_does_not_undo_it():
    rename = {"id": 1, "action": "rename_folder", "payload": {"folder_id": 30, "name": "LPs"}}
    accounts, discogs = Accounts(waiting=[rename]), Discogs(folders={30: "Vinyl"})
    assert sync.send_waiting(accounts, discogs, account_id=5) is True and discogs.folder_names == {30: "LPs"}
    late = Accounts(waiting=[{**rename, "release_id": None, "copy_id": None}], folders=[{"id": 7, "name": "LPs", "discogs_id": 30}])
    sync.refresh(late, Discogs(folders={30: "Vinyl"}, fail=("rename_folder", DiscogsUnavailable("busy"))), account_id=5)
    assert late.plans[0]["folders"] == [{"id": 30, "name": "LPs"}]


def test_a_deleted_folder_is_emptied_first_and_none_of_its_records_is_lost():
    accounts = Accounts(copies=[{**local(1, 100, instance_id=11), "on_discogs_folder": 30}],
                        waiting=[{"id": 1, "action": "delete_folder", "payload": {"folder_id": 30}}])
    # The app does not know the second record yet.
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100, "folder_id": 30}, {"instance_id": 12, "release_id": 200, "folder_id": 30},
                              {"instance_id": 13, "release_id": 300, "folder_id": 31}], folders={30: "Vinyl", 31: "Jazz"})
    sync.send_waiting(accounts, discogs, account_id=5)
    assert discogs.folder_names == {31: "Jazz"} and [copy["folder_id"] for copy in discogs.copies] == [1, 1, 31]
    assert accounts.copies[0]["on_discogs_folder"] == 1 and accounts.waiting == []


def test_a_folder_whose_deletion_is_still_waiting_does_not_come_back_with_the_read():
    accounts = Accounts(copies=[local(1, 100, instance_id=11)], first_read=False,
                        waiting=[{"id": 1, "action": "delete_folder", "release_id": None, "copy_id": None, "payload": {"folder_id": 30}}])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100, "folder_id": 30}], folders={30: "Vinyl"}, fail=("move_copy", DiscogsUnavailable("busy")))
    sync.refresh(accounts, discogs, account_id=5)
    assert accounts.plans[0]["folders"] == [] and accounts.plans[0]["delete_copies"] == [] and accounts.delayed[0] == (1, "busy")


def test_a_folder_deleted_here_while_discogs_was_making_it_does_not_stay_there():
    accounts = Accounts(copies=[local(1, 100, instance_id=11, folder_id=7)], folders=[{"id": 7, "name": "Jazz", "discogs_id": None}],
                        waiting=[{"id": 1, "action": "move_copy", "release_id": 100, "copy_id": 1}])
    accounts.link_folder = lambda **kwargs: False
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100}])
    sync.send_waiting(accounts, discogs, account_id=5)
    assert discogs.folder_names == {} and discogs.copies[0].get("folder_id", 1) == 1


def test_a_rating_reaches_discogs_alone_or_with_a_new_record():
    accounts = Accounts(copies=[{**local(1, 100, instance_id=11, rating=0), "on_discogs_folder": 30}, local(2, 200, rating=5)],
                        waiting=[{"id": 1, "action": "rate_copy", "release_id": 100, "copy_id": 1}, {"id": 2, "action": "add_copy", "release_id": 200, "copy_id": 2}])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100, "folder_id": 30, "rating": 3}], folders={30: "Vinyl"})
    sync.send_waiting(accounts, discogs, account_id=5)
    # Taking the first one's rating away touches nothing else of it.
    assert [copy["rating"] for copy in discogs.copies] == [0, 5] and not [call for call in discogs.calls if isinstance(call, tuple)]


def test_ratings_are_read_from_discogs_except_one_given_here_that_it_never_had():
    accounts = Accounts(copies=[local(1, 100, instance_id=11, rating=2), local(2, 200, instance_id=12, rating=4), local(3, 300, rating=3), local(4, 400, instance_id=14, rating=1)],
                        waiting=[{"id": 9, "action": "rate_copy", "release_id": 400, "copy_id": 4}], first_read=False)
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100, "rating": 5}, {"instance_id": 12, "release_id": 200}, {"instance_id": 13, "release_id": 300},
                              {"instance_id": 14, "release_id": 400, "rating": 5}, {"instance_id": 15, "release_id": 500, "rating": 4}],
                      fail=("rate_copy", DiscogsUnavailable("busy")))
    sync.refresh(accounts, discogs, account_id=5)
    plan = accounts.plans[0]
    assert {copy["id"]: copy["rating"] for copy in plan["link"]} == {1: 5, 2: 0, 3: 3}
    assert plan["queue"] == [("rate_copy", 300, 3)] and plan["insert"][0]["rating"] == 4
