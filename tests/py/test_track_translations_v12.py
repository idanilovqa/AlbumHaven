"""Matcher 12: a release in another script keeps a Latin-titled edition's titles of the same recordings as
translations, shown dimmed under each title."""
from __future__ import annotations

from music_app.services.track_transliteration import track_translations

DECIDED = "00000000-0000-4000-8000-0000000000d1"
ORIGINAL = ["森の歌", "風の神", "旅立ち"]
ENGLISH = ["Song of the Forest", "The Wind God", "Departure"]


def _entry(mbid, titles, recordings=("r1", "r2", "r3")):
    return {"release_mbid": mbid, "title": "x",
            "tracks": {f"1:{n}": [recording, title] for n, (recording, title) in enumerate(zip(recordings, titles), 1)}}


def _stored(*others):
    return {"release_mbid": DECIDED, "match_quality": "order_exact", "pairing": {}, "disc_position": None,
            "media": [{"position": 1, "tracks": [{"position": n, "title": t} for n, t in enumerate(ORIGINAL, 1)]}],
            "group_releases": [_entry(DECIDED, ORIGINAL), *others]}


def _tracks(titles=ORIGINAL):
    return [{"disc_number": 1, "track_number": n, "title": t} for n, t in enumerate(titles, 1)]


def test_a_latin_edition_of_the_same_recordings_gives_each_original_title_its_translation():
    stored = _stored(_entry("e1", ["Mori no Uta", "Kaze no Kami", "Tabidachi"]), _entry("e2", ENGLISH),
                     _entry("e3", ["La canción del bosque", "El dios del viento", "La partida"]), _entry("e4", ENGLISH))
    # The titles most Latin editions share lead: a lone romanized or other-language edition does not.
    assert track_translations(_tracks(), stored=stored) == {
        (1, 1): "Song of the Forest", (1, 2): "The Wind God", (1, 3): "Departure"}


def test_no_translation_for_latin_titles_other_recordings_an_edition_missing_a_song_or_an_unsure_pairing():
    assert track_translations(_tracks(ENGLISH), stored=_stored(_entry("e2", ENGLISH))) == {}
    assert track_translations(_tracks(), stored=_stored(_entry("e2", ENGLISH, ("r1", "r9", "r3")))) == {}
    assert track_translations(_tracks(), stored=_stored(_entry("e5", ENGLISH[:2], ("r1", "r2")))) == {}
    assert track_translations(_tracks(), stored={**_stored(_entry("e2", ENGLISH)), "match_quality": "ambiguous"}) == {}


def test_album_details_rows_carry_the_translation_in_the_one_read_the_latin_forms_take():
    import json
    import types

    from music_app.services.track_transliteration import apply_track_transliterations

    stored = _stored(_entry("e2", ENGLISH))

    class Connection:
        queries = 0

        def execute(self, _sql, _params):
            Connection.queries += 1
            return types.SimpleNamespace(fetchone=lambda: {
                "evidence": "kana", "release_mbid": DECIDED, "match_quality": "order_exact", "track_pairing": [],
                "track_order_differs": False, "disc_position": None, "media": json.dumps(stored["media"]),
                "group_releases": json.dumps(stored["group_releases"])})

    album = {"track_rows": _tracks()}
    apply_track_transliterations(Connection(), album, album_id=7)
    assert [row.get("title_translation") for row in album["track_rows"]] == ENGLISH
    assert Connection.queries == 1
