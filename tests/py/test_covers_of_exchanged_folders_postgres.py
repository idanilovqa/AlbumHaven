"""A cover action reaches only the album the user chose it for, also when that album's folder was exchanged with
another album's on disk. Otherwise the other album gets the cover, or loses an image file for good.

The real app and its routes, tagged MP3 files and images, a throwaway database. The library learns of the exchange
before the user acts, or not at all.
"""
from __future__ import annotations

import base64
import io
from pathlib import Path

import pytest

from tests.py.asgi_testing import decode_json, run_asgi_request
from tests.py.test_edits_always_save_rows_postgres import (  # noqa: F401 (live fixture)
    ALBUM, _rows, edit_route,
)
from tests.py.test_queued_tag_save_of_renamed_songs_postgres import _exchange, _publish

OTHER_ALBUM = "Other Album"


def _jpeg(color, size=600):
    from PIL import Image

    data = io.BytesIO()
    Image.new("RGB", (size, size), color).save(data, "JPEG")
    return data.getvalue()


def _album(route, title):
    [row] = _rows(route.setup_url, """
        select id, album_key, cover_path, metadata ->> 'cover_selection_origin' as chosen_by,
               metadata ->> 'cover_revision' as cover_revision
        from library.local_albums where title = %s""", (title,))
    return row


def _shown(route, title):
    """The album as an open page holds it."""
    row = _album(route, title)
    status, _headers, body = run_asgi_request(route.app, "GET", f"/album-details?album_id={row['id']}")
    answer = decode_json(body)
    assert status == 200, answer
    tracks = (answer.get("album") or answer)["tracks"]
    assert tracks and all(track.get("path") for track in tracks), answer
    return {"album_id": row["id"], "key": row["album_key"], "name": title, "tracks": tracks}


@pytest.fixture
def albums(edit_route):  # noqa: F811
    """Two albums, each in its own folder with a cover and one more image, and the page of the first."""
    from music_app.services.metadata import apply_text_repairs_to_file

    first = Path(next(iter(edit_route.entries))).parent
    second = first.with_name(OTHER_ALBUM)
    second.mkdir()
    for path in sorted(first.glob("*.mp3")):
        copy = second / path.name
        copy.write_bytes(path.read_bytes())
        apply_text_repairs_to_file(copy, {"album": OTHER_ALBUM})
    for folder, colors in ((first, ("red", "orange")), (second, ("blue", "green"))):
        for name, color in zip(("cover.jpg", "back.jpg"), colors):
            (folder / name).write_bytes(_jpeg(color))
    _publish(edit_route, *sorted(first.glob("*.mp3")), *sorted(second.glob("*.mp3")))
    return edit_route, first, second, _shown(edit_route, ALBUM)


ACTIONS = {
    "delete": lambda folder: ("local-delete", {"source_path": str(folder / "back.jpg")}),
    "delete-the-cover": lambda folder: ("local-delete", {"source_path": str(folder / "cover.jpg")}),
    "choose": lambda folder: ("local-select", {"source_path": str(folder / "back.jpg")}),
    "paste": lambda _folder: ("pasted-image-save", {
        "data_url": "data:image/jpeg;base64," + base64.b64encode(_jpeg("purple", 700)).decode()}),
}


def _act(route, album, action, folder):
    name, fields = ACTIONS[action](folder)
    status, _headers, body = run_asgi_request(
        route.app, "POST", f"/utilities/cover-lookup/{name}", json_body={"album": album, **fields})
    return status, decode_json(body)


def _images(folder):
    return {path.name: path.read_bytes() for path in folder.glob("*.jpg")}


@pytest.mark.parametrize("known", (True, False), ids=("exchange-known-to-the-library", "exchange-unseen"))
@pytest.mark.parametrize("action", ACTIONS)
def test_live_a_cover_action_never_reaches_the_album_that_took_the_folder(albums, action, known):
    route, first, second, page = albums
    _exchange(first, second)
    if known:
        _publish(route, *sorted(first.glob("*.mp3")), *sorted(second.glob("*.mp3")))
    images, other = {folder: _images(folder) for folder in (first, second)}, _album(route, OTHER_ALBUM)

    status, answer = _act(route, page, action, first)

    lost = {f"{folder.name}/{name}" for folder, before in images.items() for name, data in before.items()
            if _images(folder).get(name) != data}
    added = {f"{folder.name}/{name}" for folder, before in images.items() for name in _images(folder).keys() - before}
    assert not lost and not added, f"{action} changed the other album's folder: lost {lost}, added {added}"
    assert _album(route, OTHER_ALBUM) == other, f"{action} changed the other album's cover"
    assert status == 409 and answer.get("ok") is False, (status, answer)


@pytest.mark.parametrize("action", ACTIONS)
def test_live_a_cover_action_in_the_albums_own_folder_still_works(albums, action):
    route, first, _second, page = albums
    status, answer = _act(route, page, action, first)
    assert status == 200 and answer.get("ok") is True, (status, answer)
