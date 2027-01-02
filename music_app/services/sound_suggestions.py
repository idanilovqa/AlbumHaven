"""What a look-up by sound suggests: the tags of a loose track, or the release group an album's songs are on.

Nothing is read or written here, and nothing found is ever certain: each suggestion waits for a person, but for a tag
that changes in capitals alone, which is the same name whatever song was found (``is_case_only``). The score only
ranks the recordings (acoustid_client gives them the best first); no limit is put on it. A recording counts where its
length is the song's, as the matching by names counts it.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping

from music_app.services.filename_evidence import is_placeholder
from music_app.services.musicbrainz_evidence import fold, name_relation, title_agreement, version_kinds
from music_app.services.musicbrainz_loose_tracks import CERTAIN_SECONDS, REVIEW_SECONDS, tag_changes
from music_app.services.musicbrainz_track_order import same_track_title

_AGREES = frozenset({"exact", "fuzzy", "typo"})


def suggest_tags(track: Mapping[str, object], recordings: Iterable[Mapping[str, object]]) \
        -> tuple[str, list[dict[str, object]]]:
    """The result for one loose track and the tags it corrects. ``track``: its ``title``, ``artist``, ``album`` and
    ``year`` tags and ``seconds``. Where the recordings are several songs, the one its title tag names is meant."""
    fitting = [recording for recording in recordings if recording.get("title")
               and _apart(track, recording) <= REVIEW_SECONDS]
    songs = _songs(fitting)
    if not songs:
        return "not_found", []
    named = [song for song in songs if not is_placeholder("title", track.get("title"))
             and same_track_title(track.get("title"), song[0]["title"])]
    if len(named) == 1:
        songs = named
    if len(songs) > 1:
        return "several_songs", []
    [song] = songs
    decision = {"state": "review", "title": _one(recording["title"] for recording in song),
                "artist": _artist(track, song), "album": _album(track, song), "year": None, "credited": False}
    changes = tag_changes(track, decision)
    return ("suggested" if changes else "nothing_new"), changes


def suggest_release_group(album: Mapping[str, object], songs: list[Mapping[str, object]]) -> dict[str, object]:
    """The release group ``songs`` point to: at least two of them and at least half, and no other group as many. An
    album of one song also needs its length and its title, or the album's title or folder name, to agree. ``album``: its
    ``title``, its ``folder`` name and the ``release_group_mbid`` it has; each song its ``title``, ``seconds`` and
    ``recordings``, None where it was not asked yet. ``result`` "asking": the songs not asked yet may change it."""
    asked = [song for song in songs if song.get("recordings") is not None]
    groups: dict[str, Mapping[str, object]] = {}
    on: list[set[str]] = []
    for song in asked:
        found = {str(group["id"]): group for recording in song["recordings"]
                 if _apart(song, recording) <= (REVIEW_SECONDS if len(songs) > 1 else CERTAIN_SECONDS)
                 for group in recording.get("release_groups") or []
                 if group.get("title") and (len(songs) > 1 or _one_song_agrees(album, song, recording, group))}
        groups.update(found)
        on.append(set(found))
    counted = Counter(mbid for found in on for mbid in found).most_common(2)
    best, agreeing = counted[0] if counted else (None, 0)
    needed = max(2, (len(songs) + 1) // 2) if len(songs) > 1 else 1
    met = agreeing >= needed and (len(counted) == 1 or counted[1][1] < agreeing)
    told = {"songs": len(songs), "asked": len(asked), "agreeing": agreeing if met else 0,
            "release_group_mbid": None, "release_group_title": None}
    if len(asked) < len(songs) and not (met and all(not found or best in found for found in on)):
        return {**told, "result": "asking"}
    if not met:
        return {**told, "result": "several_releases" if groups else "not_found"}
    if best == str(album.get("release_group_mbid") or ""):
        return {**told, "result": "nothing_new"}
    return {**told, "result": "suggested", "release_group_mbid": best,
            "release_group_title": str(groups[best]["title"])[:1024]}


def _apart(song: Mapping[str, object], recording: Mapping[str, object]) -> float:
    seconds, length = float(song.get("seconds") or 0), float(recording.get("length") or 0) / 1000
    return abs(seconds - length) if seconds and length else float("inf")


def _songs(recordings: list[Mapping[str, object]]) -> list[list[Mapping[str, object]]]:
    """The recordings by song: one title and version by the same artists, however each recording spells it."""
    songs: list[list[Mapping[str, object]]] = []
    for recording in recordings:
        for song in songs:
            first = song[0]
            if (recording.get("artist_mbids") == first.get("artist_mbids")
                    and version_kinds(recording["title"]) == version_kinds(first["title"])
                    and same_track_title(recording["title"], first["title"])):
                song.append(recording)
                break
        else:
            songs.append([recording])
    return songs


def _one(values: Iterable[object]) -> str | None:
    found = {" ".join(str(value).split()) for value in values}
    return found.pop() if len(found) == 1 else None


def _artist(track: Mapping[str, object], song: list[Mapping[str, object]]) -> str | None:
    """The song's one artist, unless the tag already names it, alone or among others."""
    name = _one(recording["artist_names"][0] or "" for recording in song) \
        if all(len(recording.get("artist_names") or ()) == 1 for recording in song) else None
    known = not is_placeholder("artist", track.get("artist")) and name \
        and name_relation(track.get("artist"), {"canonical_name": name}) in {"same", "contains", "collaboration"}
    return None if known else name


def _album(track: Mapping[str, object], song: list[Mapping[str, object]]) -> str | None:
    """For a file naming no album: the one album its recordings are on. A compilation or a live album is never it."""
    if not is_placeholder("album", track.get("album")):
        return None
    groups = {str(group["id"]): group for recording in song for group in recording.get("release_groups") or []
              if group.get("title") and not group.get("secondary_types")}
    for kinds in (("Album",), ("Single", "EP")):
        found = [group["title"] for group in groups.values() if group.get("type") in kinds]
        if found:
            return str(found[0]) if len(found) == 1 else None
    return None


def _one_song_agrees(album: Mapping[str, object], song: Mapping[str, object], recording: Mapping[str, object],
                     group: Mapping[str, object]) -> bool:
    return bool(recording.get("title") and same_track_title(song.get("title"), recording["title"])) or any(
        fold(name) and title_agreement(name, group["title"]) in _AGREES
        for name in (album.get("title"), album.get("folder")))
