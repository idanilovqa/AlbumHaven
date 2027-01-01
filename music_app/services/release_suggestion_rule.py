"""When a release may be suggested for an album: only when its songs support it.

One rule for every place that proposes a release without deciding it (MusicBrainz candidates, Discogs releases, a
compared web page): on two counts, in Python and as an SQL condition that a test holds equal. A title, a year or an
artist alone never suggests a release.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.filename_evidence import is_placeholder
from music_app.services.musicbrainz_evidence import _LENGTHS_ONLY_TRACKS, lengths_prove
from music_app.services.musicbrainz_track_order import same_track_title, track_length_agrees
from music_app.services.tracklist_sections import local_discs

# This share of the album's files agrees, and at least this many of them (one for an album of one song).
SUPPORTING_PERCENT = 60
SUPPORTING_SONGS = 2
# Lengths alone, each at its place, speak from this many songs: the matcher's own number for titles it cannot use.
LENGTHS_ONLY_SONGS = _LENGTHS_ONLY_TRACKS

# How ``agreeing_songs`` counted.
TITLES_AND_LENGTHS = "titles_and_lengths"
TITLES_AND_PLACES = "titles_and_places"
LENGTHS_AND_PLACES = "lengths_and_places"


def songs_support(agreeing: object, files: object) -> bool:
    """Whether ``agreeing`` of an album's ``files`` let a release be suggested."""
    agreeing, files = int(agreeing or 0), int(files or 0)
    return agreeing > 0 and agreeing * 100 >= files * SUPPORTING_PERCENT and agreeing >= min(SUPPORTING_SONGS, files)


def songs_support_sql(agreeing: str, files: str) -> str:
    """``songs_support`` as an SQL condition over two integer expressions; not true for a count that is null. A stored
    suggestion's ``track_count`` is the album's number of files at its look-up (the release's own is
    ``release_track_count``), so ``tracks_agree`` and ``track_count`` are the rule's two numbers."""
    return (f"(({agreeing}) > 0 and ({agreeing}) * 100 >= ({files}) * {SUPPORTING_PERCENT}"
            f" and ({agreeing}) >= least({SUPPORTING_SONGS}, ({files})))")


def agreeing_songs(files: Iterable[Mapping[str, object]],
                   release_tracks: Iterable[Mapping[str, object]]) -> dict[str, object]:
    """How many of an album's ``files`` (title, duration_seconds, disc_number, track_number) agree with a release's
    songs: ``release_tracks`` in the release's order, each with its title and its length in milliseconds (a caller
    flattens discs, sides and headings first). ``{"agreeing", "files", "form"}``, for ``songs_support``.

    A file agrees when a song of the release has its title and its length (the matcher's own agreement of each);
    every song of the release counts once. The same title with another length does not agree. Three cases beside it:

    - A file without a usable title ("Track 01") agrees by its length with the song at its own place.
    - The release gives no length at all (``TITLES_AND_PLACES``): a title agrees only at its own place, and only
      where the release has as many songs as the album.
    - Too few agree so, yet the release has as many songs as the album, ``LENGTHS_ONLY_SONGS`` or more, and the
      lengths alone say each file is the song at its place (``lengths_prove``): all agree (``LENGTHS_AND_PLACES``).
      The titles of a release in another language or script differ although it is the album.
    """
    local = [dict(track) for disc in local_discs([dict(track) for track in files or ()]) for track in disc]
    remote = [dict(track) for track in release_tracks or ()]
    found = {"agreeing": 0, "files": len(local), "form": TITLES_AND_LENGTHS}
    if not local or not remote:
        return found
    in_place = list(zip(local, remote)) if len(local) == len(remote) else []
    if not any(track.get("length") for track in remote):
        return {**found, "form": TITLES_AND_PLACES,
                "agreeing": sum(same_track_title(own.get("title"), song.get("title")) for own, song in in_place)}
    taken: set[int] = set()
    for place, own in enumerate(local):
        if is_placeholder("title", own.get("title")):
            places = [place] if place < len(remote) else []
        else:
            places = [other for other, song in enumerate(remote)
                      if same_track_title(own.get("title"), song.get("title"))]
        match = next((other for other in places if other not in taken and track_length_agrees(own, remote[other])),
                     None)
        if match is not None:
            taken.add(match)
    if not songs_support(len(taken), len(local)) and len(in_place) >= LENGTHS_ONLY_SONGS \
            and lengths_prove(local, remote):
        return {**found, "agreeing": len(local), "form": LENGTHS_AND_PLACES}
    return {**found, "agreeing": len(taken)}
