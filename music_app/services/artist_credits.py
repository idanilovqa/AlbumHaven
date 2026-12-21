from __future__ import annotations

import re

from collections.abc import Mapping, Sequence

from music_app.services.artist_credit_parts import collapsed_credit
from music_app.services.music_identity_matching import same_artist_credit_spelling
from music_app.services.musicbrainz_album_credit_match import is_generic_artist
from music_app.services.musicbrainz_evidence import collaboration_participants, name_keys
from music_app.services.suite_titles import fold
from music_app.services.utils import repair_display_text


_STABLE_ARTIST_COMPOSITE_RE = re.compile(r"\s+/\s+")
_OWNER_LED_FEATURE_RE = re.compile(
    r"^(?P<owner>.+?)\s+(?:feat\.?|featuring|with|vs|x)\s+(?P<featured>.+)$",
    re.IGNORECASE,
)
_NUMERIC_ARTIST_SLASH_RE = re.compile(r"(?<=\d)\s*/\s*(?=\d)")
_ARTIST_PUNCT_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u02bc": "'",
        "\u00b4": "'",
        "`": "'",
    }
)


def _normalize_artist_key(value: object) -> str:
    text = " ".join(str(value or "").strip().split())
    return text.translate(_ARTIST_PUNCT_TRANSLATION).casefold()


def track_artist_credit_members(value: object, album_owner: object) -> list[str]:
    text = (repair_display_text(str(value or "")) or str(value or "")).strip()
    if not text:
        return []

    owner = str(album_owner or "").strip()
    members: list[str] = []
    for segment in (part.strip() for part in text.split(";")):
        if not segment:
            continue
        match = _OWNER_LED_FEATURE_RE.match(segment)
        candidates = (
            (owner, match.group("featured"))
            if owner
            and match is not None
            and same_artist_credit_spelling(match.group("owner"), owner)
            else (segment,)
        )
        for candidate in candidates:
            member = _NUMERIC_ARTIST_SLASH_RE.sub("/", candidate.strip())
            if member and not any(
                same_artist_credit_spelling(member, existing) for existing in members
            ):
                members.append(member)

    if owner and any(same_artist_credit_spelling(owner, member) for member in members):
        members = [
            owner,
            *(
                member
                for member in members
                if not same_artist_credit_spelling(owner, member)
            ),
        ]
    shared_parts = [
        part.strip() for part in _STABLE_ARTIST_COMPOSITE_RE.split(text) if part.strip()
    ]
    if (
        len(shared_parts) == 2
        and not all(part.isdecimal() for part in shared_parts)
        and ";" not in text
        and _OWNER_LED_FEATURE_RE.match(text) is None
        and (
            same_artist_credit_spelling(owner, text)
            or any(same_artist_credit_spelling(owner, part) for part in shared_parts)
        )
    ):
        members = shared_parts

    return [_NUMERIC_ARTIST_SLASH_RE.sub("/", member) for member in members]


def deduplicate_repeated_album_artist_members(value: object) -> list[str]:
    text = (repair_display_text(str(value or "")) or str(value or "")).strip()
    if not text:
        return []
    parts = [part.strip() for part in _STABLE_ARTIST_COMPOSITE_RE.split(text) if part.strip()]
    if len(parts) < 2:
        return []
    unique_parts: list[str] = []
    seen: set[str] = set()
    found_duplicate = False
    for part in parts:
        normalized = _normalize_artist_key(part)
        if normalized in seen:
            found_duplicate = True
            continue
        seen.add(normalized)
        unique_parts.append(part)
    return unique_parts if found_duplicate else []


# Display names name no artist ("Various Artists", "Unknown Artist"), as the album credit match reads them.
_DISPLAY_NAMES = name_keys("Various Artists") | name_keys("Unknown Artist")


def _names_no_one(name: object) -> bool:
    return bool(name_keys(name) & _DISPLAY_NAMES) or is_generic_artist(name)


def _holds(longer: str, shorter: str) -> bool:
    return bool(shorter) and longer != shorter and f" {shorter} " in f" {longer} "


def alternative_names(local_name: object, credits: Sequence[Mapping[str, object]], *,
                      local_mbid: object = None) -> list[str]:
    """The release credit's names that are another name of the local artist, in credit order: a credited artist
    with the local name among its MusicBrainz aliases, or another MusicBrainz artist than the local artist's own
    match (``local_mbid``) whose name the local one holds whole as words ("Calloway" for "Rhys Calloway") or that
    holds it ("Rhys Calloway Band"). Without a known match a contained name is a spelling of the same artist, as is
    the local artist's own MusicBrainz artist under another name. The local name itself, a display or generic name,
    a collaboration's part and an unrelated one are none."""
    local = str(local_name or "").strip()
    if not local or _names_no_one(local):
        return []
    own = str(local_mbid or "").lower()
    local_keys, words = name_keys(local), fold(local)
    found: list[str] = []
    for part in collapsed_credit(credits):
        name = str(part.get("name") or "").strip()
        keys = name_keys(name)
        if not name or keys & local_keys or _names_no_one(name) or name in found:
            continue
        aliased = local_keys & set().union(*(name_keys(alias) for alias in part.get("aliases") or []), set())
        other = bool(own) and str(part.get("artist_mbid") or "").lower() not in {"", own}
        # A collaboration on either side ("Ada North / Ben South", "Ada North feat. Cal") holds a part, not a name.
        contained = other and not collaboration_participants(local) and not collaboration_participants(name) and (
            _holds(words, fold(name)) or _holds(fold(name), words))
        if aliased or contained:
            found.append(name)
    return found
