"""The runs the server's owner can approve: how much waits, about what it costs and the least a limit must be."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from music_app.services.album_given_page import PAGE_COST_LIMIT_USD
from music_app.services.album_page_match import TRACK_LIMIT
from music_app.services.album_research_keys import KEY_ORDER_SETTING, KEY_SETTINGS, MODEL_SETTINGS
from music_app.services.album_research_questions import (
    RESEARCH_MODELS, SECOND_OPINION_MODELS, TAG_BATCH, album_request, further_look, genre_request, given_page_request, page_text_request, pasted_text_request, tag_request)
from music_app.services.album_research_runs import KINDS, least_limit_usd, payable_groups, run_items, run_plans

CLAUDE, OPENAI = {"ALBUM_HAVEN_CLAUDE_API_KEY_1": "x"}, {KEY_SETTINGS["openai:1"]: "y"}
SETTINGS = {"albums_waiting": 26, "tags_waiting": 400, "open_after": {"1": 4, "2": 10}, "second_search": True, "genres": True, "genres_waiting": 31,
            "unmatched": True, "doubtful_matches": False, "extra_tracks": True,
            "groups": {"unmatched": {"again": 7}, "doubtful_matches": {"again": 5}, "extra_tracks": {"again": 0}, "genres": {"again": 3}}}


class Ledger:
    def average_costs(self, _tasks):
        return {"album_search": Decimal("0.1"), "second_opinion": Decimal("0.3")}


def test_each_run_shows_how_many_wait_what_one_costs_and_the_least_limit():
    albums, _new, deep, last, *again, tags, genres, genres_again = run_plans(SETTINGS, Ledger(), CLAUDE)
    assert (genres["kind"], genres["waiting"], genres["low_usd"], genres["measured"]) == ("genres", 31, 0.06, False)
    assert 0 < genres["least_limit_usd"] <= albums["least_limit_usd"], "one short question"
    assert [plan["waiting"] for plan in run_plans({**SETTINGS, "genres": False}, Ledger(), CLAUDE)[-2:]] == [0, 0], "nothing to approve while the switch is off"
    assert [(plan["kind"], plan["waiting"]) for plan in (*again, genres_again)] == [
        ("again_unmatched", 7), ("again_doubtful_matches", 0), ("again_extra_tracks", 0), ("again_genres", 3)]
    assert all((plan["low_usd"], plan["high_usd"], plan["least_limit_usd"]) == (albums["low_usd"], albums["high_usd"], albums["least_limit_usd"]) for plan in again), "the same questions"
    assert genres_again["low_usd"] == genres["low_usd"]

    assert (albums["kind"], albums["waiting"], albums["low_usd"], albums["high_usd"], albums["measured"]) == ("albums", 26, 0.1, 0.4, True)
    assert (deep["waiting"], deep["measured"]) == (10, False) and deep["least_limit_usd"] > albums["least_limit_usd"] > 0
    assert (last["waiting"], last["least_limit_usd"]) == (0, None), "that round asks another provider, which has no key"
    assert tags["waiting"] == 400
    guessed = [run_plans({**SETTINGS, "second_search": again}, SimpleNamespace(average_costs=lambda _tasks: {}), CLAUDE)[0]["high_usd"]
               for again in (True, False)]
    assert guessed == [0.5, 0.2], "a decision without a search costs less than another search"
    measured = run_plans({**SETTINGS, "second_search": False}, Ledger(), CLAUDE)[0]
    assert (measured["high_usd"], measured["measured"]) == (0.15, False), "what a second search cost says nothing of it"


def test_no_question_can_cost_more_than_the_least_limit():
    album = {"title": "Amber Cedar" * 20, "tracks": [{"title": "A long title " * 5, "duration_seconds": 200, "disc_number": 1,
                                                      "track_number": number} for number in range(1, TRACK_LIMIT + 1)]}
    first = album_request(album, links=["https://a.example/" + "x" * 200] * 10, sites=["a.example"] * 20)

    for config, provider in ((CLAUDE, "claude"), (OPENAI, "openai"), ({**CLAUDE, **OPENAI}, "claude")):  # Of two the first is asked.
        assert first.highest_cost(RESEARCH_MODELS[provider]) <= least_limit_usd("albums", config)
    deep = further_look(first, 3, {"reason": "r" * 1000, "check_note": "n" * 500, "tried": [], "searched": []})
    assert deep.highest_cost(SECOND_OPINION_MODELS["claude"]) <= least_limit_usd("deep_search", CLAUDE)
    tags = tag_request(["zz grooveish"] * TAG_BATCH)
    assert tags.highest_cost(tags.models["claude"]) <= least_limit_usd("tags", CLAUDE)
    genres = genre_request({"artist": "Amberline " * 20, "title": "Amber Cedar " * 20, "year": 1993, "genres": ["folk rock"] * 3, "countries": ["SE"],
                            "lacks_genre": ["album", "artist"]})
    assert genres.highest_cost(genres.models["claude"]) <= least_limit_usd("genres", CLAUDE)
    dearer = {**CLAUDE, MODEL_SETTINGS["claude"] + "ALBUM_SEARCH": "a-model-without-a-price"}
    assert least_limit_usd("albums", dearer) > least_limit_usd("albums", CLAUDE), "the model in the settings is the one paid for"


@pytest.mark.parametrize("kind, most", [("albums", 3), ("again_unmatched", 3), ("tags", 2), ("genres", 1), ("deep_search", 9)])
def test_a_run_may_be_approved_with_a_limit_that_pays_for_one_question(kind, most):
    assert least_limit_usd(kind, {**CLAUDE, **OPENAI}) <= most


def test_a_question_about_an_ordinary_album_holds_a_few_times_what_one_costs():
    album = {"title": "Amber Cedar", "artist": "Amberline", "tracks": [
        {"title": f"Song {number}", "duration_seconds": 200, "disc_number": 1, "track_number": number} for number in range(1, 13)]}
    assert Decimal("0.4") < album_request(album, links=[], sites=()).highest_cost(RESEARCH_MODELS["claude"]) < Decimal("1.5")
    largest = {**album, "tracks": album["tracks"][:1] * TRACK_LIMIT}
    for request in (given_page_request("https://a.example/1", largest), page_text_request("https://a.example/1", "\u0436" * 60_000, largest),
                    pasted_text_request("https://a.example/1", "\u0436" * 60_000, largest)):
        assert request.highest_cost(RESEARCH_MODELS["claude"]) <= PAGE_COST_LIMIT_USD


def test_a_key_left_out_of_the_tasks_order_neither_pays_nor_sets_the_least_limit():
    both = {**CLAUDE, **OPENAI, **{KEY_ORDER_SETTING + task: "claude:1" for task in ("ALBUM_SEARCH", "SECOND_OPINION")}}
    assert least_limit_usd("albums", both) == least_limit_usd("albums", CLAUDE)
    assert least_limit_usd("albums", {**CLAUDE, KEY_ORDER_SETTING + "ALBUM_SEARCH": "openai:1"}) is None


def test_only_the_run_for_new_albums_begins_without_albums():
    class Repository:
        add_waiting = lambda self, group=None: (f"waiting {group}" if group else "waiting", {})  # noqa: E731
        add_again = lambda self, group: (f"again {group}", {})  # noqa: E731
        add_genres_again = lambda self: ("genres again", {})  # noqa: E731
        add_tags = lambda self: ("tags", {})  # noqa: E731
        add_genres = lambda self: ("genres", {})  # noqa: E731
        add_open = lambda self, after: (f"open after {after}", {})  # noqa: E731

    assert {kind: [sql for sql, _params in run_items(kind, Repository())] for kind in KINDS} == {
        "albums": ["waiting"], "new_albums": [], "deep_search": ["open after 2"], "independent_look": ["open after 3"], "tags": ["tags"], "genres": ["genres"],
        "again_unmatched": ["again unmatched"], "again_doubtful_matches": ["again doubtful_matches"], "again_extra_tracks": ["again extra_tracks"],
        "again_genres": ["genres again"]}
    assert run_items("albums", Repository(), "extra_tracks") == (("waiting extra_tracks", {}),)


def test_a_switch_whose_question_no_key_can_pay_for_gets_no_first_run():
    assert payable_groups({}) == [] and payable_groups(CLAUDE) == ["unmatched", "doubtful_matches", "extra_tracks", "genres"]
    assert payable_groups({**CLAUDE, KEY_ORDER_SETTING + "GENRE_FILL": "openai:1"}) == ["unmatched", "doubtful_matches", "extra_tracks"]


def test_nothing_starts_by_itself_unless_the_server_setting_says_so():
    from datetime import datetime, timedelta, timezone

    from music_app.services.ai_first_runs import FirstRuns, on_switch
    from music_app.services.ai_runs import AUTOMATIC_KEY, AiRuns

    def connect(_url):
        raise AssertionError("no database is even asked")
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    scope = {"payable": ["unmatched", "genres"], "account_id": 7, "now": now}
    for config in ({}, {AUTOMATIC_KEY: False}, {AUTOMATIC_KEY: "1"}):
        assert on_switch("enabled", True, config, **scope) == [] == on_switch("genres", True, config, **scope)
        assert FirstRuns(config, connect=connect).start_now("unmatched", account_id=7, now=now) is False
        assert AiRuns(config, connect=connect).start("new_albums", item_limit=5, cost_limit_usd=Decimal(20), account_id=7) is None
    ((_sql, params),) = on_switch("enabled", True, {AUTOMATIC_KEY: True}, **scope)
    assert params == {"groups": ["unmatched", "genres"], "account_id": 7, "now": now, "starts_at": now + timedelta(hours=1)}
    # Turning off always takes back what was scheduled and ends what runs, whatever the setting is now.
    assert [params for _sql, params in on_switch("genres", False, {}, **scope)] == [{"groups": ["genres"]}, {"kinds": ["first_genres", "genres", "again_genres"]}]


def test_a_write_that_loses_a_deadlock_is_made_once_more_and_no_more():
    from psycopg.errors import DeadlockDetected

    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository

    class Connection:
        tries, lost = 0, 1

        def __enter__(self):
            return self

        def __exit__(self, *_error):
            return False

        transaction = __enter__

        def execute(self, _sql, _params):
            Connection.tries += 1
            if Connection.tries <= Connection.lost:
                raise DeadlockDetected()

    repository = AlbumResearchPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=lambda _url: Connection())
    repository.retire_open_answer({"library_id": 1, "album_key": "ak"})
    assert Connection.tries == 2
    Connection.tries, Connection.lost = 0, 9
    with pytest.raises(DeadlockDetected):
        repository.retire_open_answer({"library_id": 1, "album_key": "ak"})
    assert Connection.tries == 2


def test_a_page_two_free_steps_found_is_kept_once():
    import json
    from datetime import datetime, timezone

    from music_app.services.album_research_postgres import AlbumResearchPostgresRepository

    written = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_error):
            return False

        transaction = __enter__

        def execute(self, _sql, params):
            written.append(params)

    repository = AlbumResearchPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}, connect=lambda _url: Connection())
    pages = [{"url": "https://c.example/0"}, {"url": "https://a.example/1", "by": "discogs"}, {"url": "https://b.example/2"},
             {"url": "https://a.example/1", "by": "links"}]
    repository.save_found({"library_id": 1, "album_key": "ak"}, {"own_look": pages}, now=datetime.now(timezone.utc))
    assert json.loads(written[-1]["pages"]) == pages[:3]
