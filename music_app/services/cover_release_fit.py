"""Whether a cover's release is the album: a free check before any picture is judged.

A search by name finds every release that carries the album's name: the soundtrack, its audio play, the single, another
language's edition. The picture of a release comes from that release alone, so its track list tells whether it is the
album's, by the comparison that matches albums to releases (``album_signals``)."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence

from music_app.services.musicbrainz_evidence import album_signals, loose_title
from music_app.services.musicbrainz_one_file import release_tracks as songs_of_media
from music_app.services.tracklist_sections import matchable_tracks

MUSICBRAINZ, DISCOGS = "musicbrainz", "discogs"
# A release's tracks, each with ``title`` and ``length`` in milliseconds, and the MusicBrainz release group or Discogs
# master it belongs to; None when they could not be read now.
ReadTracks = Callable[[str, str], "tuple[list[dict[str, object]], str | None] | None"]

_RELEASE_PAGES = (
    (MUSICBRAINZ, re.compile(r"https://musicbrainz\.org/release/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})/?", re.IGNORECASE)),
    (DISCOGS, re.compile(r"https://(?:www\.)?discogs\.com/(?:[a-z]{2}/)?release/(\d+)(?:-[^/?#]*)?/?", re.IGNORECASE)))


def release_of(page: object) -> tuple[str, str] | None:
    """The one release a cover's page is about. None for a shop's page, a release group or a Discogs master: those
    are no single track list."""
    address = str(page or "").split("?")[0].split("#")[0]
    return next(((source, found[1].lower()) for source, pattern in _RELEASE_PAGES if (found := pattern.fullmatch(address))), None)


def songs_of(album: Mapping[str, object]) -> list[dict[str, object]]:
    """The album's songs, as the matcher reads them. An album that is one file has no rows of its own songs: they are
    those of the release it was matched to. Unmatched, the file stays marked ``image`` and is compared with nothing."""
    songs = matchable_tracks(list(album.get("tracks") or []))
    if len(songs) != 1 or not (songs[0].get("image") or album.get("whole_release_in_one_file")):
        return songs
    return [{"title": song["title"], "duration_seconds": song["length_ms"] / 1000, "disc_number": song["disc_number"],
             "track_number": song["track_number"], "image": False} for song in songs_of_media(album.get("release_media"))] or songs


def is_another_release(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]]) -> bool:
    """True when the release's tracks agree with the album's neither by their titles nor by their lengths. False
    also where there is nothing to compare."""
    local = {"title": album.get("title"), "tracks": list(album.get("tracks") or [])}
    return bool(local["tracks"] and tracks) and "tracks_differ" in album_signals(local, {"tracks": list(tracks)})


# Of the shorter list's songs, how many both lists must have, by title or by length, and the fewest that say anything.
_SAME_SONGS, _FEWEST_SONGS = 0.6, 3


def is_another_work(album: Mapping[str, object], tracks: Sequence[Mapping[str, object]]) -> bool:
    """Whether an edition is not this album but another work of its name. Unlike ``is_another_release`` it lets an
    edition have more songs, or the same in another order. True also where there is nothing to compare."""
    local = list(album.get("tracks") or [])
    if not local or not tracks:
        return True
    if not is_another_release(album, tracks):
        return False
    if min(len(local), len(tracks)) < _FEWEST_SONGS:
        return True

    def shared(left: list, right: list, alike: Callable[[object, object], bool]) -> float:
        """Each song of the shorter list counts once, with one of the other's."""
        few, many = map(list, sorted((left, right), key=len))
        found = 0
        for one in few:
            other = next((place for place, other in enumerate(many) if alike(one, other)), None)
            if other is not None:
                found += 1
                many.pop(other)
        return found / len(few)

    titles = [[loose_title(track.get("title")) for track in listed] for listed in (local, tracks)]
    seconds = [[float(track.get("duration_seconds") or 0) for track in local],
               [float(track.get("length") or 0) / 1000 for track in tracks]]
    return max(shared(*titles, lambda one, other: bool(one) and one == other),
               shared(*seconds, lambda one, other: bool(one) and abs(one - other) <= 3)) < _SAME_SONGS


def release_tracks(source: str, release_id: str, *, musicbrainz, discogs) -> tuple[list[dict[str, object]], str | None] | None:
    """``ReadTracks`` over the two clients. ``discogs`` is None where no Discogs access is set up: nothing to compare
    with then, which is not the same as a list that could not be read now."""
    if source == DISCOGS:
        if discogs is None:
            return [], None
        release = discogs.release(int(release_id)).get("release")
        return (list(release.get("tracks") or []), str(release.get("master_id") or "") or None) if release else None
    release = musicbrainz.lookup_release_tracklist(release_id).get("release")
    if not release:
        return None
    return [track for medium in release.get("media") or [] for track in medium.get("tracks") or []], release.get("release_group_id")
