"""Latin forms of track titles in other scripts (MusicBrainz Delivery 2, S7).

In the album details tracklist a title written in a script other than Latin always shows its
Latin form after it, "夜明け • Yoake"; a Latin title shows nothing. A Cyrillic title stays as it
is. Nor does a title that already reads in Latin show one: "Yoake (夜明け)".

The Latin form comes from MusicBrainz first: the Latin pseudo-release its "transl-tracklisting"
relationship links to the album's matched release, fetched once per release by the album
release lane and stored (0252). Without one, a title with kana falls back to cutlet, and one
of ideographs only by the album's evidence (0270):
to cutlet when MusicBrainz says Japanese, another of the album's titles has kana or the artist
is from Japan; else to pypinyin with tone marks ("exact pronunciation") when MusicBrainz says
Chinese or the artist is from China, Taiwan, Hong Kong or Macao; with neither, to nothing.
Both are in requirements.txt; an install without them shows no fallback. Other scripts (Korean,
Greek, Arabic…) show only MusicBrainz's form. Tags, keys and sorting keep the real titles;
search also finds a track by its Latin form folded like a query (0255, latin_search_key).

An album title gets its Latin form the same way, from the installed fallback by the same
evidence (0256): phone album rows show it under the title (approved b3-1d3) and
search finds the album by its folded key.

A corrected title shows its own Latin form: the title in the tags where that is one, else the form above.
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any

from music_app.services.tracklist_sections import local_disc_number, local_medium, untagged_disc

# Unicode blocks, so the decision never depends on a locale or a library version.
_LATIN = ((0x0041, 0x005A), (0x0061, 0x007A), (0x00AA, 0x00AA), (0x00BA, 0x00BA), (0x00C0, 0x02AF),
          (0x1D00, 0x1DBF), (0x1E00, 0x1EFF), (0x2C60, 0x2C7F), (0xA720, 0xA7FF), (0xAB30, 0xAB6F),
          (0xFF21, 0xFF3A), (0xFF41, 0xFF5A))
_CYRILLIC = ((0x0400, 0x052F), (0x1C80, 0x1C8F), (0x2DE0, 0x2DFF), (0xA640, 0xA69F))
# Kana letters. Not the middle dot and other marks of those blocks, which Chinese titles use too.
_KANA = ((0x3041, 0x3096), (0x309D, 0x309F), (0x30A1, 0x30FA), (0x30FC, 0x30FF), (0x31F0, 0x31FF),
         (0xFF66, 0xFF9F))
# CJK ideographs with 々 〆 〇, the extensions and the compatibility ideographs.
_HAN = ((0x3005, 0x3007), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0x20000, 0x3134F))
# The scripts Settings "Exclude languages" names besides kana and ideographs (D2 row 21).
_HANGUL = ((0x1100, 0x11FF), (0x3130, 0x318F), (0xA960, 0xA97F), (0xAC00, 0xD7FF), (0xFFA0, 0xFFDC))
_GREEK = ((0x0370, 0x03FF), (0x1F00, 0x1FFF))
_ARABIC = ((0x0600, 0x06FF), (0x0750, 0x077F), (0x08A0, 0x08FF), (0xFB50, 0xFDFF), (0xFE70, 0xFEFF))
_HEBREW = ((0x0590, 0x05FF), (0xFB1D, 0xFB4F))
_THAI = ((0x0E00, 0x0E7F),)
# An album's evidence (_READING_EVIDENCE): MusicBrainz languages, the artist's countries, kana.
_JAPANESE_LANGUAGES, _JAPANESE_COUNTRIES = ("jpn",), ("JP",)
_CHINESE_LANGUAGES, _CHINESE_COUNTRIES = ("zho", "cmn", "yue"), ("CN", "TW", "HK", "MO")


def _within(character: str, ranges: tuple[tuple[int, int], ...]) -> bool:
    code = ord(character)
    return any(start <= code <= end for start, end in ranges)


def _letters(text: object) -> list[str]:
    return [character for character in str(text or "") if character.isalpha()]


def needs_transliteration(title: object) -> bool:
    """A letter in any script but Latin and Cyrillic: Japanese, Chinese, Korean, Greek,
    Arabic… A title mixing Latin and Japanese needs one; digits and punctuation never do."""
    return _needs_transliteration(str(title or ""))


@lru_cache(maxsize=8192)
def _needs_transliteration(title: str) -> bool:
    return any(not _within(letter, _LATIN) and not _within(letter, _CYRILLIC) for letter in _letters(title))


def _has(text: object, ranges: tuple[tuple[int, int], ...]) -> bool:
    return any(_within(letter, ranges) for letter in _letters(text))


def _bracketed(text: object) -> tuple[str, list[str]]:
    """The text outside brackets, and each outermost bracket's content."""
    outside, groups, depth = "", [], 0
    for character in str(text or ""):
        if character in "([（［【":
            depth += 1
            if depth == 1:
                groups.append("")
                continue
        elif character in ")]）］】" and depth:
            depth -= 1
            if not depth:
                continue
        if depth:
            groups[-1] += character
        else:
            outside += character
    return outside, groups


def _reads_in_latin(title: object, latin: object) -> bool:
    """The title already gives its reading: Latin words with the original in brackets after
    them ("Mirai Kaido (未来カイド)"), or the original with that same Latin form in brackets
    ("夜明け (Yoake)"). Other Latin words are none: "Hello 世界", "夜明け (Live)", and a
    bracket opening with Latin ("(feat. 初音ミク)", "(Live at 武道館)")."""
    outside, groups = _bracketed(title)
    if not needs_transliteration(outside):
        openings = ("".join(_letters(group))[:1] for group in groups)
        return _has(outside, _LATIN) and any(needs_transliteration(opening) for opening in openings)
    reading = latin_search_key(_bracketed(latin)[0])
    return bool(reading) and reading in (latin_search_key(group) for group in groups)


# Loanwords cutlet's English spellings read as another word, in their music sense: a track,
# not a truck; a bass, not a base; an intro, not an "Introduction". Whole words only: cutlet
# applies an exception to a word its dictionary splits out.
_LOANWORD_SPELLINGS = {"トラック": "track", "ベース": "bass", "イントロ": "intro"}
# A middle dot (・ or its half-width form) reads as a space, not cutlet's "/".
_MIDDLE_DOT = re.compile("[・･]")


@lru_cache(maxsize=1)
def _cutlet():
    try:
        import cutlet
    except ImportError:
        return None
    try:
        # The defaults: Hepburn, foreign spellings.
        katsu = cutlet.Cutlet()
        for word, latin in _LOANWORD_SPELLINGS.items():
            katsu.add_exception(word, latin)
        return katsu
    except Exception:  # A missing dictionary: no fallback rather than a failed album page.
        logging.getLogger(__name__).warning("cutlet is installed but could not start; no Japanese fallback.")
        return None


# A run of Japanese text: kana, ideographs, CJK punctuation and full-width forms. Only these go
# to cutlet; the title's other text stays as written ("Jishō" is not cutlet's to spell, and it
# answers "?" for letters it does not know).
_JAPANESE_RUN = re.compile("[　-〿぀-ヿㇰ-ㇿ㐀-䶿一-鿿豈-﫿"
                           "＀-￯\U00020000-\U0003134f]+")


def _romaji(title: str) -> str | None:
    """Each Japanese run in romaji, the rest kept; None when cutlet cannot read a run: its "?", or a KeyError for a
    character whose reading its dictionary gives as the character itself."""
    katsu = _cutlet()
    if katsu is None:
        return None
    title = _MIDDLE_DOT.sub(" ", title)
    pieces, end = [], 0
    for run in _JAPANESE_RUN.finditer(title):
        try:
            latin = str(katsu.romaji(run.group()) or "").strip()
        except KeyError:
            return None
        if not latin or latin.count("?") > run.group().count("?"):
            return None
        # cutlet capitalizes the start of what it reads; mid-title that is not a sentence start.
        pieces += [title[end:run.start()], latin if run.start() == 0 else latin[:1].lower() + latin[1:]]
        end = run.end()
    return "".join(pieces + [title[end:]])


def _pinyin(title: str) -> str | None:
    try:
        from pypinyin import Style, lazy_pinyin
    except ImportError:
        return None
    text = ""
    for part in (part.strip() for part in lazy_pinyin(title, style=Style.TONE)):
        # Syllables and other words are spaced; punctuation stays against the word before it.
        if part:
            text += part if text and not any(character.isalnum() for character in part) else f" {part}"
    text = text.strip()
    return text[:1].upper() + text[1:]


def _album_reading(stored: Mapping[str, object] | None) -> str | None:
    """How the album's ideographs read: "japanese" on any Japanese evidence, else "chinese" on
    Chinese evidence, else None."""
    evidence = set(str((stored or {}).get("evidence") or "").split())
    if evidence & {"kana", *_JAPANESE_LANGUAGES, *_JAPANESE_COUNTRIES}:
        return "japanese"
    return "chinese" if evidence & {*_CHINESE_LANGUAGES, *_CHINESE_COUNTRIES} else None


def latin_form_language(original: object, *, reading: str | None = None, evidence: str | None = None) -> str:
    """The language a Latin form is from, by its original's script, for Settings "Exclude languages"
    (D2 row 21; the codes of appearance EXCLUDED_TRANSLITERATION_LANGUAGES). Kana is Japanese;
    ideographs read as the album or artist reads them, else Chinese; any script the list does
    not name is "other". ``evidence`` is a stored reading evidence ("kana jpn JP"), read as the
    album's reading."""
    if evidence is not None:
        reading = _album_reading({"evidence": evidence})
    if _has(original, _KANA) or (reading == "japanese" and _has(original, _HAN)):
        return "jpn"
    for language, ranges in (("kor", _HANGUL), ("zho", _HAN), ("ell", _GREEK), ("ara", _ARABIC),
                             ("heb", _HEBREW), ("tha", _THAI)):
        if _has(original, ranges):
            return language
    return "other"


def fallback_transliteration(title: object, *, reading: str | None) -> str | None:
    """The installed fallback's Latin form: cutlet for a title with kana, or with ideographs
    read as Japanese; pypinyin for ideographs read as Chinese. None for ideographs with no
    reading and any other script, when the library is missing, or when its answer is not Latin."""
    text = str(title or "").strip()
    if not needs_transliteration(text):
        return None
    if _has(text, _KANA) or (reading == "japanese" and _has(text, _HAN)):
        latin = _romaji(text)
    elif reading == "chinese" and _has(text, _HAN):
        latin = _pinyin(text)
    else:
        return None
    latin = str(latin or "").strip()
    return latin if latin and not needs_transliteration(latin) else None


def transliteration_media(release: Mapping[str, object]) -> list[dict[str, object]]:
    """The stored form of a pseudo-release's tracklist (lookup_release_tracklist's release):
    each medium's position and its tracks' positions and titles."""
    return [{"position": int(medium.get("position") or 1),
             "tracks": [{"position": int(track.get("position") or 0), "title": str(track.get("title") or "")}
                        for track in medium.get("tracks") or [] if isinstance(track, Mapping)]}
            for medium in release.get("media") or [] if isinstance(medium, Mapping)]


def _musicbrainz_titles(tracks: list[Mapping[str, object]], stored: Mapping[str, object] | None,
                        ) -> dict[tuple[int, int], str]:
    """Each local (disc, track) and its title on the stored pseudo-release, paired as the data
    correction pairs tracks with the matched edition (album_track_pairing): through the stored
    pairing, by position when an exact order stored none (one disc of a larger release
    starts at its ``disc_position``), never when the pairing is ambiguous or not yet made."""
    media = (stored or {}).get("media")
    if isinstance(media, str):
        media = json.loads(media)
    remote = {(int(medium.get("position") or 1), int(track.get("position") or 0)): str(track.get("title") or "")
              for medium in media or [] for track in medium.get("tracks") or []}
    return {local: remote[place] for local, place in _release_places(tracks, stored).items() if remote.get(place)}


def _release_places(tracks: list[Mapping[str, object]], stored: Mapping[str, object] | None,
                    ) -> dict[tuple[int, int], tuple[int, int]]:
    """Each local (disc, track) and its (medium, position) on the decided release, as
    ``_musicbrainz_titles`` pairs them; none while the pairing is ambiguous or not yet made."""
    quality = (stored or {}).get("match_quality")
    if quality not in {"order_exact", "reordered"}:
        return {}
    pairing = stored.get("pairing") or {}
    first_medium = int(stored.get("disc_position") or 1)
    disc_numbers = [track.get("disc_number") for track in tracks]
    untagged = untagged_disc(disc_numbers)
    places = {}
    for track in tracks:
        local = (local_disc_number(track.get("disc_number"), untagged), int(track.get("track_number") or 0))
        place = pairing.get(local) if quality == "reordered" or pairing else (
            first_medium + local_medium(local[0], disc_numbers), local[1])
        if place:
            places[local] = tuple(place)
    return places


def track_translations(tracks: Iterable[Mapping[str, object]], *, stored: Mapping[str, object] | None = None,
                       ) -> dict[tuple[int, int], str]:
    """The translation to show under each local (disc, track) whose title is in another script (matcher 12):
    the title of the same recording on a Latin-titled edition of the decided release's group, from the
    group's stored editions (0408). One edition gives every title: of the editions holding every such
    recording under a Latin title, the titles most of them share (a lone romanized or other-language
    edition does not lead), the first in the group's order on a tie."""
    tracks = [track for track in tracks if isinstance(track, Mapping)]
    wanted = [track for track in tracks if needs_transliteration(track.get("title"))]
    releases = (stored or {}).get("group_releases") or []
    if isinstance(releases, str):
        releases = json.loads(releases)
    decided = next((entry for entry in releases if entry.get("release_mbid") == (stored or {}).get("release_mbid")), None)
    if not wanted or decided is None:
        return {}
    places = _release_places(tracks, stored)
    untagged = untagged_disc(track.get("disc_number") for track in tracks)
    recordings = {}
    for track in wanted:
        local = (local_disc_number(track.get("disc_number"), untagged), int(track.get("track_number") or 0))
        held = (decided.get("tracks") or {}).get("%d:%d" % places[local]) if local in places else None
        if not held or not held[0]:
            return {}
        recordings[local] = held[0]
    shared: Counter[tuple[str, ...]] = Counter()
    for entry in releases:
        if entry is decided:
            continue
        titles = {held[0]: str(held[1] or "").strip() for held in (entry.get("tracks") or {}).values() if held and held[0]}
        named = tuple(titles.get(recording, "") for recording in recordings.values())
        if all(named) and not any(needs_transliteration(title) for title in named):
            shared[named] += 1
    if not shared:
        return {}
    return dict(zip(recordings, shared.most_common(1)[0][0]))


# A long vowel written out or not ("Toudai" / "Todai"): the same reading.
_LONG_VOWELS = re.compile(r"(?:ou|oo|uu|aa|ii|ee)")
# How nearly two readings agree to be one title: one slip in about ten letters.
_READING_SHARE = 0.85


@lru_cache(maxsize=4096)
def _reading_key(title: str) -> str | None:
    """A Japanese title's romaji, folded and with long vowels shortened; None when it holds no
    Japanese or cutlet cannot read it."""
    if not _JAPANESE_RUN.search(title) or not _has(title, _KANA + _HAN):
        return None
    latin = _romaji(_bracketed(title)[0] or title)
    return _LONG_VOWELS.sub(lambda found: found.group()[0], latin_search_key(latin)) if latin else None


@lru_cache(maxsize=8192)
def _latin_reading_key(title: str) -> str:
    """A Latin title outside its brackets, folded as ``_reading_key`` folds a reading."""
    return _LONG_VOWELS.sub(lambda found: found.group()[0], latin_search_key(_bracketed(title)[0]))


def romaji_reads_as(local: object, remote: object, share: float = _READING_SHARE) -> bool:
    """A title in Latin letters that reads as a Japanese one (matcher 12): the Japanese title's romaji
    and the Latin title, outside its brackets (an English translation), agree with long vowels written
    or not and spacing aside ("Aoi Todai" is 青い灯台, read "Aoi toudai"); ``share`` of the letters
    agree."""
    latin_text, japanese = str(local or ""), str(remote or "")
    if needs_transliteration(latin_text) == needs_transliteration(japanese):
        # Two Latin titles hold no Japanese to read, and two others no Latin title.
        return False
    if needs_transliteration(latin_text):
        latin_text, japanese = japanese, latin_text
    reading, latin = _reading_key(japanese), _latin_reading_key(latin_text)
    if not reading or len(latin) < 3:
        return False
    return reading == latin or SequenceMatcher(None, reading, latin).ratio() >= share


def latin_search_key(text: object) -> str:
    """A Latin form or a search query folded alike (0255): without tone marks or accents,
    lower case, letters and digits only, so "Tiān mén", "tian men" and "tianmen" meet."""
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(character for character in decomposed.casefold()
                   if character.isascii() and character.isalnum())


def track_transliterations(tracks: Iterable[Mapping[str, object]], *, stored: Mapping[str, object] | None = None,
                           ) -> dict[tuple[int, int], str]:
    """The Latin form to show beside each local (disc, track) whose title needs one:
    MusicBrainz's stored pseudo-release title first, else the installed fallback, reading
    ideographs by the album's evidence."""
    tracks = [track for track in tracks if isinstance(track, Mapping)]
    wanted = [track for track in tracks if needs_transliteration(track.get("title"))]
    if not wanted:
        return {}
    musicbrainz = _musicbrainz_titles(tracks, stored)
    reading = _album_reading(stored)
    shown = {}
    untagged = untagged_disc(track.get("disc_number") for track in tracks)
    for track in wanted:
        local = (local_disc_number(track.get("disc_number"), untagged), int(track.get("track_number") or 0))
        latin = musicbrainz.get(local)
        if not latin or needs_transliteration(latin):
            latin = fallback_transliteration(track.get("title"), reading=reading)
        if latin and not _reads_in_latin(track.get("title"), latin):
            shown[local] = latin.strip()
    return shown


def _tag_or_latin_form(tag: object, title: object, latin: str | None) -> str | None:
    """The Latin form beside a corrected title: the tag it replaces where that is the title in Latin letters (as
    ``latin`` spells it, or as it reads), so that a known spelling stays on the screen, else ``latin``."""
    text = str(tag or "").strip()
    if not _has(text, _LATIN) or needs_transliteration(text) or _reads_in_latin(title, text):
        return latin
    key = _latin_reading_key(text)
    return text if key and latin and key == _latin_reading_key(latin) or romaji_reads_as(text, title) else latin


def album_title_transliteration(title: object, *, stored: Mapping[str, object] | None = None) -> str | None:
    """The Latin form to show under an album title that needs one: the installed fallback,
    reading ideographs by the album's evidence.
    MusicBrainz stores no Latin release title, so there is no MusicBrainz form to prefer."""
    latin = fallback_transliteration(title, reading=_album_reading(stored))
    return None if not latin or _reads_in_latin(title, latin) else latin


def stored_transliteration(connection: Any, album_id: object) -> dict[str, object] | None:
    """What the album's readings are made from: the evidence for its ideographs and, from its
    certain release's stored answer, the Latin pseudo-release with the track pairing."""
    from music_app.services.musicbrainz_enrichment_postgres import _row_mapping
    from music_app.services.musicbrainz_release_identity_postgres import parse_track_pairing

    row = connection.execute(
        f"""
        select decision.release_mbid::text as release_mbid, decision.match_quality, decision.track_pairing,
               decision.track_order_differs, decision.disc_position, transliteration.media,
               editions.releases as group_releases, {_READING_EVIDENCE} as evidence
        from library.local_albums albums{_EVIDENCE_JOINS}
        left join integration.musicbrainz_release_group_editions editions
          on editions.release_group_mbid = decision.release_group_mbid
        where albums.id = %(album_id)s
        """,
        {"album_id": album_id},
    ).fetchone()
    if not row:
        return None
    row = _row_mapping(row)
    return {**(parse_track_pairing(row) or {}), "disc_position": row.get("disc_position"), "media": row.get("media"),
            "release_mbid": row.get("release_mbid"), "group_releases": row.get("group_releases"),
            "evidence": row.get("evidence") or ""}


def apply_track_transliterations(connection: Any, album: dict[str, object] | None, *,
                                 album_id: object) -> dict[str, object] | None:
    """Name each track row's Latin form (``title_transliteration``) and translation (``title_translation``,
    ``track_translations``) where its title needs one. The stored MusicBrainz forms are read, in one
    keyed statement, only for an album that has such a title."""
    rows = [row for row in (album or {}).get("track_rows") or [] if isinstance(row, dict)]
    # A song's corrected title, by its file: shown in place of the tag's, so with a Latin form of its own.
    corrected = {str(track.get("path") or track.get("cue_segment_ref") or ""): track
                 for track in (album or {}).get("tracks") or []
                 if isinstance(track, dict) and needs_transliteration(track.get("display_title"))}
    if not album_id or not corrected and not any(needs_transliteration(row.get("title")) for row in rows):
        return album
    stored = stored_transliteration(connection, album_id)
    shown = track_transliterations(rows, stored=stored)
    translated = track_translations(rows, stored=stored)
    reading = _album_reading(stored)
    untagged = untagged_disc(row.get("disc_number") for row in rows)
    for row in rows:
        place = (local_disc_number(row.get("disc_number"), untagged), int(row.get("track_number") or 0))
        if translated.get(place):
            row["title_translation"] = translated[place]
        latin = shown.get(place)
        if latin:
            row["title_transliteration"] = latin
            row["title_transliteration_language"] = latin_form_language(row.get("title"), reading=reading)
    if corrected:
        _apply_corrected_transliterations(rows, corrected, stored=stored, untagged=untagged)
    return album


def _row_file(row: Mapping[str, object]) -> str:
    return str(row.get("path") or row.get("track_ref") or "")


def _apply_corrected_transliterations(rows: list[dict[str, object]], corrected: Mapping[str, dict[str, object]], *,
                                      stored: Mapping[str, object] | None, untagged: int) -> None:
    """Name each corrected title's Latin form on its track (``display_title_transliteration``)."""
    shown_rows = [{**row, "title": track["display_title"]} if (track := corrected.get(_row_file(row))) else row
                  for row in rows]
    shown = track_transliterations(shown_rows, stored=stored)
    reading = _album_reading(stored)
    for row in rows:
        track = corrected.get(_row_file(row))
        if track is None:
            continue
        place = (local_disc_number(row.get("disc_number"), untagged), int(row.get("track_number") or 0))
        if latin := _tag_or_latin_form(row.get("title"), track["display_title"], shown.get(place)):
            track["display_title_transliteration"] = latin
            track["display_title_transliteration_language"] = latin_form_language(track["display_title"],
                                                                                  reading=reading)


# A character beyond Latin, Cyrillic and general punctuation: the refreshes' coarse test for a
# title that may need a Latin form (needs_transliteration decides exactly). Every title it
# matches keeps a row, a null one when it needs no form ("Intro ♪", "★"), so it is not due again.
# 0255 and 0256 index exactly these titles with this pattern written identically, so it is
# inlined into the SQL (never a parameter): an idle pass then reads only those few titles and
# the stored rows, not every track (0.9-2.1 s per pass on a 163k-track library before).
_BEYOND_LATIN = r"[^\x01-\u024f\u0400-\u052f\u1e00-\u1eff\u2000-\u206f]"
_BEYOND_LATIN_RE = re.compile(_BEYOND_LATIN)
_SOURCE_UPDATED_AT = "greatest(decision.updated_at, transliteration.updated_at)"
_SOURCE_JOINS = """
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = albums.library_id and decision.album_key = albums.album_key and decision.state = 'release'
    left join integration.musicbrainz_release_transliterations transliteration
      on transliteration.release_mbid = decision.release_mbid"""
# The album's artist is the decided one, else the artist's settled match; never a candidate.
_EVIDENCE_JOINS = _SOURCE_JOINS + """
    left join library.local_album_artist_identities album_artist
      on album_artist.library_id = albums.library_id and album_artist.album_key = albums.album_key
    left join library.local_artist_musicbrainz_matches artist_match
      on artist_match.library_id = albums.library_id and artist_match.local_artist_id = albums.artist_id
     and artist_match.state = 'matched'"""
_KANA_PATTERN = "[" + "".join(f"\\u{start:04x}-\\u{end:04x}" for start, end in _KANA) + "]"
# What _album_reading reads, as space-separated words ("kana jpn JP"). The rows keep it and are
# redone when it differs: evidence arrives late, and a country's observed_at moves on every
# re-check. Every kana title passes the coarse test, so only the indexed titles are read.
_READING_EVIDENCE = f"""concat_ws(' ',
      case when albums.title ~ '{_KANA_PATTERN}' or exists (
          select 1 from library.local_tracks titled
          where titled.library_id = albums.library_id and titled.album_id = albums.id
            and titled.title ~ '{_BEYOND_LATIN}' and titled.title ~ '{_KANA_PATTERN}')
        then 'kana' end,
      case when transliteration.language in {(*_JAPANESE_LANGUAGES, *_CHINESE_LANGUAGES)}
        then transliteration.language end,
      (select string_agg(country.country_code, ' ' order by country.country_code)
       from integration.musicbrainz_artist_countries country
       where country.artist_mbid = coalesce(album_artist.artist_mbid, artist_match.artist_mbid)
         and country.country_code in {(*_JAPANESE_COUNTRIES, *_CHINESE_COUNTRIES)}))"""

# Albums with a track whose title may need a Latin form and no row for it (the partial index),
# or with a row whose title, release decision, MusicBrainz answer or album's reading evidence
# changed since it was made (compared as stored values, never clocks; the evidence once per album).
_DUE_LATIN_ALBUMS_SQL = f"""
    with due as (
      select tracks.album_id from library.local_tracks tracks
      where tracks.library_id = any(%(library_ids)s) and tracks.title ~ '{_BEYOND_LATIN}'
        and not exists (select 1 from library.local_track_latin_titles latin where latin.track_id = tracks.id)
      union
      select tracks.album_id from library.local_track_latin_titles latin
      join library.local_tracks tracks on tracks.id = latin.track_id
      join library.local_albums albums on albums.id = tracks.album_id{_SOURCE_JOINS}
      where latin.library_id = any(%(library_ids)s)
        and (latin.source_title is distinct from tracks.title
             or latin.source_updated_at is distinct from {_SOURCE_UPDATED_AT})
      union
      select albums.id from (
        select distinct tracks.album_id, latin.reading_evidence from library.local_track_latin_titles latin
        join library.local_tracks tracks on tracks.id = latin.track_id
        where latin.library_id = any(%(library_ids)s)
      ) made
      join library.local_albums albums on albums.id = made.album_id{_EVIDENCE_JOINS}
      where made.reading_evidence is distinct from {_READING_EVIDENCE}
    )
    select albums.id as album_id, albums.library_id, albums.album_key,
           {_SOURCE_UPDATED_AT} as source_updated_at, {_READING_EVIDENCE} as reading_evidence
    from due
    join library.local_albums albums on albums.id = due.album_id{_EVIDENCE_JOINS}
    order by albums.id
    limit %(limit)s
"""


def refresh_latin_titles(connection: Any, *, library_ids: list[int], limit: int) -> list[str]:
    """Store the shown Latin form and its search key of each track of up to ``limit`` due
    albums (0255); a track the coarse test passes over keeps no row, one needing no form or
    with no known form a null one. Returns the refreshed albums' keys."""
    from music_app.services.musicbrainz_enrichment_postgres import _row_mapping

    albums = [_row_mapping(row) for row in connection.execute(
        _DUE_LATIN_ALBUMS_SQL, {"library_ids": library_ids, "limit": limit}).fetchall()]
    for album in albums:
        tracks = [_row_mapping(row) for row in connection.execute(
            "select id, disc_number, track_number, title from library.local_tracks where album_id = %(album_id)s",
            {"album_id": album["album_id"]}).fetchall()]
        shown = track_transliterations(tracks, stored=stored_transliteration(connection, album["album_id"]))
        untagged = untagged_disc(track.get("disc_number") for track in tracks)
        rows = []
        for track in tracks:
            if not _BEYOND_LATIN_RE.search(str(track.get("title") or "")):
                continue
            latin = shown.get((local_disc_number(track.get("disc_number"), untagged),
                               int(track.get("track_number") or 0))) \
                if needs_transliteration(track.get("title")) else None
            key = latin_search_key(latin) or None
            rows.append({"track_id": track["id"], "title": str(track.get("title") or ""),
                         "latin": latin if key else None, "key": key})
        connection.execute(
            "delete from library.local_track_latin_titles where track_id = any(%(track_ids)s)"
            " and track_id <> all(%(kept)s)",
            {"track_ids": [track["id"] for track in tracks], "kept": [row["track_id"] for row in rows]})
        for row in rows:
            connection.execute(
                "insert into library.local_track_latin_titles (track_id, library_id, source_title, latin, search_key,"
                " source_updated_at, reading_evidence) values (%(track_id)s, %(library_id)s, %(title)s, %(latin)s,"
                " %(key)s, %(source)s, %(evidence)s)"
                " on conflict (track_id) do update set source_title = excluded.source_title, latin = excluded.latin,"
                " search_key = excluded.search_key, source_updated_at = excluded.source_updated_at,"
                " reading_evidence = excluded.reading_evidence",
                {**row, "library_id": album["library_id"], "source": album["source_updated_at"],
                 "evidence": album["reading_evidence"]})
    return [str(album["album_key"]) for album in albums]


# Albums whose shown title (the corrected one, else the tag's) may need a Latin form and no row for it (the partial
# indexes, 0256 and 0775), or with a row
# whose title, release decision, MusicBrainz answer or reading evidence changed since it was
# made (compared as stored values, never clocks). As for tracks (0255).
_DUE_LATIN_ALBUM_TITLES_SQL = f"""
    with due as (
      select albums.id as album_id from library.local_albums albums
      where albums.library_id = any(%(library_ids)s) and albums.title ~ '{_BEYOND_LATIN}'
        and coalesce(albums.corrected_title, albums.title) ~ '{_BEYOND_LATIN}'
        and not exists (select 1 from library.local_album_latin_titles latin where latin.album_id = albums.id)
      union
      select albums.id from library.local_albums albums
      where albums.library_id = any(%(library_ids)s) and albums.corrected_title ~ '{_BEYOND_LATIN}'
        and not exists (select 1 from library.local_album_latin_titles latin where latin.album_id = albums.id)
      union
      select albums.id from library.local_album_latin_titles latin
      join library.local_albums albums on albums.id = latin.album_id{_EVIDENCE_JOINS}
      where latin.library_id = any(%(library_ids)s)
        and (latin.source_title is distinct from coalesce(albums.corrected_title, albums.title)
             or latin.source_updated_at is distinct from {_SOURCE_UPDATED_AT}
             or latin.reading_evidence is distinct from {_READING_EVIDENCE})
    )
    select albums.id as album_id, albums.library_id, albums.album_key,
           coalesce(albums.corrected_title, albums.title) as title, albums.title as tag_title,
           {_SOURCE_UPDATED_AT} as source_updated_at, {_READING_EVIDENCE} as reading_evidence
    from due
    join library.local_albums albums on albums.id = due.album_id{_EVIDENCE_JOINS}
    order by albums.id
    limit %(limit)s
"""


def refresh_album_latin_titles(connection: Any, *, library_ids: list[int], limit: int) -> list[str]:
    """Store the shown Latin title and its search key of up to ``limit`` due albums (0256), as
    for tracks: a title the coarse test passes over keeps no row, one needing no form or with
    no known form a null one. Returns the refreshed albums' keys."""
    from music_app.services.musicbrainz_enrichment_postgres import _row_mapping

    albums = [_row_mapping(row) for row in connection.execute(
        _DUE_LATIN_ALBUM_TITLES_SQL, {"library_ids": library_ids, "limit": limit}).fetchall()]
    for album in albums:
        title = str(album.get("title") or "")
        if not _BEYOND_LATIN_RE.search(title):
            connection.execute("delete from library.local_album_latin_titles where album_id = %(album_id)s",
                               {"album_id": album["album_id"]})
            continue
        latin = _tag_or_latin_form(album.get("tag_title"), title, album_title_transliteration(
            title, stored=stored_transliteration(connection, album["album_id"]))) \
            if needs_transliteration(title) else None
        key = latin_search_key(latin) or None
        connection.execute(
            "insert into library.local_album_latin_titles (album_id, library_id, source_title, latin, search_key,"
            " source_updated_at, reading_evidence) values (%(album_id)s, %(library_id)s, %(title)s, %(latin)s,"
            " %(key)s, %(source)s, %(evidence)s)"
            " on conflict (album_id) do update set source_title = excluded.source_title, latin = excluded.latin,"
            " search_key = excluded.search_key, source_updated_at = excluded.source_updated_at,"
            " reading_evidence = excluded.reading_evidence",
            {"album_id": album["album_id"], "library_id": album["library_id"], "title": title,
             "latin": latin if key else None, "key": key, "source": album["source_updated_at"],
             "evidence": album["reading_evidence"]})
    return [str(album["album_key"]) for album in albums]
