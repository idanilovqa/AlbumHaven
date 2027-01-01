"""Other recordings of an album: a re-recording, a remake, a live version or a single carries the same artist and a like
title. To MusicBrainz each is a release group of its own, so it is another album and its cover is never this one's.

What is known of them is kept per release group (migration 0704): their titles, years and front covers' signatures. Two
free facts tell a cover of one of them: it is the same picture as that group's front, or it is dated like that group.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence

from music_app.services.cover_judgment import read_picture
from music_app.services.musicbrainz_evidence import fold
from music_app.services.picture_signature import same_picture

# The other groups of one album that are kept, those with the likest title first.
MOST_KEPT = 6
# Release groups by title and artist, as ``MusicBrainzClient.search_release_groups`` gives them; None when unreadable now.
ReadGroups = Callable[[str, str], "Sequence[Mapping[str, object]] | None"]

# What a title says of the recording and not of the album: "Amber Cedar (Live)", "Amber Cedar 2013 Re-Recorded Version".
_RECORDING_WORDS = re.compile(
    r"\b(?:re ?record(?:ed|ing|ings)|recorded|recording|remake|remade|revisited|live|version|anniversary|edition|\d{1,3}(?:st|nd|rd|th)|(?:19|20)\d\d)\b")


def _title_words(title: object) -> list[str]:
    bare = fold(re.sub(r"[(\[][^()\[\]]*[)\]]", " ", str(title or ""))) or fold(title)
    return _RECORDING_WORDS.sub(" ", bare).split() or bare.split()


def like_title(one: object, other: object) -> bool:
    """The same title, or one that begins with the other and goes on. A single word begins too many titles."""
    short, long = sorted((_title_words(one), _title_words(other)), key=len)
    return bool(short) and (short == long or len(short) > 1 and long[:len(short)] == short)


def read_others(album: Mapping[str, object], read_groups: ReadGroups, read_front: Callable[[str], Mapping[str, object] | None],
                ) -> list[dict[str, object]] | None:
    """The other release groups of the album's artist with a like title: {id, title, year, signature}. ``read_front``:
    a group's front cover with its bytes. None when MusicBrainz could not be read now."""
    title, artist = str(album["release_title"] or album["title"]), str(album["release_artist"] or album["artist"])
    groups = read_groups(title, artist)
    if groups is None:
        return None
    mbids, name = set(album.get("release_artist_mbids") or ()), fold(artist)

    def is_artists(group: Mapping[str, object]) -> bool:
        credits = group["credits"]
        if mbids:
            return any(credit["artist_mbid"] in mbids for credit in credits)
        return name in {fold("".join(f"{credit['name']}{credit['join_phrase']}" for credit in credits)),
                        *(fold(credit["artist_name"]) for credit in credits)}

    others = [group for group in groups if group["id"] != str(album["release_group_mbid"]) and is_artists(group)
              and like_title(title, group["title"])]
    others.sort(key=lambda group: _title_words(group["title"]) != _title_words(title))
    kept = []
    for group in others[:MOST_KEPT]:
        raw = read_front(str(group["id"]))
        read = read_picture(raw) if raw else None
        year = str(group["first_release_date"] or "")[:4]
        kept.append({"id": group["id"], "title": str(group["title"])[:300], "year": int(year) if year.isdigit() else None,
                     "signature": read[0] if read else None})
    return kept


def shown_on(signature: str, others: Sequence[Mapping[str, object]]) -> Mapping[str, object] | None:
    """The other recording whose front cover this picture is."""
    return next((other for other in others if other["signature"] and same_picture(str(other["signature"]), signature)), None)


def dated_like_another(year: object, own_year: object, others: Sequence[Mapping[str, object]]) -> bool:
    """Whether a cover found by name comes from a release of another recording by its year: before this album was first
    released, or in the year of another one. A year apart is the same release in another country."""
    if not isinstance(year, int) or not isinstance(own_year, int) or abs(year - own_year) <= 1:
        return False
    return year < own_year or any(other["year"] and abs(year - int(other["year"])) <= 1 for other in others)


# Why the search by artist and title may not put in what it found. The first is also not listed as a cover of the album;
# the second is a matter of days, and no reason to call the album without a cover.
ANOTHER_RECORDING, RELEASE_COVER_FIRST, NOT_ITS_OWN = "another_recording", "release_cover_first", "not_its_own"


def why_not_put_in(raw: bytes | None, year: object, facts: Mapping[str, object], *, shown: bytes | None) -> str | None:
    """For the search by artist and title alone, in an album matched to a release (``facts``: ``matched_cover_facts``).
    None: the find may be put in. A cover the album shows gives way only to the same picture or to its release's own."""
    read = read_picture(raw) if raw else None
    if read is None:
        return NOT_ITS_OWN
    if any(same_picture(str(signature), read[0]) for signature in facts["own"]):
        return None
    others = facts["others"]
    if shown_on(read[0], others or ()) or dated_like_another(year, facts["year"], others or ()):
        return ANOTHER_RECORDING
    if facts["by_id_open"]:
        return RELEASE_COVER_FIRST
    current = read_picture(shown) if shown else None
    if current is not None or facts["own"]:
        return None if current is not None and same_picture(current[0], read[0]) else NOT_ITS_OWN
    # Not known yet whether another recording exists: only a find of the album's own year.
    if others is None and not (isinstance(year, int) and facts["year"] and abs(year - int(facts["year"])) <= 1):
        return NOT_ITS_OWN
    return None


def described(other: Mapping[str, object]) -> str:
    return f"“{other['title']}”" + (f" ({other['year']})" if other["year"] else "")
