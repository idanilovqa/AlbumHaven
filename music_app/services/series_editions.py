"""Which local edition of an album a MusicBrainz series shows (migration 0957).

A series names a release group, never an edition of it. Of several local editions the one nearest to the group's
original release is shown: the fewest of its songs missing, then the fewest songs beyond it, then the fewest songs of
another length. Editions that are equal so far, or a group whose original is not known, are told apart by the album's
own facts: one without an edition label first, then the one with more songs, then the lowest id. The date of an album's
matched release says nothing: a reissue of the original is still the original's songs.

A series that names a release shows that release's album, and no other edition of its group.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence

from music_app.services.shared_songs import duplicate_card_text

# Two songs of one length: rips and pressings of one recording differ by a few seconds of silence.
_SAME_LENGTH_SECONDS = 5


def hidden_editions(albums: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """The albums each series does not show, each with the one shown in its place.

    An album: ``album_id``, ``release_group_mbid``, ``label`` (its edition, if it names one), ``songs`` ([disc,
    number, title, seconds]), ``original`` (its group's original, [disc, position, title, milliseconds]; empty when
    not known) and ``memberships`` ({"series_mbid", "release_mbid"}: the release where the series names that)."""
    listed: dict[tuple[str, str], list[tuple[tuple, str | None]]] = defaultdict(list)
    for album in albums:
        place = _nearness(album)
        for membership in album["memberships"]:
            listed[str(membership["series_mbid"]), str(album["release_group_mbid"])].append(
                (place, membership.get("release_mbid")))
    hidden = []
    for (series, group), editions in listed.items():
        named = [edition for edition in editions if edition[1]]
        # One album of each release the series names, or else one of the group.
        shown = {release: min(place for place, of in named if of == release) for _place, release in named} \
            or {None: min(place for place, _release in editions)}
        nearest = min(shown.values())
        hidden += [{"album_id": place[-1], "series_mbid": series, "release_group_mbid": group,
                    "shown_album_id": shown.get(release, nearest)[-1]}
                   for place, release in editions if place not in shown.values()]
    return hidden


def _nearness(album: Mapping[str, object]) -> tuple:
    songs = album["songs"]
    return (*_differences(songs, album.get("original") or ()), bool(album.get("label")), -len(songs),
            int(album["album_id"]))


def _differences(songs: Sequence[Sequence], original: Sequence[Sequence]) -> tuple[int, int, int]:
    """The original's songs the album misses, the album's songs beyond them, and how many of the songs in both have
    another length. A song is found by its title, at its own place first; one of another title is the same song where
    its place and length agree ("Tide" and "Tide (Remastered)")."""
    if not original:
        return 0, 0, 0
    ours = [(_place(disc, number), duplicate_card_text(title), float(seconds or 0))
            for disc, number, title, seconds in songs]
    theirs = [(_place(disc, number), duplicate_card_text(title), float(length or 0) / 1000)
              for disc, number, title, length in original]
    pairs: list[tuple[float, float]] = []

    def pair(same) -> None:
        for song in list(ours):
            found = next((track for track in theirs if same(song, track)), None)
            if found is not None:
                ours.remove(song)
                theirs.remove(found)
                pairs.append((song[2], found[2]))

    pair(lambda song, track: song[1] and song[:2] == track[:2])
    pair(lambda song, track: song[1] and song[1] == track[1])
    pair(lambda song, track: song[0] == track[0] and _same_length(song[2], track[2]))
    return len(theirs), len(ours), sum(1 for ours_, theirs_ in pairs
                                       if ours_ and theirs_ and not _same_length(ours_, theirs_))


def _place(disc: object, number: object) -> tuple[int, int]:
    return int(disc or 0) or 1, int(number or 0)


def _same_length(left: float, right: float) -> bool:
    return bool(left and right) and abs(left - right) <= _SAME_LENGTH_SECONDS
