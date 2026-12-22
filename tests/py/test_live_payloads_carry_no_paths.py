"""OCR-01 and OTR-01: no live page or payload carries a library path where a cover or track is named.

The app runs in-process on an isolated, migrated Postgres library whose root lives under a
distinctive folder. Every surface that shows covers or tracks is fetched through the real
middleware stack, as the owner and as a listener, and each response is searched for the root.
The only allowed exceptions are the owner-only display fields named below, which reach only an
actor who may read paths; the list may only shrink.
"""

import asyncio
import json
from pathlib import Path
import re
from time import monotonic, sleep
from urllib.parse import unquote

import pytest
from PIL import Image

from music_app.services.cover_references import CoverReferenceStore
from music_app.services.track_references import TrackReferenceStore
from tests.e2e.support import isolatedPostgres
from tests.py.asgi_testing import create_test_asgi_app, run_asgi_request
from tests.py.test_cover_references_postgres import as_actor, connect, member
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (fixture)
from tests.py.test_playback_native_postgres import playback_inventory  # noqa: F401 (fixture)

# Owner-only display fields: a real location for an actor with `library.paths.read`, null for
# anyone else (cover_reference_boundary.GATED_FIELDS). This list may only shrink.
TRACK_PATH_FIELDS = frozenset({"display_path", "scan_current_path", "covers_current_folder"})
_BOOTSTRAP = re.compile(r"window\.__ALBUM_HAVEN_BOOTSTRAP_PAYLOAD__ = (\{.*?\});\n", re.S)


def leaks(value, root: str, field: str = "") -> list[str]:
    """Each `field: value` whose string, decoded, contains the library root."""
    if isinstance(value, dict):
        return [leak for key, item in value.items() for leak in leaks(item, root, str(key))]
    if isinstance(value, list):
        return [leak for item in value for leak in leaks(item, root, field)]
    if isinstance(value, str) and root in unquote(value).replace("\\\\", "\\") and field not in TRACK_PATH_FIELDS:
        return [f"{field}: {value[:160]}"]
    return []


def page_leaks(html: str, root: str) -> list[str]:
    match = _BOOTSTRAP.search(html)
    assert match, "the app page embeds its bootstrap payload"
    found = leaks(json.loads(match.group(1)), root)
    markup = html.replace(match.group(0), "")
    if root in unquote(markup).replace("&#x27;", "'"):
        found.append("page markup outside the bootstrap payload")
    return found


@pytest.fixture
def library_app(playback_inventory, tmp_path, monkeypatch):
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready
    from music_app.services.local_cover_inventory import LocalCoverInventoryRepository
    from music_app.services.state import request_library_hydration_for_state

    fixture = playback_inventory
    folder = Path(fixture.paths[0]).parent
    cover = folder / "cover.jpg"
    Image.new("RGB", (64, 64), (30, 120, 90)).save(cover, format="JPEG")
    Image.new("RGB", (64, 32), (90, 30, 120)).save(folder / "booklet.jpg", format="JPEG")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        album_key = connection.execute(
            "update library.local_albums set cover_path = %s where library_id = %s returning album_key",
            (str(cover), fixture.actor.current_library_id),
        ).fetchone()["album_key"]
    ensure_gallery_projection_ready(fixture.config, connect=isolatedPostgres._connect)
    asgi_app = create_test_asgi_app(tmp_path, monkeypatch)
    image_extensions = asgi_app.state.config["IMAGE_EXTENSIONS"]
    asgi_app.state.config.update(fixture.config)
    asgi_app.state.config["IMAGE_EXTENSIONS"] = image_extensions
    # The app's cover inventory read its database when the app was made, before the fixture's was set.
    asgi_app.state.local_cover_inventory.repository = LocalCoverInventoryRepository(asgi_app.state.config)
    asgi_app.state.cover_reference_store = CoverReferenceStore(fixture.config, connect=connect)
    asgi_app.state.track_reference_store = TrackReferenceStore(fixture.config, connect=connect)
    # Inventory routes answer "still loading" until the background hydration
    # owner publishes the library; every surface here is read once it has.
    deadline = monotonic() + 30
    while not request_library_hydration_for_state(asgi_app.state.library_state, asgi_app.state.config):
        assert monotonic() < deadline, asgi_app.state.library_state.get("last_error")
        sleep(0.05)
    # The app's background cover inventory, as its lifespan starts it, has listed the album's folder before
    # the test reads the Cover Look Up gallery from that index.
    inventory = asgi_app.state.local_cover_inventory
    inventory.start()
    try:
        deadline = monotonic() + 30
        while True:
            folder_root = inventory.repository.root_for_tracks(set(fixture.paths))
            listing = inventory.repository.get(folder_root) if folder_root else None
            if listing and listing.get("available") and listing.get("complete"):
                break
            assert monotonic() < deadline, "the cover inventory never listed the album folder"
            if folder_root:
                inventory.request(folder_root)
            else:
                inventory.request_context(set(fixture.paths))
            sleep(0.05)
        root = str(Path(fixture.roots[0]["path"]))
        assert "Music" in root
        fixture.album_key = album_key
        yield asgi_app, fixture, root
    finally:
        asyncio.run(inventory.stop())


def album_payload(fixture):
    return {"key": fixture.album_key, "name": "Repair Album", "album_artist": "Owner",
            "tracks": [{"path": path} for path in fixture.paths]}


SURFACES = (
    ("GET", "/", {}),
    ("GET", "/bootstrap-data", {}),
    ("GET", "/view-data", {"surface": "albums"}),
    ("GET", "/view-data", {"surface": "albums", "q": "Repair"}),
    ("GET", "/view-data", {"artist": "Owner"}),
    ("GET", "/home-data", {}),
    ("GET", "/utilities/problematic-files", {}),
    ("GET", "/utilities/loops", {}),
    ("GET", "/status", {}),
)


def display_fields(value) -> set[str]:
    """The owner-only display fields that carry a value anywhere in `value`."""
    if isinstance(value, dict):
        return {key for key, item in value.items() if key in TRACK_PATH_FIELDS and item} | {
            field for item in value.values() for field in display_fields(item)
        }
    if isinstance(value, list):
        return {field for item in value for field in display_fields(item)}
    return set()


@pytest.mark.parametrize("viewer", ["owner", "listener"])
def test_no_cover_surface_names_a_library_path(library_app, viewer):
    asgi_app, fixture, root = library_app
    actor = fixture.actor if viewer == "owner" else member(
        fixture, "app.shell.read", "app.bootstrap.read", "library.browse.read", "library.artwork.read",
        "library.media.read", "app.status.read",
    )
    as_actor(asgi_app, actor)
    found = {}
    for method, route, query in (*SURFACES, ("GET", "/album-details", {"album_key": fixture.album_key})):
        status, headers, body = run_asgi_request(asgi_app, method, route, query=query)
        if status in {401, 403} and viewer == "listener":
            continue
        assert status == 200, (route, query, status, body[:300])
        text = body.decode("utf-8")
        if headers.get("content-type", "").startswith("text/html"):
            found[route] = page_leaks(text, root)
            # Startup cards and their inline handlers read the name the page receives.
            assert "data-cover-path" not in text and "data-cover-ref=" in text, route
        else:
            found[f"{route}?{query}"] = leaks(json.loads(text), root)
            if viewer == "listener":
                # A listener gets no real location at all, not even in an owner-only field.
                assert display_fields(json.loads(text)) == set(), (route, query)
        assert "music_dir" not in text and "cover_path" not in text and "/cover?path=" not in text, route
    if viewer == "owner":
        status, _headers, body = run_asgi_request(
            asgi_app, "POST", "/utilities/cover-lookup/gallery", json_body={"album": album_payload(fixture)},
        )
        assert status == 200, body[:300]
        found["cover lookup gallery"] = leaks(json.loads(body), root)
        assert "candidate_cover_ref" in body.decode("utf-8")

    assert {surface: sorted({leak.split(":", 1)[0] for leak in paths}) for surface, paths in found.items() if paths} == {}


def test_a_reference_from_a_page_opens_the_cover_and_the_page_names_it_the_same_way_twice(library_app):
    asgi_app, fixture, _root = library_app
    as_actor(asgi_app, fixture.actor)

    pages = [run_asgi_request(asgi_app, "GET", "/bootstrap-data")[2].decode("utf-8") for _ in range(2)]
    references = [set(re.findall(r'"cover_ref":\s*"([A-Za-z0-9_-]{22})"', page)) for page in pages]

    assert references[0] and references[0] == references[1]
    reference = next(iter(references[0]))
    status, headers, _body = run_asgi_request(asgi_app, "GET", f"/cover/{reference}")
    assert status == 200 and headers["content-type"].startswith("image/")


def test_a_listener_names_tracks_by_reference_and_finds_the_album_by_one(library_app):
    asgi_app, fixture, root = library_app
    as_actor(asgi_app, member(fixture, "library.browse.read", "library.artwork.read", "library.media.read"))

    status, _headers, body = run_asgi_request(asgi_app, "GET", "/album-details", query={"album_key": fixture.album_key})
    assert status == 200, body[:300]
    tracks = json.loads(body)["album"]["tracks"]
    assert sorted(track["file_name"] for track in tracks) == ["first.flac", "second.flac"]
    for track in tracks:
        assert re.fullmatch(r"[A-Za-z0-9_-]{22}", track["path"]) and track["track_id"] == track["path"]
        assert track["file_format"] == "flac" and track["folder_id"] == tracks[0]["folder_id"]
        assert "display_path" not in track or track["display_path"] is None
    # The player finds the album by the reference it holds, as a query either route reads.
    for query in ({"track": tracks[0]["path"]}, {"track_path": tracks[0]["path"]}):
        status, _headers, body = run_asgi_request(asgi_app, "GET", "/album-details", query=query)
        assert status == 200 and root not in body.decode("utf-8"), (query, status, body[:300])


def test_a_changed_folder_is_read_again_while_an_open_lookup_keeps_asking(library_app):
    """Q72: background folder reads wait until nobody has used the app for 5 seconds. An open lookup asks more often
    than that, so its question must not count as use, or the change it waits for would never be read."""
    asgi_app, fixture, root = library_app
    as_actor(asgi_app, fixture.actor)

    def post(route, album):
        status, _headers, body = run_asgi_request(asgi_app, "POST", route, json_body={"album": album})
        assert status == 200, body[:300]
        assert leaks(json.loads(body), root) == []
        return json.loads(body)

    gallery = post("/utilities/cover-lookup/gallery", album_payload(fixture))
    tracks = {"tracks": [{"path": track["path"]} for track in gallery["album"]["tracks"]]}
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{22}", track["path"]) for track in tracks["tracks"])
    ask = lambda: post("/utilities/cover-lookup/gallery/listing-version", tracks)
    assert ask() == {"version": gallery["local_listing_version"]}, "the answer is the version and nothing else"

    added = Path(fixture.paths[0]).parent / "added.jpg"
    Image.new("RGB", (64, 64), (200, 10, 10)).save(added, format="JPEG")
    asgi_app.state.local_cover_inventory.invalidate_paths([str(added)])  # as the folder watcher does
    deadline = monotonic() + 20
    while (version := ask()["version"]) == gallery["local_listing_version"]:
        assert monotonic() < deadline, "the changed folder was never read while the lookup kept asking"
        sleep(0.2)

    again = post("/utilities/cover-lookup/gallery", album_payload(fixture))
    assert again["local_listing_version"] == version
    assert len(again["local_covers"]) == len(gallery["local_covers"]) + 1
