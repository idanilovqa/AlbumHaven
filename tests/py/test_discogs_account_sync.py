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

    def __init__(self, *, copies=(), wants=(), waiting=(), read_due=True, first_read=True):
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
        return {"copies": self.copies, "wants": set(self.wants), "waiting": self.waiting}

    def apply_read(self, *, account_id, plan):
        self.plans.append(plan)

    def next_change(self, *, account_id):
        if not self.waiting:
            return None
        row = self.waiting[0]
        copy = next((item for item in self.copies if item["id"] == row.get("copy_id")), None)
        return {"id": row["id"], "action": row["action"], "release_id": row["release_id"], "copy_id": row.get("copy_id"), "payload": row.get("payload", {}),
                "attempts": row.get("attempts", 0), "due": True, "copy_found": copy is not None, "instance_id": copy and copy["instance_id"],
                "folder_id": 1 if copy and copy["instance_id"] else None, "media": copy["media"] if copy else "", "sleeve": copy["sleeve"] if copy else "",
                "notes": copy["notes"] if copy else ""}

    def finish_change(self, *, change_id):
        self.waiting = [row for row in self.waiting if row["id"] != change_id]

    def delay_change(self, *, change_id, attempts, error):
        self.delayed.append((change_id, error))

    def link_copy(self, *, account_id, copy_id, instance_id, folder_id):
        copy = next((item for item in self.copies if item["id"] == copy_id), None)
        if copy:
            copy["instance_id"] = instance_id
        return copy is not None

    def linked_instances(self, *, account_id, release_id):
        return {copy["instance_id"] for copy in self.copies if copy["release_id"] == release_id and copy["instance_id"] is not None}


class Discogs:
    """A user's lists on Discogs, in memory."""

    def __init__(self, *, copies=(), wants=(), fail=None):
        self.copies, self.want_ids, self.calls, self.fail, self.next_instance = [dict(copy) for copy in copies], list(wants), [], fail, 900

    def _maybe_fail(self, name):
        self.calls.append(name)
        if self.fail and self.fail[0] == name:
            raise self.fail[1]

    def field_ids(self, token, username):
        return {"media": 1, "sleeve": 2, "notes": 3}

    def _item(self, copy):
        return {"instance_id": copy["instance_id"], "id": copy["release_id"], "folder_id": 1, "date_added": "2026-01-02T03:04:05-08:00",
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

    def add_copy(self, token, username, release_id):
        self._maybe_fail("add_copy")
        self.next_instance += 1
        self.copies.append({"instance_id": self.next_instance, "release_id": release_id})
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


def local(copy_id, release_id, instance_id=None, media="", sleeve="", notes=""):
    return {"id": copy_id, "release_id": release_id, "instance_id": instance_id, "media": media, "sleeve": sleeve, "notes": notes}


def test_connecting_copies_both_ways_pairs_same_editions_and_removes_nothing():
    accounts = Accounts(copies=[local(1, 100, media="VG+", notes="mine"), local(2, 200)], wants=[300])
    discogs = Discogs(copies=[{"instance_id": 11, "release_id": 100, "fields": {1: "Near Mint (NM or M-)"}}, {"instance_id": 12, "release_id": 400}], wants=[500])
    assert sync.refresh(accounts, discogs, account_id=5) == {"changed": True}
    plan = accounts.plans[0]
    # Same edition on both sides is one record: Discogs' grade wins, and the note Discogs lacked is sent to it.
    assert plan["link"] == [{"id": 1, "instance_id": 11, "folder_id": 1, "media": "NM", "sleeve": "", "notes": "mine"}]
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
