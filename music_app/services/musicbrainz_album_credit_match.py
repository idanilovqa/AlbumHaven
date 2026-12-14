"""An artist's own MusicBrainz match from the releases its albums were matched to by tracklist.

The release stage accepts a release found by title alone only when its credit names the local
artist (``credit_names_artist``). When every album it matched to a release then credits one
and the same MusicBrainz artist, that artist is this local artist. Only an artist without a
confident match qualifies; an owner's manual decision, a confident or per-album match, and a
disputed match are left alone.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from music_app.services.musicbrainz_evidence import collaboration_participants, name_keys, same_collaboration

# MusicBrainz's "Various Artists" credits compilations, never one artist.
VARIOUS_ARTISTS_MBID = "89ad4ac3-39f7-470e-963a-56509c546377"
# "Various Artists" and "Unknown Artist" locally name no artist: MusicBrainz names who it is.
_DISPLAY_NAMES = name_keys("Various Artists") | name_keys("Unknown Artist")
# Owner, 2026-12-14: a generic tag stands for many artists. Each of its albums keeps its own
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


def credited_artist(match: Mapping[str, object] | None,
                    albums: Sequence[Mapping[str, object]]) -> dict[str, object] | None:
    """The one MusicBrainz artist every credited album names, with those albums as evidence;
    None when the match is not open to it or the credits do not all agree (a "feat." or duet
    credit names two artists), or when no credited album has two songs: one song (one title,
    one length) proves no artist (owner, 2026-12-14). The album stage already accepted only
    releases whose credit names this artist (``credit_names_artist``)."""
    if match is not None and (match.get("decision_source") != "automatic"
                              or match.get("state") not in PROMOTABLE_STATES):
        return None
    credited = [album for album in albums if any(part.get("artist_mbid") for part in album.get("credits") or [])]
    mbids = {str(part["artist_mbid"]).lower() for album in credited for part in album["credits"]
             if part.get("artist_mbid")}
    if len(mbids) != 1 or VARIOUS_ARTISTS_MBID in mbids or not any(
            int(album.get("songs") or 0) > 1 for album in credited):
        return None
    return {"artist_mbid": mbids.pop(), "album_evidence": [
        {key: album.get(key) for key in ("local_album_id", "local_title", "release_group_mbid", "release_mbid")}
        for album in credited]}


def collaboration_credit(local_name: object, match: Mapping[str, object] | None,
                         albums: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """A local collaboration's own MusicBrainz identity (owner, 2026-12-14): when every credited
    album names the same artists, each a part of the local name ("A & B", "A feat. B", "A/B")
    and every part credited, ``{"credit": [...], "album_evidence": [...]}`` in the first
    album's credit order. Otherwise ``{"reason": ...}``: what leaves it for review."""
    if match is not None and (match.get("decision_source") != "automatic"
                              or match.get("state") not in PROMOTABLE_STATES):
        return {"reason": "not_open"}
    participants = collaboration_participants(local_name)
    if not participants:
        return {"reason": "not_a_collaboration"}
    credited = [album for album in albums if any(part.get("artist_mbid") for part in album.get("credits") or [])]
    if not credited:
        return {"reason": "no_evidence"}
    sets = {frozenset(str(part.get("artist_mbid") or "").lower() for part in album["credits"]) for album in credited}
    if len(sets) != 1 or VARIOUS_ARTISTS_MBID in next(iter(sets)) or "" in next(iter(sets)):
        return {"reason": "credits_differ"}
    credit = list({str(part["artist_mbid"]).lower(): part for part in credited[0]["credits"]}.values())
    if len(credit) == 1:
        return {"reason": "one_artist"}
    if not any(int(album.get("songs") or 0) > 1 for album in credited):
        return {"reason": "one_song"}
    named = [[index for index, part in enumerate(credit)
              if name_keys(name) & _keys([part.get("name"), part.get("artist_name")])] for name in participants]
    # Each part names exactly one credited artist, and no two parts the same one.
    if any(len(indexes) != 1 for indexes in named) or sorted(sum(named, [])) != list(range(len(credit))):
        return {"reason": "names_differ"}
    return {"credit": [{"artist_mbid": str(part["artist_mbid"]).lower(), "name": part.get("name"),
                        "artist_name": part.get("artist_name"), "join_phrase": part.get("join_phrase") or ""}
                       for part in credit],
            "album_evidence": [{key: album.get(key) for key in
                                ("local_album_id", "local_title", "release_group_mbid", "release_mbid")}
                               for album in credited]}


def _keys(names: Iterable[object]) -> set[str]:
    return set().union(*(name_keys(name) for name in names if name))


def _credit_names(credits: Sequence[Mapping[str, object]]) -> list[object]:
    """Each credited name and artist name, and the whole credit as one name ("North/South")."""
    joined = "".join(f"{part.get('name') or ''}{part.get('join_phrase', ' & ')}" for part in credits)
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
    # MusicBrainz's own artist for the collaboration ("Godley & Creme").
    return any(same_collaboration(local, name) for name in names if name)
