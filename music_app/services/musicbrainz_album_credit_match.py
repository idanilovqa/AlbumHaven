"""An artist's own MusicBrainz match from the releases its albums were matched to by tracklist.

The release stage accepts a release found by title alone only when its credit names the local
artist (``credit_names_artist``). When every album it matched to a release then credits one
and the same MusicBrainz artist, that artist is this local artist. Only an artist without a
confident match qualifies; a library owner's manual decision, a confident or per-album match, and a
disputed match are left alone.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from music_app.services.artist_credit_parts import collapsed_credit
from music_app.services.musicbrainz_evidence import (
    collaboration_participants, name_keys, name_relation, same_collaboration)

# MusicBrainz's "Various Artists" credits compilations, never one artist.
VARIOUS_ARTISTS_MBID = "89ad4ac3-39f7-470e-963a-56509c546377"
# "Various Artists" and "Unknown Artist" locally name no artist: MusicBrainz names who it is.
_DISPLAY_NAMES = name_keys("Various Artists") | name_keys("Unknown Artist")
# A generic tag stands for many artists. Each of its albums keeps its own
# release's credit (Edits Queue, album by album); the tag's artist is never matched.
_GENERIC_NAMES = frozenset().union(*(name_keys(name) for name in (
    "Soundtrack", "Soundtracks", "OST", "O.S.T.", "Original Soundtrack", "Original Motion Picture Soundtrack",
    "Original Score", "Original Cast", "Original Cast Recording", "Various", "VA", "V.A.",
    "Compilation", "Unknown", "Саундтрек", "Сборник", "Разные исполнители", "Неизвестный исполнитель")))
# Match states with no confident artist yet; no row at all is "never checked".
PROMOTABLE_STATES = frozenset({"pending", "ambiguous", "not_found", "manual_review"})


def is_generic_artist(name: object) -> bool:
    """Whether a local artist tag names no one artist ("Soundtrack", "OST", "Various")."""
    return bool(name_keys(name) & _GENERIC_NAMES)


_LONG_TRACK_SECONDS = 600


def credited_artist(match: Mapping[str, object] | None, albums: Sequence[Mapping[str, object]],
                    local_name: object = None) -> dict[str, object] | None:
    """The one MusicBrainz artist every credited album names, with those albums as evidence;
    None when the match is not open to it or the credits do not all agree (a "feat." or duet
    credit names two artists), or when no credited album has two songs: one song (one title,
    one length) proves no artist; one track over ten minutes is an album. The album stage already accepted only
    releases whose credit names this artist (``credit_names_artist``).

    Where the credits name several artists (a composer with an orchestra and its conductor, a guest), the one
    every album credits under ``local_name`` itself is the artist: the others are credited beside it."""
    if match is not None and (match.get("decision_source") != "automatic"
                              or match.get("state") not in PROMOTABLE_STATES):
        return None
    credited = [album for album in albums if any(part.get("artist_mbid") for part in album.get("credits") or [])]
    mbids = {str(part["artist_mbid"]).lower() for album in credited for part in album["credits"]
             if part.get("artist_mbid")}
    if len(mbids) > 1 and local_name:
        own = set.intersection(*({str(part["artist_mbid"]).lower() for part in album["credits"]
                                  if part.get("artist_mbid") and _relation(local_name, part) == "same"}
                                 for album in credited))
        mbids = own if len(own) == 1 else mbids
    if len(mbids) != 1 or VARIOUS_ARTISTS_MBID in mbids or not any(map(_more_than_one_song, credited)):
        return None
    # ``whole``: every one of those albums is that release with certainty, song for song and length for length.
    return {"artist_mbid": mbids.pop(), "whole": all(album.get("whole") for album in credited), "album_evidence": [
        {key: album.get(key) for key in ("local_album_id", "local_title", "release_group_mbid", "release_mbid")}
        for album in credited]}


def evidence_albums(evidence: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The albums that say who an artist is: those matched to a release whose credit names the artist; without
    any, those certainly matched to a release credited under another name (``elsewhere``, artist matcher 6), where
    each credit is another spelling or form of the local name. A certain album is that release all the same, but a
    credit naming somebody else says nothing of who the local artist is."""
    albums = list(evidence.get("albums") or [])
    if any(part.get("artist_mbid") for album in albums for part in album.get("credits") or []):
        return albums
    elsewhere = list(evidence.get("elsewhere") or [])
    return elsewhere if all(_names_related(evidence.get("local_name"), part)
                            for album in elsewhere for part in album.get("credits") or []) else []


def _relation(local_name: object, part: Mapping[str, object]) -> str:
    """How a credited artist, by its credited name, its own name, its sort name or a stored alias, relates to the
    local name (``name_relation``)."""
    aliases = [part.get("name"), part.get("sort_name"), *(part.get("aliases") or [])]
    return name_relation(local_name, {"canonical_name": part.get("artist_name") or part.get("name"),
                                      "aliases": [{"name": name} for name in aliases if name]})


def _names_related(local_name: object, part: Mapping[str, object]) -> bool:
    return _relation(local_name, part) != "different"


def collaboration_credit(local_name: object, match: Mapping[str, object] | None,
                         albums: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """A local collaboration's own MusicBrainz identity: when every credited
    album names the same artists, each a part of the local name ("A & B", "A feat. B", "A/B")
    and every part credited, ``{"credit": [...], "album_evidence": [...]}`` in the first
    album's credit order. Otherwise ``{"reason": ...}``: what leaves it for review."""
    if match is not None and (match.get("decision_source") != "automatic"
                              or match.get("state") not in PROMOTABLE_STATES):
        return {"reason": "not_open"}
    participants = collaboration_participants(local_name)
    # Two surnames without a join ("North South") name two artists; the credit decides below.
    words = str(local_name or "").split()
    if not participants and len(words) < 2:
        return {"reason": "not_a_collaboration"}
    credited = [album for album in albums if any(part.get("artist_mbid") for part in album.get("credits") or [])]
    if not credited:
        return {"reason": "no_evidence"}
    sets = {frozenset(str(part.get("artist_mbid") or "").lower() for part in album["credits"]) for album in credited}
    if len(sets) != 1 or VARIOUS_ARTISTS_MBID in next(iter(sets)) or "" in next(iter(sets)):
        return {"reason": "credits_differ"}
    credit = collapsed_credit(credited[0]["credits"])
    if len(credit) == 1:
        return {"reason": "one_artist"} if participants else {"reason": "not_a_collaboration"}
    if not any(map(_more_than_one_song, credited)):
        return {"reason": "one_song"}
    keys = [_part_keys(part) for part in credit]
    named = [[index for index, part_keys in enumerate(keys) if name_keys(name) & part_keys]
             for name in participants or words]
    # Every part names its own credited artist, and every credited artist is named.
    if len(named) != len(credit) or not _assigned(named):
        return {"reason": "names_differ"}
    return {"credit": [{"artist_mbid": str(part["artist_mbid"]).lower(), "name": part.get("name"),
                        "artist_name": part.get("artist_name"), "join_phrase": part.get("join_phrase") or ""}
                       for part in credit],
            "album_evidence": [{key: album.get(key) for key in
                                ("local_album_id", "local_title", "release_group_mbid", "release_mbid")}
                               for album in credited]}


def _more_than_one_song(album: Mapping[str, object]) -> bool:
    """Two songs, or a track over ten minutes: a long single-track album is an album, not one song."""
    return int(album.get("songs") or 0) > 1 or float(album.get("longest_track_seconds") or 0) > _LONG_TRACK_SECONDS


def _assigned(named: Sequence[Sequence[int]]) -> bool:
    """Whether each part can take its own credited artist ("Hartley with Hartley": two of one name).
    Augmenting paths (Kuhn), so it stays polynomial in the at most 32 parts."""
    owner: dict[int, int] = {}

    def take(part: int, seen: set[int]) -> bool:
        for index in named[part]:
            if index not in seen:
                seen.add(index)
                if index not in owner or take(owner[index], seen):
                    owner[index] = part
                    return True
        return False

    return all(take(part, set()) for part in range(len(named)))


def _surname(name: object) -> str:
    words = str(name or "").split()
    return words[-1] if len(words) > 1 else ""


def _part_keys(part: Mapping[str, object]) -> set[str]:
    """The names a part of a local collaboration may call a credited artist by:
    its credited and main names, its MusicBrainz aliases, its surname, and its sort name's surname
    ("Nordh, Ada"). Name keys compare without spaces, so "AdaNorth" is "Ada North"."""
    sort_name = str(part.get("sort_name") or "")
    return _keys([part.get("name"), part.get("artist_name"), *(part.get("aliases") or []),
                  _surname(part.get("name")), _surname(part.get("artist_name")),
                  sort_name.split(",")[0] if "," in sort_name else ""])


def _keys(names: Iterable[object]) -> set[str]:
    return set().union(*(name_keys(name) for name in names if name))


def _credit_names(credits: Sequence[Mapping[str, object]]) -> list[object]:
    """Each credited name and artist name, and the whole credit as one name ("North/South")."""
    joined = "".join(f"{part.get('name') or ''}{part.get('join_phrase', ' & ')}" for part in collapsed_credit(credits))
    return [*(part.get(key) for part in credits for key in ("name", "artist_name")), joined]


def credit_names_artist(local_name: object, credits: Sequence[Mapping[str, object]]) -> bool:
    """Whether a release credited so can be a local album of ``local_name``: the credit names
    the artist, one participant of a local collaboration ("A & B" credited to A), or
    MusicBrainz's artist for that collaboration."""
    local = str(local_name or "").strip()
    if not local:
        return False
    if name_keys(local) & _DISPLAY_NAMES:
        return True
    names = _credit_names(credits)
    credited = _keys(names)
    if any(name_keys(name) & credited for name in [local, *collaboration_participants(local)]):
        return True
    # MusicBrainz's own artist for the collaboration ("Varga & Hollis").
    return any(same_collaboration(local, name) for name in names if name)
