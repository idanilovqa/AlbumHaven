"""Settings "Exclude languages" (D2 row 21): each Latin form names the language it is from, and the
account's Appearance preference lists the languages whose Latin forms are hidden. Cyrillic is
never given a Latin form (test_track_transliteration), so Russian is not a choice."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from music_app.services.appearance_preferences_postgres import (
    EXCLUDED_TRANSLITERATION_LANGUAGES,
    expand_appearance_preferences,
    normalize_appearance_preferences,
)
from music_app.services.track_transliteration import apply_track_transliterations, latin_form_language
from tests.py.test_album_latin_titles import _PayloadConnection
from tests.py.test_library_source_appearance import aggregate
from tests.py.test_track_transliteration import CASES, _Connection, _stored, _tracks, no_fallbacks  # noqa: F401

REPO = Path(__file__).resolve().parents[2]
FIELD = "excluded_transliteration_languages"


# The language of a Latin form ----------------------------------------------------------------

@pytest.mark.parametrize(("original", "reading", "language"), [
    ("カナエの気持ち", None, "jpn"),          # kana is Japanese whatever the album says
    ("カナエの気持ち", "chinese", "jpn"),
    ("天門", "japanese", "jpn"),             # ideographs read as the album or artist reads them
    ("天門", "chinese", "zho"),
    ("天門", None, "zho"),                   # with no Japanese evidence, ideographs are Chinese
    ("사랑", None, "kor"),
    ("Αγάπη", None, "ell"),
    ("حب", None, "ara"),
    ("אהבה", None, "heb"),
    ("รัก", None, "tha"),
    ("Սեր", None, "other"),                  # Armenian, Georgian, Devanagari…: Other
    ("Hello 世界", "japanese", "jpn"),
])
def test_each_latin_form_names_the_language_of_its_original(original, reading, language):
    assert latin_form_language(original, reading=reading) == language
    assert language in EXCLUDED_TRANSLITERATION_LANGUAGES


def test_album_details_name_each_track_latin_forms_language(no_fallbacks):  # noqa: F811
    stored = _stored()
    connection = _Connection({"evidence": "kana", "release_mbid": CASES["release_with_transliteration"],
                              "match_quality": "order_exact", "track_pairing": [], "track_order_differs": False,
                              "disc_position": None, "media": json.dumps(stored["media"])})
    album = {"track_rows": _tracks(["桜花抄", "Kiss"])}
    apply_track_transliterations(connection, album, album_id=7)
    first, second = album["track_rows"]
    assert (first["title_transliteration"], first["title_transliteration_language"]) == ("Oukashou", "jpn")
    assert "title_transliteration_language" not in second, "a title with no Latin form names no language"


def test_cards_name_the_language_of_an_album_titles_latin_form():
    from music_app.services.musicbrainz_correction_display import project_correction_display

    connection = _PayloadConnection([
        {"album_key": "a", "corrected_title": None, "corrected_album_artist": None, "title_latin": "Tenmon",
         "title_latin_evidence": "JP"},
        {"album_key": "b", "corrected_title": None, "corrected_album_artist": None, "title_latin": "Tiān mén",
         "title_latin_evidence": "zho"}])
    payload = {"groups": [{"albums": [{"key": "a", "name": "天門", "album_artist": "X"},
                                      {"key": "b", "name": "天门", "album_artist": "X"}]}]}
    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"}, payload,
                               connect=lambda _url: connection)
    a, b = payload["groups"][0]["albums"]
    assert (a["title_latin"], a["title_latin_language"]) == ("Tenmon", "jpn")
    assert (b["title_latin"], b["title_latin_language"]) == ("Tiān mén", "zho")
    [(sql, _params)] = connection.queries
    assert "latin.reading_evidence as title_latin_evidence" in " ".join(sql.split())


def test_romanized_artist_names_name_their_language_by_the_artists_countries():
    from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository

    rows = [{"local_artist_name": "早見 航", "canonical_name": "Jon Hayami", "sort_name": "Hayami, Jon",
             "aliases": [], "countries": "JP"},
            {"local_artist_name": "唐朝", "canonical_name": "Tang Dynasty", "sort_name": "Tang Dynasty",
             "aliases": [], "countries": "CN"},
            {"local_artist_name": "아이유", "canonical_name": "IU", "sort_name": "IU", "aliases": [], "countries": None}]
    class Connection(_PayloadConnection):
        def execute(self, sql, params=None):
            return super().execute(sql, params)

    connection = Connection(rows)
    repository = MusicBrainzEnrichmentPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://x"},
                                                         connect=lambda _url: connection)
    assert repository.list_romanized_artist_forms() == {
        "names": {"早見 航": "Jon Hayami", "唐朝": "Tang Dynasty", "아이유": "IU"},
        "languages": {"早見 航": "jpn", "唐朝": "zho", "아이유": "kor"}}
    [(sql, _params)] = connection.queries
    assert "integration.musicbrainz_artist_countries" in sql


# The preference ------------------------------------------------------------------------------

def test_the_choices_are_the_approved_list_without_russian():
    assert EXCLUDED_TRANSLITERATION_LANGUAGES == ("jpn", "zho", "kor", "ell", "ara", "heb", "tha", "other")


def test_a_saved_list_is_kept_in_the_lists_order_once_each():
    normalized = normalize_appearance_preferences(aggregate(**{FIELD: ["kor", "jpn", "kor"]}))
    assert normalized[FIELD] == ["jpn", "kor"]


@pytest.mark.parametrize("value", ["jpn", ["rus"], ["JPN"], [None], [1], {"jpn": True}])
def test_an_unknown_language_or_shape_is_refused(value):
    with pytest.raises(ValueError):
        normalize_appearance_preferences(aggregate(**{FIELD: value}))


def test_an_older_saved_preference_excludes_nothing():
    assert expand_appearance_preferences({"main_surface_color": None, "panel_background_color": None})[FIELD] == []


def test_migration_0425_adds_the_column_empty_by_default_with_no_backfill():
    sql = (REPO / "migrations/postgres/0425_add_excluded_transliteration_languages.sql").read_text(encoding="utf-8")
    flat = " ".join(sql.split())
    assert ("alter table app.user_appearance_preferences add column if not exists"
            " excluded_transliteration_languages text[] not null default '{}'") in flat
    assert "'jpn', 'zho', 'kor', 'ell', 'ara', 'heb', 'tha', 'other'" in flat
    assert "update " not in flat.lower(), "no backfill"


# Real SQL: every save statement keeps the list (an owned verification database) ------------------

from tests.py.test_library_source_appearance_live import account, database  # noqa: E402,F401


def test_live_every_writer_saves_reloads_and_keeps_the_excluded_languages(database, account):  # noqa: F811
    from psycopg.errors import CheckViolation

    from tests.e2e.support import isolatedPostgres

    setup, runtime = database
    account_id, repository = account
    migration = REPO / "migrations/postgres/0425_add_excluded_transliteration_languages.sql"
    for _ in range(2):  # idempotent
        with isolatedPostgres._connect(setup) as connection:
            connection.execute(migration.read_text(encoding="utf-8"))
    assert repository.load_preferences(account_id=account_id)[FIELD] == []
    saved = repository.save_preferences(account_id=account_id, preferences=aggregate(**{FIELD: ["kor", "jpn"]}),
                                        expected_revision=0)
    assert saved[FIELD] == ["jpn", "kor"]
    assert repository.load_preferences(account_id=account_id)[FIELD] == ["jpn", "kor"]
    # A writer that omits the field keeps the saved list.
    omitted = {key: value for key, value in aggregate().items() if key != FIELD}
    assert repository.save_preferences(account_id=account_id, preferences=omitted,
                                       expected_revision=1)[FIELD] == ["jpn", "kor"]
    profile = repository.save_device_profiles(
        account_id=account_id, preferences=aggregate(**{FIELD: ["zho"]}), expected_revision=2,
        action_button_outlines=True,
        device_profiles={"mobile": {"album": {"mode": "custom", "values": {FIELD: ["tha"]}}}})
    assert profile[FIELD] == ["zho"]
    loaded = repository.load_device_profiles(account_id=account_id)
    assert loaded["device_profiles"]["mobile"]["sections"]["album"]["values"][FIELD] == ["tha"]
    palette = {key: value for key, value in aggregate().items()
               if key in {"main_surface_color", "panel_background_color", "palette_id", "panel_index", "player_override"}}
    assert repository.save_preferences(account_id=account_id, client_profile="mobile",
                                       preferences={**palette, FIELD: ["ara"]})[FIELD] == ["ara"]
    legacy = {"main_surface_color": None, "panel_background_color": None}
    assert repository.save_preferences(account_id=account_id, client_profile="tv",
                                       preferences={**legacy, FIELD: ["heb"]})[FIELD] == ["heb"]
    with pytest.raises(CheckViolation):
        with isolatedPostgres._connect(runtime) as connection:
            connection.execute("update app.user_appearance_preferences set excluded_transliteration_languages ="
                               " array['rus'] where account_id = %s", (account_id,))
