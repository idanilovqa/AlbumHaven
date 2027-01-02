"""Machine translations of titles on real isolated PostgreSQL (migration 0566). No provider is called: the answers
are made up, and the statements run as the app's own role."""
from __future__ import annotations

import pytest

from music_app.services.ai_runs import NotApproved
from music_app.services.title_translations import TitleTranslations, read_answers
from music_app.services.track_songs_postgres import (
    ALBUM_MACHINE_TITLE_COLUMN,
    ALBUM_SONGS_COLUMN,
    ALBUM_TRACKS_CTE,
    TITLE_LANGUAGES_COLUMN,
)
from tests.e2e.support import isolatedPostgres
from tests.py.test_track_identity_postgres import NOW, library  # noqa: F401 - the fixture

HARBOUR, BOATS = "Стеклянная гавань", "Бумажные кораблики"


def _shown(library, key):  # noqa: F811
    [album] = library.query("select id from library.local_albums where album_key = %s", key)
    with library.connect() as connection:
        row = connection.execute(
            f"with {ALBUM_TRACKS_CTE} select {ALBUM_SONGS_COLUMN} as songs, {ALBUM_MACHINE_TITLE_COLUMN} as machine"
            " from library.local_albums album where album.id = %(album_id)s", {"album_id": album["id"]}).fetchone()
    return [song.get("machine_title") for song in row["songs"] or []], (row["machine"] or {}).get("english")


def test_titles_in_another_script_are_asked_once_in_an_approved_run_and_shown_as_a_machine_s(library):  # noqa: F811
    titles = TitleTranslations({"ALBUM_HAVEN_APP_DATABASE_URL": library.runtime_url}, connect=isolatedPostgres._connect)
    # English titles, and ones with only a curly quote or a dash beyond ASCII, are never asked about.
    library.album("one", [HARBOUR, "Paper Boats", "Don\u2019t Stop \u2013 Live"])
    library.album("two", [HARBOUR])
    library.query("update library.local_albums set title = %s where album_key = 'two'", BOATS)
    library.settle()
    assert {row["title"] for row in library.query("select title from library.title_translations")} == {HARBOUR, BOATS}
    state = titles.state()
    assert (state["enabled"], state["waiting"], state["offer"], state["approval"]) == (
        False, 2, {"albums": 2, "cost_limit_usd": 1}, None)

    # AI is off: no run, and nothing to ask.
    with pytest.raises(NotApproved):
        titles.approve(albums=2, cost_limit_usd=1, account_id=None)
    assert titles.next_titles() is None
    library.query("insert into app.ai_settings (settings_key, enabled) values (1, true)"
                  " on conflict (settings_key) do update set enabled = true")

    english = {HARBOUR: "Glass Harbour", BOATS: None}
    asked = []
    for limit in (1, 10):
        titles.approve(albums=limit, cost_limit_usd=1, account_id=None)
        assert titles.state()["enabled"] is True
        run_id, batch = titles.next_titles()
        assert len(batch) == 1
        asked.append(batch[0][1])
        answer = {"titles": [{"number": 1, "english": english[batch[0][1]]}]}
        titles.keep(run_id, read_answers(batch, answer), model="model-a", now=NOW)
        # The run had nothing left and ended by itself.
        assert titles.next_titles() is None
        approval = titles.state()["approval"]
        assert (titles.state()["enabled"], approval["albums"], approval["albums_used"], approval["used_up"]) == (
            False, limit, 1, "albums")
    assert sorted(asked) == sorted(english), "each title once, the second run only what the first left"
    assert {row["title"]: (row["state"], row["english"], row["model"]) for row in library.query(
        "select title, state, english, model from library.title_translations")} == {
        HARBOUR: ("translated", "Glass Harbour", "model-a"), BOATS: ("same", None, "model-a")}
    with pytest.raises(NotApproved):
        titles.approve(albums=10, cost_limit_usd=1, account_id=None)

    assert _shown(library, "one") == (["Glass Harbour"], None)
    assert _shown(library, "two") == (["Glass Harbour"], None), "an album title that means nothing else shows nothing"
    # The same title on an album added later is known already: nothing new waits.
    library.album("three", [HARBOUR])
    library.query("update library.local_albums set title = %s where album_key = 'three'", HARBOUR)
    library.settle()
    assert _shown(library, "three") == (["Glass Harbour"], "Glass Harbour")
    assert titles.state()["waiting"] == 0


def test_a_language_left_out_is_not_counted_not_asked_and_shows_no_translation(library):  # noqa: F811
    titles = TitleTranslations({"ALBUM_HAVEN_APP_DATABASE_URL": library.runtime_url}, connect=isolatedPostgres._connect)
    russian, japanese, german = "Стеклянные кораблики", "夜明けの歌", "Schöne Gläser und Boote"
    library.album("one", [russian, japanese, german, HARBOUR])
    library.settle()
    library.query("insert into app.ai_settings (settings_key, enabled) values (1, true)"
                  " on conflict (settings_key) do update set enabled = true")
    assert (titles.state()["waiting"], titles.state()["untold"], titles.state()["excluded"]) == (4, 0, [])

    # Left out before a run: neither counted nor taken in.
    titles.exclude(["rus"])
    state = titles.state()
    assert (state["waiting"], state["offer"]["albums"], state["excluded"]) == (2, 2, ["rus"])
    titles.exclude([])
    assert titles.state()["waiting"] == 4

    # Left out while a run goes on: what was not asked yet is no longer the run's, and the run ends with the rest.
    titles.approve(albums=10, cost_limit_usd=1, account_id=None)
    titles.exclude(["rus", "deu"])
    run_id, batch = titles.next_titles()
    assert [title for _key, title in batch] == [japanese]
    titles.keep(run_id, read_answers(batch, {"titles": [{"number": 1, "english": "Song of Dawn"}]}), model="model-a", now=NOW)
    state = titles.state()
    assert (state["enabled"], state["waiting"], state["approval"]["albums_used"]) == (False, 0, 1)
    with pytest.raises(NotApproved):
        titles.approve(albums=10, cost_limit_usd=1, account_id=None)

    # A run of nothing but titles left out afterwards ends without a question.
    titles.exclude([])
    titles.approve(albums=10, cost_limit_usd=1, account_id=None)
    titles.exclude(["rus", "deu"])
    assert titles.next_titles() is None and titles.state()["enabled"] is False

    # An answer is kept while its language is left out, and shows again.
    titles.exclude(["jpn"])
    assert _languages(library, "one") == {"excluded": ["jpn"], "release": None}
    assert library.query("select english from library.title_translations where title = %s", japanese) == [{"english": "Song of Dawn"}]
    titles.exclude([])
    assert _languages(library, "one") is None
    with pytest.raises(ValueError):
        titles.exclude(["xxx"])


def _languages(library, key):  # noqa: F811
    # As in album details' statement, whose one read of the release decision the column uses.
    [row] = library.query("with album_decision as (select * from library.local_album_musicbrainz_releases)"
                          f" select {TITLE_LANGUAGES_COLUMN} as languages from library.local_albums album where album.album_key = %s", key)
    return row["languages"]


def test_titles_kept_before_their_languages_were_wait_until_they_are_told(library):  # noqa: F811
    from music_app.services.track_identity_postgres import TrackIdentityPostgresRepository

    titles = TitleTranslations({"ALBUM_HAVEN_APP_DATABASE_URL": library.runtime_url}, connect=isolatedPostgres._connect)
    library.album("one", [HARBOUR, "天空之城"])
    library.settle()
    library.query("update library.title_translations set languages = null")
    assert (titles.state()["waiting"], titles.state()["untold"]) == (0, 2)
    repository = TrackIdentityPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": library.runtime_url}, connect=isolatedPostgres._connect)
    assert repository.tell_title_languages() is False
    assert (titles.state()["waiting"], titles.state()["untold"]) == (2, 0)
    assert library.query("select languages from library.title_translations where title = '天空之城'") == [{"languages": ["jpn", "zho"]}]
