from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Callable

from music_app.services import music_identity_matching as identity_matching
from music_app.services.edition_title_normalization import names_edition, says_edition, without_edition_words


contains_cyrillic = identity_matching.contains_cyrillic
transliterate_cyrillic = identity_matching.transliterate_cyrillic
replace_search_symbols = identity_matching.replace_search_symbols
normalize = identity_matching.normalize_search_text
similarity = identity_matching.artist_identity_similarity
incompatible_artist_identity_markers = identity_matching.incompatible_artist_identity_markers
canonical_artist_identity = identity_matching.canonical_artist_identity
same_artist_identity = identity_matching.same_artist_identity
automatic_artist_identity_match_allowed = identity_matching.automatic_artist_identity_match_allowed


_ALBUM_VARIANT_KEYWORDS = (
    "anniversary",
    "bonus",
    "deluxe",
    "edition",
    "expanded",
    "feat",
    "feature",
    "featured",
    "featuring",
    "ft",
    "instrumental",
    "mix",
    "mono",
    "remaster",
    "remastered",
    "remix",
    "remixed",
    "remixes",
    "remixing",
    "reissue",
    "single",
    "stereo",
    "soundtrack",
    "svenska",
    "swedish",
    "version",
    "ep",
)
_FEATURE_VARIANT_KEYWORDS = {"feat", "feature", "featured", "featuring", "ft"}
_MIX_VARIANT_KEYWORDS = {"mix", "mixed", "mixes", "mixing"}
_REMASTER_VARIANT_KEYWORDS = {"remaster", "remastered"}
_REMIX_VARIANT_KEYWORDS = {"remix", "remixed", "remixes", "remixing"}
# Which words name an edition is ``edition_title_normalization``'s rule. The lists below are for searching alone: a
# cover is the same whatever the album was sold in, so packaging counts as an edition here and never in a tag, and a
# note that also names another recording or part stays whole, where a tag's title keeps that half of it.

# Beside the single, EP, mix and guest words of ``incompatible_album_variant_markers`` and a numbered part.
_OTHER_RECORDING = re.compile(
    r"\b(?:live|concert|unplugged|demos?|acoustic|instrumentals?|karaoke|soundtracks?|singles|eps|sessions?|guests?|covers"
    r"|" + "|".join(map(normalize, ("живое", "живая", "живой", "ремикс", "саундтрек", "сингл", "часть")))
    + r"|(?:" + "|".join(map(normalize, ("концерт", "акустич", "инструментал", "сесси"))) + r")\w*"
    r"|" + normalize("том") + r" (?:\d+|[ivx]+))\b"
)
# Without the word "edition", a trailing bracket is an edition or packaging note only when every word in it names an
# edition, is listed here or is a number, and at least one names the edition or the packaging. An unlisted word (live,
# volume, a language) keeps the bracket. The edition tag needs no such name: any listed word in it is about the edition.
_PACKAGING_NAMES = {
    "bonus", "boxset", "cd", "collector", "collectors", "digibook", "digipac", "digipack", "digipak", "disc", "disk",
    "jewelcase", "lp", "mediabook", "pressing", "slipcase", "special", "vinyl",
}
_PACKAGING_DETAILS = {
    "2lp", "2cd", "3cd", "amazon", "bandcamp", "bit", "blu", "box", "case", "colored", "coloured", "definitive", "dvd",
    "eu", "europe", "european", "exclusive", "first", "gatefold", "import", "itunes", "japan", "jewel", "mailorder",
    "of", "original", "press", "ray", "s", "set", "store", "the", "tour", "track", "tracks", "uk", "us", "usa", "with",
    *map(normalize, ("коллекционное", "лимитированное", "ограниченное", "подарочное", "расширенное", "специальное")),
}
# "Japanese Edition" names a region; "Japanese Version" names a language.
_REGION_EDITION_NOTE = re.compile(r"\bjapanese (?=(?:\w+ )*(?:edition|pressing|import)\b)")
# "LP 2" numbers a band's album, not a pressing.
_NUMBERED_LP = re.compile(r"\blp \d")
_TRAILING_BRACKET = re.compile(r"\s*(?:\(([^()]*)\)|\[([^\[\]]*)\]|\{([^{}]*)\})\s*$")
# The last words after " - " or ": ".
_TRAILING_TAIL = re.compile(r"(?:\s+[-–—]|:)\s+((?:(?!\s[-–—]\s|:\s)[^()\[\]{}])+)$")
# match_score counts a release more than this many years away as another one.
_NEAR_RELEASE_YEARS = 3
_VARIOUS_ARTIST_KEYS = {"va", "v a", "various", "various artist", "various artists"}
_LANGUAGE_VARIANT_ALIASES = {
    "chinese": "chinese",
    "danish": "danish",
    "dansk": "danish",
    "dutch": "dutch",
    "finnish": "finnish",
    "french": "french",
    "german": "german",
    "italian": "italian",
    "japanese": "japanese",
    "korean": "korean",
    "norwegian": "norwegian",
    "polish": "polish",
    "portuguese": "portuguese",
    "russian": "russian",
    "spanish": "spanish",
    "svenska": "swedish",
    "swedish": "swedish",
}
_LANGUAGE_VERSION = re.compile(rf"\b(?:english|{'|'.join(_LANGUAGE_VARIANT_ALIASES)})(?: \w+)? version\b")
_COLLABORATION_SEPARATOR_RE = re.compile(
    r"\s*,\s*|\s+(?:with|feat(?:uring)?\.?|ft\.?)\s+|\s+&\s+",
    re.IGNORECASE,
)
_SIMPLE_NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
AUTOMATIC_PRIMARY_PROVIDER_ORDER = ("apple", "deezer", "youtube_music", "spotify")
EARLY_MANUAL_PRIMARY_PROVIDER_ORDER = ("apple", "deezer")
MANUAL_PRIMARY_PROVIDER_ORDER = ("apple", "deezer", "youtube_music", "spotify")
APPLE_SUFFICIENT_COVER_EDGE = 1200
MIN_AUTHORITATIVE_COVER_EDGE = 1200


def parse_year(value: object) -> int | None:
    if value is None:
        return None
    match = re.search(r"(19|20)\d{2}", str(value))
    if not match:
        return None
    try:
        return int(match.group(0))
    except ValueError:
        return None


def canonical_album_title(value: str) -> str:
    working = re.sub(
        r"(?<![A-Za-z0-9])e\s*\.\s*p\.?(?![A-Za-z0-9])",
        "EP",
        transliterate_cyrillic(value or ""),
        flags=re.IGNORECASE,
    )
    working = re.sub(
        r"\s*[\(\[\{][^)\]\}]*\b(?:"
        + "|".join(_ALBUM_VARIANT_KEYWORDS)
        + r")\b[^)\]\}]*[\)\]\}]",
        "",
        working,
        flags=re.IGNORECASE,
    )
    working = re.sub(
        r"\s*[-:]\s*(?:"
        + "|".join(_ALBUM_VARIANT_KEYWORDS)
        + r")\b.*$",
        "",
        working,
        flags=re.IGNORECASE,
    )
    return normalize(working)


def _parse_simple_roman_numeral(value: str) -> int | None:
    text = str(value or "").strip().upper()
    if not text or not re.fullmatch(r"[IVX]+", text):
        return None
    values = {"I": 1, "V": 5, "X": 10}
    total = 0
    previous = 0
    for char in reversed(text):
        current = values.get(char, 0)
        if current < previous:
            total -= current
        else:
            total += current
            previous = current
    return total if total > 0 else None


def _parse_simple_number_word(value: str) -> int | None:
    return _SIMPLE_NUMBER_WORDS.get(str(value or "").strip().casefold())


def extract_album_part_marker(value: str) -> int | None:
    text = transliterate_cyrillic(value or "")
    if not text:
        return None
    match = re.search(
        r"\b(?:pt|part|volume|vol|book)\.?\s*([0-9]+|[ivx]+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
        text,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    raw_marker = str(match.group(1) or "").strip()
    if raw_marker.isdigit():
        try:
            return int(raw_marker)
        except ValueError:
            return None
    word_value = _parse_simple_number_word(raw_marker)
    if word_value is not None:
        return word_value
    return _parse_simple_roman_numeral(raw_marker)


def canonical_album_title_without_part_marker(value: str) -> str:
    text = transliterate_cyrillic(value or "")
    text = re.sub(
        r"\b(?:pt|part|volume|vol|book)\.?\s*(?:[0-9]+|[ivx]+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\s+", " ", text).strip()
    return canonical_album_title(text)


def terminal_album_sequence(value: str) -> tuple[str, int | None]:
    normalized = canonical_album_title(value)
    base, separator, raw_marker = normalized.rpartition(" ")
    if not separator or not base or not raw_marker:
        return normalized, None
    if raw_marker.isdigit():
        return base, int(raw_marker)
    marker = _parse_simple_roman_numeral(raw_marker)
    if marker is None:
        return normalized, None
    return base, marker


def normalize_edition(value: str) -> str:
    return normalize(transliterate_cyrillic(value or ""))


def build_query_variants(
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
) -> list[tuple[str, str, str | None, int | None]]:
    variants = [(artist, album, edition, year)]
    plain_language_album = re.sub(
        r"\s*[\(\[\{]\s*(?:svenska|swedish)\s*[\)\]\}]\s*$",
        "",
        album,
        flags=re.IGNORECASE,
    ).strip()
    if plain_language_album and plain_language_album != album.strip():
        variants.append((artist, plain_language_album, edition, year))
    translit_artist = transliterate_cyrillic(artist)
    translit_album = transliterate_cyrillic(album)
    translit_edition = transliterate_cyrillic(edition or "")
    symbol_artist = replace_search_symbols(artist)
    symbol_album = replace_search_symbols(album)
    symbol_edition = replace_search_symbols(edition or "")
    translit_symbol_artist = transliterate_cyrillic(symbol_artist)
    translit_symbol_album = transliterate_cyrillic(symbol_album)
    translit_symbol_edition = transliterate_cyrillic(symbol_edition)

    if (
        (symbol_artist.strip() and symbol_artist != artist)
        or (symbol_album.strip() and symbol_album != album)
        or (symbol_edition.strip() and symbol_edition != (edition or ""))
    ):
        variants.append((symbol_artist or artist, symbol_album or album, symbol_edition or edition, year))
    if contains_cyrillic(artist) or contains_cyrillic(album):
        if (
            (translit_artist.strip() and translit_artist != artist)
            or (translit_album.strip() and translit_album != album)
            or (translit_edition.strip() and translit_edition != (edition or ""))
        ):
            variants.append((translit_artist or artist, translit_album or album, translit_edition or edition, year))
        if (
            (translit_symbol_artist.strip() and translit_symbol_artist != artist)
            or (translit_symbol_album.strip() and translit_symbol_album != album)
            or (translit_symbol_edition.strip() and translit_symbol_edition != (edition or ""))
        ):
            variants.append(
                (
                    translit_symbol_artist or artist,
                    translit_symbol_album or album,
                    translit_symbol_edition or edition,
                    year,
                )
            )
    elif (
        (translit_symbol_artist.strip() and translit_symbol_artist != artist)
        or (translit_symbol_album.strip() and translit_symbol_album != album)
        or (translit_symbol_edition.strip() and translit_symbol_edition != (edition or ""))
    ):
        variants.append((translit_symbol_artist or artist, translit_symbol_album or album, translit_symbol_edition or edition, year))
    deduped: list[tuple[str, str, str | None, int | None]] = []
    seen: set[tuple[str, str, str, int | None]] = set()
    for variant_artist, variant_album, variant_edition, variant_year in variants:
        key = (
            " ".join(variant_artist.split()),
            " ".join(variant_album.split()),
            " ".join(str(variant_edition or "").split()),
            variant_year,
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(key)
    return deduped


def _names_edition_or_packaging(text: str) -> bool | None:
    """Whether a note names an edition or packaging; None when it says anything else."""
    if any(letter.isalpha() and not normalize(letter) for letter in transliterate_cyrillic(text)):
        return None  # Letters ``normalize`` leaves out could say anything.
    note = _REGION_EDITION_NOTE.sub("", normalize(text))
    # Read as written, for Cyrillic, and normalized, for accents ("Édition").
    if says_edition(text) or says_edition(note):
        return None if _names_other_recording(text) else True
    rest = _REGION_EDITION_NOTE.sub("", normalize(without_edition_words(text)))
    words = {word for word in without_edition_words(rest).split() if not re.fullmatch(r"\d+(?:st|nd|rd|th)?", word)}
    if words - _PACKAGING_NAMES - _PACKAGING_DETAILS or _NUMBERED_LP.search(note):
        return None
    return names_edition(text) or names_edition(note) or bool(set(note.split()) & _PACKAGING_NAMES)


def _names_other_recording(note: str) -> bool:
    """Whether an edition's note also names another recording or part ("Deluxe Live Edition")."""
    normalized = normalize(note)
    markers = {marker for marker in incompatible_album_variant_markers(note) if not marker.startswith("language:")}
    return bool(
        markers or extract_album_part_marker(note) is not None
        or any(pattern.search(normalized) for pattern in (_OTHER_RECORDING, _LANGUAGE_VERSION, _NUMBERED_LP))
    )


def album_title_without_edition(album: str) -> str:
    """The title without its trailing edition or packaging notes; the title itself when it has none.

    A note stands in brackets or, when it holds the word "edition", after a dash or colon."""
    title = str(album or "").strip()
    while match := _TRAILING_BRACKET.search(title) or _TRAILING_TAIL.search(title):
        note = next(filter(None, match.groups()), "")
        bare = title[:match.start()].strip()
        if not bare or not _names_edition_or_packaging(note):
            break
        if match.re is _TRAILING_TAIL and not (says_edition(note) or says_edition(normalize(note))):
            break
        title = bare
    return title


def bare_album_title(album: str, edition: str | None) -> str | None:
    """The title to search once more when the title with its edition found nothing.

    The edition stands at the end of the title or in its own tag. None without one, and for a tag
    that may name another recording (live, demo, remix)."""
    tag = str(edition or "").strip()
    if tag and _names_edition_or_packaging(tag) is None:
        return None
    bare = album_title_without_edition(album)
    return bare if bare and (tag or bare != str(album or "").strip()) else None


def bare_title_match_score(
    target_artist: str,
    target_album: str,
    target_edition: str | None,
    target_year: int | None,
    candidate_artist: str,
    candidate_album: str,
    candidate_year: int | None,
    *,
    enforce_year: bool = True,
) -> float:
    """``match_score`` for a search by the bare title: the same title apart from editions, never a distant year.

    The search may name no year, so the year always counts here, whatever ``enforce_year`` says.
    """
    candidate_title = album_title_without_edition(candidate_album)
    if normalize(candidate_title) != normalize(target_album):
        return 0.0
    if target_year and candidate_year and abs(target_year - candidate_year) > _NEAR_RELEASE_YEARS:
        return 0.0
    return match_score(
        target_artist, target_album, None, target_year, candidate_artist, candidate_title, candidate_year,
    )


# What a provider's search takes to look for a bare title: that title alone, matched by the rule above.
BARE_TITLE_SEARCH = {
    "build_query_variants": lambda artist, album, edition, year: [(artist, album, edition, year)],
    "match_score": bare_title_match_score,
}


def meaningful_title_tokens(value: str) -> set[str]:
    return {
        token for token in canonical_album_title(value).split()
        if len(token) >= 3 and token not in _ALBUM_VARIANT_KEYWORDS
    }


def is_short_album_title(value: str) -> bool:
    normalized = canonical_album_title(value)
    return bool(normalized) and len(normalized.replace(" ", "")) <= 2


def has_release_type_marker(value: str) -> bool:
    normalized = normalize(value)
    tokens = set(normalized.split())
    return any(token in tokens for token in {"single", "ep"})


def remaster_identity(value: str) -> tuple[bool, frozenset[int]]:
    tokens = normalize(value).split()
    marker_indexes = [
        index for index, token in enumerate(tokens)
        if token in _REMASTER_VARIANT_KEYWORDS
    ]
    years: set[int] = set()
    for marker_index in marker_indexes:
        for year_index in (marker_index - 1, marker_index + 1):
            if 0 <= year_index < len(tokens) and re.fullmatch(r"(?:19|20)\d{2}", tokens[year_index]):
                years.add(int(tokens[year_index]))
    return bool(marker_indexes), frozenset(years)


def incompatible_album_variant_markers(value: str) -> set[str]:
    normalized_initialisms = re.sub(
        r"(?<![A-Za-z0-9])e\s*\.\s*p\.?(?![A-Za-z0-9])",
        "EP",
        str(value or ""),
        flags=re.IGNORECASE,
    )
    tokens = set(normalize(normalized_initialisms).split())
    markers = tokens & {"single", "ep"}
    if tokens & _MIX_VARIANT_KEYWORDS:
        markers.add("mix")
    if tokens & _REMIX_VARIANT_KEYWORDS:
        markers.add("remix")
    if tokens & _FEATURE_VARIANT_KEYWORDS:
        markers.add("feature")
    markers.update(
        f"language:{canonical}"
        for token, canonical in _LANGUAGE_VARIANT_ALIASES.items()
        if token in tokens
    )
    return markers


def has_live_marker(value: str) -> bool:
    normalized = normalize(value)
    tokens = set(normalized.split())
    return "live" in tokens


def is_self_titled_album(artist: str, album: str) -> bool:
    artist_core = canonical_album_title(artist)
    album_core = canonical_album_title(album)
    return bool(artist_core and album_core and artist_core == album_core)


def suspicious_digit_album_substitution(left: str, right: str) -> bool:
    left_norm = canonical_album_title(left)
    right_norm = canonical_album_title(right)
    if not left_norm or not right_norm or left_norm == right_norm:
        return False
    left_has_digit = any(char.isdigit() for char in left_norm)
    right_has_digit = any(char.isdigit() for char in right_norm)
    if left_has_digit == right_has_digit:
        return False
    leet_map = str.maketrans({
        "0": "o",
        "1": "i",
        "3": "e",
        "4": "a",
        "5": "s",
        "6": "g",
        "7": "t",
        "8": "b",
        "9": "g",
    })
    left_leet = left_norm.translate(leet_map)
    right_leet = right_norm.translate(leet_map)
    if left_leet != right_leet:
        return False
    return any(a != b and (a.isdigit() or b.isdigit()) for a, b in zip(left_norm, right_norm))


def edition_match_bonus(target_album: str, target_edition: str | None, candidate_album: str) -> float:
    normalized_edition = normalize_edition(target_edition or "")
    if not normalized_edition:
        return 0.0
    candidate_norm = normalize(candidate_album)
    combined_target = normalize(f"{target_album} {target_edition or ''}")
    if normalized_edition and normalized_edition in candidate_norm:
        return 0.22
    if combined_target and candidate_norm:
        combined_similarity = SequenceMatcher(None, combined_target, candidate_norm).ratio()
        if combined_similarity >= 0.94:
            return 0.16
        if combined_similarity >= 0.88:
            return 0.08
    return -0.04


def album_match_bonus(target_album: str, candidate_album: str) -> float:
    target_album_norm = canonical_album_title(target_album)
    candidate_album_norm = canonical_album_title(candidate_album)
    if not target_album_norm or not candidate_album_norm:
        return 0.0
    if target_album_norm == candidate_album_norm:
        return 0.35
    if (
        candidate_album_norm.startswith(target_album_norm)
        or target_album_norm.startswith(candidate_album_norm)
    ) and abs(len(target_album_norm) - len(candidate_album_norm)) <= 4:
        return 0.12
    return 0.0


def compound_release_title_starts_with_album(target_album: str, candidate_album: str) -> bool:
    parts = re.split(r"\s+\+\s+", str(candidate_album or ""), maxsplit=1)
    if len(parts) != 2 or not parts[1].strip():
        return False
    return canonical_album_title(parts[0]) == canonical_album_title(target_album)


def candidate_album_title_expands_target(target_album: str, candidate_album: str) -> bool:
    if compound_release_title_starts_with_album(target_album, candidate_album):
        return True
    if extract_album_part_marker(target_album) != extract_album_part_marker(candidate_album):
        return False
    candidate_is_remaster, _candidate_remaster_years = remaster_identity(candidate_album)
    if candidate_is_remaster:
        return False
    target_title = canonical_album_title(target_album)
    candidate_title = canonical_album_title(candidate_album)
    return bool(target_title and candidate_title.startswith(f"{target_title} "))


def release_year_from_match_meta(meta: dict | None) -> int | None:
    metadata = meta or {}
    return parse_year(metadata.get("year") or metadata.get("releaseDate"))


def prefer_exact_album_title_matches(
    matches: list[tuple[float, str, dict]],
    *,
    target_album: str,
) -> list[tuple[float, str, dict]]:
    target_title = canonical_album_title(target_album)
    if not target_title:
        return matches
    exact_matches = [
        item
        for item in matches
        if canonical_album_title(
            str(
                (item[2] or {}).get("album")
                or (item[2] or {}).get("collectionName")
                or (item[2] or {}).get("title")
                or ""
            )
        )
        == target_title
    ]
    return exact_matches or matches


def prefer_release_year_matches(
    matches: list[tuple[float, str, dict]],
    *,
    target_year: int | None,
) -> list[tuple[float, str, dict]]:
    if target_year is None:
        return matches
    exact_year_matches = [
        item for item in matches
        if release_year_from_match_meta(item[2]) == target_year
    ]
    near_year_matches = [
        item for item in matches
        if (
            release_year_from_match_meta(item[2]) is not None
            and abs(release_year_from_match_meta(item[2]) - target_year) <= 1
        )
    ]
    if exact_year_matches:
        return exact_year_matches
    if near_year_matches:
        return near_year_matches
    return matches


def _cover_artist_match_target(target_artist: str, candidate_artist: str) -> str | None:
    candidate_artist = re.sub(r"\*+$", "", str(candidate_artist or "").strip()).strip()
    if identity_matching.automatic_artist_identity_match_allowed(
        target_artist,
        candidate_artist,
    ):
        return target_artist
    components = [
        component.strip()
        for component in _COLLABORATION_SEPARATOR_RE.split(str(target_artist or ""))
        if component.strip()
    ]
    candidate_components = [
        component.strip()
        for component in _COLLABORATION_SEPARATOR_RE.split(candidate_artist)
        if component.strip()
    ]
    if len(components) > len(candidate_components) >= 2:
        unmatched_components = list(components)
        for candidate_component in candidate_components:
            match_index = next(
                (
                    index
                    for index, component in enumerate(unmatched_components)
                    if identity_matching.automatic_artist_identity_match_allowed(
                        component,
                        candidate_component,
                    )
                ),
                None,
            )
            if match_index is None:
                break
            unmatched_components.pop(match_index)
        else:
            return candidate_artist
    if len(components) < 2:
        return None
    matching_components = [
        component
        for component in components
        if identity_matching.automatic_artist_identity_match_allowed(
            component,
            candidate_artist,
        )
    ]
    if not matching_components:
        return None
    return max(
        matching_components,
        key=lambda component: similarity(component, candidate_artist),
    )


def match_score(
    target_artist: str,
    target_album: str,
    target_edition: str | None,
    target_year: int | None,
    candidate_artist: str,
    candidate_album: str,
    candidate_year: int | None,
    *,
    enforce_year: bool = True,
) -> float:
    target_is_various_artists = normalize(target_artist) in _VARIOUS_ARTIST_KEYS
    if target_is_various_artists:
        if enforce_year and target_year and candidate_year != target_year:
            return 0.0
        artist_score = 1.0
    else:
        artist_match_target = _cover_artist_match_target(target_artist, candidate_artist)
        if artist_match_target is None:
            return 0.0
        artist_score = similarity(artist_match_target, candidate_artist)
        if artist_match_target != target_artist:
            artist_score *= 0.98
    album_score = similarity(target_album, candidate_album)
    target_variant_markers = incompatible_album_variant_markers(target_album)
    candidate_variant_markers = incompatible_album_variant_markers(candidate_album)
    target_language_markers = {marker for marker in target_variant_markers if marker.startswith("language:")}
    candidate_language_markers = {marker for marker in candidate_variant_markers if marker.startswith("language:")}
    if (
        target_variant_markers - target_language_markers
        != candidate_variant_markers - candidate_language_markers
        or not candidate_language_markers.issubset(target_language_markers)
    ):
        return 0.0
    target_album_is_remaster, target_album_remaster_years = remaster_identity(target_album)
    target_edition_is_remaster, target_edition_remaster_years = remaster_identity(target_edition or "")
    candidate_is_remaster, candidate_remaster_years = remaster_identity(candidate_album)
    target_is_remaster = target_album_is_remaster or target_edition_is_remaster
    if target_is_remaster != candidate_is_remaster:
        return 0.0
    target_remaster_years = target_album_remaster_years | target_edition_remaster_years
    if target_remaster_years and candidate_remaster_years and target_remaster_years.isdisjoint(
        candidate_remaster_years
    ):
        return 0.0
    target_album_core = canonical_album_title(target_album)
    candidate_album_core = canonical_album_title(candidate_album)
    target_part_marker = extract_album_part_marker(target_album)
    candidate_part_marker = extract_album_part_marker(candidate_album)
    if (
        target_part_marker is not None
        and candidate_part_marker is not None
        and target_part_marker != candidate_part_marker
    ):
        return 0.0
    if target_part_marker is not None and candidate_part_marker is None:
        target_base_title = canonical_album_title_without_part_marker(target_album)
        candidate_base_title = canonical_album_title_without_part_marker(candidate_album)
        if target_base_title and candidate_base_title and (
            target_base_title == candidate_base_title
            or candidate_base_title.startswith(target_base_title)
            or target_base_title.startswith(candidate_base_title)
        ):
            return 0.0
    target_sequence_base, target_sequence_marker = terminal_album_sequence(target_album)
    candidate_sequence_base, candidate_sequence_marker = terminal_album_sequence(candidate_album)
    if (
        target_sequence_base == candidate_sequence_base
        and target_sequence_marker != candidate_sequence_marker
        and (target_sequence_marker is not None or candidate_sequence_marker is not None)
    ):
        return 0.0
    title_expansion_match = candidate_album_title_expands_target(
        target_album,
        candidate_album,
    )
    album_core_score = similarity(target_album_core, candidate_album_core)
    is_self_titled_target = is_self_titled_album(target_artist, target_album)
    self_titled_album_identity_matches = (
        target_album_core == candidate_album_core
        or re.sub(r"^the\s+", "", target_album_core) == re.sub(r"^the\s+", "", candidate_album_core)
    )
    if is_self_titled_target:
        if not self_titled_album_identity_matches:
            return 0.0
        if artist_score < 0.9:
            return 0.0
        if target_year:
            if candidate_year is None or candidate_year != target_year:
                return 0.0
    if (
        is_short_album_title(target_album)
        and target_album_core != candidate_album_core
        and not title_expansion_match
        and not (is_self_titled_target and self_titled_album_identity_matches)
    ):
        return 0.0
    target_tokens = meaningful_title_tokens(target_album)
    candidate_tokens = meaningful_title_tokens(candidate_album)
    if target_tokens and candidate_tokens and not (target_tokens & candidate_tokens) and album_core_score < 0.93:
        return 0.0
    if (
        target_tokens != candidate_tokens
        and (target_tokens < candidate_tokens or candidate_tokens < target_tokens)
        and not title_expansion_match
        and not (is_self_titled_target and self_titled_album_identity_matches)
    ):
        return 0.0
    if has_release_type_marker(candidate_album) and not has_release_type_marker(target_album) and album_core_score < 0.9:
        return 0.0
    if (
        has_live_marker(target_album) != has_live_marker(candidate_album)
        and not title_expansion_match
        and album_core_score < 0.95
    ):
        return 0.0
    if suspicious_digit_album_substitution(target_album, candidate_album):
        year_delta = abs(target_year - candidate_year) if target_year and candidate_year else None
        year_is_off = bool(year_delta is not None and year_delta >= 2)
        artist_is_weak = artist_score < 0.78
        if year_is_off or artist_is_weak:
            return 0.0
    if title_expansion_match:
        album_core_score = max(album_core_score, 0.82)
    effective_album_score = max(album_score, album_core_score)
    exact_album_bonus = album_match_bonus(target_album, candidate_album)
    if album_core_score < 0.82:
        return 0.0
    if effective_album_score < 0.6:
        return 0.0
    if artist_score < 0.45:
        return 0.0
    edition_bonus = edition_match_bonus(target_album, target_edition, candidate_album)
    year_bonus = 0.0
    if enforce_year and target_year and candidate_year:
        year_delta = abs(target_year - candidate_year)
        if year_delta == 0:
            year_bonus = 0.24
        elif year_delta == 1:
            year_bonus = 0.1
        elif year_delta <= _NEAR_RELEASE_YEARS:
            year_bonus = 0.02
        else:
            year_bonus = -0.22
    return (effective_album_score * 0.65) + (artist_score * 0.35) + year_bonus + exact_album_bonus + edition_bonus


def strong_match_cutoff(best_score: float) -> float:
    if best_score >= 1.2:
        return best_score - 0.16
    if best_score >= 1.0:
        return best_score - 0.13
    if best_score >= 0.85:
        return best_score - 0.1
    return max(0.0, best_score - 0.06)


def candidate_area_score_key(candidate: object) -> tuple[int, float]:
    width = int(getattr(candidate, "width", 0) or 0)
    height = int(getattr(candidate, "height", 0) or 0)
    score = float(getattr(candidate, "score", 0.0) or 0.0)
    return (width * height, score)


def candidate_dedupe_sort_key(candidate: object) -> tuple[float, int, str]:
    score = float(getattr(candidate, "score", 0.0) or 0.0)
    width = int(getattr(candidate, "width", 0) or 0)
    height = int(getattr(candidate, "height", 0) or 0)
    return (-score, -(width * height), str(getattr(candidate, "url", "") or ""))


def dedupe_candidates(candidates: list[object]) -> list[object]:
    deduped: list[object] = []
    seen: set[str] = set()
    for candidate in sorted(candidates, key=candidate_dedupe_sort_key):
        key = str(getattr(candidate, "url", "") or "").strip().casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)
    return deduped


def select_largest_candidate(candidates: list[object]) -> object | None:
    if not candidates:
        return None
    return max(candidates, key=candidate_area_score_key)


def cover_candidate_is_acceptable(
    candidate: object | None,
    *,
    apple_sufficient_cover_edge: int = APPLE_SUFFICIENT_COVER_EDGE,
    min_authoritative_cover_edge: int = MIN_AUTHORITATIVE_COVER_EDGE,
) -> bool:
    if candidate is None:
        return False
    width = int(getattr(candidate, "width", 0) or 0)
    height = int(getattr(candidate, "height", 0) or 0)
    score = float(getattr(candidate, "score", 0.0) or 0.0)
    if (
        width >= apple_sufficient_cover_edge
        and height >= apple_sufficient_cover_edge
        and score >= 0.85
    ):
        return True
    return width >= min_authoritative_cover_edge and height >= min_authoritative_cover_edge and score >= 0.9


def primary_fallback_rank(candidate: object | None) -> tuple[float, int, int, int]:
    if candidate is None:
        return (0.0, 0, 0, 0)
    width = int(getattr(candidate, "width", 0) or 0)
    height = int(getattr(candidate, "height", 0) or 0)
    return (
        float(getattr(candidate, "score", 0.0) or 0.0),
        width * height,
        width,
        height,
    )


def provider_priority_index(provider: object, order: tuple[str, ...] = AUTOMATIC_PRIMARY_PROVIDER_ORDER) -> int:
    source = str(provider or "").strip()
    try:
        return order.index(source)
    except ValueError:
        return len(order)


def order_provider_items(
    items: list[object],
    *,
    order: tuple[str, ...] = AUTOMATIC_PRIMARY_PROVIDER_ORDER,
    provider_name: Callable[[object], object] | None = None,
) -> list[object]:
    def item_priority(indexed_item: tuple[int, object]) -> tuple[int, int]:
        index, item = indexed_item
        provider = provider_name(item) if callable(provider_name) else getattr(item, "source", "")
        return (provider_priority_index(provider, order), index)

    return [item for _index, item in sorted(enumerate(items), key=item_priority)]


def select_primary_cover_candidate(
    candidates: list[object],
    *,
    provider_order: tuple[str, ...] = AUTOMATIC_PRIMARY_PROVIDER_ORDER,
    apple_sufficient_cover_edge: int = APPLE_SUFFICIENT_COVER_EDGE,
    min_authoritative_cover_edge: int = MIN_AUTHORITATIVE_COVER_EDGE,
) -> object | None:
    matching_candidates = [
        candidate
        for candidate in candidates
        if float(getattr(candidate, "score", 0.0) or 0.0) > 0.0
    ]
    for candidate in order_provider_items(matching_candidates, order=provider_order):
        if cover_candidate_is_acceptable(
            candidate,
            apple_sufficient_cover_edge=apple_sufficient_cover_edge,
            min_authoritative_cover_edge=min_authoritative_cover_edge,
        ):
            return candidate
    if not matching_candidates:
        return None
    return max(matching_candidates, key=primary_fallback_rank)


def album_name_in_alt(album: str, alt_text: str) -> bool:
    target = canonical_album_title(album)
    candidate = canonical_album_title(alt_text)
    if not target or not candidate:
        return False
    if target in candidate:
        return True
    return similarity(target, candidate) >= 0.9


def album_query_part_variants(value: str) -> list[str]:
    raw = " ".join(str(value or "").split()).strip()
    if not raw:
        return []
    variants = [raw]
    marker = extract_album_part_marker(raw)
    if marker is not None:
        word_lookup = {
            1: "One",
            2: "Two",
            3: "Three",
            4: "Four",
            5: "Five",
            6: "Six",
            7: "Seven",
            8: "Eight",
            9: "Nine",
            10: "Ten",
        }
        roman_lookup = {
            1: "I",
            2: "II",
            3: "III",
            4: "IV",
            5: "V",
            6: "VI",
            7: "VII",
            8: "VIII",
            9: "IX",
            10: "X",
        }
        replacements = [f"Pt. {marker}", f"Part {marker}"]
        if marker in roman_lookup:
            replacements.extend([f"Pt. {roman_lookup[marker]}", f"Part {roman_lookup[marker]}"])
        if marker in word_lookup:
            replacements.extend([f"Part {word_lookup[marker]}"])
        normalized_replacements = list(dict.fromkeys(replacements))
        variant_pattern = (
            r"\b(?:pt|part|volume|vol|book)\.?\s*(?:[0-9]+|[ivx]+|one|two|three|four|five|six|seven|eight|nine|ten)\b"
        )
        for replacement in normalized_replacements:
            replaced = re.sub(variant_pattern, replacement, raw, count=1, flags=re.IGNORECASE)
            if replaced and replaced not in variants:
                variants.append(replaced)
    return variants
