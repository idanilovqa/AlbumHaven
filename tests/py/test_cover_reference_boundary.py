"""The edge that turns cover paths into opaque references and back (no database)."""

from html import escape
import json
from urllib.parse import parse_qs, quote

import pytest

from music_app.services.cover_reference_boundary import (
    UNAVAILABLE_COVER_URL,
    carries_cover_paths,
    publish_cover_references,
    publish_track_references,
    resolve_cover_references,
    resolve_track_query,
    resolve_track_references,
    withhold_gated_fields,
)

COVER = r"C:\Music\Broadcast\Tender Buttons\cover.jpg"
CANDIDATE = r"C:\Music\Broadcast\Tender Buttons\Art\back.jpg"
REFERENCES = {COVER: "CoverReference00000000", CANDIDATE: "CandidateReference0000"}


class Namer:
    def __init__(self, known=REFERENCES):
        self.known = dict(known)
        self.calls = []

    def __call__(self, library_id, wanted):
        self.calls.append((library_id, dict(wanted)))
        return {path: self.known[path] for path in wanted if path in self.known}


def publish(text, library_id=7, namer=None):
    namer = namer or Namer()
    return publish_cover_references(text, library_id, namer), namer


def test_json_cover_fields_become_reference_fields_with_one_naming_call():
    body = json.dumps({
        "albums": [
            {"cover_path": COVER, "tracks": [{"path": "C:/Music/x.flac", "cover_path": COVER}]},
            {"cover_path": None},
            {"cover_path": ""},
        ],
        "active_cover_path": COVER,
        "selected_cover_path": COVER,
        "track": {"coverPath": COVER},
        "optimistic_cover_path": COVER,
    })

    published, namer = publish(body)

    payload = json.loads(published)
    assert payload["albums"][0]["cover_ref"] == REFERENCES[COVER]
    assert payload["albums"][0]["tracks"][0]["cover_ref"] == REFERENCES[COVER]
    assert payload["albums"][1]["cover_ref"] is None and payload["albums"][2]["cover_ref"] == ""
    assert payload["active_cover_ref"] == payload["selected_cover_ref"] == REFERENCES[COVER]
    assert payload["track"]["coverRef"] == payload["optimistic_cover_ref"] == REFERENCES[COVER]
    assert "cover_path" not in published and "coverPath" not in published and "Broadcast" not in published
    # Track paths are not covers and are left alone (opaque track references come later).
    assert payload["albums"][0]["tracks"][0]["path"] == "C:/Music/x.flac"
    assert namer.calls == [(7, {COVER: "cover"})]


def test_lookup_candidates_are_named_as_candidates_unless_they_are_also_the_cover():
    body = json.dumps({
        "active_cover_path": COVER,
        "selected_source_cover_path": CANDIDATE,
        # The pending-save prediction: the folder's cover.jpg and the backup a save makes of it.
        "cover_jpg_cover_path": COVER,
        "cover_backup_cover_path": CANDIDATE,
        "local_covers": [
            {"candidate_cover_path": COVER, "is_active": True},
            {"candidate_cover_path": CANDIDATE, "duplicate_of_cover_path": COVER},
        ],
    })

    published, namer = publish(body)

    assert namer.calls == [(7, {COVER: "cover", CANDIDATE: "candidate"})]
    payload = json.loads(published)
    assert payload["selected_source_cover_ref"] == REFERENCES[CANDIDATE]
    assert [item["candidate_cover_ref"] for item in payload["local_covers"]] == [REFERENCES[COVER], REFERENCES[CANDIDATE]]
    assert payload["local_covers"][1]["duplicate_of_cover_ref"] == REFERENCES[COVER]
    assert payload["cover_jpg_ref"] == REFERENCES[COVER] and payload["cover_backup_ref"] == REFERENCES[CANDIDATE]
    assert "Broadcast" not in published


def test_html_attributes_and_legacy_urls_in_every_encoding_become_references():
    encoded = quote(COVER)
    html = (
        f'<img src="/cover?path={encoded}&amp;size=480&amp;v=r1" data-cover-path="{escape(COVER)}">'
        f'<script>window.x = {{"cover_preview_url": "/cover?path={encoded}\\u0026size=480"}};</script>'
        f'<a href="/cover?path={encoded}">full</a>'
        f'{{"cover_preview_url":"/cover?path={encoded}&v=r2"}}'
    )

    published, _namer = publish(html)

    reference = REFERENCES[COVER]
    assert f'src="/cover/{reference}?size=480&amp;v=r1"' in published
    assert f'data-cover-ref="{reference}"' in published
    assert f'"/cover/{reference}?size=480"' in published
    assert f'href="/cover/{reference}"' in published
    assert f'"/cover/{reference}?v=r2"' in published
    assert "path=" not in published and "Broadcast" not in published


def test_a_path_that_cannot_be_named_never_leaves_as_itself():
    body = json.dumps({"cover_path": COVER, "cover_preview_url": f"/cover?path={quote(COVER)}&size=480"})
    attribute = f'<img data-cover-path="{escape(COVER)}">'

    for library_id, namer in ((None, Namer()), (7, Namer(known={}))):
        published = publish_cover_references(body + attribute, library_id, namer)
        assert "Broadcast" not in published
        assert '"cover_ref": null' in published
        assert f'"{UNAVAILABLE_COVER_URL}?size=480"' in published
        assert 'data-cover-ref=""' in published
    assert Namer().calls == []


def test_text_without_cover_paths_is_returned_unchanged_without_naming():
    namer = Namer()
    body = json.dumps({"albums": [{"cover_ref": "x", "path": "C:/Music/a.flac"}], "url": "/cover/x?size=1"})

    assert not carries_cover_paths(body)
    assert publish_cover_references(body, 7, namer) is body
    assert namer.calls == []


def test_request_references_become_paths_and_unknown_or_malformed_ones_become_null():
    seen = []

    def resolve(library_id, references):
        seen.append((library_id, set(references)))
        return {REFERENCES[COVER]: COVER}

    body = json.dumps({
        "album": {"cover_ref": REFERENCES[COVER], "tracks": [{"path": "C:/Music/a.flac"}]},
        "source_cover_ref": "UnknownReference000000",
        "next_cover_ref": REFERENCES[COVER],
        "selected_cover_ref": "../../etc/passwd",
        "coverRef": None,
    })

    resolved = json.loads(resolve_cover_references(body, 7, resolve))

    assert resolved["album"]["cover_path"] == COVER
    assert resolved["source_path"] is None
    assert resolved["next_cover_path"] == COVER
    assert resolved["selected_cover_path"] is None
    assert resolved["coverPath"] is None
    assert resolved["album"]["tracks"][0]["path"] == "C:/Music/a.flac"
    assert seen == [(7, {REFERENCES[COVER], "UnknownReference000000"})]


def test_requests_from_an_actor_without_a_library_resolve_nothing():
    body = json.dumps({"cover_ref": REFERENCES[COVER]})

    resolved = json.loads(resolve_cover_references(body, None, lambda *_args: {REFERENCES[COVER]: COVER}))

    assert resolved == {"cover_path": None}


def test_a_request_body_resolves_every_uncached_reference_in_one_query():
    from contextlib import contextmanager

    from music_app.services.cover_references import CoverReferenceStore

    statements = []
    rows = [
        {"library_id": 7, "private_path": f"C:/Music/{index}/cover.jpg", "kind": "cover", "reference": f"Reference{index:013d}"}
        for index in range(50)
    ] + [{"library_id": 8, "private_path": "C:/Other/cover.jpg", "kind": "cover", "reference": "ForeignReference000000"}]

    class Connection:
        def execute(self, query, params):
            statements.append(params)
            wanted = set(params[0])
            return type("Result", (), {"fetchall": lambda _self: [row for row in rows if row["reference"] in wanted]})()

    @contextmanager
    def connect(_url, *, workload):
        yield Connection()

    store = CoverReferenceStore({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=connect)
    references = {row["reference"] for row in rows} | {"../../etc/passwd"}

    resolved = store.paths_for(7, references)

    assert resolved == {row["reference"]: row["private_path"] for row in rows[:50]}
    assert len(statements) == 1
    # A second body naming the same references is answered from the cache.
    assert store.paths_for(7, references) == resolved
    assert len(statements) == 1




TRACK = r"C:\Music\Invented Band\First Record\01 Opening.flac"
SIBLING = r"C:\Music\Invented Band\First Record\02 Second.flac"
DISC_TRACK = r"C:\Music\Invented Band\First Record\CD2\01 Encore.mp3"
OTHER_FOLDER = r"C:\Music\Invented Band\Second Record\01 Other.flac"
UNSCANNED = r"C:\Music\Invented Band\First Record\03 Not Scanned.flac"
FOLDER = r"C:\Music\Invented Band\First Record"
TRACK_REFERENCES = {
    TRACK: "TrackReference00000001", SIBLING: "TrackReference00000002",
    DISC_TRACK: "TrackReference00000003", OTHER_FOLDER: "TrackReference00000004",
}


class TrackNamer:
    """Names only track files, as the store names only files in the library's inventory."""

    def __init__(self):
        self.calls = []

    def __call__(self, library_id, paths):
        self.calls.append((library_id, set(paths)))
        return {path: TRACK_REFERENCES[path] for path in paths if path in TRACK_REFERENCES}


def test_every_track_path_leaves_as_its_reference_under_any_field_and_unnamed_ones_as_null():
    body = json.dumps({
        "tracks": [{"path": TRACK, "key": TRACK, "title": "Opening"}, {"path": UNSCANNED}, {"path": ""}],
        "committed_values": {TRACK: {"album": "First Record"}},
        "row_keys": [f"{TRACK}::album", f"{SIBLING}::problem-file::missing-title"],
        "src": "/track?path=" + quote(TRACK),
        "track_paths": [SIBLING, UNSCANNED],
        "folder": FOLDER, "relative": "First Record/01 Opening.flac", "message": f"Saved {TRACK}",
        "display_path": TRACK,
    })
    namer = TrackNamer()

    payload = json.loads(publish_track_references(body, 7, namer))

    assert payload["tracks"][0] == {
        "path": "TrackReference00000001", "track_id": "TrackReference00000001", "file_name": "01 Opening.flac",
        "file_format": "flac", "folder_id": payload["tracks"][0]["folder_id"], "key": "TrackReference00000001",
        "title": "Opening",
    }
    assert payload["tracks"][1:] == [{"path": None}, {"path": ""}]
    assert payload["committed_values"] == {"TrackReference00000001": {"album": "First Record"}}
    assert payload["row_keys"] == ["TrackReference00000001::album", "TrackReference00000002::problem-file::missing-title"]
    assert payload["src"] == "/track?path=TrackReference00000001"
    assert payload["track_paths"] == ["TrackReference00000002", None]
    # Not a whole track path: left to the field rules (a folder, a relative name, a sentence).
    assert (payload["folder"], payload["relative"], payload["message"]) == (
        FOLDER, "First Record/01 Opening.flac", f"Saved {TRACK}"
    )
    # Display fields are withheld or kept by capability (`withhold_gated_fields`), never renamed here.
    assert payload["display_path"] == TRACK
    assert namer.calls == [(7, {TRACK, SIBLING, UNSCANNED})]


def test_a_track_path_member_on_an_owner_surface_also_carries_its_location():
    body = json.dumps({"rows": [{"path": TRACK}]})

    row = json.loads(publish_track_references(body, 7, TrackNamer(), display_paths=True))["rows"][0]

    assert row["path"] == "TrackReference00000001" and row["display_path"] == TRACK


def test_folder_ids_name_the_album_folder_and_reveal_nothing():
    body = json.dumps({"tracks": [{"path": path} for path in (TRACK, SIBLING, DISC_TRACK, OTHER_FOLDER)]})

    folders = [track["folder_id"] for track in json.loads(publish_track_references(body, 7, TrackNamer()))["tracks"]]

    # A disc folder belongs to its album folder; another album folder has its own name.
    assert folders[0] == folders[1] == folders[2] != folders[3]
    assert all(len(folder) == 24 and "Record" not in folder for folder in folders)
    # Another library names the same folder differently.
    assert folders[0] not in publish_track_references(json.dumps({"path": TRACK}), 8, TrackNamer())


def test_track_paths_in_a_page_leave_as_references_in_attributes_and_scripts():
    page = (
        f'<div data-track-path="{escape(TRACK)}" data-src="/track?path={quote(TRACK)}" data-x="{escape(UNSCANNED)}">'
        f'</div><script>window.__BOOT__ = {json.dumps({"albums": [{"tracks": [{"path": TRACK}]}]})};</script>'
    )

    published = publish_track_references(page, 3, TrackNamer(), html=True)

    assert 'data-track-path="TrackReference00000001"' in published
    assert 'data-src="/track?path=TrackReference00000001"' in published
    assert 'data-x=""' in published
    assert '"path": "TrackReference00000001", "track_id": "TrackReference00000001"' in published
    assert "Invented Band" not in published


def test_without_an_actor_library_no_track_path_leaves_and_nothing_is_asked():
    body = json.dumps({"tracks": [{"path": TRACK, "key": TRACK}]})
    namer = TrackNamer()

    assert json.loads(publish_track_references(body, None, namer)) == {"tracks": [{"path": None, "key": None}]}
    assert namer.calls == []
    unrelated = json.dumps({"albums": []})
    assert publish_track_references(unrelated, 3, namer) is unrelated


def test_a_track_store_that_cannot_answer_refuses_the_text():
    def failing(_library_id, _paths):
        raise RuntimeError("pool timeout")

    with pytest.raises(RuntimeError):
        publish_track_references(json.dumps({"tracks": [{"path": TRACK}]}), 7, failing)


def resolver(library_id, references):
    assert library_id == 7
    return {reference: path for path, reference in TRACK_REFERENCES.items() if reference in references}


def test_track_references_in_a_request_body_reach_the_route_as_paths():
    body = json.dumps({
        "updates": {"TrackReference00000001": {"album": ""}},
        "source_path": "TrackReference00000002",
        "row_keys": ["TrackReference00000003::title"],
        "unknown": "TrackReference99999999", "title": "Not a reference",
    })

    payload = json.loads(resolve_track_references(body, 7, resolver))

    assert payload == {
        "updates": {TRACK: {"album": ""}}, "source_path": SIBLING, "row_keys": [f"{DISC_TRACK}::title"],
        "unknown": "TrackReference99999999", "title": "Not a reference",
    }
    # No library: nothing is resolved, so a reference never becomes a path.
    assert resolve_track_references(body, None, resolver) == body


def test_track_references_in_a_query_reach_the_route_as_paths_except_track():
    query = b"track_path=TrackReference00000001&track=TrackReference00000001&bins=280"

    resolved = parse_qs(resolve_track_query(query, 7, resolver).decode("ascii"))

    assert resolved == {"track_path": [TRACK], "track": ["TrackReference00000001"], "bins": ["280"]}
    assert resolve_track_query(b"path=TrackReference99999999", 7, resolver) == b"path=TrackReference99999999"


def test_gated_fields_reach_only_actors_with_their_capability():
    body = json.dumps({
        "display_path": TRACK, "scan_current_path": TRACK, "covers_current_folder": FOLDER,
        "open_directory_ref": [f"{TRACK}::0"], "scan_current_file": "01 Opening.flac",
    })

    listener = json.loads(withhold_gated_fields(body, lambda action: False))
    opener = json.loads(withhold_gated_fields(body, lambda action: action == "library.files.open_location"))

    assert listener == {"display_path": None, "scan_current_path": None, "covers_current_folder": None,
                        "open_directory_ref": None, "scan_current_file": "01 Opening.flac"}
    assert opener["open_directory_ref"] == [f"{TRACK}::0"] and opener["display_path"] is None
    assert withhold_gated_fields(body, lambda action: True) is body  # nothing withheld: no pass over the body
