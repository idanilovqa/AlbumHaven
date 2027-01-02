"""Latin forms of track titles (MusicBrainz Delivery 2, S7), one
test per rule with its negative case. MusicBrainz answers are replayed from responses recorded
once from the local mirror (``delivery-2-transliteration-mirror.json``): 天門's "秒速5センチメートル",
which links an English transliteration and an English translation. The fallback libraries are
stood in for, so the tests never need them installed."""
from __future__ import annotations

import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import pytest

from music_app.services import track_transliteration as module
from music_app.services.musicbrainz_client import MusicBrainzClient, latin_transliteration_id
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from music_app.services.track_transliteration import (
    apply_track_transliterations,
    album_title_transliteration,
    fallback_transliteration,
    latin_search_key,
    needs_transliteration,
    track_transliterations,
    transliteration_media,
)
from tests.py.musicbrainz_test_mirror import OK

_FIXTURE = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "musicbrainz"
                       / "delivery-2-transliteration-mirror.json").read_text(encoding="utf-8"))
CASES = _FIXTURE["cases"]
JAPANESE_TITLES = ["桜花抄", "想い出は遠くの日々", "焦燥", "雪の駅", "Kiss", "カナエの気持ち", "夢", "空と海の詩",
                   "届かない気持ち", "End Theme", "One more time, One more chance (piano version)"]
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
JAPANESE = {"evidence": "jpn"}  # A stored answer: a Japanese release with no Latin pseudo-release.
CHINESE = {"evidence": "zho"}


def _replay_client(asked=None):
    def get_json(url, _agent, **_kwargs):
        parsed = urlparse(url)
        key = parsed.path.replace("/ws/2", "") + "?" + parsed.query
        if asked is not None:
            asked.append(key)
        assert key in _FIXTURE["responses"], f"unrecorded mirror request {key}"
        return _FIXTURE["responses"][key], OK

    return MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test", get_json=get_json)


@pytest.fixture
def no_fallbacks(monkeypatch):
    """Neither cutlet nor pypinyin is installed."""
    monkeypatch.setitem(sys.modules, "cutlet", None)
    monkeypatch.setitem(sys.modules, "pypinyin", None)
    module._cutlet.cache_clear()
    yield
    module._cutlet.cache_clear()


@pytest.fixture
def fallbacks(monkeypatch):
    """Stand-ins answering as cutlet 0.5.2 and pypinyin 0.55.0 do for these titles."""
    romaji = {"桜花抄": "Ouka shou", "焦燥": "Shousou", "天門": "Tenmon", "世界": "Sekai",
              "カナエの気持ち": "Kanae no kimochi", "夢": "Yume", "自傷": "Jishou", "モラニズム叱": "Moranizumu ?",
              "華談": "Ka Dan", "東京傷年": "Tokyoshou nen", "零": "Rei"}
    pinyin = {"天门": ["tiān", "mén"], "天門": ["tiān", "mén"], "桜花抄": ["yīng", "huā", "chāo"], "你好 Love": ["nǐ", "hǎo", " Love"], "你好，世界": ["nǐ", "hǎo", "，", "shì", "jiè"],
              "華談": ["huá", "tán"], "東京傷年": ["dōng", "jīng", "shāng", "nián"],
              "零-beyond the G.-": ["líng", "-beyond the G.-"], "直線移動": ["zhí", "xiàn", "yí", "dòng"],
              "夢回唐朝": ["mèng", "huí", "táng", "cháo"], "太陽": ["tài", "yáng"]}
    monkeypatch.setitem(sys.modules, "cutlet", types.SimpleNamespace(
        Cutlet=lambda: types.SimpleNamespace(romaji=lambda text: romaji[text], add_exception=lambda word, latin: None)))
    monkeypatch.setitem(sys.modules, "pypinyin", types.SimpleNamespace(
        Style=types.SimpleNamespace(TONE="tone"), lazy_pinyin=lambda text, style: pinyin[text]))
    module._cutlet.cache_clear()
    yield
    module._cutlet.cache_clear()


def _tracks(titles, disc=1):
    return [{"disc_number": disc, "track_number": number, "title": title} for number, title in enumerate(titles, 1)]


# Script detection: Unicode blocks --------------------------------------------------------

@pytest.mark.parametrize("title", ["桜花抄", "カナエの気持ち", "사랑", "Αγάπη", "حب", "Hello 世界", "ｶﾅｴ"])
def test_a_title_with_letters_beyond_latin_and_cyrillic_needs_a_latin_form(title):
    assert needs_transliteration(title)


@pytest.mark.parametrize("title", ["Kiss", "Café Ægir Œuvre", "Вокзал", "Їжак і Ґава", "1999!", "", "♪ — ★", "ＡＢＣ"])
def test_latin_cyrillic_digits_and_punctuation_need_none(title):
    assert not needs_transliteration(title)


# A title that already reads in Latin shows no romanized form -----------------------------

@pytest.mark.parametrize("title", [
    "Moranizm San (モラニズム惨, Disaster)",
    "Moranizm Tsū/Two (モラニズム痛, Massacre)",
    "Jishō (Shōnen Pilot) ~Moranizm~ (自傷 (少年パイロット) 〜モラニズム〜, Self-mutilation (pilot boy) ~Moranizm~)",
    "Boko (凹 ～ボコ～)",
    "Mirai Kaido （未来カイド）",
])
def test_a_title_that_already_reads_in_latin_shows_no_romanized_form(title, monkeypatch):
    from music_app.services import track_transliteration as module

    monkeypatch.setattr(module, "fallback_transliteration", lambda *_args, **_kwargs: "Romanized")
    assert module.track_transliterations(_tracks([title])) == {}
    assert module.album_title_transliteration(title) is None


def test_a_latin_reading_after_the_original_shows_no_romanized_form(monkeypatch):
    from music_app.services import track_transliteration as module

    monkeypatch.setattr(module, "fallback_transliteration", lambda *_args, **_kwargs: "Oukashou (Ōkashō)")
    assert module.album_title_transliteration("桜花抄 (Oukashou)") is None
    assert module.track_transliterations(_tracks(["桜花抄 (Oukashou)"])) == {}


@pytest.mark.parametrize("title", [
    "Hello 世界",  # Latin words, no reading of the rest
    "桜花抄 (Live)",  # a Latin note
    "桜花抄 [2011 Remaster]",
    "Kiss (feat. 初音ミク)",  # a credit, not the title's original
    "Concert (Live at 武道館)",
    "桜花抄",
])
def test_latin_words_that_are_no_reading_keep_the_romanized_form(title, monkeypatch):
    from music_app.services import track_transliteration as module

    monkeypatch.setattr(module, "fallback_transliteration", lambda *_args, **_kwargs: "Romanized (Live)")
    assert module.track_transliterations(_tracks([title])) == {(1, 1): "Romanized (Live)"}
    assert module.album_title_transliteration(title) == "Romanized (Live)"


# MusicBrainz: the transl-tracklisting pseudo-release -------------------------------------

def test_the_linked_transliteration_is_chosen_and_the_translation_beside_it_is_not():
    found = _replay_client().lookup_release_transliteration(CASES["release_with_transliteration"])
    # "English transliteration", not "5 Centimeters Per Second" ("English translation").
    assert found == {"classification": "complete", "transliteration_mbid": CASES["transliteration"], "language": "jpn",
                     "translates": []}


def test_a_release_linking_no_transliteration_has_none():
    found = _replay_client().lookup_release_transliteration(CASES["release_without_transliteration"])
    assert found == {"classification": "complete", "transliteration_mbid": None, "language": "jpn", "translates": []}


def test_a_release_without_a_musicbrainz_language_gives_none():
    """The recorded release with its language removed."""
    key = f"/release/{CASES['release_with_transliteration']}?inc=release-rels&fmt=json"
    release = {**_FIXTURE["responses"][key], "text-representation": {"script": "Jpan"}}
    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test",
                               get_json=lambda _url, _agent, **_kwargs: (release, OK))
    assert client.lookup_release_transliteration(CASES["release_with_transliteration"])["language"] == ""


def _relation(mbid, *, script="Latn", language="jpn", note="", direction="forward", kind="transl-tracklisting"):
    return {"type": kind, "direction": direction, "target-type": "release",
            "release": {"id": mbid, "disambiguation": note,
                        "text-representation": {"script": script, "language": language}}}


def test_only_a_forward_latin_transliteration_in_the_releases_language_counts():
    first, second = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"

    def chosen(*relations):
        return latin_transliteration_id({"text-representation": {"script": "Jpan", "language": "jpn"},
                                         "relations": list(relations)})

    assert chosen(_relation(second), _relation(first)) == first
    assert chosen(_relation(first), _relation(second, note="Romaji transliteration")) == second
    assert chosen(_relation(first, script="Kana")) is None
    assert chosen(_relation(first, language="eng")) is None
    assert chosen(_relation(first, note="English translation")) is None
    assert chosen(_relation(first, direction="backward")) is None
    assert chosen(_relation(first, kind="remaster")) is None


def test_a_pseudo_release_names_the_releases_it_translates_by_its_backward_links():
    first, second = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"
    pseudo = {"status": "Pseudo-Release", "relations": [
        _relation(second, direction="backward", script="Jpan"), _relation(first, direction="backward", script="Jpan"),
        _relation(first, direction="backward", script="Jpan"), _relation(second, kind="remaster", direction="backward")]}
    client = MusicBrainzClient(base_url="http://127.0.0.1:5050/ws/2", user_agent="Test",
                               get_json=lambda _url, _agent, **_kwargs: (pseudo, OK))
    assert client.lookup_release_transliteration(first)["translates"] == [first, second]


def test_the_pseudo_releases_tracklist_is_stored_by_medium_and_position():
    release = _replay_client().lookup_release_tracklist(CASES["transliteration"])["release"]
    [medium] = transliteration_media(release)
    assert medium["position"] == 1
    assert [track["title"] for track in medium["tracks"][:3]] == ["Oukashou", "Omoide wa Tooku no Hibi", "Shousou"]
    assert [track["position"] for track in medium["tracks"]] == list(range(1, 12))


# Pairing with the local tracks -----------------------------------------------------------

def _stored(quality="order_exact", pairing=None, disc_position=None):
    release = _replay_client().lookup_release_tracklist(CASES["transliteration"])["release"]
    return {"match_quality": quality, "pairing": pairing or {}, "disc_position": disc_position,
            "media": transliteration_media(release)}


def test_musicbrainz_forms_pair_by_position_when_the_order_is_exact(no_fallbacks):
    shown = track_transliterations(_tracks(JAPANESE_TITLES), stored=_stored())
    # Latin titles ("Kiss", "End Theme", "One more time…") show nothing.
    assert shown == {(1, 1): "Oukashou", (1, 2): "Omoide wa Tooku no Hibi", (1, 3): "Shousou", (1, 4): "Yuki no Eki",
                     (1, 6): "Kanae no Kimochi", (1, 7): "Yume", (1, 8): "Sora to Umi no Shi",
                     (1, 9): "Todoke Kanai Kimochi"}


def test_a_reordered_album_pairs_through_the_stored_pairing_and_an_ambiguous_one_not_at_all(no_fallbacks):
    tracks = _tracks(["焦燥", "桜花抄"])
    reordered = _stored("reordered", {(1, 1): (1, 3), (1, 2): (1, 1)})
    assert track_transliterations(tracks, stored=reordered) == {(1, 1): "Shousou", (1, 2): "Oukashou"}
    assert track_transliterations(tracks, stored=_stored("ambiguous")) == {}
    assert track_transliterations(tracks, stored={**_stored(), "match_quality": None}) == {}


def test_one_disc_of_a_larger_release_starts_at_its_disc_position(no_fallbacks):
    stored = _stored(disc_position=2)
    stored["media"] = [{"position": 1, "tracks": [{"position": 1, "title": "Wrong"}]}, *(
        {**medium, "position": 2} for medium in stored["media"])]
    assert track_transliterations(_tracks(["桜花抄"]), stored=stored) == {(1, 1): "Oukashou"}


# Cyrillic is never given a Latin form (D2 row 21: Russian is not an excludable language) ----

CYRILLIC_TITLES = ["Вокзал", "Тихая гавань", "Їжак і Ґава", "Город под именем Ветер"]


def test_a_cyrillic_title_never_gets_a_latin_form_even_when_musicbrainz_supplies_one(fallbacks):
    """MusicBrainz's Latin pseudo-release names every track, and the album reads as Japanese
    with the fallbacks installed: the Cyrillic titles still show none, and the album's Cyrillic
    title none either. Only the Japanese title beside them gets its form."""
    stored = {"match_quality": "order_exact", "pairing": {}, "evidence": "jpn kana",
              "media": [{"position": 1, "tracks": [
                  {"position": index, "title": latin} for index, latin in
                  enumerate(["Vokzal", "Tikhaya gavan", "Yizhak i Gava", "Gorod pod imenem Veter", "Yume"], 1)]}]}
    assert track_transliterations(_tracks([*CYRILLIC_TITLES, "夢"]), stored=stored) == {(1, 5): "Yume"}
    assert album_title_transliteration("Тихая гавань", stored=stored) is None
    assert all(fallback_transliteration(title, reading="japanese") is None for title in CYRILLIC_TITLES)


def test_a_cyrillic_artist_name_never_gets_a_latin_form_even_when_musicbrainz_has_one():
    from music_app.services.musicbrainz_matching import romanized_name

    artist = {"canonical_name": "Vokzal", "sort_name": "Vokzal",
              "aliases": [{"name": "Vokzal", "locale": "en", "primary": True, "kind": "Artist name"}]}
    assert romanized_name("Вокзал", artist) is None
    assert romanized_name("Волны", {**artist, "canonical_name": "Volny", "sort_name": "Volny", "aliases": []}) is None


# MusicBrainz first, then the optional fallbacks ------------------------------------------

def test_musicbrainz_wins_over_cutlet(fallbacks):
    shown = track_transliterations(_tracks(["桜花抄", "想い出は遠くの日々", "焦燥"]), stored=_stored())
    assert shown == {(1, 1): "Oukashou", (1, 2): "Omoide wa Tooku no Hibi", (1, 3): "Shousou"}
    # cutlet alone would say "Ouka shou".
    assert track_transliterations(_tracks(["桜花抄"]), stored=JAPANESE)[(1, 1)] == "Ouka shou"


def test_a_title_cutlet_fails_on_is_unreadable_and_stops_nothing(monkeypatch):
    def romaji(text):
        raise KeyError(text)

    monkeypatch.setitem(sys.modules, "cutlet", types.SimpleNamespace(
        Cutlet=lambda: types.SimpleNamespace(romaji=romaji, add_exception=lambda word, latin: None)))
    module._cutlet.cache_clear()
    try:
        assert module._romaji("夢の港") is None
        assert module.romaji_reads_as("夢の港", "Yume no minato") is False
    finally:
        module._cutlet.cache_clear()


def test_without_musicbrainz_japanese_falls_back_to_cutlet_when_installed(fallbacks):
    shown = track_transliterations(_tracks(["桜花抄", "Hello 世界", "Kiss", "カナエの気持ち"]), stored=JAPANESE)
    assert shown == {(1, 1): "Ouka shou", (1, 2): "Hello sekai", (1, 4): "Kanae no kimochi"}


def test_without_musicbrainz_or_the_fallbacks_nothing_is_shown(no_fallbacks):
    assert track_transliterations(_tracks(["桜花抄", "Hello 世界", "天门"])) == {}


def test_japanese_wins_chinese_needs_evidence_and_ideographs_alone_show_nothing(fallbacks):
    """Ideographs are read by the album's evidence, never by a fall back to pinyin."""
    for evidence in ("jpn", "kana", "JP", "kana jpn JP", "zho JP", "kana CN"):
        assert track_transliterations(_tracks(["天門"]), stored={"evidence": evidence}) == {(1, 1): "Tenmon"}
    for evidence in ("zho", "cmn", "yue", "CN", "TW", "HK", "MO"):
        assert track_transliterations(_tracks(["天門"]), stored={"evidence": evidence}) == {(1, 1): "Tiān mén"}
    for stored in ({"evidence": ""}, {}, None):
        assert track_transliterations(_tracks(["天門"]), stored=stored) == {}
    # A title with kana is romaji whatever the album is.
    assert track_transliterations(_tracks(["カナエの気持ち"]), stored=CHINESE) == {(1, 1): "Kanae no kimochi"}
    assert fallback_transliteration("天门", reading="chinese") == "Tiān mén"
    assert fallback_transliteration("你好 Love", reading="chinese") == "Nǐ hǎo Love"
    assert fallback_transliteration("你好，世界", reading="chinese") == "Nǐ hǎo， shì jiè"


# Japanese titles that were read as Chinese, on albums with Japanese evidence: the
# artist is from Japan, and most of the albums also have titles with kana.
@pytest.mark.parametrize(("title", "evidence", "latin"), [
    ("Sekai (世界)", "kana JP", None),  # It already reads in Latin, so no romanized form.
    ("Tokyo Shounen (東京傷年)", "kana JP", None),
    ("華談", "kana JP", "Ka Dan"),
    ("東京傷年", "kana JP", "Tokyoshou nen"),
    ("東京傷年", "kana", "Tokyoshou nen"),
    ("零-beyond the G.-", "JP", "Rei-beyond the G.-"),
])
def test_japanese_titles_are_never_read_as_chinese(fallbacks, title, evidence, latin):
    expected = {(1, 1): latin} if latin else {}
    assert track_transliterations(_tracks([title]), stored={"evidence": evidence}) == expected


def test_a_chinese_album_keeps_its_pinyin(fallbacks):
    """唐朝's 夢回唐朝 (1992): a Chinese band's Chinese album."""
    for evidence in ("zho CN", "CN", "zho"):
        assert track_transliterations(_tracks(["夢回唐朝", "太陽"]), stored={"evidence": evidence}) == {
            (1, 1): "Mèng huí táng cháo", (1, 2): "Tài yáng"}


def test_ideographs_on_an_album_with_neither_evidence_show_no_romanized_form(fallbacks):
    """An English release by a French artist, with a title of ideographs."""
    assert track_transliterations(_tracks(["直線移動"]), stored={"evidence": ""}) == {}


def test_the_installed_libraries_give_the_approved_mockups_forms():
    """The real cutlet and pypinyin pinned in requirements.txt (the mockup's 1A forms)."""
    pytest.importorskip("cutlet")
    pytest.importorskip("pypinyin")
    module._cutlet.cache_clear()
    assert track_transliterations(_tracks(["桜花抄", "想い出は遠くの日々", "Kiss", "カナエの気持ち", "Вокзал", "사랑"]),
                                  stored=JAPANESE) == {
        (1, 1): "Ouka shou", (1, 2): "Omoide wa tooku no hibi", (1, 4): "Kanae no kimochi"}
    assert fallback_transliteration("天门", reading="chinese") == "Tiān mén"
    # Latin letters cutlet does not know stay as written.
    assert fallback_transliteration("Moranizm Tsū/Two (モラニズム痛, Massacre)", reading="japanese") == (
        "Moranizm Tsū/Two (moranizumutsuu, Massacre)")
    assert fallback_transliteration("Moranizm Shichi (モラニズム叱, Scold)", reading="japanese") is None


@pytest.mark.parametrize("title, latin", [
    ("ラストトラック", "Last track"), ("ゴーストトラック・ベース", "Ghost track bass"),
    ("イントロ", "Intro"), ("ベース", "Bass")])
def test_loanwords_cutlet_reads_as_other_english_words_read_as_the_music_words(title, latin):
    """cutlet's English spellings stay ("Ghost"), but トラック is a track, not a truck, and ベース a bass."""
    pytest.importorskip("cutlet")
    module._cutlet.cache_clear()
    assert fallback_transliteration(title, reading="japanese") == latin


@pytest.mark.parametrize("title", ["夢・零", "夢･零"])
def test_a_japanese_middle_dot_reads_as_a_space(title, fallbacks):
    assert fallback_transliteration(title, reading="japanese") == "Yume rei"


def test_other_scripts_show_only_musicbrainz_and_cyrillic_never_shows_anything(fallbacks):
    assert track_transliterations(_tracks(["사랑", "Αγάπη"])) == {}
    korean = {"match_quality": "order_exact", "pairing": {},
              "media": [{"position": 1, "tracks": [{"position": 1, "title": "Sarang"}, {"position": 2, "title": "Vokzal"}]}]}
    # Even a stored Latin form never shows beside a Cyrillic title (1E).
    assert track_transliterations(_tracks(["사랑", "Вокзал"]), stored=korean) == {(1, 1): "Sarang"}


def test_an_answer_still_not_in_latin_script_is_never_shown(fallbacks, monkeypatch):
    unchanged = {"match_quality": "order_exact", "pairing": {}, "evidence": "jpn", "media": [{"position": 1, "tracks": [
        {"position": 1, "title": "Hello 世界"}]}]}
    # MusicBrainz's copy of the original title gives way to the fallback (a Japanese album).
    assert track_transliterations(_tracks(["Hello 世界"]), stored=unchanged) == {
        (1, 1): "Hello sekai"}
    monkeypatch.setitem(sys.modules, "cutlet", types.SimpleNamespace(
        Cutlet=lambda: types.SimpleNamespace(romaji=lambda text: "桜花 shou", add_exception=lambda word, latin: None)))
    module._cutlet.cache_clear()
    assert fallback_transliteration("桜花抄", reading="japanese") is None
    assert track_transliterations(_tracks(["Hello 世界"]), stored=unchanged) == {}


# Search keys: a Latin form and a query fold alike -------------------

@pytest.mark.parametrize("query", ["tian men", "Tian Men", "tianmen", "TIĀN-MÉN", "Ｔｉａｎ ｍｅｎ"])
def test_a_plain_query_folds_to_the_tone_marked_forms_key(query):
    assert latin_search_key(query) == latin_search_key("Tiān mén") == "tianmen"


@pytest.mark.parametrize("text", ["天门", "", "♪ — ★", None])
def test_text_with_nothing_latin_folds_to_no_key(text):
    assert latin_search_key(text) == ""


def test_a_different_pronunciation_keeps_a_different_key():
    assert latin_search_key("Tiān mǎ") != latin_search_key("Tiān mén")


# cutlet reads only a title's Japanese runs ---------------------------------------------------

def test_only_the_japanese_runs_are_romanized_and_the_latin_text_stays_as_written(fallbacks):
    assert fallback_transliteration("Jishō (自傷)", reading="japanese") == "Jishō (jishou)"
    assert fallback_transliteration("Hello 世界", reading="japanese") == "Hello sekai"


def test_a_run_cutlet_cannot_read_shows_no_latin_form_rather_than_a_question_mark(fallbacks):
    assert fallback_transliteration("Moranizm Shichi (モラニズム叱, Scold)", reading="japanese") is None


# Album details payload --------------------------------------------------------------------

class _Connection:
    def __init__(self, row):
        self.row, self.queries = row, 0

    def execute(self, _sql, _params):
        self.queries += 1
        return types.SimpleNamespace(fetchone=lambda: self.row)


def test_album_details_rows_carry_the_latin_form_only_where_one_is_shown(no_fallbacks):
    stored = _stored()
    connection = _Connection({"evidence": "kana",
                              "release_mbid": CASES["release_with_transliteration"], "match_quality": "order_exact",
                              "track_pairing": [], "track_order_differs": False, "disc_position": None,
                              "media": json.dumps(stored["media"])})
    album = {"name": "秒速5センチメートル", "track_rows": _tracks(JAPANESE_TITLES[:5])}
    apply_track_transliterations(connection, album, album_id=7)
    assert [row.get("title_transliteration") for row in album["track_rows"]] == [
        "Oukashou", "Omoide wa Tooku no Hibi", "Shousou", "Yuki no Eki", None]
    # Tags stay the tags.
    assert [row["title"] for row in album["track_rows"]] == JAPANESE_TITLES[:5]


def test_a_corrected_song_title_has_its_own_latin_form_and_the_tags_stays_beside_the_tag(monkeypatch):
    from music_app.services import track_transliteration as module

    readings = {"夜明け": "Yoake", "雪": "Yuki", "夢": "Yume"}
    monkeypatch.setattr(module, "_romaji", readings.get)
    connection = _Connection({"release_mbid": "r", "match_quality": "order_exact", "track_pairing": [],
                              "track_order_differs": False, "disc_position": None, "media": [], "evidence": "jpn"})
    # The tag is the title in Latin letters; another title; in its own script already; not corrected.
    tags, shown = ["Yo-ake", "Snow", "焦燥", "夢", "Kiss"], ["夜明け", "雪", "夢", None, "Kiss!"]
    rows = [{**row, "path": f"music/{number}.flac"} for number, row in enumerate(_tracks(tags))]
    tracks = [{"path": row["path"], "title": row["title"], **({"display_title": title} if title else {})}
              for row, title in zip(rows, shown)]
    apply_track_transliterations(connection, {"track_rows": rows, "tracks": tracks}, album_id=7)
    assert [track.get("display_title_transliteration") for track in tracks] == ["Yo-ake", "Yuki", "Yume", None, None]
    assert tracks[0]["display_title_transliteration_language"] == "jpn"
    assert [row.get("title_transliteration") for row in rows] == [None, None, None, "Yume", None]
    assert connection.queries == 1 and [row["title"] for row in rows] == tags


def test_an_album_of_latin_and_cyrillic_titles_asks_the_database_nothing(no_fallbacks):
    connection = _Connection(None)
    album = {"track_rows": _tracks(["Kiss", "Вокзал"])}
    apply_track_transliterations(connection, album, album_id=7)
    assert connection.queries == 0 and all("title_transliteration" not in row for row in album["track_rows"])


# The album release lane: asked once per release ------------------------------------------

class _Repository:
    def __init__(self, due):
        self.due, self.stored = due, []

    def claim_due_job(self, **_kwargs):
        return None

    def enqueue(self, **_kwargs):
        return 0

    def claim_transliteration(self, *, now):
        return self.due

    def track_recordings_batch(self, **_kwargs):
        return {"albums": [], "waiting": 0}

    def claim_work_originals(self, **_kwargs):
        return []

    def reread_undetermined_works(self, **_kwargs):
        return None  # No pass over the undetermined works runs.

    def claim_work_recording_browse(self, **_kwargs):
        return None  # No large work waits to be read further.

    def store_transliteration(self, **kwargs):
        self.stored.append(kwargs)

    def refresh_latin_titles(self):
        self.refreshed = getattr(self, "refreshed", 0) + 1
        return self.latin_due if hasattr(self, "latin_due") else 0


def _lane(due, client=None):
    repository, asked = _Repository(due), []
    result = MusicBrainzAlbumReleaseProcessor(repository=repository, client=client or _replay_client(asked),
                                              now=lambda: NOW).process_next(worker_id="w")
    return result, repository.stored, asked


def test_a_due_release_asks_its_link_then_its_transliteration_once_and_stores_it():
    result, stored, asked = _lane({"release_mbid": CASES["release_with_transliteration"], "titles": JAPANESE_TITLES})
    assert result == {"processed": True, "state": "succeeded"}
    assert asked == [f"/release/{CASES['release_with_transliteration']}?inc=release-rels&fmt=json",
                     f"/release/{CASES['transliteration']}?inc=recordings+artist-credits+release-groups+series-rels"
                     "&fmt=json"]
    [row] = stored
    assert (row["release_mbid"], row["transliteration_mbid"]) == (CASES["release_with_transliteration"],
                                                                  CASES["transliteration"])
    assert row["media"][0]["tracks"][0] == {"position": 1, "title": "Oukashou"}
    assert row["language"] == "jpn"


def test_a_release_linking_none_is_stored_as_none_after_one_ask():
    _result, stored, asked = _lane({"release_mbid": CASES["release_without_transliteration"], "titles": ["桜花抄"]})
    assert len(asked) == 1
    assert (stored[0]["transliteration_mbid"], stored[0]["media"]) == (None, [])


def test_a_release_whose_titles_need_no_latin_form_is_stored_without_asking():
    _result, stored, asked = _lane({"release_mbid": CASES["release_without_transliteration"],
                                    "titles": ["Kiss", "Вокзал", "Song’s — Remix"]})
    assert asked == [] and (stored[0]["transliteration_mbid"], stored[0]["language"]) == (None, "")


def test_a_failed_ask_stores_nothing_and_ends_the_pass():
    class Down:
        asked = 0

        def lookup_release_transliteration(self, _mbid):
            Down.asked += 1
            return {"classification": "provider_unavailable"}

    result, stored, _asked = _lane({"release_mbid": CASES["release_with_transliteration"], "titles": ["桜花抄"]},
                                   client=Down())
    assert (result, stored, Down.asked) == ({"processed": False, "state": "idle"}, [], 1)


def test_nothing_due_is_idle():
    assert _lane(None)[0] == {"processed": False, "state": "idle"}


def test_an_idle_lane_refreshes_due_latin_titles_and_reports_the_work():
    repository = _Repository(None)
    repository.latin_due = 3
    result = MusicBrainzAlbumReleaseProcessor(repository=repository, client=_replay_client(),
                                              now=lambda: NOW).process_next(worker_id="w")
    assert (result, repository.refreshed) == ({"processed": True, "state": "succeeded"}, 1)


def test_a_stored_answer_ends_the_pass_before_any_latin_refresh():
    repository = _Repository({"release_mbid": CASES["release_without_transliteration"], "titles": ["Kiss"]})
    MusicBrainzAlbumReleaseProcessor(repository=repository, client=_replay_client(), now=lambda: NOW).process_next(
        worker_id="w")
    assert len(repository.stored) == 1 and not hasattr(repository, "refreshed")
