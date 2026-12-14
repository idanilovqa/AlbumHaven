"""Album Details answers a conditional request for an album it already sent with a bodiless 304 (owner, 2026-12-11).

The page keeps the albums it opened last in memory and opens them again at once; it then asks /album-details once
with the ETag of the copy it shows. The ETag names that album's own answer (its payload, read per key from the
indexed projection), so a change to another album leaves it unchanged and a change to the album itself replaces it.
"""
from __future__ import annotations

from tests.py.test_album_details_stored_duplicates_postgres import _album_key
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation,
    watcher_repair_inventory,
)


def _tracks(fixture, folder: str, album: str) -> list[dict[str, object]]:
    entries = []
    for number in (1, 2):
        entry = fixture.entry(f"Owner/{folder}/{number:02d}.flac", album=album)
        entry.update(track_number=number, title=f"{album} Song {number}")
        entries.append(entry)
    return entries


def _retitle(fixture, entry, title: str) -> None:
    fixture.adapter.persist_structural_tag_edit(
        changed_paths={entry["path"]}, previous_file_entries={entry["path"]: dict(entry)},
        updated_file_entries={entry["path"]: {**entry, "title": title}},
        changed_field_names={"title"}, rebuild_relation_projection=True,
    )
    entry["title"] = title
    _finish_live_reconciliation(fixture.config)


def test_live_album_details_answers_304_until_the_album_itself_changes(watcher_repair_inventory, tmp_path, monkeypatch):
    import config as app_config

    from tests.py.asgi_testing import create_test_asgi_app, decode_json, run_asgi_request

    fixture = watcher_repair_inventory
    opened = _tracks(fixture, "Opened", "Opened Album")
    other = _tracks(fixture, "Other", "Other Album")
    fixture.seed(*opened, *other)
    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    app = create_test_asgi_app(tmp_path / "album-details-app", monkeypatch)
    app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = fixture.runtime_url
    album_key = _album_key(fixture, opened[0])

    def request(etag: str = "") -> tuple[int, dict[str, str], bytes]:
        headers = {"If-None-Match": etag} if etag else {}
        return run_asgi_request(app, "GET", "/album-details", query={"album_key": album_key}, headers=headers)

    status, headers, body = request()
    assert status == 200, body
    etag = headers.get("etag", "")
    assert etag.startswith('"') and etag.endswith('"') and len(etag) > 2
    assert headers.get("cache-control") == "private, no-store"
    assert [track["title"] for track in decode_json(body)["album"]["tracks"]] == ["Opened Album Song 1", "Opened Album Song 2"]

    # The same album again: the same answer, so the same ETag.
    status, headers, body = request()
    assert (status, headers.get("etag")) == (200, etag)

    # Asked with the ETag of the copy the page shows: no body.
    status, headers, body = request(etag)
    assert (status, body) == (304, b"")
    assert headers.get("etag") == etag
    assert headers.get("cache-control") == "private, no-store"
    # A weak validator or a list naming it matches too.
    assert request(f'"other", W/{etag}')[0] == 304
    assert request('"another-answer"')[0] == 200

    # Another album's save leaves this album's answer as it was.
    _retitle(fixture, other[0], "Other Album Renamed Song")
    status, _headers, body = request(etag)
    assert (status, body) == (304, b"")

    # Its own save replaces it: the full answer with the new value and a new ETag.
    _retitle(fixture, opened[0], "Opened Album Renamed Song")
    status, headers, body = request(etag)
    assert status == 200, body
    assert headers.get("etag") not in ("", etag)
    assert [track["title"] for track in decode_json(body)["album"]["tracks"]] == [
        "Opened Album Renamed Song", "Opened Album Song 2"]
    assert request(headers["etag"])[0] == 304


def test_album_details_not_found_ignores_a_validator(watcher_repair_inventory, tmp_path, monkeypatch):
    import config as app_config

    from tests.py.asgi_testing import create_test_asgi_app, run_asgi_request

    fixture = watcher_repair_inventory
    fixture.seed(*_tracks(fixture, "Kept", "Kept Album"))
    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", fixture.runtime_url)
    app = create_test_asgi_app(tmp_path / "album-details-app", monkeypatch)
    app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = fixture.runtime_url

    status, headers, _body = run_asgi_request(
        app, "GET", "/album-details", query={"album_key": "no such album"}, headers={"If-None-Match": "*"})
    assert status == 404
    assert "etag" not in headers
