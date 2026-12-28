import pytest

from music_app.services.physical_collection_discogs import DiscogsUnavailable
from music_app.services.physical_collection_postgres import AlreadyOwned, FolderExists
from music_app.services.record_photo import PhotoReadingUnavailable, PhotoUnreadable
from tests.py.asgi_testing import create_test_asgi_app, decode_json, run_asgi_request

EDITION = {"release_id": 21, "artist": "Sample Band", "title": "First Record"}


class Repository:
    def __init__(self):
        self.calls, self.owned, self.stored = [], False, False

    def members(self, **kwargs):
        return [{"account_id": kwargs["account_id"], "display_name": "Me", "is_self": True}, {"account_id": 77, "display_name": "Other", "is_self": False}]

    def load_page(self, **kwargs):
        self.calls.append(("load_page", kwargs))
        return {"total": 1, "items": [], "next_cursor": None}

    def folders(self, **kwargs):
        self.calls.append(("folders", kwargs))
        return [{"id": 4, "name": "Vinyl", "records": 2}]

    def create_folder(self, **kwargs):
        self.calls.append(("create_folder", kwargs))
        return 4

    def rename_folder(self, **kwargs):
        self.calls.append(("rename_folder", kwargs))
        if kwargs["name"] == "Taken":
            raise FolderExists()
        return kwargs["folder_id"] == 4

    def delete_folder(self, **kwargs):
        self.calls.append(("delete_folder", kwargs))
        return kwargs["folder_id"] == 4

    def owned_editions(self, **kwargs):
        self.calls.append(("owned_editions", kwargs))
        return []

    def marks(self, **kwargs):
        return {"owned": [21], "wanted": []}

    def stored_edition(self, _release_id):
        return self.stored

    def add_copy(self, **kwargs):
        self.calls.append(("add_copy", kwargs))
        if self.owned and not kwargs["second_copy"]:
            raise AlreadyOwned()
        return {"copy_id": 9, "release_id": kwargs["release_id"]}

    def update_copy(self, **kwargs):
        self.calls.append(("update_copy", kwargs))
        return kwargs["copy_id"] == 9

    def remove_copy(self, **kwargs):
        self.calls.append(("remove_copy", kwargs))
        return kwargs["copy_id"] == 9

    def add_want(self, **kwargs):
        self.calls.append(("add_want", kwargs))

    def remove_want(self, **kwargs):
        self.calls.append(("remove_want", kwargs))

    def replace_edition(self, **kwargs):
        self.calls.append(("replace_edition", kwargs))
        return 10 if kwargs["copy_id"] == 9 else None

    def scans(self, **kwargs):
        self.calls.append(("scans", kwargs))
        return [{"id": 5}]

    def save_scan(self, **kwargs):
        self.calls.append(("save_scan", kwargs))
        return {"id": 5, "searched": kwargs["editions"] is not None, "query": kwargs["query"]}

    def remove_scan(self, **kwargs):
        self.calls.append(("remove_scan", kwargs))
        return kwargs["scan_id"] == 5

    def owned_match_keys(self, **kwargs):
        self.calls.append(("owned_match_keys", kwargs))
        return {kwargs["match_keys"][0]}


class Discogs:
    def __init__(self):
        self.down = False

    def _check(self):
        if self.down:
            raise DiscogsUnavailable("unreachable")

    def search(self, text, **filters):
        self._check()
        return [dict(EDITION)] if text else []

    def search_printed(self, facts):
        self._check()
        return [dict(EDITION, release_id=23)]

    def album_editions(self, artist, title, **filters):
        self._check()
        return {"editions": [dict(EDITION, release_id=22)], "choices": {"format": ["Vinyl"]}}

    def release(self, release_id):
        self._check()
        return dict(EDITION, release_id=release_id)


@pytest.fixture
def client(tmp_path, monkeypatch):
    app = create_test_asgi_app(tmp_path, monkeypatch)
    app.state.physical_collection_repository, app.state.physical_collection_discogs = Repository(), Discogs()

    def call(method, path, **kwargs):
        status, _headers, body = run_asgi_request(app, method, path, **kwargs)
        return status, decode_json(body)

    return app.state.physical_collection_repository, app.state.physical_collection_discogs, call


def test_own_list_reads_the_session_account_and_another_member_is_read_only_or_refused(client):
    repository, _discogs, call = client
    status, payload = call("GET", "/api/physical-collection", query={"list": "wants", "q": "sample", "cursor": "2026-01-01T00:00:00+00:00|5"})
    assert status == 200 and payload["own"] is True
    own = repository.calls[-1][1]
    assert own["wants"] is True and own["own"] is True and own["search"] == "sample" and own["cursor"] == ("2026-01-01T00:00:00+00:00", 5)
    account_id = own["owner_account_id"]

    status, payload = call("GET", "/api/physical-collection", query={"member": 77})
    assert status == 200 and payload["own"] is False
    assert repository.calls[-2][1]["owner_account_id"] == 77 and repository.calls[-2][1]["own"] is False

    assert call("GET", "/api/physical-collection", query={"member": 78}) == (404, {"error": "member_not_found"})
    assert call("GET", "/api/physical-collection", query={"member": "x"}) == (404, {"error": "member_not_found"})
    assert call("GET", "/api/physical-collection/members")[1]["members"][0] == {"account_id": account_id, "display_name": "Me", "is_self": True}


def test_search_and_album_editions_carry_owned_and_wanted_marks(client):
    _repository, discogs, call = client
    assert call("GET", "/api/physical-collection/editions/search", query={"q": "SL 804"}) == (
        200, {"editions": [dict(EDITION, owned=True, wanted=False)]})
    assert call("GET", "/api/physical-collection/editions/for-album", query={"artist": "Sample Band", "title": "First Record"}) == (
        200, {"editions": [dict(EDITION, release_id=22, owned=False, wanted=False)], "choices": {"format": ["Vinyl"]}})
    assert call("GET", "/api/physical-collection/editions/for-album", query={"artist": "Sample Band"}) == (400, {"error": "invalid_request"})
    discogs.down = True
    assert call("GET", "/api/physical-collection/editions/search", query={"q": "SL 804"}) == (503, {"error": "discogs_unreachable"})


def test_adding_a_copy_stores_the_edition_for_the_session_account_and_asks_before_a_second_copy(client):
    repository, discogs, call = client
    assert call("POST", "/api/physical-collection/copies", json_body={"release_id": 21}) == (201, {"copy_id": 9, "release_id": 21})
    added = repository.calls[-1][1]
    assert added["edition"]["release_id"] == 21 and added["second_copy"] is False and type(added["account_id"]) is int

    repository.owned = True
    assert call("POST", "/api/physical-collection/copies", json_body={"release_id": 21}) == (409, {"error": "already_owned"})
    assert call("POST", "/api/physical-collection/copies", json_body={"release_id": 21, "second_copy": True})[0] == 201

    for body in ({}, {"release_id": "x"}, {"release_id": 21, "account_id": 5}, {"release_id": 21, "second_copy": "yes"}):
        assert call("POST", "/api/physical-collection/copies", json_body=body) == (400, {"error": "invalid_request"})

    discogs.down = True
    assert call("POST", "/api/physical-collection/copies", json_body={"release_id": 30}) == (503, {"error": "discogs_unreachable"})
    repository.stored = True
    assert call("POST", "/api/physical-collection/copies", json_body={"release_id": 30, "second_copy": True})[0] == 201
    assert repository.calls[-1][1]["edition"] is None


def test_a_copy_is_changed_and_removed_only_with_valid_values_and_an_owned_id(client):
    repository, _discogs, call = client
    good = {"media": "VG+", "sleeve": "generic", "notes": "  both posters "}
    assert call("PATCH", "/api/physical-collection/copies/9", json_body=good) == (200, {"copy_id": 9})
    assert repository.calls[-1][1]["notes"] == "both posters"
    assert call("PATCH", "/api/physical-collection/copies/10", json_body=good) == (404, {"error": "copy_not_found"})
    for bad in ({**good, "media": "generic"}, {**good, "sleeve": "mint"}, {**good, "notes": "x" * 2001}, {"media": "VG"}, {**good, "account_id": 2}):
        assert call("PATCH", "/api/physical-collection/copies/9", json_body=bad) == (400, {"error": "invalid_request"})
    assert call("DELETE", "/api/physical-collection/copies/9") == (200, {"copy_id": 9})
    assert call("DELETE", "/api/physical-collection/copies/10") == (404, {"error": "copy_not_found"})


def test_wants_and_owned_albums(client):
    repository, _discogs, call = client
    assert call("PUT", "/api/physical-collection/wants/21") == (200, {"release_id": 21})
    assert repository.calls[-1][0] == "add_want" and repository.calls[-1][1]["edition"]["release_id"] == 21
    assert call("DELETE", "/api/physical-collection/wants/21") == (200, {"release_id": 21})
    assert call("PUT", "/api/physical-collection/wants/zero") == (400, {"error": "invalid_request"})
    albums = [{"key": "a", "artist": "The Sample Band", "title": "First Record (Remastered)"}, {"key": "b", "artist": "Sample Band", "title": "Second"},
              {"key": "c", "artist": "sample band", "title": "first record"}]
    assert call("POST", "/api/physical-collection/owned-albums", json_body={"albums": albums}) == (200, {"owned_album_keys": ["a", "c"]})
    assert type(repository.calls[-1][1]["account_id"]) is int
    for bad in ({}, {"albums": "a"}, {"albums": [1]}, {"albums": [{"key": "a"}]}, {"albums": [albums[0]] * 101}):
        assert call("POST", "/api/physical-collection/owned-albums", json_body=bad) == (400, {"error": "invalid_request"})


def test_folders_come_with_a_first_page_and_filter_add_and_move_by_id(client):
    repository, _discogs, call = client
    status, payload = call("GET", "/api/physical-collection", query={"folder": "4"})
    assert status == 200 and payload["folders"] == [{"id": 4, "name": "Vinyl", "records": 2}]
    assert [name for name, _ in repository.calls[-2:]] == ["load_page", "folders"] and repository.calls[-2][1]["folder"] == 4
    account_id = repository.calls[-1][1]["owner_account_id"]
    # 0 is "no folder"; no folder parameter is every folder; a later page does not repeat the folder list.
    call("GET", "/api/physical-collection", query={"folder": "0"})
    assert repository.calls[-2][1]["folder"] == 0
    call("GET", "/api/physical-collection")
    assert repository.calls[-2][1]["folder"] is None
    assert "folders" not in call("GET", "/api/physical-collection", query={"cursor": "2026-01-01T00:00:00+00:00|5"})[1]
    # Another member's folders are read for that member.
    call("GET", "/api/physical-collection", query={"member": 77})
    assert repository.calls[-1] == ("folders", {"owner_account_id": 77})

    assert call("POST", "/api/physical-collection/folders", json_body={"name": "  Box   sets "}) == (201, {"id": 4, "name": "Box sets"})
    assert repository.calls[-1] == ("create_folder", {"account_id": account_id, "name": "Box sets"})
    for body in ({}, {"name": " "}, {"name": "x" * 101}, {"name": "All"}, {"name": "uncategorized"}, {"name": 5}, {"name": "A", "account_id": 2}):
        assert call("POST", "/api/physical-collection/folders", json_body=body) == (400, {"error": "invalid_request"})

    one = "/api/physical-collection/folders/4"
    assert call("PATCH", one, json_body={"name": " Jazz  LPs "}) == (200, {"id": 4, "name": "Jazz LPs"})
    assert repository.calls[-1] == ("rename_folder", {"account_id": account_id, "folder_id": 4, "name": "Jazz LPs"})
    assert call("PATCH", one, json_body={"name": "Taken"}) == (409, {"error": "folder_exists"})
    assert call("PATCH", one, json_body={"name": "Uncategorized"}) == (400, {"error": "invalid_request"})
    assert call("DELETE", one) == (200, {"id": 4})
    assert repository.calls[-1] == ("delete_folder", {"account_id": account_id, "folder_id": 4})
    for method, body in (("PATCH", {"name": "A"}), ("DELETE", None)):
        assert call(method, "/api/physical-collection/folders/5", json_body=body) == (404, {"error": "folder_not_found"})
        assert call(method, "/api/physical-collection/folders/x", json_body=body) == (400, {"error": "invalid_request"})

    assert call("POST", "/api/physical-collection/copies", json_body={"release_id": 21, "folder": 4})[0] == 201
    assert repository.calls[-1][1]["folder_id"] == 4
    call("POST", "/api/physical-collection/copies", json_body={"release_id": 21, "second_copy": True})
    assert repository.calls[-1][1]["folder_id"] is None
    good = {"media": "", "sleeve": "", "notes": ""}
    call("PATCH", "/api/physical-collection/copies/9", json_body=good)
    assert repository.calls[-1][1]["folder"] is None and repository.calls[-1][1]["rating"] is None
    call("PATCH", "/api/physical-collection/copies/9", json_body={**good, "rating": 0})
    assert repository.calls[-1][1]["rating"] == 0
    for bad in (6, -1, "3", True, None, 2.5):
        assert call("PATCH", "/api/physical-collection/copies/9", json_body={**good, "rating": bad}) == (400, {"error": "invalid_request"})
    call("PATCH", "/api/physical-collection/copies/9", json_body={**good, "folder": 0})
    assert repository.calls[-1][1]["folder"] == 0
    call("PATCH", "/api/physical-collection/copies/9", json_body={**good, "folder": 4})
    assert repository.calls[-1][1]["folder"] == 4
    for bad in ("x", -1, True, None):
        assert call("PATCH", "/api/physical-collection/copies/9", json_body={**good, "folder": bad}) == (400, {"error": "invalid_request"})
        assert call("POST", "/api/physical-collection/copies", json_body={"release_id": 21, "folder": bad}) == (400, {"error": "invalid_request"})


def test_a_scan_is_kept_for_the_session_account_even_when_discogs_is_down(client):
    repository, discogs, call = client
    status, body = call("POST", "/api/physical-collection/scans", json_body={"text": " 4006381333931 "})
    assert status == 201 and body["scan"]["searched"] is True
    name, saved = repository.calls[-1]
    assert name == "save_scan" and saved["kind"] == "barcode" and saved["query"] == "4006381333931" and saved["editions"][0]["release_id"] == 21
    account = saved["account_id"]
    discogs.down = True
    status, body = call("POST", "/api/physical-collection/scans", json_body={"text": "4006381333931"})
    assert status == 201 and body["scan"]["searched"] is False and repository.calls[-1][1]["editions"] is None
    for bad in ({}, {"text": ""}, {"text": 5}, {"text": "x" * 201}, {"text": "a", "account_id": 77}):
        assert call("POST", "/api/physical-collection/scans", json_body=bad)[0] == 400
    status, body = call("GET", "/api/physical-collection/scans")
    assert status == 200 and body["scans"] == [{"id": 5}] and repository.calls[-1] == ("scans", {"account_id": account})
    assert call("DELETE", "/api/physical-collection/scans/5")[0] == 200 and repository.calls[-1][1] == {"account_id": account, "scan_id": 5}
    assert call("DELETE", "/api/physical-collection/scans/6")[0] == 404
    assert call("DELETE", "/api/physical-collection/scans/x")[0] == 400


class Reader:
    def __init__(self):
        self.photos, self.answer = [], {"artist": "Sample Band", "title": "First Record", "label": "", "catalog_number": "SL 001", "barcode": ""}

    def available(self):
        return True

    def read(self, photo):
        self.photos.append(photo)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_a_photo_is_read_searched_and_only_its_text_is_kept(client):
    repository, _discogs, call = client
    reader = call.__closure__[0].cell_contents.state.record_photo_reader = Reader()
    headers = {"Content-Type": "image/jpeg"}
    assert call("GET", "/api/physical-collection/scans")[1]["reads_photos"] is True
    status, _body = call("POST", "/api/physical-collection/scans/photo", body=b"jpeg", headers=headers)
    saved = repository.calls[-1][1]
    assert status == 201 and reader.photos == [b"jpeg"]
    assert saved["kind"] == "photo" and saved["query"] == "Sample Band First Record SL 001" and saved["editions"][0]["release_id"] == 23
    assert b"jpeg" not in repr(saved).encode()
    assert call("POST", "/api/physical-collection/scans/photo", body=b"x", headers={"Content-Type": "text/html"})[0] == 400
    assert call("POST", "/api/physical-collection/scans/photo", body=b"", headers=headers)[0] == 400
    reader.answer = PhotoUnreadable("nothing_printed")
    assert call("POST", "/api/physical-collection/scans/photo", body=b"jpeg", headers=headers) == (422, {"error": "photo_unreadable"})
    reader.answer = PhotoReadingUnavailable("no_key")
    assert call("POST", "/api/physical-collection/scans/photo", body=b"jpeg", headers=headers) == (503, {"error": "photo_reading_unavailable"})


def test_another_edition_takes_the_place_of_an_owned_copy_only(client):
    repository, _discogs, call = client
    status, body = call("PUT", "/api/physical-collection/copies/9/edition", json_body={"release_id": 33})
    assert (status, body) == (200, {"copy_id": 10, "release_id": 33}) and repository.calls[-1][1]["edition"]["release_id"] == 33
    assert call("PUT", "/api/physical-collection/copies/8/edition", json_body={"release_id": 33})[0] == 404
    assert call("PUT", "/api/physical-collection/copies/9/edition", json_body={"release_id": "x"})[0] == 400
