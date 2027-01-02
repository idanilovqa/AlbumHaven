"""What kind of change each MusicBrainz data correction is, and which apply without a click
(MusicBrainz Delivery 2, S4).

Pure functions: an album's tags and its certain release go in, classified difference rows come
out. The classifier takes the first kind that fits, top to bottom. Curly against straight
quotes, apostrophes and dashes are not differences at all.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping

from music_app.services.album_bonus_joins import discs_of_one_album, proposed_disc_name
from music_app.services.album_disc_titles import clean_album_disc_marker
from music_app.services.album_separation import is_disc_folder_name
from music_app.services.artist_credit_parts import collapsed_credit
from music_app.services.artist_credits import alternative_names
from music_app.services.disc_album_title import is_disc_label, keeps_own_title, takes_disc_title
from music_app.services.edition_title_normalization import split_added_edition, split_edition, with_edition
from music_app.services.filename_evidence import is_placeholder
from music_app.services.music_identity_matching import transliterate_cyrillic
from music_app.services.musicbrainz_album_credit_match import VARIOUS_ARTISTS_MBID
from music_app.services.musicbrainz_evidence import (
    collaboration_participants, loosely_same_song, mojibake_repair, name_keys, near_title, part_numbers, with_latin_letters)
from music_app.services.musicbrainz_file_conversion import conversion_rows
from music_app.services.musicbrainz_one_file import one_file_rows
from music_app.services.musicbrainz_release_identity import credit_text, names_no_artist
from music_app.services.musicbrainz_track_order import lengths_agree_in_place, same_track_title, track_length_agrees
from music_app.services.musicbrainz_waiting_values import shows_waiting
from music_app.services.release_versions import (
    _versions_named, album_loses_part, is_instrumental, song_loses_part, with_version_words, without_added_marker)
from music_app.services.shared_songs import duplicate_card_text
from music_app.services.suite_titles import (
    SuitePart, album_suites, headed_suite_title, parse_suite_title, richer_title, roman_numeral, song_separator,
    suite_heads, suite_key, suite_name_in, suite_title)
from music_app.services.suite_titles import fold as suite_fold
from music_app.services.title_capitals import settled_capitals, title_language, voted_language, with_accents
from music_app.services.tracklist_sections import local_disc_number, local_medium, musicbrainz_disc_names, untagged_disc

KINDS = (
    "case", "spacing", "case_spacing", "punctuation", "accents", "small_edit", "edition_suffix",
    "track_title", "album_title", "track_artist_renamed", "track_artist_joined", "album_artist_renamed",
    "album_artist_joined", "leading_the", "placeholder", "sequence_title", "disc_split", "bonus_disc",
    "original_year", "track_order", "part_number", "disc_track_number", "suite_part",
    "artist_rename",
)
# An artist the release matcher confirmed under another name (0443): one row per album of the artist, decided or
# not, renaming its album artist and the track artists under the old name. Always waits for approval.
ARTIST_RENAME_KIND = "artist_rename"
# A broken file's row proposes deleting its track; the stored value names that change.
BROKEN_FILE_VALUE = "delete"
# A track whose file sits in another album's folder: its folder row's current value, and its kind.
FOREIGN_FOLDER_VALUE = "shared"
RELEASE_FOLDER_KIND = "release_folder"
# An album's files in a folder outside its own album folder (Problematic Files' "Album in multiple folders"): one
# row per outside folder, moving its files into the album folder. Applied on its own only from a secondary root
# into the main library; otherwise it waits for approval.
ALBUM_FOLDER_KIND = "album_folder"
_MAIN_ROOT = "main_library"
# Another local album that is a later disc of this album's edition: one item adds it (album_bonus_discs),
# always waiting for approval. Its row names the pair: the bonus album's key, and its release and disc position.
BONUS_DISC_KIND = "bonus_disc_of_album"
# The release group an album's songs are on by their sound (0955): always waits for approval and writes no file. Its
# value is the group's id; the queue shows the title.
SOUND_KIND, SOUND_FIELD = "sound_release", "release"


def bonus_disc_value(release_mbid: object, disc_position: object) -> str:
    """A bonus-disc row's proposed value: the edition and the disc the bonus album is."""
    return f"{release_mbid}:{int(disc_position)}"

# Every artist change, joined, featured or another name: applied, with Undo, on a perfect match (perfect_match), but
# for an album artist replaced by someone else (names_another_artist).
PERFECT_MATCH_AUTO_KINDS = frozenset({"track_artist_joined", "track_artist_renamed", "album_artist_joined",
                                      "album_artist_renamed"})
# An album's own fields are corrected together: every one applies, with Undo, on a certain match (the matcher's
# stored certainty, ``certain_match``), and every one waits on any other match but for a small fix (SMALL_FIX_KINDS).
# An album artist replaced by someone else waits on every match (names_another_artist).
# A song's fields keep their own rule.
ALBUM_OWN_FIELDS = frozenset({"album", "edition", "year", "album_artist"})
# Spelling alone: all a credited album artist may give way to.
_SPELLING_KINDS = frozenset({"case", "spacing", "case_spacing", "punctuation", "accents", "small_edit"})
# The same name written otherwise: applied, with Undo, on every match, certain or not, whichever provider it is from and
# also on an album whose other changes wait whole.
SMALL_FIX_KINDS = _SPELLING_KINDS | {"leading_the"}
_TRACK_NUMBER = re.compile(r"\s*(\d{1,3})\s*[.\-_)]\s*")
# Confident changes, applied with no approval: spelling, a leading "The" in an artist name and a
# placeholder filled from a certain match. The matcher's own kinds (a title from a numbered
# sequence, a disc of a split release or a bonus disc of the edition) never come from classify();
# nor does an album's original year, which only the matcher proposes. The edition's track order
# (track_order) is the matcher's too, one proposal for the album: no edition has the album's own order (the
# matcher would have matched it), so the edition's order is shown at once and Undo keeps the album's.
AUTO_KINDS = _SPELLING_KINDS | {"leading_the", "placeholder", "sequence_title", "disc_split", "disc_track_number", "bonus_disc",
                                "original_year", "track_order", "suite_part"}
REVIEW_KINDS = frozenset(KINDS) - AUTO_KINDS
# The Edits Queue review group of albums the guard (or an ambiguous pairing) sends to review whole.
WHOLE_ALBUM_GROUP = "whole_album"
# The group of the empty disc numbers filled in (disc_split rows).
DISC_MISSING_GROUP = "disc_missing"
SUBSTANTIAL_TITLE_KINDS = frozenset({"track_title", "album_title"})
# More than this share of an album's titles changing substantially sends it to review whole.
GUARD_SHARE = 0.30

_TYPOGRAPHIC = str.maketrans("’‘ʼ`´“”„–—‐‑",
                             "'''''\"\"\"----")
_SUFFIX = re.compile(r"\s*([\(\[][^\)\]]*[\)\]]|\s-\s.*)$")
_JOINED = re.compile(r"\b(feat\.?|ft\.?|featuring|with|vs\.?|x)\b|[&,;]| and ", re.IGNORECASE)
_LEADING_THE = re.compile(r"^the\s+", re.IGNORECASE)
_YEAR = re.compile(r"^\d{4}$")
# MusicBrainz's special purpose values ("[untitled]", "[silence]", "[unknown]", "[data track]"): no real value.
_SPECIAL_PURPOSE = re.compile(r"^\[[^\[\]]+\]$")
# What a release calls a spoken bit between its songs. A song titled with nothing but its number there ("[03]", "03"),
# its own or its rank among the spoken bits, shows SPOKEN_TITLE; its file keeps the number.
_SPOKEN_BIT = re.compile(r"^\[(?:dialog(?:ue)?|диалог|конферанс)\]$", re.IGNORECASE)
_NUMBER_ALONE = re.compile(r"^(?:\[0*(\d{1,3})\]|0*(\d{1,3}))$")
SPOKEN_TITLE = "[dialogue]"


def is_year_change(current: object, proposed: object) -> bool:
    """An original year: a 4-digit year replacing another, or filling a missing one."""
    current, proposed = str(current or "").strip(), str(proposed or "").strip()
    return bool(_YEAR.match(proposed)) and (current == "" or bool(_YEAR.match(current))) and current != proposed


def _spoken_bits(media) -> dict[int, set[int]]:
    """Each spoken bit of a release, by its track's id(): its rank among them on its disc and over the release."""
    ranks: dict[int, set[int]] = {}
    for medium in media or ():
        before = len(ranks)
        for track in medium.get("tracks") or ():
            if _SPOKEN_BIT.match(str(track.get("title") or "").strip()):
                over = len(ranks) + 1
                ranks[id(track)] = {over - before, over}
    return ranks


def _titled_by_number(title: object, numbers: set[int]) -> bool:
    alone = _NUMBER_ALONE.match(str(title or "").strip())
    return bool(alone) and int(alone[1] or alone[2]) in numbers


def _latin_only(text: str) -> bool:
    return all(unicodedata.name(char, "").startswith("LATIN") for char in text if char.isalpha())


def replaces_script(current: object, proposed: object) -> bool:
    """A Latin value for a tag written in another script. ``is_proposable`` refuses it; an album's title is the one
    exception: an album found by its songs under another title is that release, so the release's title is proposed
    for it, on a certain match only and always waiting for approval (``compare_album``)."""
    current, proposed = str(current or "").strip(), str(proposed or "").strip()
    return bool(proposed) and not _latin_only(current) and _latin_only(proposed) \
        and not _SPECIAL_PURPOSE.match(proposed)


def is_proposable(field: str, current: object, proposed: object) -> bool:
    """Whether a MusicBrainz value may replace a tag at all: an original year never later than the
    tag's (a later release group is a reissue, compilation or two-in-one); never a special purpose
    value; never a Latin value for one written in another script (a transliteration or foreign edition);
    never a bilingual value in another script that holds a Latin tag's own text ("アンダー・ファイア = Under
    Fire" for "Under Fire"), whose Latin half the tag already is. An original-script restoration of a
    transliterated tag stays proposable."""
    current, proposed = str(current or "").strip(), str(proposed or "").strip()
    if field == "year":
        return current == "" or proposed < current
    if _SPECIAL_PURPOSE.match(proposed):
        return False
    if not _latin_only(current):
        return not _latin_only(proposed)
    own = _letters(unaccented(comparable(current)))
    return (_latin_only(proposed) or not own or _placeholder(field, current)
            or own not in _letters(unaccented(comparable(proposed))))


def _placeholder(field: str, value: str) -> bool:
    """An empty tag, or the placeholders the matcher reads past ("[unknown]", "Unknown Album", "Track 01")."""
    return is_placeholder("artist" if field in ("artist", "album_artist") else field, value)


# Marks of another script drawn like a Latin one, by the Latin mark each looks like.
_LOOKALIKE_MARKS = {"\u05be": "-", "\u058a": "-", "\u1400": "-", "\u05f3": "'", "\u055a": "'", "\u05f4": '"',
                    "\u05c3": ":", "\u0589": ":", "\ua789": ":", "\u060c": ",", "\u061b": ";", "\u061f": "?",
                    "\u066a": "%"}
LOOKALIKE_MARKS = "".join(_LOOKALIKE_MARKS)


def in_own_letters(current: object, proposed: str) -> str:
    """``proposed`` with letters of another script in a Latin word as the Latin ones they look like
    (with_latin_letters), and with the marks of a script it has no letter of ("Lantern\u05beGate", its hyphen Hebrew) as the Latin
    ones they look like, so that such a mark alone is no change. One the tag itself has stays."""
    def plain(match: re.Match[str]) -> str:
        script = unicodedata.name(match[0]).split()[0]
        return match[0] if match[0] in str(current or "") or any(
            char.isalpha() and unicodedata.name(char, "").startswith(script) for char in proposed
        ) else _LOOKALIKE_MARKS[match[0]]
    proposed = with_latin_letters(proposed, current)
    return re.sub(f"[{LOOKALIKE_MARKS}]", plain, proposed)


# Scripts that write a word with one sign, or no space between words.
_UNSPACED = ("CJK", "HIRAGANA", "KATAKANA", "HANGUL", "THAI", "LAO", "KHMER", "MYANMAR")


def _other_script(char: str) -> bool:
    """A letter that is not Latin in any style: no "\u00ba", no "\u02bb", which are written in Latin words."""
    return char.isalpha() and unicodedata.category(char) != "Lm" and not any(
        unicodedata.name(plain, "").startswith("LATIN") for plain in unicodedata.normalize("NFKC", char))


def puts_symbols(current: object, proposed: object) -> bool:
    """Whether a proposed value writes a word of a Latin tag with a letter of another script as a symbol ("\u03a9mega",
    "the \u03c0"): inside a Latin word, or alone beside other words. A name wholly in its original script is none."""
    current = str(current or "")
    if not _letters(current) or any(map(_other_script, current)):
        return False
    words = "".join(char if char.isalnum() or unicodedata.category(char)[0] == "M" else " "
                    for char in str(proposed or "")).split()
    letters = {word: [char for char in word if char.isalpha()] for word in words}
    foreign = [word for word in words if any(map(_other_script, word))]
    mixed = [word for word in foreign if not all(map(_other_script, letters[word]))]
    return bool(foreign) and (len(words) > 1 or bool(mixed)) and all(
        (word in mixed or len(word) == 1) and not any(
            unicodedata.name(char, "").startswith(_UNSPACED) for char in letters[word]) for word in foreign)


def comparable(value: object) -> str:
    """The text as compared: typographic quotes, apostrophes and dashes as plain ASCII."""
    return unicodedata.normalize("NFC", str(value or "")).translate(_TYPOGRAPHIC).replace("…", "...")


def _spaced(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def unaccented(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def _without_the(text: str) -> str:
    return _letters(unaccented(_LEADING_THE.sub("", _spaced(text))))


def _without_suffixes(text: str) -> str:
    previous = None
    while previous != text:
        previous, text = text, _SUFFIX.sub("", text).strip()
    return text


def plain_letters(text: str) -> str:
    """Letters and digits alone, without case or accents."""
    return _letters(unaccented(text))


def edit_distance(left: str, right: str, *, limit: int) -> int:
    """Edits between two texts, or ``limit + 1`` once they are further apart. Only the band
    within ``limit`` is compared, so the work grows with the length, not its square."""
    beyond = limit + 1
    if abs(len(left) - len(right)) > limit:
        return beyond
    previous = {column: column for column in range(min(len(right), limit) + 1)}
    for row, left_char in enumerate(left, 1):
        current: dict[int, int] = {}
        for column in range(max(0, row - limit), min(len(right), row + limit) + 1):
            current[column] = row if column == 0 else min(
                beyond, previous.get(column, beyond) + 1, current.get(column - 1, beyond) + 1,
                previous.get(column - 1, beyond) + (left_char != right[column - 1]))
        if min(current.values()) > limit:
            return beyond
        previous = current
    return previous.get(len(right), beyond)


def classify(field: str, current: object, proposed: object) -> str:
    """The kind of one change; ``field`` is album, album_artist, title, artist or year."""
    if field == "year":
        return "original_year"
    a, b = comparable(current), comparable(proposed)
    if _placeholder(field, a) and not _placeholder(field, b):
        return "placeholder"
    if a.casefold() == b.casefold():
        return "case"
    if _spaced(a) == _spaced(b):
        return "spacing"
    if _spaced(a).casefold() == _spaced(b).casefold():
        return "case_spacing"
    if not _letters(a) and not _letters(b):
        # Symbols alone ("!!!", "???") have no letters to agree on: another name, for review.
        return {"album": "album_title", "title": "track_title", "album_artist": "album_artist_renamed",
                "artist": "track_artist_renamed"}[field]
    if _letters(a) == _letters(b):
        return "punctuation"
    if plain_letters(a) == plain_letters(b):
        return "accents"
    if field in ("artist", "album_artist") and _without_the(a) == _without_the(b):
        return "leading_the"
    if field in ("title", "album"):
        stripped = _without_suffixes(a)
        if stripped and stripped.casefold() == _without_suffixes(b).casefold():
            return "edition_suffix"
        if edit_distance(plain_letters(a), plain_letters(b), limit=2) <= 2:
            return "small_edit"
        return "track_title" if field == "title" else "album_title"
    prefix = "track_artist" if field == "artist" else "album_artist"
    return f"{prefix}_joined" if _joined_credit(a, b) else f"{prefix}_renamed"


def _components(text: str) -> set[str]:
    """The artists a credit names, split on its join words and folded."""
    return {plain_letters(part) for part in _JOINED.split(text) if part and plain_letters(part)}


def is_case_only(row: Mapping[str, object]) -> bool:
    """Whether a changed name differs in capitals alone, whatever its row is listed as (a numbered sequence's title). It
    is the same name whichever song, artist or release it is found for, so nobody is asked about it."""
    return row["field"] in _TAG_FIELDS and classify(row["field"], row["current_value"], row["proposed_value"]) == "case"


def _is_small_fix(row: Mapping[str, object]) -> bool:
    """Whether a changed name is the same one written otherwise, so it applies whatever the match. A letter or two off
    is that only in a title long enough to tell ("No Day" is not "No Way") and never in a part number, which a song's
    own track number before its title ("05. Sail Out") is not; a title that names an edition moves with it
    (edition_rows). Writing in another script is no spelling."""
    if is_case_only(row):
        return True
    current, proposed = row["current_value"], row["proposed_value"]
    if (row["kind"] not in SMALL_FIX_KINDS or row["field"] == "album" and split_edition(current)[1]
            or _latin_only(current) and not _latin_only(proposed)):
        return False
    if row["field"] == "title" and (own := _TRACK_NUMBER.match(current)) and int(own[1]) == row["track_number"]:
        current = current[own.end():]
    return row["kind"] != "small_edit" or bool(near_title(current, proposed))


# What a tag of a fixed length holds of a longer name (ID3v1: 30 characters, spaces at its end lost), or one that says
# so with an ellipsis.
_CUT_OFF_LENGTHS = range(28, 31)
_ELLIPSIS = re.compile(r"\s*(?:…|\.{3})$")


def completes_cut_off(current: object, proposed: object) -> bool:
    """Whether the proposed name is the tag's own, which stops where the tag had no room for the rest. A tag that ends
    in a number inside a longer one ("Part 1" of "Part 12") tells nothing."""
    current = str(current or "").strip()
    start, whole = plain_letters(_ELLIPSIS.sub("", current)), plain_letters(proposed)
    if not (len(current) in _CUT_OFF_LENGTHS or _ELLIPSIS.search(current) and len(start) >= 8):
        return False
    return len(whole) > len(start) and whole.startswith(start) and not (start[-1:] + whole[len(start)]).isdigit()


def _joined_credit(current: str, proposed: str) -> bool:
    """A credit that adds or drops artists, or orders or joins the same ones otherwise: one side's
    artists all stand on the other side. A collaboration given an unrelated name is renamed."""
    if not (_JOINED.search(current) or _JOINED.search(proposed)):
        return False
    a, b = _components(current), _components(proposed)
    return bool(a and b) and (a <= b or b <= a)


# Words that name no one: articles and join words are shared by unrelated names.
_FILLER_WORDS = frozenset({"the", "a", "an", "and", "with", "feat", "ft", "featuring", "vs", "x", "of", "und", "et", "y"})


def _words(text: str) -> set[str]:
    return {word for word in re.findall(r"\w+", plain_letters_spaced(text)) if word not in _FILLER_WORDS}


def plain_letters_spaced(text: object) -> str:
    """Words without case or accents, Cyrillic transliterated, spaces kept."""
    return unaccented(transliterate_cyrillic(comparable(text))).casefold()


def _close(left: str, right: str) -> bool:
    """A close spelling: at most one edit in four letters (one at least, three at most)."""
    allowed = min(3, max(1, min(len(left), len(right)) // 4))
    return bool(left and right) and edit_distance(left, right, limit=allowed) <= allowed


def is_drastic(current: object, proposed: object) -> bool:
    """Whether a proposed value looks nothing like the tag: after folding (and transliterating Cyrillic)
    the two share no artist of a credit, no word and no close spelling of either. One classifier for
    the Edits Queue's "Drastic changes"."""
    a, b = plain_letters_spaced(current), plain_letters_spaced(proposed)
    if not a.strip() or not b.strip():
        return False
    if name_keys(current) & name_keys(proposed) or _components(a) & _components(b):
        return False
    words_a, words_b = _words(a), _words(b)
    if words_a & words_b:
        return False
    whole_a, whole_b = _letters(a), _letters(b)
    return not (_close(whole_a, whole_b)
                or any(_close(left, right) for left in words_a | _components(a) for right in words_b | _components(b)
                       if min(len(left), len(right)) >= 4))


def names_another_artist(current: object, proposed: object) -> bool:
    """Whether an album artist is replaced by someone else: neither name is a spelling of the other, nor holds the other
    or its artists whole. One word in common names no one ("Ada North", "Ben North")."""
    if name_keys(current) & name_keys(proposed):
        return False
    a, b = plain_letters_spaced(current), plain_letters_spaced(proposed)
    words_a, words_b = _words(a), _words(b)
    if words_a and words_b and (words_a <= words_b or words_b <= words_a):
        return False
    return not (_components(a) & _components(b) or _close(_letters(a), _letters(b)))


def _credits_own_artist(album: Mapping[str, object]) -> bool:
    """Whether the release credits the MusicBrainz artist the local one is matched to, under whatever name."""
    own = str(album.get("artist_mbid") or "").lower()
    return bool(own) and {str(part.get("artist_mbid") or "").lower()
                          for part in album.get("release_credit_parts") or ()} == {own}


def credited_album_artist(credit: list[dict[str, object]]) -> str:
    """The album artist of a release's credit: as credited, even where the artist's main name is
    another, but that main name where only punctuation or typography differs. Empty without every
    credited name: the main name never stands in for one (credit_text would use it). An artist the
    credit repeats counts once."""
    credit = collapsed_credit(credit)
    if not all(part.get("name") for part in credit):
        return ""
    credited = credit_text(credit)
    main = str(credit[0].get("artist_name") or "").strip() if len(credit) == 1 else ""
    return main if main and classify("album_artist", credited, main) in _SPELLING_KINDS else credited


def _various_artists_only(credit: list[dict[str, object]]) -> bool:
    return bool(credit) and all(str(part.get("artist_mbid") or "").lower() == VARIOUS_ARTISTS_MBID
                                or comparable(part.get("name")).strip().casefold() == "various artists"
                                for part in credit)


def _other_name_of(local_artist: object, credit: list[dict[str, object]], local_mbid: object) -> bool:
    """Whether every artist a credit names is another name of the local artist (``alternative_names``): the tag
    stays, and Album Details lists the credited name beside it."""
    parts = collapsed_credit(credit)
    return bool(parts) and len(alternative_names(local_artist, parts, local_mbid=local_mbid)) == len(parts)


def _credited_form_of(local_artist: object, credit: list[dict[str, object]]) -> bool:
    """Whether a release credits the local artist alone under another credited form ("Robin's
    Ensemble" for "Ensemble"): shown on the album, never written to its tag."""
    if len(credit) != 1 or _placeholder("album_artist", str(local_artist or "")):
        return False
    name, main = (str(credit[0].get(key) or "").strip() for key in ("name", "artist_name"))
    # A spelling-only credit ("EX-AM" for "EX/AM") is the main name: that stays a tag change.
    return bool(name and main and credited_album_artist(credit) != main) and any(
        name_keys(part) & name_keys(main) for part in [local_artist, *collaboration_participants(local_artist)])


# One enclosing pair, as compared (curly quotes are already plain).
_WRAPPERS = frozenset({("«", "»"), ("»", "«"), ('"', '"'), ("'", "'"), ("[", "]"), ("(", ")"), ("‹", "›"),
                       ("「", "」"), ("『", "』"), ("{", "}"), ("<", ">")})


def _unwrapped(text: str) -> str:
    return text[1:-1].strip() if len(text) > 2 and (text[0], text[-1]) in _WRAPPERS else text


def is_wrapper_only(current: object, proposed: object) -> bool:
    """Whether one side is the other in one enclosing pair of quotes, guillemets or brackets."""
    a, b = _spaced(comparable(current)), _spaced(comparable(proposed))
    return any(_unwrapped(wrapped) != wrapped and _unwrapped(wrapped).casefold() == bare.casefold()
               for wrapped, bare in ((a, b), (b, a)))


def _known_form(value: object, forms: object) -> bool:
    """Whether a tag is, folded, one of the release group's own titles or credits."""
    own = plain_letters(comparable(value))
    return bool(own) and any(plain_letters(comparable(form)) == own for form in forms or ())


def _group_releases(album: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The releases of the matched group, as 0408's release_group_editions row keeps them; none when the
    group is not known yet."""
    return [entry for entry in album.get("group_releases") or () if isinstance(entry, Mapping)]


def _group_titles(album: Mapping[str, object]) -> list[object]:
    return [entry.get("title") for entry in _group_releases(album)]


def _group_credits(album: Mapping[str, object]) -> list[str]:
    """Each release's credit as shown: its names and join phrases."""
    return ["".join(f"{part.get('name') or ''}{part.get('join_phrase') or ''}"
                    for part in collapsed_credit(entry.get("artist_credit")))
            for entry in _group_releases(album)]


def group_track_titles(album: Mapping[str, object]) -> dict[str, list[object]]:
    """Each decided-release track's title on every release of the group, keyed "medium:position" (audio
    tracks only): found by its recording, else at the same place; None where a release lacks the song."""
    releases = _group_releases(album)
    decided = next((entry for entry in releases if entry.get("release_mbid") == album.get("release_mbid")), None)
    if decided is None:
        return {}

    def title_on(entry, place, recording):
        tracks = entry.get("tracks") or {}
        if recording:
            found = next((track for track in tracks.values() if track and track[0] == recording), None)
            if found is not None:
                return found[1]
        track = tracks.get(place)
        return track[1] if track and (not recording or not track[0]) else None

    return {place: [title_on(entry, place, (track or [None])[0]) for entry in releases]
            for place, track in (decided.get("tracks") or {}).items()}


def _withheld(field: str, current: object, proposed: object, album: Mapping[str, object],
              group_titles: object) -> bool:
    """A tag another release of the matched release group carries (a reissue's
    title, a credit's other form) is a known a.k.a., never changed. A title only wrapped or unwrapped
    is proposed only where every release of the group has it so; unknown releases propose nothing."""
    if field == "album":
        return _known_form(current, [split_edition(title)[0] for title in _group_titles(album)])
    if field == "album_artist":
        return _known_form(current, _group_credits(album))
    if field == "title" and is_wrapper_only(current, proposed):
        # A release lacking the song (null) has no say; with no release holding it, nothing is proposed.
        held = [title for title in group_titles or () if title is not None]
        wanted = _spaced(comparable(proposed))
        return not held or any(_spaced(comparable(title)) != wanted for title in held)
    return False


_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9",
          "x": "10", "xi": "11", "xii": "12", "xiii": "13", "xiv": "14", "xv": "15", "xvi": "16", "xvii": "17",
          "xviii": "18", "xix": "19", "xx": "20"}
_FEATURED = re.compile(r"\s*[\(\[]?\s*\b(?:feat\.?|ft\.?|featuring)\s+(?P<names>[^\)\]]+?)\s*[\)\]]?\s*$", re.IGNORECASE)


def _title_word(token: str) -> str:
    """A title word as compared: folded, a Roman numeral as its number."""
    word = plain_letters(comparable(token))
    return _ROMAN.get(word, word)


def _title_words(text: object) -> list[str]:
    return [word for word in map(_title_word, str(text or "").split()) if word]


def _adds_version(current: object, proposed: object) -> bool:
    """Whether a proposal only adds a version or edition suffix to the tag ("Sail Out (live)")."""
    bare = _without_suffixes(_spaced(comparable(proposed)))
    return bare != _spaced(comparable(proposed)) and bare.casefold() == _spaced(comparable(current)).casefold()


def _numerals_only(current: object, proposed: object) -> bool:
    """Whether two titles differ only by Roman against Arabic numerals ("Episode 1", "Episode I")."""
    # A lone dash or colon is no word: "Song - Coda" and "Song: Coda" differ by punctuation, not numerals.
    plain = lambda text: [word for word in (plain_letters(comparable(token)) for token in str(text or "").split())
                          if word]
    return plain(current) != plain(proposed) and _title_words(current) == _title_words(proposed)


# A part of a suite numbered bare ("Titania (2)") or named ("Titania, Part 2", "Titania Pt. II").
_BARE_PART = re.compile(r"^(?P<base>.*?\S)\s*\((?P<number>\d{1,3})\)$")
_NAMED_PART = re.compile(r"^(?P<base>.*?\S)[\s,:.\-]*\(?\b(?:part|pt\.?)\s*(?P<number>\d{1,3}|[ivx]+)\)?$", re.IGNORECASE)


def _part(pattern: re.Pattern[str], text: object) -> tuple[list[str], str] | None:
    found = pattern.match(comparable(text).strip())
    return (_title_words(found.group("base")), _title_word(found.group("number"))) if found else None


def _bare_suites(titles: object) -> set[tuple[str, ...]]:
    """The suites numbered bare among titles: two or more sharing a title before "(1)", "(2)"…, numbered from 1.
    A lone "Song (2)" (a second take) is not a suite."""
    numbers: dict[tuple[str, ...], set[str]] = {}
    for title in titles:
        if found := _part(_BARE_PART, title):
            numbers.setdefault(tuple(found[0]), set()).add(found[1])
    return {base for base, found in numbers.items() if len(found) > 1 and "1" in found}


def numbers_parts_bare(media: object) -> bool:
    """Whether a release numbers a suite's parts bare in one of its media: MusicBrainz should name them "Part 1"."""
    return any(_bare_suites(track.get("title") for track in medium.get("tracks") or ()) for medium in media or ())


def _index_form_only(local_part: SuitePart | None, proposed: str) -> bool:
    """Whether a proposal only writes a local suite part's index in the one form ("Titania (1)" as "Titania,
    Part 1"): the same suite, index and song."""
    found = parse_suite_title(proposed)
    return local_part is not None and found is not None and suite_key(found) == suite_key(local_part) \
        and suite_fold(found.song) == suite_fold(local_part.song)


def _part_to_bare_number(current: object, proposed: object) -> bool:
    """Whether a proposal only turns a named part ("Part 2") into a bare number ("(2)"): never proposed."""
    named = _part(_NAMED_PART, current)
    return named is not None and named == _part(_BARE_PART, proposed)


def _richer_discogs_title(album: Mapping[str, object], local: Mapping[str, object],
                          remote: Mapping[str, object]) -> str | None:
    """The album's Discogs title at the local track's place (``discogs_titles``, by the Discogs match's pairing)
    where it begins with the release's whole title and says more, and the files' title does not: the richer
    title, whichever source holds it (G8). None otherwise."""
    titles = album.get("discogs_titles") or {}
    found = titles.get((int(local.get("disc_number") or 1), int(local.get("track_number") or 0)))
    if not found or richer_title(found, remote.get("title")) is None \
            or richer_title(local.get("title"), remote.get("title")) is not None:
        return None
    return str(found)


def _credit_artists(credit: object) -> frozenset[str]:
    return frozenset(str(part.get("artist_mbid") or "").lower() or comparable(part.get("name")).casefold()
                     for part in credit or () if isinstance(part, Mapping))


def _track_credit(track: Mapping[str, object], release_credit: object) -> list[Mapping[str, object]]:
    """A release track's artist: its own credit, or its recording's where the track's only repeats the release's
    and the recording names another artist (a promo credited to one band holding another's recordings)."""
    credit = list(track.get("artist_credit") or [])
    recording = list(track.get("recording_artist_credit") or [])
    if recording and credit and _credit_artists(credit) == _credit_artists(release_credit) \
            and _credit_artists(recording) != _credit_artists(credit):
        return recording
    return credit


def released_track_artist(track: Mapping[str, object], release_credit: object) -> str:
    """A release track's artist as text, the release's own where the track names none; empty where that is
    "Various Artists", who are no one."""
    credit = _track_credit(track, release_credit) or list(release_credit or [])
    return "" if _various_artists_only(credit) else credit_text(credit)


def _names_every_track_artist(album: Mapping[str, object]) -> bool:
    """Whether a split album's artist ("Ada North / Ben South") names exactly the artists the release credits on
    its tracks, more than its own credit names: it stays, and each track takes its own artist (matcher 12). A
    release crediting them all ("Ada North; Ben South") is still proposed in its own form."""
    participants = collaboration_participants(album.get("artist_name"))
    credits = [_track_credit(track, album.get("release_credit_parts")) for medium in album.get("media") or ()
               for track in medium.get("tracks") or ()]
    released = [{"name": name} for name in collaboration_participants(album.get("release_credit"))]
    if len(participants) < 2 or not credits or all(_credit_names(name, released) for name in participants):
        return False
    credited = [{"name": part.get("name")} for credit in credits for part in credit if isinstance(part, Mapping)]
    return all(_credit_names(name, credited) for name in participants) and all(
        any(name_keys(part.get("name")) & name_keys(name) for name in participants) for part in credited)


def _credit_names(names: str, credit: object) -> bool:
    """Whether a track credit names every artist of a title's "feat. …" (alias-aware keys)."""
    keys = set().union(*(name_keys(part.get(key)) for part in credit or () if isinstance(part, Mapping)
                         for key in ("name", "artist_name")), set())
    named = [name for name in re.split(r"\s*(?:,|&|\band\b|/)\s*", names) if name.strip()]
    return bool(named) and all(name_keys(name) & keys for name in named)


def _proposed_value(field: str, current: object, proposed: object, album: Mapping[str, object],
                    remote: Mapping[str, object] | None, local: Mapping[str, object] | None = None, *,
                    suite: bool = False) -> str | None:
    """The value to propose for a compared change, or None for none. A Roman against an Arabic numeral
    is no change outside a suite (whose bare number reads Roman, ``suite_title``), nor is a named part against a bare number; a title drops "feat. X" only where the track's credit names X, else keeps it. An album title is proposed as the release has it, series words or not."""
    proposed = in_own_letters(current, str(proposed or "").strip())
    if field in ("album", "title") and (repaired := mojibake_repair(current, proposed)):
        # Letters misread in another code page ("Prelśdio"): repaired, a richer local title kept whole
        # ("Prelúdio - Vidro" for the release's "Prelúdio", matcher 12).
        return repaired if comparable(repaired).startswith(comparable(proposed)) else proposed
    if field in ("album", "title") and ((not suite and _numerals_only(current, proposed))
                                       or _part_to_bare_number(current, proposed)):
        return None
    if field == "title" and not suite and not _FEATURED.search(comparable(current)) \
            and (richer := richer_title(current, proposed)) is not None:
        # The files say more than the source ("Interlude - Glass"): only its spelling of the part both hold (G8).
        # A "feat. X" the files add is the featured artist's rule below, not more of the title.
        # Not where the source's title ends inside the files' bracket ("(instrumental version)" for "(instrumental)"):
        # its closing bracket would land mid-phrase. The files' own wording stays.
        return richer if richer != str(current or "") and _bracket_depths(richer) == _bracket_depths(current) else None
    if field == "title" and remote is not None and _adds_version(current, proposed) and not (
            same_track_title(current, remote.get("title")) and track_length_agrees(dict(local or {}), dict(remote))):
        # A version word ("(instrumental)", "(live)") only for the track that is that
        # version: paired by its title, its length agreeing.
        return None
    if field == "title" and remote is not None:
        featured = _FEATURED.search(comparable(current))
        if featured and not _FEATURED.search(comparable(proposed)) \
                and not _credit_names(featured.group("names"), remote.get("artist_credit")):
            kept = comparable(current)[:featured.start()].strip()
            if _title_words(kept) == _title_words(proposed):
                return None
            return f"{proposed} {str(current or '')[featured.start():].strip()}"
    return proposed


def one_tag_change(field: str, current: object, proposed: object) -> str | None:
    """What one tag of a file with no album of its own (a loose track) is corrected to, by the rules an album's tags
    follow: version words, accents and richer titles kept, no other script. None for no change."""
    value = str(proposed or "").strip()
    if not value:
        return None  # Else the tag's own version words would be all that is left of it.
    if field in _TAG_FIELDS:
        value = _proposed_value(field, current, value, {}, None)
        value = _settled_text(field, current, value, None, trusted=True, suite=False) if value is not None else None
    return value if _differs(current, value) and is_proposable(field, current, value) else None


def _only_adds_marker(current: object, proposed: str, local: Mapping[str, object] | None,
                      remote: Mapping[str, object] | None,
                      listed: Mapping[str, list[Mapping[str, object]]]) -> bool:
    """Whether a song's new title adds a version marker ("(live)") to the old one, any other difference being one
    that applies by itself, and the file is that version: the paired recording's length agrees, and no disc of the
    release (``listed``: its tracks by their title's letters) holds the song unmarked at a length that agrees too (an
    instrumental's at any: both takes last as long)."""
    rest = without_added_marker(current, proposed)
    if not rest or remote is None or not track_length_agrees(dict(local or {}), dict(remote)) \
            or _differs(current, rest) and (classify("title", current, rest) not in _SPELLING_KINDS
                                            or part_numbers(current) != part_numbers(rest)):
        return False
    instrumental = is_instrumental({"title": proposed})
    return not any(instrumental or not track.get("length") or track_length_agrees(dict(local or {}), dict(track))
                   for track in listed.get(plain_letters(rest), ()))


def _rewrites(current: object, proposed: str) -> bool:
    return _differs(current, proposed) and is_proposable("title", current, proposed) \
        and classify("title", current, proposed) == "track_title"


def _settled_text(field: str, current: object, proposed: str, language: str | None, *, trusted: bool,
                  suite: bool) -> str | None:
    """A proposed title keeps the tag's version words ("(live)") and part number, and takes only the capitals its
    language writes (``language``: its album's); a name takes the capitals of a ``trusted`` source alone. No tag loses
    an accent the source left out. None for no change."""
    titled = field in ("album", "title")
    if titled and not _placeholder(field, str(current or "")):
        kept = with_version_words(current, proposed)
        if kept is None or not suite and (
                album_loses_part if field == "album" else song_loses_part)(current, kept):
            return None
        proposed = kept
        language = title_language(proposed, language)
        # A plain title tagged without one capital, in no language known: any capitals are better than none.
        if language is None and str(current or "").islower() and proposed.isascii():
            language = "en"
    return settled_capitals(current, with_accents(current, proposed), language if titled else None, trusted=trusted)


def _bracket_depths(title: object) -> list[int]:
    """How deep in round or square brackets each bracket of the title sits, in order: equal for two titles
    bracketed alike, and never so once one of them closes a bracket the other leaves open."""
    depths, depth = [], 0
    for character in str(title or ""):
        if character in "([":
            depth += 1
            depths.append(depth)
        elif character in ")]":
            depth -= 1
            depths.append(depth)
    return depths


def _differs(current: object, proposed: object) -> bool:
    return bool(str(proposed or "").strip()) and comparable(current) != comparable(proposed)


def perfect_match(album: Mapping[str, object], quality: object, pairs) -> bool:
    """The album is its release: every local track pairs with a release track (in any order), and every pair
    agrees (``_every_pair_agrees``)."""
    return _every_pair_agrees(quality, pairs) and _every_track_paired(album, pairs)


def _every_track_paired(album: Mapping[str, object], pairs) -> bool:
    paired = {(disc, number) for disc, number, _local, _remote in pairs}
    untagged = untagged_disc(local.get("disc_number") for local in album.get("tracks") or [])
    addressed = {(local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0))
                 for local in album.get("tracks") or []}
    return addressed <= paired


def _proves_new_names(album: Mapping[str, object], quality: object, pairs) -> bool:
    """Whether a match may give the album a title or an artist that has nothing of its own: every track of the album is
    a track of the release, or of its one disc the album is, none missing, with lengths that agree."""
    position = int(album.get("disc_position") or 0)
    listed = sum(len(medium.get("tracks") or ()) for medium in album.get("media") or ()
                 if not position or int(medium.get("position") or 0) == position)
    return quality in ("order_exact", "reordered") and _every_track_paired(album, pairs) and listed <= len(pairs) \
        and lengths_agree_in_place([dict(local) for _disc, _number, local, _remote in pairs],
                                   [dict(remote) for _disc, _number, _local, remote in pairs])


def _every_pair_agrees(quality: object, pairs) -> bool:
    """Whether every pair of a certain pairing agrees on title (as the matcher compares titles) and length (within
    its tolerance), whatever tracks either side has beside them."""
    return quality in ("order_exact", "reordered") and bool(pairs) and all(
        same_track_title(local.get("title"), remote.get("title")) and track_length_agrees(dict(local), dict(remote))
        for _disc, _number, local, remote in pairs)


def _proven_places(quality: object, pairs, own, closest: bool) -> set[tuple[int, int, int]]:
    """The places (and the track, where its place is shared) whose own pair proves the song on a partial match: its
    length agrees, whatever its tag calls it. An edition that is only the closest one may hold another song of that
    length there, so its title must agree too."""
    if quality not in ("order_exact", "reordered"):
        return set()
    proven, doubted = set(), set()
    for disc, number, local, remote in pairs:
        song = track_length_agrees(dict(local), dict(remote)) and (
            not closest or same_track_title(local.get("title"), remote.get("title")))
        (proven if song else doubted).add((disc, number, int(own(local) or 0)))
    return proven - doubted


def _one_song(titles: set[str]) -> bool:
    """Whether the titles at one place are one song's, spelled differently (its copies)."""
    first, *others = sorted(titles)
    return all(same_track_title(first, title) and part_numbers(first) == part_numbers(title) for title in others)


def paired_tracks(album: Mapping[str, object]) -> list[tuple[int, int, Mapping[str, object], Mapping[str, object]]]:
    """Each local track, at its address, with the release track it is compared against: by the stored edition
    pairing (every release decision stores one); by position when an exact order stored none; without one, by
    position only where the titles agree. An ambiguous pairing pairs none. Of two different local tracks at one
    position (a disc tagged without its number, an album's own song numbered again), only the one whose title is
    the release song's pairs, when exactly one is (copies of one song spelled differently all pair); their rows
    name their tracks (``shared_places``). An
    untagged track is disc 1, or disc 0 beside a tagged disc, as the matcher's pairing addresses it. A pairing
    entry naming the track's file pairs it, at the entry's place (an untagged file's, read from its name). A joined
    disc's songs (``joined_songs``) pair by such an entry alone and leave the album's own songs' places to them."""
    pairing = album.get("pairing")
    quality = (pairing or {}).get("match_quality")
    if quality == "ambiguous":
        return []
    by_position = {(int(medium.get("position") or 1), int(track.get("position") or 0)): track
                   for medium in album.get("media") or [] for track in medium.get("tracks") or []}
    first_medium = int(album.get("disc_position") or 1)
    stored = (pairing or {}).get("pairing") or {}
    disc_tags = [local.get("disc_number") for local in album.get("tracks") or []]
    untagged = untagged_disc(disc_tags)
    addressed = [(local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0), local)
                 for local in album.get("tracks") or []]
    by_file, joined = pairing_by_file(album), joined_songs(album)
    titles: dict[tuple[int, int], set[str]] = {}
    for disc, number, local in addressed:
        if int(local.get("track_id") or 0) not in joined:
            titles.setdefault((disc, number), set()).add(comparable(local.get("title")).casefold())
    pairs = []
    for disc, number, local in addressed:
        # A pairing that names the track's file pairs it at the place it gives (an untagged file's, from its name).
        place = (disc, number)
        if (entry := by_file.get(int(local.get("track_id") or 0))) is not None:
            place = (int(entry["disc_number"]), int(entry["track_number"]))
            remote = by_position.get((int(entry["release_disc"]), int(entry["release_position"])))
        elif int(local.get("track_id") or 0) in joined:
            remote = None
        elif quality == "reordered" or stored:
            remote = by_position.get(stored.get((disc, number)))
        else:
            remote = by_position.get((first_medium + local_medium(disc, disc_tags), number))
            if remote is not None and pairing is None and not same_track_title(local.get("title"), remote.get("title")):
                remote = None
        if remote is not None and number and int(local.get("track_id") or 0) not in joined \
                and len(titles[(disc, number)]) > 1 and not _one_song(titles[(disc, number)]):
            release_song = {title for title in titles[(disc, number)] if same_track_title(title, remote.get("title"))}
            if len(release_song) != 1 or comparable(local.get("title")).casefold() not in release_song:
                remote = None
        if remote is not None:
            pairs.append((*place, local, remote))
    return pairs


def joined_songs(album: Mapping[str, object]) -> set[int]:
    """The local tracks of the discs joined to the album (album_bonus_joins), each a disc of its own."""
    return {int(track_id) for disc in album.get("joined_discs") or () for track_id in disc.get("track_ids") or ()}


def pairing_by_file(album: Mapping[str, object]) -> dict[int, Mapping[str, object]]:
    """The stored pairing's entries (``pairing_entries``, as the matcher writes track_pairing) by the local track
    each names; none for an ambiguous pairing."""
    if ((album.get("pairing") or {}).get("match_quality")) == "ambiguous":
        return {}
    return {int(entry["local_track_id"]): entry for entry in album.get("pairing_entries") or ()
            if entry.get("local_track_id")}


def merged_suites(album: Mapping[str, object]) -> dict[int, int]:
    """Each local track of a merged join (several files the release holds as one track) with its part number, the
    files in their places' order."""
    groups: dict[tuple[int, int], list[Mapping[str, object]]] = {}
    for entry in pairing_by_file(album).values():
        if entry.get("joined") == "merged":
            groups.setdefault((int(entry["release_disc"]), int(entry["release_position"])), []).append(entry)
    return {int(entry["local_track_id"]): part
            for entries in groups.values() if len(entries) > 1
            for part, entry in enumerate(sorted(entries, key=lambda item: (int(item["disc_number"]),
                                                                            int(item["track_number"]))), start=1)}


def several_song_files(album: Mapping[str, object]) -> set[int]:
    """The local tracks whose file holds several songs of the release: a run of an album held as several files
    (``several_files``), or a file the pairing splits over release tracks. No one song names such a file."""
    return {int(part["local_track_id"]) for part in album.get("several_files") or ()
            if part.get("local_track_id") and int(part["track_count"]) > 1} | {
        track_id for track_id, entry in pairing_by_file(album).items() if entry.get("joined") == "split"}


def _fields_without_tags(album: Mapping[str, object], untagged: int, own) -> set[tuple[str, int, int, object]]:
    """(field, disc, track, track id where its place is shared) of each value the songs have from their folder's and
    files' names alone (each track's ``from_names``). The album's own fields are such where every song's are."""
    tracks = album.get("tracks") or ()
    found = {(field, local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0),
              own(local)) for local in tracks for field in ("title", "artist", "track_number", "disc_number")
             if field in (local.get("from_names") or ())}
    return found | {(field, 0, 0, None) for field in ("album", "album_artist")
                    if tracks and all(field in (local.get("from_names") or ()) for local in tracks)}


def shared_places(album: Mapping[str, object]) -> set[tuple[int, int]]:
    """The (disc, track) places two different local tracks hold, as paired_tracks addresses them."""
    disc_tags = [local.get("disc_number") for local in album.get("tracks") or ()]
    untagged = untagged_disc(disc_tags)
    titles: dict[tuple[int, int], set[str]] = {}
    for local in album.get("tracks") or ():
        place = (local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0))
        titles.setdefault(place, set()).add(comparable(local.get("title")).casefold())
    return {place for place, held in titles.items() if len(held) > 1}


def _shared_renumbers(album: Mapping[str, object], paired: set[int],
                      release_places: set[tuple[int, int]]) -> list[tuple[int, int, int, int]]:
    """The album's own songs at a place a release song holds (``release_places``), each numbered after the last track its disc holds (and
    the release's last song on it), in their own order: (disc, number, new number, track id)."""
    disc_tags = [local.get("disc_number") for local in album.get("tracks") or ()]
    untagged = untagged_disc(disc_tags)
    first_medium = int(album.get("disc_position") or 1)
    release_counts = {int(medium.get("position") or 1): len(medium.get("tracks") or ()) for medium in album.get("media") or ()}
    held: dict[int, list[tuple[int, int]]] = {}
    for local in album.get("tracks") or ():
        disc = local_disc_number(local.get("disc_number"), untagged)
        held.setdefault(disc, []).append((int(local.get("track_number") or 0), int(local.get("track_id") or 0)))
    found = []
    for disc, tracks in sorted(held.items()):
        last = max([release_counts.get(first_medium + local_medium(disc, disc_tags), 0), *(n for n, _id in tracks)])
        for number, track_id in sorted(tracks):
            if track_id and track_id not in paired and (disc, number) in release_places:
                last += 1
                found.append((disc, number, last, track_id))
    return found


_EXTRA_FITS_SECONDS = 3


def _doubtful_extras(album: Mapping[str, object], pairs) -> set[int]:
    """The album's own songs (files neither a pair nor the stored pairing holds) whose new number is never automatic: one as long as a release track
    (it may be that track's file, left unpaired), and one in another folder than every paired file (another release
    filed under the album)."""
    paired = {id(local) for _disc, _number, local, _remote in pairs}
    named = pairing_by_file(album)
    home = {local.get("folder_key") for _disc, _number, local, _remote in pairs} - {None, ""}
    lengths = [float(track["length"]) / 1000 for medium in album.get("media") or ()
               for track in medium.get("tracks") or () if track.get("length")]
    found = set()
    for local in album.get("tracks") or ():
        seconds = float(local.get("duration_seconds") or 0)
        if id(local) not in paired and local.get("track_id") and int(local["track_id"]) not in named and (
                seconds and any(abs(seconds - length) <= _EXTRA_FITS_SECONDS for length in lengths)
                or home and local.get("folder_key") and local["folder_key"] not in home):
            found.add(int(local["track_id"]))
    return found


_IN_BRACKETS = re.compile(r"[(\[]([^()\[\]]+)[)\]]")


def _names_song(title: str, song: str) -> bool:
    """Whether a tag names a release song written another way: as the matcher's titles agree, without a leading "The",
    or by the name of two words or more the release gives in brackets. Another part or version is another song."""
    if part_numbers(title) != part_numbers(song) or _versions_named(title) != _versions_named(song):
        return False
    own = _without_the(comparable(title))
    names = [name for name in _IN_BRACKETS.findall(comparable(song)) if len(name.split()) > 1 and not _versions_named(name)]
    return same_track_title(title, song) or bool(own) and own in {_without_the(name) for name in (comparable(song), *names)}


def _may_name_song(title: str, song: str) -> bool:
    """Whether a tag could mean a release song at all: its other takes and parts, and a title nearly the same, count."""
    title, song = (_LEADING_THE.sub("", _spaced(text)) for text in (title, song))
    return same_track_title(title, song) or loosely_same_song(title, song) or near_title(title, song) > 0


def _song_written_otherwise(title: str, own: int, songs: Mapping[int, str], listed: list[str]) -> int | None:
    """The one song of ``songs`` a tag names written another way (``_names_song``); None where it could be the song its
    file is paired with (``own``), or a second one of all the release's songs (``listed``)."""
    named = [song for song, name in songs.items() if song != own and _names_song(title, name)]
    if len(named) != 1 or _may_name_song(title, songs[own]):
        return None
    return named[0] if sum(_may_name_song(title, name) for name in listed) <= 1 else None


def _hold_crossed_titles(rows: list[dict[str, object]], pairs, album: Mapping[str, object]) -> None:
    """A title that is another song's of the release is never replaced without approval, whatever its kind. Where the
    file paired with that other song changes its title too, the titles stand on each other's songs: all of them are
    the album's one track order change, a reworded title among them included, not renames of their own. A title that
    changes in capitals alone already stands on its own song. A title whose letters are no release song's is read as the
    one song it names written another way, only where that song's own file is titled as another song in turn."""
    def letters(title: object) -> str:
        return plain_letters(comparable(title))

    songs: dict[str, set[int]] = {}
    paired: dict[tuple[int, int, str], set[int]] = {}
    for disc, number, local, remote in pairs:
        songs.setdefault(letters(remote.get("title")), set()).add(id(remote))
        paired.setdefault((disc, number, str(local.get("title") or "")), set()).add(id(remote))
    changed: dict[int, list[dict[str, object]]] = {}
    for row in rows:
        if row["field"] == "title" and row["kind"] not in ("suite_part", "part_number") and not is_case_only(row):
            for song in paired.get((row["disc_number"], row["track_number"], row["current_value"]), ()):
                changed.setdefault(song, []).append(row)
    # Only the songs whose own file has another title can have lent theirs; every song of the release can be meant.
    lent = {id(remote): str(remote.get("title") or "") for *_place, remote in pairs if id(remote) in changed}
    listed = [str(track.get("title") or "") for medium in album.get("media") or () for track in medium.get("tracks") or ()]
    crossed: list[tuple[dict[str, object], int, set[int]]] = []
    read: list[tuple[dict[str, object], int, set[int]]] = []
    for song, found in changed.items():
        for row in found:
            title = letters(row["current_value"])
            named = songs.get(title, set()) if title else set()
            if named and song not in named:
                crossed.append((row, song, named))
            elif title and not named and len(changed) > 1:
                other = _song_written_otherwise(str(row["current_value"]), song, lent, listed)
                if other is not None:
                    read.append((row, song, {other}))
    while True:
        titled_as_another = {song for _row, song, _named in [*crossed, *read]}
        kept = [entry for entry in read if entry[2] <= titled_as_another]
        if len(kept) == len(read):
            break
        read = kept
    for row, _song, named in [*crossed, *read]:
        row["mode"] = "review"
        others = [other for name in named for other in changed.get(name, ())]
        for member in [row, *others] if others else ():
            member.update(kind="track_order", mode="review")


def _hold_taken_numbers(rows: list[dict[str, object]], album: Mapping[str, object], pairs) -> None:
    """An automatic track number that another file of the album keeps on that disc waits for approval: two files
    would hold one number. A copy of the same release song may share it. So does the number of an own song that may
    be a release track's file or another release's (``_doubtful_extras``)."""
    doubtful = _doubtful_extras(album, pairs)
    for row in rows:
        if row["field"] == "track_number" and row.get("mode") == "auto" and row["kind"] == "disc_track_number" \
                and int(row.get("local_track_id") or 0) in doubtful:
            row["mode"] = "review"
    disc_tags = [local.get("disc_number") for local in album.get("tracks") or ()]
    untagged = untagged_disc(disc_tags)
    song = {id(local): id(remote) for _disc, _number, local, remote in pairs}
    named = {track_id: (entry["release_disc"], entry["release_position"])
             for track_id, entry in pairing_by_file(album).items()}
    placed = [(local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0), local)
              for local in album.get("tracks") or ()]
    moves = {(row["disc_number"], row["track_number"], int(row.get("local_track_id") or 0)): row
             for row in rows if row["field"] in ("track_number", "disc_number")}
    # Read from the rows, not ``moves``: a file moved to another disc and number has a row for each at one key.
    discs = {(row["disc_number"], row["track_number"], int(row.get("local_track_id") or 0)): str(row["proposed_value"])
             for row in rows if row["field"] == "disc_number"}
    for row in rows:
        if row["field"] != "track_number" or row.get("mode") != "auto" or not str(row["proposed_value"]).isdigit():
            continue
        place, track_id = (row["disc_number"], row["track_number"]), int(row.get("local_track_id") or 0)
        disc = discs.get((*place, track_id), discs.get((*place, 0), str(place[0])))
        own = [local for *at, local in placed
               if (int(local.get("track_id") or 0) == track_id if track_id else tuple(at) == place)]
        songs = {song[id(local)] for local in own if id(local) in song} | {
            named[int(local["track_id"])] for local in own if int(local.get("track_id") or 0) in named}
        if any(str(other_disc) == disc and number == int(row["proposed_value"])
               and not any(local is held for held in own)
               and (other_disc, number, int(local.get("track_id") or 0)) not in moves
               and (other_disc, number, 0) not in moves and song.get(id(local)) not in songs
               and named.get(int(local.get("track_id") or 0)) not in songs
               for other_disc, number, local in placed):
            row["mode"] = "review"


def _gap_renumbers(album: Mapping[str, object], paired: set[tuple[int, int]]) -> list[tuple[int, list[tuple[int, int]]]]:
    """Per local disc, the album's own songs to renumber: each unpaired track numbered past the release's last
    song on its medium and past a gap after the number before it, as (number, the number after the one before)."""
    disc_tags = [local.get("disc_number") for local in album.get("tracks") or ()]
    untagged = untagged_disc(disc_tags)
    first_medium = int(album.get("disc_position") or 1)
    release_counts = {int(medium.get("position") or 1): len(medium.get("tracks") or ()) for medium in album.get("media") or ()}
    numbers: dict[int, set[int]] = {}
    for local in album.get("tracks") or ():
        numbers.setdefault(local_disc_number(local.get("disc_number"), untagged), set()).add(int(local.get("track_number") or 0))
    found = []
    for disc, held in sorted(numbers.items()):
        last_release = release_counts.get(first_medium + local_medium(disc, disc_tags), 0)
        previous, renumbered = 0, []
        for number in sorted(held - {0}):
            extra = (disc, number) not in paired and number > last_release
            if extra and previous and number > previous + 1:
                renumbered.append((number, previous + 1))
                previous += 1
            else:
                previous = number
        if renumbered:
            found.append((disc, renumbered))
    return found


# The fields each kind the matcher sends may name; a proposal whose kind does not fit is left out.
_SENT_KIND_FIELDS = {"original_year": {"year"}, "sequence_title": {"title", "track_number"},
                     "disc_split": {"disc_number", "disc_total"}, "bonus_disc": {"disc_number", "disc_total"},
                     "track_order": {"track_number", "disc_number"}}
_TAG_FIELDS = frozenset({"album", "album_artist", "title", "artist"})
_SHOWN_FIELDS = ALBUM_OWN_FIELDS | {"title", "artist", "track_number", "disc_number"}
# What one song says of the file it is in.
_SONG_FIELDS = frozenset({"title", "artist", "track_number"})


def _own_proposals(album: Mapping[str, object]) -> list[tuple[Mapping[str, object], str]]:
    """The matcher's proposals with their kinds. A track order that moves nothing and only fills the empty disc number
    of songs already in place is the disc they are on, not an order."""
    proposals = [(proposal, kind) for proposal in album.get("proposals") or () if (kind := _proposal_kind(proposal))]
    order = [proposal for proposal, kind in proposals if kind == "track_order"]
    if not all(proposal["field"] == "disc_number" and str(proposal.get("current_value") or "0") == "0" for proposal in order):
        return proposals
    return [(proposal, "disc_split" if kind == "track_order" else kind) for proposal, kind in proposals]


def _proposal_kind(proposal: Mapping[str, object]) -> str | None:
    """The kind of one matcher proposal, or None to leave it out. A tag value is classified as
    any compared one; the sent kind names it only where that is no change for approval, so a
    sent kind never makes a big change automatic."""
    field, sent = proposal.get("field"), proposal.get("kind")
    current, proposed = proposal.get("current_value"), proposal.get("proposed_value")
    fits = field in _SENT_KIND_FIELDS.get(sent, ())
    if field in _TAG_FIELDS:
        own = classify(field, current, proposed)
        return sent if fits and own not in REVIEW_KINDS else own
    if not fits or (field == "year" and not is_year_change(current, proposed)):
        return None
    return sent


def _same_name(name: object, other: object) -> bool:
    return comparable(name).casefold() == comparable(other).casefold()


def folder_base_name(folder: str) -> str:
    return folder.replace("\\", "/").rstrip("/").rpartition("/")[2]


def album_folder_rows(tracks: list[Mapping[str, object]], *, source: str,
                      exceptions: Mapping[tuple, str]) -> list[dict[str, object]]:
    """One row per folder of the album outside its own album folder: the album folders the folder rule keeps one
    album (album_separation; disc and part folders belong to theirs), the one holding most of its tracks its own (of two holding as many, the one in the main library).
    The row names both folders by name and its outside folder's first track. A folder of copies, of another disc, or
    with a song at a place that is taken there or by a folder proposed before it, is never proposed (``why_folder_stays``). A folder of found tracks (another
    album's folder) is the found tracks' own rows' to move; one the user removed from the queue stays."""
    from music_app.services.album_separation import album_folder_groups, why_folder_stays

    groups = album_folder_groups(tracks)
    if len(groups) < 2:
        return []
    members = [[track for track in tracks if track.get("folder") in group] for group in groups]
    home = max(range(len(groups)), key=lambda index: (
        len(members[index]), all(track.get("root_kind") == _MAIN_ROOT for track in members[index]), -index))
    home_name = folder_base_name(min(groups[home], key=len))
    home_roots = {track.get("root_kind") for track in members[home]}
    rows, together = [], members[home]
    for index, group in enumerate(groups):
        outside = members[index]
        if index == home or not outside or all(track.get("foreign_folder") for track in outside):
            continue
        change = ("folder", 0, 0, folder_base_name(min(group, key=len)), home_name)
        if change in exceptions or why_folder_stays(together, outside):
            continue
        together = [*together, *outside]
        automatic = home_roots == {_MAIN_ROOT} and all(track.get("root_kind") not in (None, _MAIN_ROOT)
                                                       for track in outside)
        rows.append({"field": "folder", "disc_number": 0, "track_number": 0, "current_value": change[3],
                     "proposed_value": change[4], "kind": ALBUM_FOLDER_KIND, "source": source, "extra": False,
                     "mode": "auto" if automatic else "review",
                     "local_track_id": min(int(track["track_id"]) for track in outside)})
    return rows


def disc_album_folder_name(year: object, title: object) -> str:
    """The album folder the discs of a joined album go under: "<year> - <album>", the album's name alone without a
    year."""
    from music_app.services.move_planner import safe_path_name

    name = safe_path_name(str(title or ""))
    return f"{int(year)} - {name}" if str(year or "").strip().isdigit() and int(year) > 0 else name


def disc_folder_place(row: Mapping[str, object]) -> tuple[str, int] | None:
    """The album folder's name and the disc of a folder row that moves a joined disc's folder ("<album folder>/CD<n>");
    None for any other row. A folder's own name holds no "/"."""
    folder, slash, disc = str(row.get("proposed_value") or "").rpartition("/CD")
    if row.get("kind") != ALBUM_FOLDER_KIND or not slash or not folder or not disc.isdigit():
        return None
    return folder, int(disc)


def disc_folder_rows(album: Mapping[str, object], *, source: str,
                     exceptions: Mapping[tuple, str]) -> list[dict[str, object]]:
    """One row per disc folder of an album whose discs were joined from albums of their own (``joined_discs``: each
    joined disc's songs and the disc it is shown as) and do not stand under one album folder: its folder moves to
    "<year> - <album>/CD<n>". Always waits for approval. The disc is the join's, not the files' tag, which may still say
    disc 1. Nothing is proposed when the album's own songs are on several discs or in several folders, when a disc
    is in several folders or shares its folder with another disc, or when every disc folder already stands under one
    parent as a disc folder; a folder already in its place gets no row, and one the user removed from the queue stays,
    also when the album has another title since."""
    of_disc = {int(track_id): int(disc["disc"]) for disc in album.get("joined_discs") or () if disc.get("disc")
               for track_id in disc.get("track_ids") or ()}
    tracks = [track for track in album.get("tracks") or () if track.get("folder") and track.get("track_id") is not None]
    own = [track for track in tracks if int(track["track_id"]) not in of_disc]
    own_discs = {int(track.get("disc_number") or 0) or 1 for track in own}
    if not of_disc or not own or len(own_discs) != 1 or own_discs & set(of_disc.values()):
        return []
    folders: dict[int, set[str]] = {}
    for track in tracks:
        folders.setdefault(of_disc.get(int(track["track_id"]), next(iter(own_discs))), set()).add(str(track["folder"]))
    places = {disc: next(iter(held)).replace("\\", "/").rstrip("/") for disc, held in folders.items() if len(held) == 1}
    if len(places) != len(folders) or len(places) < 2 or len(set(places.values())) != len(places):
        return []
    if len({place.rpartition("/")[0] for place in places.values()}) == 1 \
            and all(is_disc_folder_name(folder_base_name(place)) for place in places.values()):
        return []
    name = disc_album_folder_name(album.get("year"), album.get("title"))
    removed = {(kept[3], str(kept[4]).rpartition("/")[2]) for kept in exceptions if kept[0] == "folder"}
    rows = []
    for disc, place in sorted(places.items()):
        parent, _, base = place.rpartition("/")
        if (base, f"CD{disc}") in removed or (base == f"CD{disc}" and folder_base_name(parent) == name):
            continue
        rows.append({"field": "folder", "disc_number": 0, "track_number": 0, "current_value": base,
                     "proposed_value": f"{name}/CD{disc}", "kind": ALBUM_FOLDER_KIND, "source": source, "extra": False,
                     "mode": "review",
                     "local_track_id": min(int(track["track_id"]) for track in tracks
                                           if str(track["folder"]).replace("\\", "/").rstrip("/") == place)})
    return rows


def mark_foreign_folders(tracks: list[dict[str, object]]) -> None:
    """Mark each track whose file sits in another album's folder: one whose other files (the folder's stored
    audio count less this album's own files there) outnumber the album's own. A folder with no stored count is
    never guessed."""
    own = Counter(track.get("folder_key") for track in tracks if track.get("folder_key"))
    for track in tracks:
        folder, count = track.get("folder_key"), track.get("folder_audio_files")
        if folder and count is not None:
            track["foreign_folder"] = int(count) - own[folder] > own[folder]


# A folder with more audio files than this is no album's folder, and is not read for the album it belongs to.
ALBUM_FOLDER_FILES = 500
_BRACKETS = re.compile(r"\s*[(\[{].*$")


def _folder_words(name: str) -> str:
    """A title's or folder's words, a number written against a word apart from it: "1973Harbour"."""
    return duplicate_card_text(re.sub(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)", " ", name))


def mark_other_albums_folders(tracks: list[dict[str, object]], folders: Iterable[Mapping[str, object]],
                              titles: Iterable[object], *, title: object) -> None:
    """Mark each track in a folder that is another album's (``other_albums_folder``), the only place a track is
    proposed to leave: one other album (``folders``: each shared folder's largest) has more than half of its files, and
    is no other disc or edition of this album, by its release or its title; and the folder is not named after this album
    (its ``title`` or its release's ``titles``). An artist's general folder, with many albums' files, is no album's."""
    named = {words for name in (title, *titles) for text in (comparable(name), _BRACKETS.sub("", comparable(name)))
             if (words := _folder_words(text))}
    others = {str(folder["folder_key"]) for folder in folders if (owner := folder.get("owner"))
              and 2 * int(owner["files"]) > int(folder["audio"]) and not owner["same_release"]
              and not discs_of_one_album(title, owner["title"])}
    for track in tracks:
        path = str(track.get("folder") or "")
        name = folder_base_name(path)
        if is_disc_folder_name(name):
            name = f"{folder_base_name(path[:-len(name) - 1])} {name}"
        track["other_albums_folder"] = track.get("folder_key") in others and not any(
            f" {words} " in f" {_folder_words(name)} " for words in named)


_HEADING_END = re.compile(r"[:\-\u2013\u2014,/|.]\s*$")


def album_title_target(tag: object, release_title: object, group_title: object) -> object:
    """The title an album's tag is compared with: the release's, unless the release's title only puts a series
    heading before its release group's title ("Collection, XV: Quiet Harbour", group "Quiet Harbour") and the tag
    is the group's title or a near spelling of it, without the heading: then the group's. A symbol as the group's
    title ("\u25bc") against a spelled-out tag: the tag itself, so nothing is proposed."""
    release, group = comparable(release_title).strip(), comparable(group_title).strip()
    if not group or len(release) <= len(group) or not release.casefold().endswith(group.casefold()):
        return release_title
    heading = plain_letters(_HEADING_END.sub("", release[:len(release) - len(group)]))
    if not heading or not _HEADING_END.search(release[:len(release) - len(group)]):
        return release_title
    local, wanted = plain_letters(comparable(tag)), plain_letters(group)
    if len(wanted) < 2 and len(local) >= 2:
        return tag  # A symbol, which a spelled-out tag is not a spelling of.
    if heading in local or not (local == wanted or _close(local, wanted)):
        return release_title
    return str(group_title)


def edition_rows(rows: list[dict[str, object]], *, title: object, proposed: object, edition: object, source: str,
                 released_edition: str = "", known: object = "", exceptions: Mapping[tuple[object, ...], str] | None = None,
                 shown_only: bool = False) -> list[dict[str, object]]:
    """``rows`` with the album's edition row, for every source: the edition ``title`` (the album's) names moves to the
    edition tag, which holds ``edition``. The title's row and it are one change, decided together, so where one cannot
    be proposed the other is not. A title naming none lets an empty tag take the one ``proposed`` (the source's title,
    ``known`` without its edition) names, or the ``released_edition`` taken out of it before. ``shown_only``: neither is written to files, as a CUE sheet keeps its title."""
    exceptions = exceptions or {}
    plain, released = split_edition(proposed, known=known)
    released = ", ".join(filter(None, (released, released_edition)))
    named = split_edition(title, known=plain)[1]
    row = next((row for row in rows if row["field"] == "album"), None)
    if named and row is None:
        return rows
    held = str(edition or "").strip()
    wanted = with_edition(held, named) if named else held or released
    change = ("edition", 0, 0, held, wanted)
    if named and shown_only:
        row["shown_only"] = True
    if wanted == held:
        return rows
    if exceptions.get(change) == "confirmed_edit":
        return [other for other in rows if other is not row] if named else rows
    kept = change in exceptions or bool(named and row["kept"])
    if named:
        row["kept"] = kept
    added = {"field": "edition", "disc_number": 0, "track_number": 0, "current_value": held, "proposed_value": wanted,
             "kind": "edition_suffix", "kept": kept, "source": source, "extra": False, "marker": False,
             **({"shown_only": True} if shown_only else {})}
    at = rows.index(row) + 1 if row else 0
    return [*rows[:at], added, *rows[at:]]


def renamed_by_hand(exceptions: Mapping[tuple, str], title: object) -> bool:
    """Whether the album's title ``title`` is one the user typed and kept against the album's match."""
    held = ("album", 0, 0, str(title or ""))
    return any(origin == "confirmed_edit" and change[:4] == held for change, origin in exceptions.items())


def _mark_shown(rows: list[dict[str, object]], album: Mapping[str, object]) -> None:
    """Mark (``pair_proven``) the waiting values that show although the match is not certain (shows_waiting), or whose
    name only completes a cut-off tag. Where more than half of the album's songs would take a name of something else,
    none of its song titles shows; an edition taken out of an album title shows with that title alone."""
    waiting = [row for row in rows if row["mode"] == "review" and row["field"] in _SHOWN_FIELDS]
    shown = {id(row) for row in waiting if row["field"] in _TAG_FIELDS and completes_cut_off(
                 row["current_value"], row["proposed_value"])
             or shows_waiting(row, album.get("artist_name"), placeholder=row["field"] in _TAG_FIELDS and _placeholder(
                 str(row["field"]), str(row["current_value"] or "")))}
    titles = [row for row in waiting if row["field"] == "title"]
    if 2 * sum(id(row) not in shown for row in titles) > len(album.get("tracks") or ()):
        shown -= {id(row) for row in titles}
    if any(row["field"] == "album" and id(row) not in shown for row in waiting):
        shown -= {id(row) for row in waiting if row["field"] == "edition"}
    for row in waiting:
        if id(row) in shown:
            row["pair_proven"] = True


def compare_album(album: Mapping[str, object]) -> dict[str, object]:
    """Every difference between an album's tags and its certain release, classified.

    ``album`` carries title, artist_name, release_title, release_credit, media, tracks
    [{disc_number, track_number, title, artist}] and ``pairing`` as album_track_pairing
    returns it (None until the album is re-checked). Tracks pair as paired_tracks says. An
    ambiguous pairing compares no tracks and sends the album to review whole; so does the
    guard. ``exceptions`` maps a kept change (field, disc, track, tag, MusicBrainz value) to its
    origin, as musicbrainz_tag_exceptions.excepted_fields reads it: a confirmed edit is left out,
    and a removed correction stays a suggestion that never applies automatically. A value that is
    not proposable is left out, unless the library owner kept or ``approved`` that exact change. ``proposals``
    holds the matcher's own changes (0281), which replace the compared change at their place. ``artist_rename``
    ({from, to}) is the artist's confirmed rename (0443), for an album still under its old name.
    ``edition`` is the album's edition tag, which takes the edition its title names.
    ``partial_match`` ("closest" for the closest edition only) is a release that holds only part of the album, or the
    album only part of it: a title or artist of a track its own pair proves carries ``pair_proven`` and is shown like
    one of a certain match, and the tracks' artists apply once every pair agrees; the album's own fields still wait.
    Returns {"rows": [...], "review_whole": bool}."""
    rows: list[dict[str, object]] = []
    exceptions = album.get("exceptions") or {}
    approved = album.get("approved") or frozenset()
    seen_changes: set[tuple[object, ...]] = set()

    proposals = _own_proposals(album)
    proposed_places = {(proposal["field"], int(proposal.get("disc_number") or 0),
                        int(proposal.get("track_number") or 0)) for proposal, _kind in proposals}

    # Where the release came from: Discogs-only albums compare on this same path.
    source = str(album.get("source") or "musicbrainz")

    # Each release track's titles across the release group.
    group_tracks = group_track_titles(album)
    group_keys = {id(track): f"{int(medium.get('position') or 1)}:{int(track.get('position') or 0)}"
                  for medium in album.get("media") or [] for track in medium.get("tracks") or []}

    listed: dict[str, list[Mapping[str, object]]] = {}
    for medium in album.get("media") or []:
        for track in medium.get("tracks") or []:
            listed.setdefault(plain_letters(str(track.get("title") or "")), []).append(track)

    shared = shared_places(album)
    untagged = untagged_disc([local.get("disc_number") for local in album.get("tracks") or ()])

    language = voted_language(track.get("title") for tracks in (
        album.get("tracks") or (), *(medium.get("tracks") or () for medium in album.get("media") or ())) for track in tracks)

    # A file of several songs takes no song's title, artist or number: its songs come from its CUE sheet or split.
    several = several_song_files(album)
    several_places = {
        place for local in album.get("tracks") or () if int(local.get("track_id") or 0) in several
        for place in [(local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0))]
        if place not in shared} | {(disc, number) for disc, number, local, _remote in paired_tracks(album)
                                   if int(local.get("track_id") or 0) in several}

    def own(local):
        """A track's id where its place is shared, so its row writes it alone."""
        place = (local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0))
        return local.get("track_id") if place in shared else None

    def names_album(current):
        """Whether a track is titled as its album and the release spells the album so too: a slip in its track title."""
        return plain_letters(comparable(current)) == plain_letters(comparable(title)) \
            == plain_letters(comparable(release_title)) != ""

    # What only a folder's or file's name says (0952's folders) is no tag: the change is compared with the empty one.
    unnamed = _fields_without_tags(album, untagged, own)

    # The titles the source writes substantially otherwise, whatever words of its own the tag keeps: the guard's count.
    rewritten = set()

    def add(field, disc, track, current, proposed, kind=None, remote=None, local=None, extra=False, track_id=None, suite=False,
            trusted=source != "discogs", read=None, shown_only=False):
        # ``read``: the tag as it is compared, where that is not the whole of it (an album title without its edition).
        # ``shown_only``: never written to the file.
        if (field, disc, track, track_id) in unnamed:
            current = read = ""
        read = current if read is None else read
        if kind is None and (field, disc, track) in proposed_places:
            return
        if field in _SONG_FIELDS and (int(track_id) in several if track_id else (disc, track) in several_places):
            return
        change = (field, disc, track, str(current or ""), str(proposed or "").strip())
        if change not in approved and change not in exceptions:
            if _withheld(field, read, proposed, album, group_tracks.get(group_keys.get(id(remote)))):
                if read == current:
                    return
                proposed = read
            if kind is None:
                proposed = _proposed_value(field, read, proposed, album, remote, local, suite=suite)
                if field == "title" and proposed is not None and _rewrites(current, proposed) \
                        and exceptions.get((field, disc, track, str(current or ""), proposed)) != "confirmed_edit":
                    rewritten.add((disc, track, str(current or "")))
                if proposed is not None and field in _TAG_FIELDS:
                    proposed = _settled_text(field, read, proposed, language, trusted=trusted, suite=suite)
                if field == "title" and names_album(current) and proposed is not None \
                        and classify(field, current, proposed) == "small_edit":
                    return
                if proposed is None:
                    if read == current:
                        return
                    proposed = read
                change = (field, disc, track, str(current or ""), proposed)
            elif field in _TAG_FIELDS:  # The matcher's own: a title the release has at another place.
                proposed = in_own_letters(current, str(proposed or "").strip())
                change = (field, disc, track, str(current or ""), proposed)
        # Copies with different titles can still share an artist change: it is one change.
        # An album title the user typed and kept against the match is still suggested: it waits for approval whatever
        # its kind, and is not shown in place of the tag meanwhile.
        by_hand = field == "album" and renamed_by_hand(exceptions, current)
        if (_differs(current, proposed) and (by_hand or exceptions.get(change) != "confirmed_edit")
                and (shown_only or is_proposable(field, current, proposed) or change in exceptions or change in approved
                     or field == "album" and replaces_script(current, proposed))
                and change not in seen_changes):
            seen_changes.add(change)
            rows.append({"field": field, "disc_number": disc, "track_number": track,
                         "current_value": str(current or ""), "proposed_value": str(proposed).strip(),
                         "kind": kind or classify(field, current, proposed), "kept": by_hand or change in exceptions,
                         "source": source, "extra": extra, **({"after_undo": True} if by_hand else {}),
                         "marker": field == "title" and kind is None and source == "musicbrainz"
                         and _only_adds_marker(
                             current, str(proposed).strip(), local, remote, listed),
                         # Two tracks at one place: the row names its own.
                         **({"local_track_id": track_id} if track_id else {}),
                         **({"shown_only": True} if shown_only else {})})

    # An album that is one disc of a larger release (a collection's fourth disc) is that disc's own title where it
    # has one (matcher 12; a bare "CD 4" names nothing) and the tag is not the release's title already
    # (disc_album_title), unless other local albums hold the release's other discs: one album split in two, proposed
    # to be combined instead. A disc MusicBrainz gives no name of its own keeps one its tag gives it.
    position, titles = int(album.get("disc_position") or 0), (album.get("release_title"), album.get("release_group_title"))
    disc_name = next((disc["name"] for disc in musicbrainz_disc_names({"media": album.get("media")})
                      if disc["position"] == position), "")
    disc_title = disc_name if disc_name and not album.get("other_discs_local") \
        and takes_disc_title(album.get("title"), disc_name, titles) else ""
    own_title = bool(position and not disc_title and album.get("release_title")
                     and (not disc_name or is_disc_label(disc_name)) and keeps_own_title(album.get("title"), titles))
    # An edition is no part of a title: the tag's and the release's are compared without it (edition_rows moves it).
    group_title = split_edition(album.get("release_group_title"))[0]
    # Nor are edition words the release alone adds ("[Bonus Tracks]").
    named_title, added_edition = split_added_edition(
        disc_title or album.get("release_title"), album.get("title"), album.get("release_group_title"))
    release_title = split_edition(named_title, known=group_title)[0]
    title = split_edition(album.get("title"), known=release_title)[0]
    if release_title:
        if own_title:
            target = title
        elif disc_title:
            target = release_title
        elif position and plain_letters(comparable(title)) == plain_letters(comparable(group_title)):
            target = group_title  # A box named otherwise than its group: the tag is the group's title already.
        else:
            target = album_title_target(title, release_title, group_title)
        add("album", 0, 0, album.get("title"), target, read=title)
        rows = edition_rows(rows, title="" if ("album", 0, 0, None) in unnamed else album.get("title"),
                            proposed=named_title, edition=album.get("edition"),
                            released_edition=added_edition, source=source, known=group_title, exceptions=exceptions,
                            # A CUE sheet has no field for an edition and is not rewritten for one.
                            shown_only=any(track.get("cue") for track in album.get("tracks") or ()))
    # "Various Artists" is proposed like any album artist; tracks keep their own.
    if ("album_artist", 0, 0, None) in unnamed or not (
            _credited_form_of(album.get("artist_name"), album.get("release_credit_parts") or [])
            or _other_name_of(album.get("artist_name"), album.get("release_credit_parts") or [],
                              album.get("artist_mbid"))
            or _names_every_track_artist(album)):
        add("album_artist", 0, 0, album.get("artist_name"), album.get("release_credit"))
    quality = (album.get("pairing") or {}).get("match_quality")
    # Copies of one song at one position are one track: the same change twice can't be decided
    # (one decision per exact change) and would weigh twice in the guard.
    pairs, copies = [], set()
    for disc, number, local, remote in paired_tracks(album):
        copy = (disc, number, local.get("title"), local.get("artist"))
        if copy not in copies:
            copies.add(copy)
            pairs.append((copy[0], copy[1], local, remote))
    compared_titles = len(pairs)
    local_tracks = list(album.get("tracks") or ())
    suite_parts = dict(zip(map(id, local_tracks), album_suites(track.get("title") for track in local_tracks)))
    remote_tracks = [track for medium in album.get("media") or () for track in medium.get("tracks") or ()]
    suite_parts |= dict(zip(map(id, remote_tracks), album_suites(track.get("title") for track in remote_tracks)))
    # A song added to a local part follows the separator its suite's other parts use.
    separators = {}
    for part in map(suite_parts.get, map(id, local_tracks)):
        if (separator := song_separator(part)) is not None:
            separators.setdefault(suite_key(part)[0], separator)
    # A suite head in front of a song (an index, then the name the album's titles share) stays before the source's
    # song (G10).
    heads = dict(zip(map(id, local_tracks), suite_heads(track.get("title") for track in local_tracks)))
    merged = merged_suites(album)
    spoken_bits = _spoken_bits(album.get("media"))
    # The places of tracks another artist recorded (``_track_credit`` took the recording's credit): an artist rename
    # never renames them.
    recorded_elsewhere: set[tuple[int, int]] = set()
    for disc, number, local, remote in pairs:
        if (part := merged.get(int(local.get("track_id") or 0))) is not None:
            # A file of a track the release holds whole is named as its part ("The Crown I: Opening"), unless its
            # title already names that suite.
            suite = str(remote.get("title") or "").strip()
            if suite and not suite_name_in(local.get("title"), suite):
                add("title", disc, number, local.get("title"), f"{suite} {roman_numeral(part)}: {local.get('title')}",
                    "suite_part", track_id=own(local))
            continue
        spoken = id(remote) in spoken_bits and _titled_by_number(local.get("title"), {number, *spoken_bits[id(remote)]})
        # Whichever side names a suite keeps its name and index, in the one form for the index.
        local_part, remote_part = suite_parts.get(id(local)), suite_parts.get(id(remote))
        headed = headed_suite_title(heads.get(id(local)), local.get("title"), remote.get("title"))
        proposed = headed or suite_title(
            local.get("title"), local_part, remote.get("title"), remote_part,
            separator=separators.get(suite_key(local_part)[0], " - ") if local_part else " - ")
        if spoken:
            # No title of the album's, so the guard weighs its songs without it.
            compared_titles -= 1
            add("title", disc, number, local.get("title"), SPOKEN_TITLE, "placeholder", track_id=own(local), shown_only=True)
        elif headed is None and _index_form_only(local_part, proposed):
            add("title", disc, number, local.get("title"), proposed, "part_number", track_id=own(local))
        elif headed is not None or local_part is not None or remote_part is not None:
            add("title", disc, number, local.get("title"), proposed, remote=remote, local=local, track_id=own(local),
                suite=True)
        else:
            richer = _richer_discogs_title(album, local, remote)
            add("title", disc, number, local.get("title"), richer or proposed,
                remote=remote, local=local, track_id=own(local), trusted=source != "discogs" and not richer)
        credit = _track_credit(remote, album.get("release_credit_parts"))
        if credit != list(remote.get("artist_credit") or []):
            recorded_elsewhere.add((disc, number))
        # The album artist's own MusicBrainz artist names a track tagged with the album artist only.
        own_mbid = album.get("artist_mbid") \
            if comparable(local.get("artist")) == comparable(album.get("artist_name")) else None
        # "Various Artists" names no one; a track takes only its own artist, and keeps its tag where the credit is
        # only another form of it ("LBN" for "Long Band Name") or another name of the same act.
        if not _various_artists_only(credit) and (("artist", disc, number, own(local)) in unnamed or not (
                _credited_form_of(local.get("artist"), credit)
                or _other_name_of(local.get("artist"), credit, own_mbid))):
            add("artist", disc, number, local.get("artist"), credit_text(credit), track_id=own(local))
        if ("track_number", disc, number, own(local)) in unnamed and (
                "track_number", disc, number) not in proposed_places:
            add("track_number", disc, number, "", group_keys[id(remote)].split(":")[1], "disc_track_number",
                track_id=own(local))
    # A bonus track found on another edition of the album (BONUS FROM ANOTHER EDITION, matcher 12) takes that
    # edition's title: "edition_titles" names each one's file with the edition track's title. Never by its place:
    # a joined disc without disc tags has its songs at the numbers of the album's own.
    songs = {int(track.get("track_id") or 0): track for track in album.get("tracks") or ()}
    for item in album.get("edition_titles") or ():
        if (local := songs.get(int(item["track_id"]))) is not None:
            add("title", local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0),
                local.get("title"), item.get("proposed"), track_id=own(local))
    # Each track takes the number and name of the release disc it is paired with: an album
    # that is one disc of a release (a "(CD2)" folder, whose title loses the marker through the album title row
    # above), and an album holding several discs' tracks on one level, whose tracks moving to another disc are
    # numbered on it ("14" is "1" of CD2). A matcher's own disc or track number at a place wins.
    # A bonus disc of another local album waits in that album's item, which numbers and names its disc.
    # An album of one disc whose release's others the library does not hold takes no disc number, unless its title
    # names the disc (that marker leaves the title). A disc that takes one takes it whole, the album's own songs too.
    if not album.get("bonus_disc_waiting") and (
            int(album.get("disc_position") or 0) or len(album.get("media") or ()) > 1):
        names = {str(int(medium.get("position") or 1)): str(medium.get("title") or "").strip()
                 for medium in album.get("media") or ()}
        media_of: dict[int, set[str]] = {}
        for _disc, _number, local, remote in pairs:
            media_of.setdefault(local_disc_number(local.get("disc_number"), untagged), set()).add(
                group_keys[id(remote)].split(":")[0])
        lone = len({local_disc_number(local.get("disc_number"), untagged) for local in local_tracks}) == 1 \
            and len(set().union(*media_of.values())) == 1 \
            and not album.get("other_discs_local") and not album.get("beside_main_album") \
            and clean_album_disc_marker(album.get("title")) is None
        for disc, number, local, remote in pairs:
            medium, position = group_keys[id(remote)].split(":")
            if names.get(medium):
                add("disc_subtitle", disc, number, local.get("disc_subtitle") or "", names[medium], "disc_split", track_id=own(local))
            if lone or ("disc_number", disc, number) in proposed_places or (
                    str(local.get("disc_number") or "") == medium
                    and ("disc_number", disc, number, own(local)) not in unnamed):
                continue
            add("disc_number", disc, number, local.get("disc_number") or "", medium, "disc_split", track_id=own(local))
            if ("track_number", disc, number) not in proposed_places:
                add("track_number", disc, number, str(number), position, "disc_track_number", track_id=own(local))
        paired = {id(local) for _disc, _number, local, _remote in pairs}
        for local in () if lone else local_tracks:
            disc, number = local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0)
            media = media_of.get(disc, ())
            if number and id(local) not in paired and len(media) == 1 and str(local.get("disc_number") or "") not in media \
                    and ("disc_number", disc, number) not in proposed_places:
                add("disc_number", disc, number, local.get("disc_number") or "", *media, "disc_split", track_id=own(local))
    elif len(album.get("media") or ()) == 1:
        # A lone disc of a one-disc release keeps no "disc 1 of 2": its disc total is cleaned.
        for disc, number, local, _remote in pairs:
            if str(local.get("total_discs") or "").strip() not in {"", "0", "1"}:
                add("disc_total", disc, number, str(local["total_discs"]), "1", "disc_split", track_id=own(local))
    # The songs of a bonus disc joined to the album (album_bonus_joins) take the name MusicBrainz gives that disc.
    named = {(row["disc_number"], row["track_number"], row.get("local_track_id")) for row in rows
             if row["field"] == "disc_subtitle"}
    for joined in album.get("joined_discs") or ():
        name, songs = proposed_disc_name(joined), {int(track_id) for track_id in joined.get("track_ids") or ()}
        for local in local_tracks if name else ():
            place = (local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0))
            if int(local.get("track_id") or 0) in songs and (*place, own(local)) not in named:
                add("disc_subtitle", *place, local.get("disc_subtitle") or "", name, "disc_split", track_id=own(local))
    # The album's own songs (on no release) numbered past a gap after the release's last song follow it: 7, then
    # 12, is 7, then 8. Only with a certain pairing, and never where a release song is missing (it holds no file).
    # A joined disc keeps its own numbers, from 1 again: its songs follow no song of the album.
    disc_songs = joined_songs(album)
    own_songs = {**album, "tracks": [local for local in album.get("tracks") or ()
                                     if int(local.get("track_id") or 0) not in disc_songs]}
    own_pairs = [pair for pair in pairs if int(pair[2].get("track_id") or 0) not in disc_songs]
    if quality in ("order_exact", "reordered"):
        for disc, renumbered in _gap_renumbers(own_songs, {(disc, number) for disc, number, _local, _remote in own_pairs}):
            for number, proposed in renumbered:
                if ("track_number", disc, number) not in proposed_places:
                    add("track_number", disc, number, str(number), str(proposed), "disc_track_number")
    # The album's own songs numbered again at a release song's place (1, 2 after the last track) follow the last
        # track; only with a certain pairing.
    if quality in ("order_exact", "reordered"):
        # The album's own songs alone: a joined disc's entry names no place of theirs.
        by_file = {track_id: entry for track_id, entry in pairing_by_file(album).items() if track_id not in disc_songs}
        paired_ids = {int(local.get("track_id") or 0) for _disc, _number, local, _remote in own_pairs} | set(by_file)
        # A release song's place also where only the stored pairing names its files (copies titled apart).
        held = shared & ({(disc, number) for disc, number, _local, _remote in own_pairs} | {
            (int(entry["disc_number"]), int(entry["track_number"])) for entry in by_file.values()})
        for disc, number, proposed, track_id in _shared_renumbers(own_songs, paired_ids, held):
            add("track_number", disc, number, str(number), str(proposed), "disc_track_number", track_id=track_id)
    # A proposal at a place no single tagged track holds (an untagged file's, from its name) names its file.
    tagged = {}
    for local in album.get("tracks") or ():
        place = (local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0))
        tagged[place] = None if place in tagged or place in shared else local.get("track_id")
    files = {(int(entry["disc_number"]), int(entry["track_number"])): int(track_id)
             for track_id, entry in pairing_by_file(album).items()}
    for proposal, kind in proposals:
        place = (int(proposal.get("disc_number") or 0), int(proposal.get("track_number") or 0))
        add(proposal["field"], place[0], place[1],
            proposal.get("current_value"), proposal.get("proposed_value"), kind, extra=bool(proposal.get("extra")),
            track_id=None if tagged.get(place) or not place[1] else files.get(place))
    rewritten |= {(row["disc_number"], row["track_number"], row["current_value"])
                  for row in rows if row["field"] == "title" and row["kind"] == "track_title"}
    review_whole = quality == "ambiguous" or (compared_titles > 0 and len(rewritten) / compared_titles > GUARD_SHARE)
    perfect = perfect_match(album, quality, pairs)
    # The album's own fields follow the match's stored certainty (``certain_match``); a source that stores none
    # (a Discogs release) is certain when every track agrees.
    certain = bool(album["certain_match"]) if "certain_match" in album else perfect
    # Together they wait too where the title or the artist would be replaced by a name with nothing of it, unless the
    # songs prove the release whole or a person chose it.
    certain_names = certain and (bool(album.get("artist_chosen")) or _proves_new_names(album, quality, pairs) or not any(
        row["field"] in ("album", "album_artist") and row["kind"] != "placeholder"
        and is_drastic(row["current_value"], row["proposed_value"]) for row in rows))
    partial = album.get("partial_match")
    # A song tagged "Various" names nobody: it takes its own artist as an empty tag does, where its pair is in no
    # doubt, whatever another song of the album is called.
    nameless = [row for row in rows if row["field"] == "artist" and names_no_artist(row["current_value"])]
    if nameless:
        proven = _proven_places(quality, pairs, own, partial == "closest")
        whole = _proves_new_names(album, quality, pairs)
        for row in nameless:
            if whole or (row["disc_number"], row["track_number"], int(row.get("local_track_id") or 0)) in proven:
                row["kind"] = "placeholder"
    automatic = AUTO_KINDS | (PERFECT_MATCH_AUTO_KINDS if perfect or partial and _every_pair_agrees(quality, pairs)
                              else frozenset())
    if partial and not review_whole:
        proven = _proven_places(quality, pairs, own, partial == "closest")
        for row in rows:
            if row["field"] in ("title", "artist") and (row["disc_number"], row["track_number"],
                                                        int(row.get("local_track_id") or 0)) in proven:
                row["pair_proven"] = True
    replaced_by = None
    # The release's Latin title for a title tagged in another script: only where the songs make the release certain.
    if not certain:
        rows = [row for row in rows
                if not (row["field"] == "album" and replaces_script(row["current_value"], row["proposed_value"]))]
    # A symbol for a plain word is a styling, which waits; an album title's edition waits with it.
    styled = {row["field"] for row in rows if row["field"] in ("album", "album_artist")
              and row["kind"] != "placeholder" and puts_symbols(row["current_value"], row["proposed_value"])}
    if "album" in styled:
        styled.add("edition")
    for row in rows:
        kept, marker = row.pop("kept"), row.pop("marker")
        symbols = row["field"] in styled or row["field"] in ("title", "artist") and row["kind"] != "placeholder" \
            and puts_symbols(row["current_value"], row["proposed_value"])
        # A title in other letters is another name to the reader: never written without approval.
        symbols = symbols or row["field"] == "album" and replaces_script(row["current_value"], row["proposed_value"])
        if row["field"] in ALBUM_OWN_FIELDS:
            # Not on an album sent to review whole: its pairing or its titles are in doubt whatever the tier. A small
            # fix is the same name on any of them.
            # The original year is the release group's: known, it needs no certain release.
            # A person who saved the release already chose its artist (``artist_chosen``): that never waits again.
            chosen = row["field"] == "album_artist" and album.get("artist_chosen")
            # Another artist's name is never written without approval, however certain the match; it is shown meanwhile.
            replaced = row["kind"] == "album_artist_renamed" and not _credits_own_artist(album) \
                and names_another_artist(row["current_value"], row["proposed_value"])
            row["mode"] = "auto" if not kept and (chosen or not review_whole and not replaced and not symbols and (
                certain_names or row["field"] == "year" and album.get("group_known")) or _is_small_fix(row)) else "review"
            if replaced and not chosen and not kept:
                replaced_by = (row["current_value"], row["proposed_value"])
        elif marker and certain and not review_whole and not kept and not symbols:
            row.update(kind="edition_suffix", mode="auto")
        else:
            # An ambiguous pairing does not tell which song a song's change is for: only its capitals are no question.
            # A song's shown-only title changes no file, so nothing about it is to be approved.
            row["mode"] = "auto" if not kept and not symbols and (
                row["kind"] in automatic and not review_whole or row.get("shown_only") and quality != "ambiguous"
                or _is_small_fix(row) and (quality != "ambiguous" or is_case_only(row))) else "review"
    if replaced_by:
        # The songs' same change is one with it, and waits with it; a song by a third artist keeps its own rule.
        for row in rows:
            if row["field"] == "artist" and all(map(_same_name, (row["current_value"], row["proposed_value"]), replaced_by)):
                row["mode"] = "review"
    _hold_crossed_titles(rows, pairs, album)
    # A joined disc is a disc of its own, whatever number its files are tagged with: it takes none of the album's.
    _hold_taken_numbers(rows, own_songs, own_pairs)
    # Where every new title only stands on another's song, the album is listed by that one track order change, however
    # many titles it moves; any other new title keeps it whole. What the guard held back above still waits.
    if quality != "ambiguous" and rewritten <= {(row["disc_number"], row["track_number"], row["current_value"])
                                                for row in rows if row["field"] == "title" and row["kind"] == "track_order"}:
        review_whole = False
    # Review whole names what waits: an album with nothing waiting is never listed as needing it. An original year
    # depends on the release group alone, not on the pairing or the titles: waiting, it is listed as a year.
    review_whole = review_whole and any(row["mode"] == "review" and row["kind"] != "original_year" for row in rows)
    # A file the scan read no audio from (length 0) is broken on any pairing: its track is proposed for deletion,
    # always waiting for approval, and is no part of the guard. One the user removed from the queue stays; a CUE
    # sheet's track has no file of its own.
    for track in album.get("tracks") or ():
        seconds = track.get("duration_seconds")
        change = ("file", int(track.get("disc_number") or 0), int(track.get("track_number") or 0),
                  str(track.get("title") or ""), BROKEN_FILE_VALUE)
        if seconds is not None and float(seconds) <= 0 and not track.get("cue") and change not in exceptions:
            rows.append({"field": "file", "disc_number": change[1], "track_number": change[2],
                         "current_value": change[3], "proposed_value": BROKEN_FILE_VALUE, "kind": "broken_file",
                         "source": source, "extra": False, "mode": "review"})
    # A joined album's discs that do not stand under one album folder are proposed their place there; the songs of a
    # joined disc are never the rest of the album's own folder.
    # The album folder takes the title the app shows (``year`` is the shown one already).
    disc_rows = disc_folder_rows({**album, "title": album.get("shown_title") or album.get("title")},
                                 source=source, exceptions=exceptions)
    joined = joined_songs(album)
    rows.extend(row for row in album_folder_rows(list(album.get("tracks") or ()), source=source, exceptions=exceptions)
                if not (disc_rows and int(row["local_track_id"]) in joined))
    rows.extend(disc_rows)
    # An album held as one file of its whole release: its CUE sheet, and its split where the file's format allows.
    rows.extend(one_file_rows(album, source=source, exceptions=exceptions))
    # An album whose songs are separate files in a rare lossless format: its conversion, waiting for approval.
    rows.extend(conversion_rows(album, source=source, exceptions=exceptions))
    # A paired track whose file sits in another album's folder is proposed its release's own
    # folder, as the release's track: always waiting, and moved only once the user names where.
    if quality != "ambiguous":
        for disc, number, local, remote in pairs:
            change = ("folder", disc, number, FOREIGN_FOLDER_VALUE, group_keys[id(remote)])
            if local.get("other_albums_folder") and change not in exceptions:
                rows.append({"field": "folder", "disc_number": disc, "track_number": number,
                             "current_value": change[3], "proposed_value": change[4], "kind": RELEASE_FOLDER_KIND,
                             "source": source, "extra": False, "mode": "review",
                             **({"local_track_id": local["track_id"]} if local.get("track_id") else {})})
    rename = album.get("artist_rename")
    if rename and _same_name(album.get("artist_name"), rename["from"]):
        # In place of the album's own artist rows: its album artist, and each track still under the old name, at its
        # place (copies at one place are one row; where two different tracks share it, the row names its own). A
        # track another artist recorded (G10) keeps its own row instead.
        rows = [row for row in rows if row["field"] != "album_artist"
                and not (row["field"] == "artist" and _same_name(row["current_value"], rename["from"])
                         and (row["disc_number"], row["track_number"]) not in recorded_elsewhere)]
        renamed = {"kind": ARTIST_RENAME_KIND, "kept": False, "source": source, "extra": False, "mode": "review",
                   "proposed_value": str(rename["to"])}
        rows.append({**renamed, "field": "album_artist", "disc_number": 0, "track_number": 0,
                     "current_value": str(album.get("artist_name") or "")})
        # An album compared against no release passes its tracks with the rename alone.
        tracks = list(album.get("tracks") or rename.get("tracks") or ())

        def place_of(local):
            return local_disc_number(local.get("disc_number"), untagged), int(local.get("track_number") or 0)

        # A place another artist's track also holds: no copies of one song, so each renamed track names its own.
        mixed = {place_of(local) for local in tracks if not _same_name(local.get("artist"), rename["from"])}
        places = sorted({(*place_of(local), str(local.get("artist") or ""),
                          own(local) or (int(local.get("track_id") or 0) if place_of(local) in mixed else 0))
                         for local in tracks if _same_name(local.get("artist"), rename["from"])})
        places = [place for place in places if place[:2] not in recorded_elsewhere]
        rows.extend({**renamed, "field": "artist", "disc_number": disc, "track_number": number, "current_value": artist,
                     **({"local_track_id": track_id} if track_id else {})}
                    for disc, number, artist, track_id in places)
    for bonus in album.get("bonus_discs") or ():
        rows.append({"field": "bonus_disc", "disc_number": 0, "track_number": 0,
                     "current_value": str(bonus["album_key"]),
                     "proposed_value": bonus_disc_value(bonus["release_mbid"], bonus["disc_position"]),
                     "kind": BONUS_DISC_KIND, "source": source, "extra": False, "mode": "review"})
    if album.get("certain_match") is not True:  # Every waiting value of a certain match shows.
        _mark_shown(rows, album)
    if album.get("sound_release"):
        change = (SOUND_FIELD, 0, 0, "", str(album["sound_release"]))
        if exceptions.get(change) != "confirmed_edit":
            rows.append({"field": SOUND_FIELD, "disc_number": 0, "track_number": 0, "current_value": "",
                         "proposed_value": change[4], "kind": SOUND_KIND, "source": "musicbrainz", "extra": False,
                         "mode": "review", "shown_only": True})
    return {"rows": rows, "review_whole": review_whole}
