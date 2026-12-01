"""The edge that turns cover paths into opaque references and back (no database)."""

from html import escape
import json
from urllib.parse import quote

from music_app.services.cover_reference_boundary import (
    UNAVAILABLE_COVER_URL,
    carries_cover_paths,
    publish_cover_references,
    publish_track_references,
    resolve_cover_references,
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
        "selected_cover_ref": "../../etc/passwd",
        "coverRef": None,
    })

    resolved = json.loads(resolve_cover_references(body, 7, resolve))

    assert resolved["album"]["cover_path"] == COVER
    assert resolved["source_path"] is None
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
FOLDER = r"C:\Music\Invented Band\First Record"


class TrackNamer:
    """Names only track files, as the store names only files in the library's inventory."""

    def __init__(self):
        self.calls = []

    def __call__(self, library_id, paths):
        self.calls.append((library_id, set(paths)))
        return {path: "TrackReference00000001" for path in paths if path == TRACK}


def test_a_track_path_leaves_with_its_reference_and_other_paths_get_none():
    body = json.dumps({"tracks": [{"path": TRACK, "title": "Opening"}, {"path": ""}, {"path": None}],
                       "folder": {"path": FOLDER}, "track": {"path": TRACK}})
    namer = TrackNamer()

    published = publish_track_references(body, 7, namer)

    payload = json.loads(published)
    assert payload["tracks"][0] == {"path": TRACK, "track_id": "TrackReference00000001", "title": "Opening"}
    assert payload["track"]["track_id"] == "TrackReference00000001"
    assert "track_id" not in payload["tracks"][1] and "track_id" not in payload["tracks"][2]
    assert payload["folder"] == {"path": FOLDER}
    assert namer.calls == [(7, {TRACK, FOLDER})]


def test_track_references_reach_the_page_bootstrap_and_need_an_actor_library():
    page = '<script>window.__BOOT__ = {"albums": [{"tracks": [{"path": %s}]}]};</script>' % json.dumps(TRACK)
    namer = TrackNamer()

    assert '"track_id": "TrackReference00000001"' in publish_track_references(page, 3, namer)
    # No library (signed out, not a member): nothing is named, nothing is asked.
    assert publish_track_references(page, None, namer) == page
    assert len(namer.calls) == 1
    unrelated = json.dumps({"albums": []})
    assert publish_track_references(unrelated, 3, namer) is unrelated and len(namer.calls) == 1


def test_a_track_store_that_cannot_answer_leaves_the_response_as_it_was():
    body = json.dumps({"tracks": [{"path": TRACK}]})

    def failing(_library_id, _paths):
        raise RuntimeError("pool timeout")

    assert publish_track_references(body, 7, failing) is body
