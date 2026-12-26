"""Where the songs only an edition has stand in a local album (Delivery 2, 0765).

The matched release is compared with its release group's plain edition: the songs the plain one lacks are the
edition's own. The answer is stored with the album's release decision, so showing an album reads nothing more:

- ``after``: every own song follows the main track list, or stands on a disc without a main song;
- ``inside``: one stands before the end of the main list, or the album holds no main song;
- ``none``: the album holds no song of the edition's own (a remaster);
- None: not known. Nothing is guessed.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence

from music_app.services.edition_title_normalization import names_edition
from music_app.services.musicbrainz_track_order import same_track_title
from music_app.services.release_versions import _versions_named

Place = tuple[int, int]


def placement_releases(editions: Iterable[Mapping[str, object]],
                       rows: Iterable[Mapping[str, object]]) -> list[dict[str, object]]:
    """A group's releases as stored (``rows``, 0408) with what only its browse (``editions``) says of each."""
    return [{**row, **{key: edition.get(key) for key in ("date", "status", "disambiguation")}}
            for edition, row in zip(editions, rows)]


def plain_edition(releases: Iterable[Mapping[str, object]]) -> Mapping[str, object] | None:
    """The album as first released: of the releases naming no edition, an official one, dated, of the earliest year,
    with the fewest songs. Stored releases have no status or date, so there the fewest songs decide."""
    def rank(release: Mapping[str, object]) -> tuple:
        date = str(release.get("date") or "")
        return release.get("status") != "Official", not date, date[:4], len(release["tracks"]), date, \
            str(release["release_mbid"])

    plain = [release for release in releases if release.get("tracks")
             and not names_edition(release.get("title")) and not names_edition(release.get("disambiguation"))]
    return min(plain, key=rank, default=None)


def edition_placement(releases: Sequence[Mapping[str, object]], *, release_mbid: object, disc_position: int | None,
                      pairing: Iterable[Mapping[str, object]]) -> tuple[str | None, list[Place]]:
    """The placement of the own songs of ``release_mbid``, one of its group's ``releases``, and the album's places
    (disc, track) that hold them, by ``pairing`` (the decision's track_pairing). ``disc_position``: the album is that
    one disc of the release, and its files are paired with that disc."""
    matched = _listed(releases, release_mbid)
    plain = plain_edition(releases)
    return _placement(matched, plain, disc_position, pairing) if matched and plain else (None, [])


def _placement(matched: Mapping[str, object], plain: Mapping[str, object], disc_position: int | None,
               pairing: Iterable[Mapping[str, object]]) -> tuple[str | None, list[Place]]:
    own = _own_places(_songs(matched), _songs(plain))
    held: dict[Place, bool] = {}
    for entry in pairing:
        remote = (int(disc_position or entry["release_disc"]), int(entry["release_position"]))
        local = (int(entry["disc_number"]), int(entry["track_number"] or 0))  # Disc 0: untagged beside a tagged disc.
        # A file of several songs is the main list's while one of them is.
        held[local] = held.get(local, True) and remote in own
    if not held:
        return None, []
    places = sorted(place for place, is_own in held.items() if is_own)
    main = [place for place, is_own in held.items() if not is_own]
    if not places:
        return "none", []
    main_discs, end = {disc for disc, _track in main}, max(main, default=None)
    after = end is not None and all(place > end or place[0] not in main_discs for place in places)
    return "after" if after else "inside", places


def settled_placement(releases: Sequence[Mapping[str, object]], *, release_mbid: object, disc_position: int | None,
                      pairing: Sequence[Mapping[str, object]]) -> tuple[str | None, list[Place]] | None:
    """``edition_placement`` from releases stored without their dates: None where it depends on which release that
    names no edition came first, or where the matched release is not listed."""
    matched = _listed(releases, release_mbid)
    if not matched:
        return None
    answers = [_placement(matched, release, disc_position, pairing) for release in releases if plain_edition([release])]
    if not answers:
        return None, []
    return answers[0] if all(answer == answers[0] for answer in answers) else None


def discogs_placement(tracks: Iterable[Mapping[str, object]], plain: Iterable[Mapping[str, object]], *,
                      disc_position: int | None, pairing: Sequence[Mapping[str, object]]
                      ) -> tuple[str | None, list[Place]] | None:
    """The placement of the own songs of a Discogs release (its stored ``tracks``), which its lookup paired with the
    album. ``plain``: the releases that may be the plain edition. None where they do not settle it."""
    matched = {"tracks": discogs_songs(tracks)}
    answers = [_placement(matched, release, disc_position, pairing) for release in plain]
    return answers[0] if answers and all(answer == answers[0] for answer in answers) else None


def discogs_songs(tracks: Iterable[Mapping[str, object]]) -> dict[str, list[object]]:
    """Discogs tracks as a release's songs are stored (0408): titles by disc and place on it, no recordings."""
    songs, places = {}, Counter()
    for track in tracks:
        disc = int(track["disc"])
        places[disc] += 1
        songs[f"{disc}:{places[disc]}"] = [None, track["title"]]
    return songs


def _listed(releases: Iterable[Mapping[str, object]], release_mbid: object) -> Mapping[str, object] | None:
    return next((release for release in releases if release["release_mbid"] == release_mbid and release["tracks"]), None)


def _songs(release: Mapping[str, object]) -> list[tuple[Place, object, object]]:
    return sorted((tuple(map(int, place.split(":"))), recording, title)
                  for place, (recording, title) in release["tracks"].items())


def _own_places(songs: list[tuple[Place, object, object]], plain: list[tuple[Place, object, object]]) -> set[Place]:
    """The places of ``songs`` the plain edition lacks. Each of its songs answers for one: by its recording first,
    then by its title, since a remaster is a recording of its own."""
    recordings = {recording: index for index, (_place, recording, _title) in enumerate(plain) if recording}
    left = dict(enumerate(title for _place, _recording, title in plain))
    unknown = []
    for place, recording, title in songs:
        index = recordings.pop(recording, None)
        if index is None:
            unknown.append((place, title))
        else:
            del left[index]
    own = set()
    for place, title in unknown:
        same = next((index for index, other in left.items() if same_track_title(title, other)
                     and _versions_named(title) == _versions_named(other)), None)
        if same is None:
            own.add(place)
        else:
            del left[same]
    return own
