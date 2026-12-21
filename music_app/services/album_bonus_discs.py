"""A local album that is the bonus disc of another local album's edition (MusicBrainz Delivery 2, album grouping).

``find_bonus_disc`` decides it from the release groups the same artist's other albums are decided to, each with
its stored releases (0408: ``tracks`` maps "<medium>:<position>" to [recording, title]). A medium is a bonus disc
when it comes after the fewest media any release of its group has: a group whose releases all have two discs
is a double album, and medium 1 is never a bonus. An album that is one disc locally is that bonus disc when its
tracks agree with exactly one such disc (track count and titles, as the matcher compares an album with a
release). The same disc in several editions is one fit; the main album's own edition is chosen when it holds it.

``bonus_disc_plan`` is what the Edits Queue item applies: both albums' files under the main album's folder in
subtitled disc folders ("CD1 - <main title>", "CD2 - <disc title>"), and the bonus tracks taking the main album's
album, album artist, year and genres with their disc. ``boxset_plan`` is the same for a box's parts (the matcher's
boxset_part_of_local_albums decisions), each disc in the main part's folder and every track with the box's album and album artist. Pure: the caller reads the rows
by key and applies the plan through Combine's mover and the tag writer.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import re

from music_app.services.album_local_membership import DISC_FOLDER
from music_app.services.musicbrainz_evidence import album_signals
from music_app.services.tracklist_sections import local_discs

# Characters a folder name cannot hold, removed; the rest of the name is kept.
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _media(release: Mapping[str, object]) -> dict[int, list[str]]:
    """A stored release's track titles by medium, each in position order."""
    media: dict[int, dict[int, str]] = {}
    for place, value in (release.get("tracks") or {}).items():
        medium, _, position = str(place).partition(":")
        title = value[1] if isinstance(value, (list, tuple)) and len(value) > 1 else ""
        media.setdefault(int(medium), {})[int(position or 0)] = str(title or "")
    return {medium: [titles[position] for position in sorted(titles)] for medium, titles in media.items()}


def _fits(tracks: list[Mapping[str, object]], titles: list[str]) -> bool:
    signals = album_signals({"tracks": tracks}, {"tracks": [{"title": title} for title in titles]})
    return {"track_count", "track_list"} <= signals


def find_bonus_disc(album_tracks: list[Mapping[str, object]],
                    groups: Iterable[Mapping[str, object]]) -> dict[str, object] | None:
    """The bonus disc of another local album that the given album is, or None. ``groups`` holds, for each release
    group another album of the same artist is decided to: ``release_group_mbid``, ``main_album_key``,
    ``main_release_mbid`` and its stored ``releases``."""
    if len(local_discs(list(album_tracks))) != 1:
        return None
    fits: dict[tuple[str, tuple[str, ...]], dict[str, object]] = {}
    for group in groups:
        releases = [(release, _media(release)) for release in group.get("releases") or ()]
        fewest = min((len(media) for _release, media in releases if media), default=0)
        for release, media in releases:
            for position in sorted(media):
                if position <= max(fewest, 1) or not _fits(list(album_tracks), media[position]):
                    continue
                key = (str(group["release_group_mbid"]), tuple(title.casefold() for title in media[position]))
                found = fits.setdefault(key, {
                    "release_group_mbid": str(group["release_group_mbid"]), "release_mbid": str(release["release_mbid"]),
                    "disc_position": position, "main_album_key": str(group["main_album_key"])})
                if str(release["release_mbid"]) == str(group.get("main_release_mbid") or ""):
                    found.update(release_mbid=str(release["release_mbid"]), disc_position=position)
    return next(iter(fits.values())) if len(fits) == 1 else None


def _folder_name(disc: int, title: str) -> str:
    return f"CD{disc} - {' '.join(_INVALID.sub(' ', title).split())}"


def _album_root(folder: str) -> str:
    parent, _, name = folder.replace("\\", "/").rstrip("/").rpartition("/")
    return parent if parent and DISC_FOLDER.match(name) else folder.replace("\\", "/").rstrip("/")


def _media_titles(media: list[Mapping[str, object]]) -> dict[int, str]:
    return {int(medium.get("position") or index): str(medium.get("title") or "").strip()
            for index, medium in enumerate(media, 1)}


def _disc_folder_plan(root: str, total: int,
                      discs: Iterable[tuple[int, str, Iterable[Mapping[str, object]], Mapping[str, object]]],
                      ) -> dict[str, object]:
    """The moves into "<root>/CD<n> - <subtitle>" and the tags of each disc's tracks: its values with the disc."""
    moves: list[tuple[str, str]] = []
    tags: dict[int, dict[str, object]] = {}
    for disc, subtitle, tracks, values in discs:
        target = f"{root}/{_folder_name(disc, subtitle)}"
        for track in tracks:
            path = str(track["path"]).replace("\\", "/")
            destination = f"{target}/{path.rpartition('/')[2]}"
            if destination != path:
                moves.append((path, destination))
            tags[int(track["track_id"])] = {**values, "disc_number": str(disc), "total_discs": str(total),
                                            "disc_subtitle": subtitle}
    return {"moves": moves, "tags": tags}


def bonus_disc_plan(main: Mapping[str, object], bonus: Mapping[str, object], *, media: list[Mapping[str, object]],
                    disc_position: int) -> dict[str, object]:
    """The moves (from, to) and per-track tag values that make ``bonus`` disc ``disc_position`` of ``main``.

    ``media`` is the edition's media in order (position, title). The main album's files go to "CD1 - <medium 1
    title, else the main album's title>" in the main album's folder (the parent, when it is already a disc
    folder); the bonus album's files to "CD<n> - <medium n title, else the bonus album's title>"."""
    titles = _media_titles(media)
    taken = {"album": str(main["title"]), "album_artist": str(main.get("album_artist") or ""),
             **({"year": str(main["year"])} if main.get("year") else {}),
             **({"genre": list(main["genres"])} if main.get("genres") else {})}
    return _disc_folder_plan(_album_root(str(main["folder"])), len(media), [
        (1, titles.get(1) or str(main["title"]), main.get("tracks") or (), {}),
        (disc_position, titles.get(disc_position) or str(bonus["title"]), bonus.get("tracks") or (), taken)])


def boxset_plan(parts: Iterable[Mapping[str, object]], *, media: list[Mapping[str, object]], box_title: str,
                album_artist: str) -> dict[str, object]:
    """The moves and per-track tags that make the ``parts`` (``folder``, ``title``, ``first_disc``, ``tracks``)
    one album of the box: every part's discs in "CD<n> - <medium n title, else the part's title>" in the main
    part's folder (the part with the lowest disc), every track with the box's album, album artist and disc."""
    ordered = sorted(parts, key=lambda part: int(part["first_disc"]))
    titles = _media_titles(media)
    values = {"album": box_title, "album_artist": album_artist}
    discs = [(int(part["first_disc"]) + index, titles.get(int(part["first_disc"]) + index) or str(part["title"]),
              tracks, values)
             for part in ordered for index, tracks in enumerate(local_discs(list(part.get("tracks") or ())))]
    return _disc_folder_plan(_album_root(str(ordered[0]["folder"])), len(media), discs)
