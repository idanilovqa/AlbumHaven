"""Whether an album that is one disc of a larger release is titled as that disc or as the release."""
from __future__ import annotations

import re

from music_app.services.album_disc_titles import clean_album_disc_marker
from music_app.services.edition_title_normalization import split_edition
from music_app.services.musicbrainz_evidence import title_agreement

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
    plain = split_edition(title)[0]
    plain = (clean_album_disc_marker(plain) or (plain,))[0]
    releases = [split_edition(release)[0] for release in release_titles if release]
    if any(_words(plain) == _words(release) for release in releases):
        return False
    own = _words(title)
    if any(own[start:start + len(disc)] == disc for start in range(len(own) - len(disc) + 1)):
        return True
    return not any(title_agreement(plain, release) in ("exact", "fuzzy") for release in releases)
