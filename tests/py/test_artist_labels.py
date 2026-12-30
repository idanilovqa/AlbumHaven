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
        names, shown_for = artist_labels._artist_names({"artists_sidebar": rows, "selected_artist": ""})
    finally:
        sys.setprofile(None)
    assert names == {f"{kind} {number}" for kind in ("Artist", "Family") for number in range(1000)} | {"Tag", "Shown"}
    assert shown_for == []
    assert len(calls) < 10, f"{len(calls)} calls for {len(rows)} rows"


def test_of_a_track_row_only_the_credit_line_is_looked_at():
    """Album Details names an album's songs in rows of some forty values each, twice: none but the galleries its
    credit line opens is an artist's name."""
    walked = []

    class Row(dict):
        def items(self):
            walked.append(self)
            return super().items()

    rows = [Row(title=f"Song {number}", track_stats=Row(scrobble_count=0), playback_state=Row(status_label=""),
                secondary_credit=[{"name": "guest", "join": " / ", "artist": "星門"}, {"name": "Other", "join": "",
                                                                                      "artist": None}])
            for number in range(150)]
    rows.append(Row(title="Alone", secondary_credit=None))
    names, shown_for = artist_labels._artist_names(
        {"album": {"album_artist": "Avlen", "track_rows": rows, "gallery_list_block": {"track_rows": list(rows)}}})
    assert (names, shown_for, walked) == ({"Avlen", "星門"}, [], [])


def test_only_the_named_original_script_artists_are_read_and_an_unmatched_one_answers_empty():
    connection = Connection([matched("早見 航", "Jon Hayami", "JP"), matched("唐朝", "Tang Dynasty", "CN")])
    payload = attach({
        "artists_sidebar": [{"artist": "早見 航"}, {"artist": "Avlen"}],
        "artist_groups": [{"artist": "唐朝", "albums": [{"album_artist": "唐朝", "display_artist": "아이유"}]}],
    }, connection)
    assert payload["artist_labels"] == {
        "names": {"早見 航": "Jon Hayami", "唐朝": "Tang Dynasty", "아이유": ""},
        "languages": {"早見 航": "jpn", "唐朝": "zho"}}
    [(sql, params), (_by_tag, tag_params)] = connection.queries
    assert params == {"artist_keys": sorted(["早見 航", "唐朝", "아이유"])}
    assert tag_params == {"artist_keys": ["唐朝"]}, "the shown name without a label is looked for by its album's tag"
    assert "artists.artist_key = any(%(artist_keys)s::text[])" in sql
    assert "integration.musicbrainz_artist_countries" in sql


def test_the_shown_musicbrainz_name_is_labelled_only_when_it_replaces_the_tag():
    connection = Connection([matched("星門", "Seimon", "JP")])
    shown = attach({"artist_groups": [{"artist": "Star Gate", "artist_musicbrainz": {
        "canonical_name": "星門", "credited_as": "Star Gate"}}]}, connection)
    assert shown["artist_labels"]["names"] == {"星門": "Seimon"}
    attach_artist_labels(CONFIG, {"artist_groups": [{"artist": "Seimon", "artist_musicbrainz": {
        "canonical_name": "星門"}}]}, connect=never_connect)


class ShownConnection(Connection):
    """No artist of the library has the shown name; the albums' MusicBrainz artist is read by its id."""

    def execute(self, sql, params=None):
        result = super().execute(sql, params)
        if "artist_mbids" not in (params or {}):
            result.fetchall = lambda: []
        return result


SEIMON = "00000000-0000-4000-8000-0000000000b1"


def shown_album(tag, shown="星門", **identity):
    return {"key": tag, "name": "Lantern", "album_artist": tag, "display_artist": shown,
            **(identity or {"album_artist_mbid": SEIMON})}


def seimon(**names):
    return {**matched(None, "星門", "JP", [{"name": "Seimon", "locale": "en", "primary": True, "kind": "Artist name"},
                                          {"name": "Star Gate", "primary": False, "kind": "Artist name"},
                                          {"name": "Saymon", "primary": False, "kind": "Search hint"}]),
            "artist_mbid": SEIMON, "sort_name": "Seimon", **names}


@pytest.mark.parametrize("tag, latin", [
    ("Seimon", "Seimon"), ("Seimōn", "Seimōn"), ("Star Gate", "Star Gate"),
    # A name MusicBrainz does not know the artist by, a search hint and a Cyrillic one give way to its own Latin name.
    ("Star Gates", "Seimon"), ("Saymon", "Seimon"), ("Сеймон", "Seimon"), ("Ø", "Seimon"),
])
def test_a_corrected_name_shows_the_tag_it_replaces_where_that_is_its_latin_form(tag, latin):
    connection = ShownConnection([seimon()])
    labels = attach({"albums": [shown_album(tag)]}, connection)["artist_labels"]
    assert labels == {"names": {"星門": latin}, "languages": {"星門": "jpn"}}
    [_by_name, (sql, params)] = connection.queries
    assert params == {"artist_mbids": [SEIMON]} and "remote.mbid = any(%(artist_mbids)s::uuid[])" in sql


def test_album_details_names_its_musicbrainz_artist_and_a_thousand_albums_cost_one_more_read():
    details = {"album": shown_album("Seimon", musicbrainz_artist={"artist_mbid": SEIMON})}
    assert attach(details, ShownConnection([seimon()]))["artist_labels"]["names"] == {"星門": "Seimon"}
    # An album without a decision of its own is its tag's artist.
    connection = Connection([seimon(artist_key="star gate")])
    details = {"album": shown_album("Star Gate", musicbrainz_artist=None)}
    assert attach(details, connection)["artist_labels"]["names"] == {"星門": "Star Gate"}
    assert [params for _sql, params in connection.queries] == [{"artist_keys": ["星門"]}, {"artist_keys": ["star gate"]}]
    connection = ShownConnection([seimon()])
    attach({"albums": [shown_album("Star Gate"), *(shown_album("Seimon") for _ in range(999))]}, connection)
    assert len(connection.queries) == 2


def test_a_name_the_albums_artist_does_not_have_and_one_the_library_labels_stay_as_they_are():
    joint = attach({"albums": [shown_album("Seimon", "星門 & 早見 航")]}, ShownConnection([seimon()]))
    assert joint["artist_labels"]["names"] == {"星門 & 早見 航": ""}
    connection = Connection([matched("星門", "Seimon", "JP")])
    assert attach({"albums": [shown_album("Star Gate")]}, connection)["artist_labels"]["names"] == {"星門": "Seimon"}
    assert len(connection.queries) == 1, "a name the library labels needs no second read"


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
