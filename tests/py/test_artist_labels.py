"""``artist_labels``: a response's artists carry their Latin forms and split qualifiers, read by artist key."""
import logging
import sys

import pytest

from music_app.routes import client_layout_asgi, web_asgi
from music_app.services import artist_labels
from music_app.services.artist_labels import attach_artist_labels

CONFIG = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}


class Connection:
    def __init__(self, artists=(), groups=()):
        self.artists, self.groups, self.queries = artists, groups, []

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=None):
        self.queries.append((" ".join(sql.split()), params))
        rows = self.groups if "split_album_groups" in sql else self.artists
        return type("Rows", (), {"fetchall": lambda _self: list(rows)})()


def matched(key, canonical, countries=None, aliases=()):
    return {"artist_key": key, "canonical_name": canonical, "sort_name": canonical, "aliases": list(aliases),
            "countries": countries}


def attach(payload, connection):
    return attach_artist_labels(CONFIG, payload, connect=lambda _url: connection)


def never_connect(_url):
    raise AssertionError("a response with nothing to label reads nothing")


@pytest.mark.parametrize("payload", [
    {"artists_sidebar": [{"artist": "Avlen", "artist_display": "Avlen"}, {"artist": "Тихая гавань"}],
     "artist_groups": [{"artist": "Ångström Łódź", "albums": [{"name": "夜の歌", "album_artist": "Ångström Łódź"}]}]},
    # Track artists carry no label.
    {"album": {"album_artist": "Avlen", "tracks": [{"artist": "星門"}]}, "non_album_tracks": [{"artist": "星門"}]},
    {"artists": [], "artist_count": 0},
])
def test_a_response_whose_artists_are_latin_or_cyrillic_reads_nothing_more(payload):
    before = repr(payload)
    assert repr(attach_artist_labels(CONFIG, payload, connect=never_connect)) == before


def test_the_names_of_a_long_answer_are_collected_without_a_call_for_each_of_its_values():
    """A gallery answer names thousands of artists in rows of plain values. Asking each value whether it is a
    mapping took longer than encoding the whole answer."""
    rows = [{"artist": f" Artist {number} ", "key": f"artist {number}", "count": number, "country": None,
             "genres": ["Rock", "Pop"], "family": {"group_label": f"Family {number}", "size": 2.5}}
            for number in range(1000)]
    rows.append({"artist": "Tag", "tag_differs": True, "canonical_name": "Shown", "tracks": [{"artist": "Guest"}]})
    calls = []
    sys.setprofile(lambda frame, event, _arg: calls.append(frame.f_code.co_name) if event == "call" else None)
    try:
        names = artist_labels._artist_names({"artists_sidebar": rows, "selected_artist": ""})
    finally:
        sys.setprofile(None)
    assert names == {f"{kind} {number}" for kind in ("Artist", "Family") for number in range(1000)} | {"Tag", "Shown"}
    assert len(calls) < 10, f"{len(calls)} calls for {len(rows)} rows"


def test_only_the_named_original_script_artists_are_read_and_an_unmatched_one_answers_empty():
    connection = Connection([matched("早見 航", "Jon Hayami", "JP"), matched("唐朝", "Tang Dynasty", "CN")])
    payload = attach({
        "artists_sidebar": [{"artist": "早見 航"}, {"artist": "Avlen"}],
        "artist_groups": [{"artist": "唐朝", "albums": [{"album_artist": "唐朝", "display_artist": "아이유"}]}],
    }, connection)
    assert payload["artist_labels"] == {
        "names": {"早見 航": "Jon Hayami", "唐朝": "Tang Dynasty", "아이유": ""},
        "languages": {"早見 航": "jpn", "唐朝": "zho"}}
    [(sql, params)] = connection.queries
    assert params == {"artist_keys": sorted(["早見 航", "唐朝", "아이유"])}
    assert "artists.artist_key = any(%(artist_keys)s::text[])" in sql
    assert "integration.musicbrainz_artist_countries" in sql


def test_the_shown_musicbrainz_name_is_labelled_only_when_it_replaces_the_tag():
    connection = Connection([matched("星門", "Seimon", "JP")])
    shown = attach({"artist_groups": [{"artist": "Star Gate", "artist_musicbrainz": {
        "canonical_name": "星門", "credited_as": "Star Gate"}}]}, connection)
    assert shown["artist_labels"]["names"] == {"星門": "Seimon"}
    attach_artist_labels(CONFIG, {"artist_groups": [{"artist": "Seimon", "artist_musicbrainz": {
        "canonical_name": "星門"}}]}, connect=never_connect)


def test_split_groups_are_read_for_their_own_name_and_another_name_in_parentheses_answers_empty():
    connection = Connection(groups=[
        {"artist_name": "Avelok", "group_label": "Avelok (Poland)"},
        {"artist_name": "Avelok", "group_label": "Avelok (Spain)"},
        {"artist_name": "Alder Keeper", "group_label": "Alder Keeper (US band, 1964-1975)"}])
    payload = attach({"artists_sidebar": [
        {"artist": "Avelok (Poland)"}, {"artist": "Foo (Live)"}, {"artist": "Alder Keeper (US band, 1964-1975)"},
        {"artist": "Avelok"}]}, connection)
    assert payload["artist_labels"] == {"split_artists": {
        "Avelok (Poland)": "Poland", "Foo (Live)": "", "Alder Keeper (US band, 1964-1975)": "US band, 1964-1975"}}
    [(sql, params)] = connection.queries
    assert params == {"artist_keys": ["alder keeper", "avelok", "foo"]}
    assert "split_match.state = 'per_album'" in sql
    assert "named.artist_key = any(%(artist_keys)s::text[])" in sql
    assert "library.local_album_artist_groups" not in sql, "never the whole split view"


def test_an_original_script_split_name_carries_both_labels():
    connection = Connection([matched("星門", "Seimon", "JP")], [{"artist_name": "星門", "group_label": "星門 (Japan)"}])
    labels = attach({"album": {"album_artist": "星門", "musicbrainz_artist": {"group_label": "星門 (Japan)"}}},
                    connection)["artist_labels"]
    assert labels["names"]["星門"] == "Seimon"
    assert labels["split_artists"] == {"星門 (Japan)": "Japan"}


def test_a_failed_read_leaves_the_response_as_it_was_and_logs_no_traceback(caplog):
    def broken(_url):
        raise RuntimeError("database unavailable")

    payload = {"artists": [{"artist": "星門"}]}
    with caplog.at_level(logging.WARNING):
        assert attach_artist_labels(CONFIG, payload, connect=broken) == {"artists": [{"artist": "星門"}]}
    [record] = caplog.records
    assert record.exc_info is None and "database unavailable" not in record.getMessage()


def test_the_page_itself_carries_the_labels_of_its_first_rows(monkeypatch):
    """The kept offline page and its first draw show them: they are in the page's own initial view."""
    monkeypatch.setattr(web_asgi, "library_browse_postgres_is_effective", lambda _config: True)
    monkeypatch.setattr(web_asgi, "_request_targets_root_albums_surface", lambda *_args: True)
    monkeypatch.setattr(web_asgi, "_build_postgres_root_startup_view", lambda **_kwargs: (
        {"artists_sidebar": [{"artist": "星門", "count": 1}], "artist_count": 1, "album_count": 1}, None, 1.0))
    monkeypatch.setattr(artist_labels, "gallery_addition_connection",
                        lambda _url: Connection([matched("星門", "Seimon", "JP")]))
    payload, _elapsed, _preview = web_asgi._build_bootstrap_payload(
        query_args=web_asgi.QueryParams(""), config=CONFIG, logger=logging.getLogger(__name__), library_state={},
        query_raw="", selected_artist="", refreshed=False, request_started_epoch_ms=0)
    assert payload["initial_view"]["artist_labels"]["names"] == {"星門": "Seimon"}


@pytest.mark.parametrize("module, function", [
    ("api_read_asgi_routes", "_view_data_response"), ("api_read_asgi_routes", "library_artist_tree"),
    ("api_read_asgi_routes", "_album_details_response"), ("api_read_asgi_routes", "_build_home_data_payload"),
    ("client_layout_asgi", "recent_albums"), ("web_asgi", "_build_bootstrap_payload"),
])
def test_every_response_that_names_gallery_artists_uses_the_one_helper(module, function):
    import importlib

    code = getattr(importlib.import_module(f"music_app.routes.{module}"), function).__code__
    assert "attach_artist_labels" in code.co_names


def test_the_recent_albums_answer_carries_the_labels(monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace

    actor = SimpleNamespace(account_id=1)
    repository = SimpleNamespace(load=lambda **_kwargs: [{"album_artist": "星門"}])
    monkeypatch.setattr(client_layout_asgi, "_library_scope", lambda *_args: 1)
    monkeypatch.setattr(client_layout_asgi, "_policy_config", lambda _request: CONFIG)
    monkeypatch.setattr(client_layout_asgi, "allowed_actions_for_request",
                        lambda *_args: SimpleNamespace(as_payload=lambda: {}))
    monkeypatch.setattr(artist_labels, "gallery_addition_connection",
                        lambda _url: Connection([matched("星門", "Seimon", "JP")]))
    request = SimpleNamespace(state=SimpleNamespace(current_actor=actor),
                              app=SimpleNamespace(state=SimpleNamespace(recent_albums_repository=repository)))
    body = json.loads(asyncio.run(client_layout_asgi.recent_albums(request)).body)
    assert body["artist_labels"]["names"] == {"星門": "Seimon"}
