from __future__ import annotations
from functools import lru_cache
import re
import unicodedata


def artist_collation_key(value: object) -> tuple[str, str]:
    folded = str(value or "").strip().casefold()
    text = folded.replace("\u2019", "'").replace("\u2018", "'")
    while text and unicodedata.category(text[0]).startswith("P"):
        text = text[1:].lstrip()
    return text, folded

# Folder words that name one disc or part of a release ("CD 2", "Part 2", "Часть 2").
DISC_PART_FOLDER_WORDS = r"cd|disc|disk|disque|part|pt|parte|partie|teil|часть|диск"
# A folder named only by one of those words and its number ("CD3", "Часть 1").
DISC_PART_FOLDER_NAME_RE = re.compile(rf"(?:{DISC_PART_FOLDER_WORDS})\.?\s*[-_.]?\s*\d{{1,2}}", re.IGNORECASE)
_QUESTIONABLE_MARKERS = {"??", "�"}
_SUSPICIOUS_MOJIBAKE_SEQUENCES = (
    "Ð", "Ñ", "Ã", "Â", "ÄÄ", "ÄÅ", "ÄÆ", "ÄÇ", "ÄÈ", "ÄÉ", "ÄÊ", "ÄË", "ÄÌ", "ÄÍ", "ÄÎ", "ÄÏ", "ÄÒ", "ÄÓ",
    "Ýï", "Þð", "Øå", "Ð°", "Ñ‚", "Ñƒ", "Ñ�", "Ðµ", "Ð¾", "Ð¸", "Ð½", "Ð»", "Ðº",
    "Àë", "Áå", "Âî", "Ãî", "Äå", "Åë", "Æè", "Çà", "Èë", "Éî", "Êð", "Ëå", "Ìî", "Íà", "Îò", "Ïî", "Ðî", "Ñë",
    "Òå", "Óñ", "Ôå", "Õî", "Öå", "×å", "Øå", "Ùå", "Úå", "Ûé", "Üÿ", "Ýò", "Þð", "ß ",
    "àë", "áå", "âî", "ãî", "äå", "åë", "æè", "çà", "èë", "éî", "êð", "ëå", "ìî", "íà", "îò", "ïî", "ðî", "ñë",
    "òå", "óñ", "ôå", "õî", "öå", "÷å", "øå", "ùå", "úå", "ûé", "üÿ", "ýò", "þð",
)
_LIKELY_VALID_EXTENDED_LATIN = set("ðÐþÞæÆøØåÅöÖäÄüÜéÉíÍóÓáÁúÚýÝ")
_CP1251_AS_LATIN_CODEPOINTS = set(range(0x00C0, 0x0100)) | {0x00A8, 0x00B8}
MOJIBAKE_ENCODING_CANDIDATE_CHARS = "".join(
    chr(codepoint) for codepoint in sorted(_CP1251_AS_LATIN_CODEPOINTS)
)
MOJIBAKE_CANDIDATE_MARKERS = sorted(
    _QUESTIONABLE_MARKERS | set(_SUSPICIOUS_MOJIBAKE_SEQUENCES)
)
MOJIBAKE_CANDIDATE_PATTERN = "|".join(
    re.escape(marker) for marker in MOJIBAKE_CANDIDATE_MARKERS
)


def _is_cp1251_as_latin_char(char: str) -> bool:
    return ord(char) in _CP1251_AS_LATIN_CODEPOINTS


def _has_dense_cp1251_as_latin_signal(text: str) -> bool:
    meaningful_chars = [
        char for char in text
        if char.isalpha() or _is_cp1251_as_latin_char(char)
    ]
    if len(meaningful_chars) < 4:
        return False
    suspicious_count = sum(1 for char in meaningful_chars if _is_cp1251_as_latin_char(char))
    return suspicious_count >= 3 and (suspicious_count / len(meaningful_chars)) >= 0.45


def _is_cjk_unified_char(char: str) -> bool:
    return 0x3400 <= ord(char) <= 0x9FFF


def _count_ascii_letters(text: str) -> int:
    return sum(1 for char in text if char.isascii() and char.isalpha())


def _count_cjk_chars(text: str) -> int:
    return sum(1 for char in text if _is_cjk_unified_char(char))


def _count_latin_letters(text: str) -> int:
    return sum(1 for char in text if ("A" <= char <= "Z") or ("a" <= char <= "z"))


def _script_bonus(char: str) -> int:
    codepoint = ord(char)
    if 0x0400 <= codepoint <= 0x04FF:
        return 4
    if 0x3040 <= codepoint <= 0x30FF:
        return 4
    if 0x4E00 <= codepoint <= 0x9FFF:
        return 4
    if char.isalpha():
        return 2
    if char.isdigit():
        return 1
    return 0


def _text_readability_score(text: str) -> int:
    score = 0
    for char in text:
        if char in {"?", "�"}:
            score -= 6
        category = unicodedata.category(char)
        if category.startswith("L") or category.startswith("N"):
            score += _script_bonus(char)
        elif char.isspace():
            score += 1
        elif category.startswith("P"):
            score += 0
        else:
            score -= 1
        if char in _LIKELY_VALID_EXTENDED_LATIN:
            score += 2
    if "??" in text:
        score -= 10
    for marker in _SUSPICIOUS_MOJIBAKE_SEQUENCES:
        if marker in text:
            score -= max(4, len(marker) * 2)
    return score


def _has_strong_mojibake_signal(text: str) -> bool:
    if text.isascii():
        return "??" in text
    if any(marker in text for marker in _QUESTIONABLE_MARKERS):
        return True
    if _has_dense_cp1251_as_latin_signal(text):
        return True
    if _has_utf16_byte_swap_signal(text):
        return True
    return any(marker in text for marker in _SUSPICIOUS_MOJIBAKE_SEQUENCES)


def _has_utf16_byte_swap_signal(text: str) -> bool:
    normalized = str(text or "")
    if len(normalized) < 4:
        return False
    original_cjk = _count_cjk_chars(normalized)
    if original_cjk < 3:
        return False
    original_ascii_letters = _count_ascii_letters(normalized)
    for source_encoding, target_encoding in (("utf-16be", "utf-16le"), ("utf-16le", "utf-16be")):
        try:
            candidate = normalized.encode(source_encoding).decode(target_encoding)
        except Exception:
            continue
        if not candidate or candidate == normalized:
            continue
        if _is_plausible_utf16_swap_repair(normalized, candidate, original_ascii_letters=original_ascii_letters, original_cjk=original_cjk):
            return True
    return False


def _is_plausible_utf16_swap_repair(
    original: str,
    candidate: str,
    *,
    original_ascii_letters: int | None = None,
    original_cjk: int | None = None,
) -> bool:
    if not candidate or candidate == original:
        return False
    if not candidate.isprintable():
        return False
    original_ascii_letters = _count_ascii_letters(original) if original_ascii_letters is None else original_ascii_letters
    original_cjk = _count_cjk_chars(original) if original_cjk is None else original_cjk
    candidate_ascii_letters = _count_ascii_letters(candidate)
    candidate_latin_letters = _count_latin_letters(candidate)
    candidate_cjk = _count_cjk_chars(candidate)
    candidate_alpha = sum(1 for char in candidate if char.isalpha())
    if original_cjk < 3:
        return False
    if candidate_ascii_letters < max(3, original_ascii_letters + 3):
        return False
    if candidate_latin_letters < max(3, candidate_alpha // 2):
        return False
    if candidate_cjk >= original_cjk:
        return False
    return True


# What a Western text may hold right after an accented letter: a closing quote, dots or a dash ("CAFÉ…", «BLÅ»), or a mark.
_WESTERN_PUNCTUATION = frozenset("…‘’‚“”„«»‹›–—•")
_WESTERN_MARKS = frozenset("™®©°ªº²³¹¼½¾")
# The first characters of UTF-8 read as Western that no Western text sets before either.
_UTF8_LEADS_NOT_WESTERN = frozenset("ÂÐÑ")
# Letters of the German and Nordic alphabets: a text of these alone ("äöüß", "ÅÄÖ") is one.
_UMLAUT_LETTERS = frozenset("ÄÖÜäöüßÅåÆæØø")


def _western_byte(char: str) -> int | None:
    """The byte a Western reading (Windows-1252, or Latin-1 for its control characters) showed as ``char``."""
    if ord(char) < 0x100:
        return ord(char)
    try:
        return char.encode("cp1252")[0]
    except UnicodeEncodeError:
        return None


def _utf8_read_as_western(text: str) -> str | None:
    """What ``text`` says when its Western characters are the bytes of a UTF-8 text; None unless that is certain.

    Every accented character must be part of a valid sequence, so "Björn" or a mix never qualifies. An accented letter
    with a quote or dots after it is a valid sequence too ("BLÅ…"): such pairs alone decide nothing."""
    codes = [_western_byte(char) for char in text]
    if text.isascii() or None in codes:
        return None
    try:
        reading = bytes(codes).decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(unicodedata.category(char) in {"Cn", "Co"} for char in reading if ord(char) >= 0x80):
        return None
    position, previous_wide = 0, False
    for char in reading:
        length = len(char.encode("utf-8"))
        if length == 1:
            position, previous_wide = position + 1, False
            continue
        rest, after = text[position + 1:position + length], text[position + length:position + length + 1]
        western_after = _WESTERN_PUNCTUATION if text[position] == "Ã" else _WESTERN_PUNCTUATION | _WESTERN_MARKS
        if previous_wide or text[position] in _UTF8_LEADS_NOT_WESTERN or not set(rest) <= western_after:
            return reading
        if after.isalpha() and _western_byte(after) < 0x80 and "’" not in rest:
            return reading
        position, previous_wide = position + length, True
    return None


def _is_cyrillic_word(word: str) -> bool:
    return (word[1:].islower() or word.isupper()) and len(set(word.casefold())) >= 3 and any(
        char in "аеёиоуыэюяіїє" for char in word.casefold())


def _cyrillic_read_as_western(text: str) -> str | None:
    """What ``text`` says when all its letters are Windows-1251 read as Western ("Ïåñíÿ"); None unless every word of it
    is then a plain Cyrillic word. Longer texts and mixes are weighed by ``_text_readability_score``."""
    if any(char.isascii() and char.isalpha() for char in text) or {
            char for char in text if char.isalpha()} <= _UMLAUT_LETTERS:
        return None
    try:
        reading = bytes(_western_byte(char) or 0 for char in text).decode("cp1251")
    except UnicodeDecodeError:
        return None
    words = re.findall(r"[^\W\d_]+", reading)
    if "\x00" in reading or sum(map(len, words)) < 4 or not any(len(word) >= 3 for word in words):
        return None
    return reading if all(_is_cyrillic_word(word) for word in words if len(word) >= 3) else None


def _breaks_a_latin_word(reading: str) -> bool:
    """Whether a mostly Latin word of ``reading`` holds Cyrillic letters ("Bдcker" for "Bäcker"): never a clear one."""
    if not any(0x0400 <= ord(char) <= 0x04FF for char in reading):
        return False
    for word in re.findall(r"[^\W\d_]+", reading):
        cyrillic = sum(0x0400 <= ord(char) <= 0x04FF for char in word)
        if 0 < cyrillic < _count_latin_letters(word):
            return True
    return False


def _has_only_lone_cyrillic_letters(reading: str) -> bool:
    """Whether the Cyrillic of a partly Latin ``reading`` is single letters only: "а la carte" was "à la carte"."""
    words = [word for word in re.findall(r"[^\W\d_]+", reading) if 0x0400 <= ord(word[0]) <= 0x04FF]
    return bool(words) and all(len(word) == 1 for word in words) and _count_latin_letters(reading) > 0


def misread_utf8_reading(text: str) -> str | None:
    """The certain reading of UTF-8 shown as Western, or None. A text misread twice is read twice."""
    reading = None
    for _ in range(3):
        better = _utf8_read_as_western(reading or text)
        if better is None:
            break
        reading = better
    return None if reading and any(unicodedata.category(char) == "Cc" for char in reading) else reading


# Windows-1252 punctuation that Latin-1 reads as an invisible control character, by where it may stand.
_APOSTROPHES = {"\x91": "‘", "\x92": "’"}
_OPENING_MARKS = {"\x82": "‚", "\x84": "„", "\x8b": "‹", "\x91": "‘", "\x93": "“"}
_CLOSING_MARKS = {"\x92": "’", "\x94": "”", "\x9b": "›"}
_DASHES = {"\x96": "–", "\x97": "—"}
_DOTS = {"\x85": "…"}


def _windows_punctuation(before: str, char: str, after: str) -> str | None:
    """The punctuation mark ``char`` stands for between its neighbours ("" at an end), or None where it does not fit."""
    if char in _APOSTROPHES and before.isalnum() and after.isalnum():
        return _APOSTROPHES[char]
    if char in _OPENING_MARKS and (not before or before in " ([/-") and after.isalnum():
        return _OPENING_MARKS[char]
    if char in _CLOSING_MARKS and (before.isalnum() or before and before in ".,!?)") and not (
            after.isalnum() or after in ("'", '"')):
        return _CLOSING_MARKS[char]
    if char == "\x92" and (not before or before == " ") and after.isalnum():
        return _APOSTROPHES[char]  # "’Round", "’90s"
    if char in _DASHES and (before == after == " " or before.isalnum() and after.isalnum()):
        return _DASHES[char]
    if char in _DOTS and (before.isalnum() or before == " " or not before):
        return _DOTS[char]
    return None


def _punctuation_read_as_latin(text: str) -> str | None:
    """``text`` with its control characters as the Windows punctuation they were; None unless each one fits its place."""
    if not any("\x80" <= char <= "\x9f" for char in text) or _has_strong_mojibake_signal(text):
        return None
    reading = []
    for index, char in enumerate(text):
        if "\x80" <= char <= "\x9f":
            char = _windows_punctuation(text[index - 1:index], char, text[index + 1:index + 2])
            if char is None:
                return None
        reading.append(char)
    return "".join(reading)


def misread_text_reading(text: str) -> str | None:
    """The one certain reading of a text shown in the wrong encoding, or None."""
    if text.isascii():
        return None
    reading = misread_utf8_reading(text)
    if reading and (_breaks_a_latin_word(reading) or _has_only_lone_cyrillic_letters(reading)):
        return None
    return _cyrillic_read_as_western(reading or text) or reading or _punctuation_read_as_latin(text)


def earlier_text_readings(text: str) -> set[str]:
    """What ``text`` may have been shown as by an earlier version: itself or one re-reading; empty for a text that never
    looked misread."""
    if not _has_strong_mojibake_signal(text):
        return {text} if _punctuation_read_as_latin(text) else set()
    readings = {text}
    for source_encoding in ("latin-1", "cp1252"):
        for target_encoding in ("utf-8", "cp1251"):
            try:
                readings.add(text.encode(source_encoding).decode(target_encoding).strip())
            except UnicodeError:
                continue
    return readings if len(readings) > 1 else set()


@lru_cache(maxsize=16384)
def looks_like_mojibake(text: str | None, *, require_repair_improvement: bool = True) -> bool:
    if not text:
        return False
    normalized = str(text)
    if not _has_strong_mojibake_signal(normalized):
        return False
    if not require_repair_improvement:
        return True
    if misread_text_reading(normalized):
        return True
    original_score = _text_readability_score(normalized)
    for candidate in _repair_text_candidates(normalized):
        if _is_plausible_utf16_swap_repair(normalized, candidate):
            return True
        if _text_readability_score(candidate) >= original_score + 8:
            return True
    return False


def _repair_text_candidates(text: str) -> list[str]:
    """The readings of ``text``, the likeliest first: the certain one alone, where there is one."""
    if certain := misread_text_reading(text):
        return [certain]
    candidates: list[str] = []
    # A text that is valid UTF-8 only by an accented letter before a quote or dots ("AMANHÃ…") is right as it is.
    targets = ("utf-8", "cp1251") if misread_utf8_reading(text) else ("cp1251",)
    for source_encoding in ("latin-1", "cp1252"):
        for target_encoding in targets:
            try:
                repaired = text.encode(source_encoding).decode(target_encoding)
            except Exception:
                continue
            if repaired and repaired != text and repaired not in candidates and not _breaks_a_latin_word(repaired):
                candidates.append(repaired)
    for source_encoding, target_encoding in (("utf-16be", "utf-16le"), ("utf-16le", "utf-16be")):
        try:
            repaired = text.encode(source_encoding).decode(target_encoding)
        except Exception:
            continue
        if (
            repaired
            and repaired != text
            and repaired not in candidates
            and _is_plausible_utf16_swap_repair(text, repaired)
        ):
            candidates.append(repaired)
    return candidates


@lru_cache(maxsize=8192)
def repair_display_text(text: str | None) -> str | None:
    if text is None:
        return None
    normalized = str(text)
    if certain := misread_text_reading(normalized):
        return certain
    if not looks_like_mojibake(normalized):
        return normalized

    for candidate in _repair_text_candidates(normalized):
        if _is_plausible_utf16_swap_repair(normalized, candidate):
            return candidate

    best = normalized
    best_score = _text_readability_score(normalized)
    for candidate in _repair_text_candidates(normalized):
        candidate_score = _text_readability_score(candidate)
        if candidate_score > best_score:
            best = candidate
            best_score = candidate_score
    return best


def collect_text_repairs(text: str | None) -> list[str]:
    if text is None:
        return []
    normalized = str(text)
    if certain := misread_text_reading(normalized):
        return [certain]
    if not looks_like_mojibake(normalized):
        return []
    candidates = []
    for candidate in _repair_text_candidates(normalized):
        if _is_plausible_utf16_swap_repair(normalized, candidate):
            candidates.append(candidate)
            continue
        if _text_readability_score(candidate) >= _text_readability_score(normalized) + 8:
            candidates.append(candidate)
    return candidates


def title_case_tag_value(text: str | None) -> str | None:
    if text is None:
        return None
    normalized = str(text)
    if not normalized.strip():
        return normalized

    def convert_word(match: re.Match[str]) -> str:
        word = match.group(0)
        letters = [char for char in word if char.isalpha()]
        if len(letters) > 1 and all(char.isupper() for char in letters):
            return word
        if len(word) > 1 and any(char.isupper() for char in word[1:]):
            return word
        return word[:1].upper() + word[1:].lower()

    # A word glued to digits (the "th" of "20th", the "s" of "80's") is not a new word.
    return re.sub(r"(?<![^\W_])(?<!\d['’])[^\W\d_]+(?:['’][^\W\d_]+)?", convert_word, normalized, flags=re.UNICODE)

def safe_int(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, list):
        value = value[0] if value else None
    if value is None:
        return None
    text = str(value).split("/")[0].strip()
    return int(text) if text.lstrip("-").isdigit() else None

def clamp_rating_10(value: int | None) -> int | None:
    if value is None:
        return None
    return max(0, min(10, int(value)))

def format_duration(total_seconds: int) -> str:
    minutes, seconds = divmod(max(total_seconds, 0), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {seconds:02d}s"
