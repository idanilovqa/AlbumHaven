"""Whether an album that is one disc of a larger release is titled as that disc or as the release."""
from __future__ import annotations

import re
import unicodedata

from music_app.services.album_disc_titles import clean_album_disc_marker
from music_app.services.edition_title_normalization import split_edition
from music_app.services.filename_evidence import is_placeholder
from music_app.services.musicbrainz_evidence import fold, title_agreement

# The words a disc is labelled with ("Bonus CD Version 1995", "The Original 1971 Stereo Mix"): alone they say which
# disc it is, not what the album is called.
_LABEL_WORD = re.compile(
    r"(?:the|an?|of|and|with|main|first|second|new|full|special|limited|deluxe|expanded|enhanced|anniversary"
    r"|bonus|extras?|additional|studio|original|released|unreleased|album|editions?|versions?|re-?master(?:s|ed)?"
    r"|cds?|dis[ck]s?|dvds?|sacds?|blurays?|blu|rays?|lps?|vinyl|audio|video|film|materials?|tracks?"
    r"|mono|stereo|quad|surround|mix(?:es)?|remix(?:es|ed)?|instrumentals?|orchestral|acoustic|live|demos?"
    r"|soundtrack|motion|picture|score"
    r"|бонус\w*|диски?|альбом|трек(?:и|ов)?|верси[яи]|издание|ремикс\w*|концерт|инструментал\w*)", re.IGNORECASE)
_BRACKETS = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_CATALOGUE_NUMBER = re.compile(r"[A-Z]{2,6}[ -]?\d{3,}(?:-\d+)?")
_BARE_DISC = re.compile(r"\W*(?:cd|dis[ck]|диск)\W*\d*\W*", re.IGNORECASE)
_SUBTITLE = re.compile(r"\s*:\s+|\s+[-–—]\s+")
# "Those Who Wander ... (Disc 1)": a title cut short.
_CUT_SHORT = re.compile(r"(?:\.{2,}|…)\s*(?:[(\[][^()\[\]]*[)\]]\s*)*$")
_LATIN_OR_CYRILLIC = re.compile(r"[a-zа-яё]", re.IGNORECASE)
# Latin letters a Russian word is mistyped with.
_LOOKALIKES = str.maketrans("aceopxyABCEHKMOPTX", "асеорхуАВСЕНКМОРТХ")


def _words(text: object) -> list[str]:
    return re.findall(r"\w+", str(text or "").casefold().replace("&", " and "))


def is_disc_label(name: str) -> bool:
    """A disc's name that only labels it: "bonus disc", "the released album (HBR 9241)", a bare number."""
    words = _words(_BRACKETS.sub(" ", name)) or _words(name)
    if _CATALOGUE_NUMBER.fullmatch(name.strip()):
        return True
    rest = [word for word in words if not _LABEL_WORD.fullmatch(word)]
    # A number beside label words is a year or a count; four digits by themselves may be a title ("1984").
    return all(word.isdigit() for word in rest) and (len(rest) < len(words) or len("".join(rest)) < 3)


def _bare_titles(title: object, release_titles: tuple[object, ...]) -> tuple[str, list[str]]:
    """The tag without its edition and disc number, and each release title without its edition."""
    plain = split_edition(title)[0]
    marked = clean_album_disc_marker(plain)
    return marked[0] if marked else plain, [split_edition(release)[0] for release in release_titles if release]


def takes_disc_title(title: object, disc_title: str, release_titles: tuple[object, ...]) -> bool:
    """Whether the album tagged ``title`` is called ``disc_title``, its disc's name, and not one of the
    ``release_titles`` (the release's and its group's). It is where the tag is that name, says it beside the release's
    title, or is another title altogether; never where the tag is the release's title, edition and disc words aside,
    or the name is only a label."""
    disc = _words(disc_title)
    if _words(title) == disc:
        return True
    if is_disc_label(disc_title):
        return False
    plain, releases = _bare_titles(title, release_titles)
    if any(_words(plain) == _words(release) for release in releases):
        return False
    own = _words(title)
    if any(own[start:start + len(disc)] == disc for start in range(len(own) - len(disc) + 1)):
        return True
    # The disc's name often says more: "Live in Porto" is the beginning of "Live in Porto 12/03/2010".
    parts = [_words(part) for part in (plain, *_SUBTITLE.split(plain)[1:])]
    if any(len(part) > 1 and disc[:len(part)] == part for part in parts):
        return True
    return not any(title_agreement(plain, release) in ("exact", "fuzzy") for release in releases)


def keeps_own_title(title: object, release_titles: tuple[object, ...]) -> bool:
    """Whether the tag ``title`` of one disc, which MusicBrainz gives no name of its own, names another thing than the
    release: the disc's own name, which the release's title would replace. A spelling, a shortening or another script of
    one of ``release_titles`` is the release's title; where the two cannot be told apart, the tag stays."""
    if is_placeholder("album", title) or _BARE_DISC.fullmatch(str(title)):
        return False
    plain, releases = _bare_titles(title, release_titles)
    if _CUT_SHORT.search(str(title)) and any(_letters(release).startswith(_letters(plain)) for release in releases):
        return False
    return not any(_names_release(plain, release) for release in releases)


def _names_release(title: str, release: str) -> bool:
    title = re.sub(r"\w+", _one_script, title)
    ours, theirs = _letters(title), _letters(release)
    if ours == theirs or _letters(_BRACKETS.sub(" ", title)) == theirs:
        return True
    if not _LATIN_OR_CYRILLIC.search(release) and any(map(str.isalpha, release)):
        # Another script, which nothing here reads: a transliteration or translation, unless the tag only labels a disc.
        return bool(_LATIN_OR_CYRILLIC.search(title)) and not is_disc_label(title)
    if theirs in map(_letters, _SUBTITLE.split(title)[1:]):
        return True  # "Composer: Lantern Gate".
    agreement = title_agreement(title, release)
    if agreement in ("fuzzy", "typo"):
        # Letters left out, doubled or swapped are a slip; another letter may make another word ("Night", "Light").
        mine, other = fold(title).replace(" ", ""), fold(release).replace(" ", "")
        return len(mine) != len(other) or sorted(mine) == sorted(other)
    # A tag that goes on after the release's title names more than the release.
    return agreement == "exact" and not ours.startswith(theirs)


def _letters(text: str) -> str:
    plain = unicodedata.normalize("NFKD", "".join(_words(text)))
    return "".join(char for char in plain if not unicodedata.combining(char))


def _one_script(word: re.Match[str]) -> str:
    """A word of Russian letters with Latin ones among them, all Russian."""
    return word.group().translate(_LOOKALIKES) if re.search(r"[а-яё]", word.group(), re.IGNORECASE) else word.group()
