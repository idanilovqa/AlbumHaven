"""Tracklist sub-sections from the matched release (MusicBrainz Delivery 2, S8).

A sub-section is a named part of one disc, such as "Bonus EP" for tracks 9-13 of
a one-disc "Album / Bonus EP".
It is not a CD: one name over a whole local disc names that disc, never a section, and a name
like "CD 2" never becomes one (two discs are no sections).

The source is Discogs tracklist headings, never tags: from the release the MusicBrainz
release links to or the Discogs fallback release. An album titled with " / " (two albums on
one disc) is always checked on Discogs unless MusicBrainz names its media. A MusicBrainz medium
title is that CD's name (``musicbrainz_disc_names``), never a section.

The result is display data: ``[{"disc_number", "track_number", "section"}]`` for each local
track under a heading, in disc and track order. Tags never change.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

# Discogs unavailable: hourly for a day, then daily, never after a week.
_HOURLY_FOR = timedelta(hours=24)
_RETRIES_END_AFTER = timedelta(days=7)

# "CD 2", "Disc 2: Name", "Disk II", "CD1 - Bonus": a disc's own name.
_DISC_NAME = re.compile(r"^\s*(?:cd|dis[ck])\s*(?:\d+|[ivx]+)\b", re.IGNORECASE)


def untagged_disc(disc_numbers) -> int:
    """The disc a track with no disc tag (none or 0) is addressed as: disc 1, unless another
    track of its album carries a disc tag; then its own disc 0, so the untagged tracks are
    never mixed into the tagged disc 1."""
    return 0 if any(_tag(number) for number in disc_numbers) else 1


def local_disc_number(disc_number: object, untagged: int) -> int:
    """A track's disc address: its disc tag, or ``untagged`` (``untagged_disc``) without one."""
    return _tag(disc_number) or untagged


def local_medium(disc: int, disc_numbers) -> int:
    """Which medium a local disc is, counted from the album's first (0): a tagged disc N is the
    Nth; the untagged disc 0 follows the highest tagged disc."""
    return disc - 1 if disc else max((_tag(number) for number in disc_numbers), default=0)


def _tag(disc_number: object) -> int:
    try:
        return max(0, int(disc_number or 0))
    except (TypeError, ValueError):
        return 0


# A pregap hidden track ("Hidden Track One Audio", number 0) this short is no song.
_PREGAP_SECONDS = 2


def matchable_tracks(tracks: list[dict[str, object]]) -> list[dict[str, object]]:
    """The album's songs as a release lists them. A whole-disc image (``image``: a CUE sheet's
    source or a ".iso" rip) beside its own split tracks, and a pregap hidden track, are left out;
    when they were, untagged tracks whose numbers start again, in file order (``id``), are
    numbered by disc (one folder of several CUE discs), keeping their tag (``tag_disc_number``). A CUE
    sheet's song with no disc number is on its image's disc (``cue_disc``), and an untagged file in one of an
    album's disc folders on that folder's disc (``_on_folder_discs``)."""
    tracks = _on_folder_discs(tracks)
    if any(track.get("cue_disc") and not track.get("disc_number") for track in tracks):
        tracks = sorted((
            {**track, "disc_number": int(track["cue_disc"]), "tag_disc_number": track.get("disc_number")}
            if track.get("cue_disc") and not track.get("disc_number") else track for track in tracks),
            key=lambda track: (int(track.get("disc_number") or 0) or 1000, int(track.get("track_number") or 0)))
    songs = [track for track in tracks
             if not (int(track.get("track_number") or 0) == 0
                     and 0 < float(track.get("duration_seconds") or 0) < _PREGAP_SECONDS)]
    split = [track for track in songs if not track.get("image")]
    if split and len(split) < len(songs):
        songs = split
    numbers = [track.get("track_number") for track in songs]
    if len(songs) == len(tracks) or any(track.get("disc_number") for track in songs) \
            or not all(numbers) or len(set(numbers)) == len(numbers) \
            or any(track.get("id") is None for track in songs):
        return songs
    numbered, disc, last = [], 0, None
    for track in sorted(songs, key=lambda track: int(track["id"])):
        disc += last is None or int(track["track_number"]) <= last
        last = int(track["track_number"])
        numbered.append({**track, "disc_number": disc, "tag_disc_number": track.get("disc_number")})
    return sorted(numbered, key=lambda track: (track["disc_number"], int(track["track_number"])))


def _on_folder_discs(tracks: list[dict[str, object]]) -> list[dict[str, object]]:
    """The tracks, each without a disc tag in a disc folder ("CD3 - Instrumental Tracks") on the disc its folder names,
    keeping its tag (``tag_disc_number``); as they are where the album's tags and folders name fewer than two discs."""
    if all(_tag(track.get("disc_number")) for track in tracks):
        return tracks
    from music_app.services.library import disc_folder_number  # One reader of a folder's disc for copies and matching.

    folders = {track.get("folder") for track in tracks if not _tag(track.get("disc_number")) and track.get("folder")}
    discs = {folder: disc_folder_number(f"{folder}/track") for folder in folders}
    if not any(discs.values()) or len({_tag(track.get("disc_number")) or discs.get(track.get("folder")) or 0
                                       for track in tracks}) < 2:
        return tracks
    placed = [{**track, "disc_number": discs[track["folder"]], "tag_disc_number": track.get("disc_number")}
              if not _tag(track.get("disc_number")) and discs.get(track.get("folder")) else track for track in tracks]
    return sorted(placed, key=lambda track: (_tag(track.get("disc_number")) or 1000, int(track.get("track_number") or 0)))


def tag_places(tracks: list[dict[str, object]], decision: dict[str, object]) -> None:
    """A decision made over discs ``matchable_tracks`` numbered names each file by its own tag
    place again (its pairing and track artists), as everything reading it does: files that
    share a place propose no move."""
    renumbered = {(track["disc_number"], int(track["track_number"] or 0)) for track in tracks if "tag_disc_number" in track}
    if not renumbered:
        return
    # Two files can share the numbered place (a tagged disc 2 and a "CD2" folder): an entry naming its file is that one's.
    files = {track["id"]: "tag_disc_number" in track for track in tracks if track.get("id") is not None}
    untagged = untagged_disc(track.get("tag_disc_number", track.get("disc_number")) for track in tracks)
    edition = decision.get("edition") or {}
    for entry in [*(edition.get("track_pairing") or []), *(edition.get("unpaired_release_positions") or []),
                  *(decision.get("track_artists") or [])]:
        if (entry.get("disc_number"), int(entry.get("track_number") or 0)) in renumbered \
                and files.get(entry.get("local_track_id"), True):
            entry["disc_number"] = untagged


def local_discs(tracks: list[dict[str, object]]) -> list[list[dict[str, object]]]:
    """The album's tracks grouped by disc address (``local_disc_number``), tagged discs in
    order and the untagged disc 0 after them, each in track order."""
    untagged = untagged_disc(track.get("disc_number") for track in tracks)
    discs: dict[int, list[dict[str, object]]] = {}
    for track in tracks:
        discs.setdefault(local_disc_number(track.get("disc_number"), untagged), []).append(track)
    return [sorted(discs[number], key=lambda track: int(track.get("track_number") or 0))
            for number in sorted(discs, key=lambda number: (number == 0, number))]


def _sections(discs: list[list[dict[str, object]]], remote: list[list[str | None]]) -> list[dict[str, object]]:
    """Each local disc beside the remote disc it is, as one heading (or None) per remote track.
    A disc whose track count differs proves nothing, so nothing is shown. One heading over the
    whole disc names that disc; otherwise every heading is a section, the first included."""
    if len(discs) != len(remote) or any(len(local) != len(names) for local, names in zip(discs, remote)):
        return []
    found = []
    untagged = untagged_disc(track.get("disc_number") for local in discs for track in local)
    for local, names in zip(discs, remote):
        if len(set(names)) < 2:
            continue
        for track, name in zip(local, names):
            if name and not _DISC_NAME.match(name):
                found.append({"disc_number": local_disc_number(track.get("disc_number"), untagged),
                              "track_number": int(track.get("track_number") or 0), "section": name})
    return found


def musicbrainz_names_media(release: dict[str, object] | None) -> bool:
    """MusicBrainz names a section or a CD: then Discogs is not asked."""
    return any(str(medium.get("title") or "").strip()
               for medium in (release or {}).get("media") or [] if isinstance(medium, dict))


def repeats_track_number(disc: list[dict[str, object]]) -> bool:
    """A local disc that repeats a track number is two discs, one of them untagged: it has no
    sub-sections, whether found now or stored before this rule."""
    return len({track.get("track_number") for track in disc}) < len(disc)


def musicbrainz_disc_names(release: dict[str, object] | None) -> list[dict[str, object]]:
    """Each titled medium of a release on several media, by position, the first included: a CD's
    name ("Verse", "Chorus"), never a sub-section. A bare "CD 2" names nothing."""
    media = [medium for medium in (release or {}).get("media") or [] if isinstance(medium, dict)]
    if len(media) < 2:
        return []
    return [{"position": int(medium.get("position") or index), "name": name}
            for index, medium in enumerate(media, start=1)
            for name in [str(medium.get("title") or "").strip()] if name and not _DISC_NAME.match(name)]


def wants_discogs_sections(title: object, release: dict[str, object] | None) -> bool:
    """A title with " / " suggests two albums on one disc."""
    return " / " in str(title or "") and not musicbrainz_names_media(release)


def discogs_sections(discs: list[list[dict[str, object]]], tracks: list[dict[str, object]]) -> list[dict[str, object]]:
    """Discogs headings (``section`` on each track ``DiscogsMetadataClient.release`` returns),
    disc by disc in order."""
    remote: dict[int, list[str | None]] = {}
    for track in tracks:
        remote.setdefault(int(track.get("disc") or 1), []).append(str(track.get("section") or "").strip() or None)
    return _sections(discs, [remote[disc] for disc in sorted(remote)])


def section_retry_at(first_failed_at: datetime, failed_at: datetime) -> datetime | None:
    """When to ask Discogs again after it was unavailable at ``failed_at`` (first at
    ``first_failed_at``); None once a week has passed. A definitive answer is never retried."""
    step = timedelta(hours=1) if failed_at - first_failed_at < _HOURLY_FOR else timedelta(days=1)
    retry_at = failed_at + step
    return retry_at if retry_at <= first_failed_at + _RETRIES_END_AFTER else None
