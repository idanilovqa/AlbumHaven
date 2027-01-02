"""Combine: one album in several album folders becomes one folder.

The user keeps one of the album's folders, as Problematic Files lists them (``folder_sources`` of the album's
detail, each signed by DuplicateCopyReferenceService like a copy). Every music file of the other folders moves
into the kept folder under the kept folder's own naming as one recorded relocation (the Edits Queue's
``relocate_many``, which repoints the files' rows and keeps their old links playing), the moved files' entries are
published for those files only, and each other folder that is left empty is removed. Nothing moves when a name is
taken, a folder holds a CUE sheet, or the album's folders changed since they were listed; a move that fails puts
the moved files back.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
import logging
import os
from pathlib import Path
import re

from music_app.services.musicbrainz_file_steps import FileStepFailed
from music_app.services.save_tasks import acquire_structural_tag_edit_reservation, structural_tag_edit_resource_keys

_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
# A kept file's name: its number (with any disc prefix), a separator, then the rest ("07 - Title", "1-07. Title").
_NUMBERED = re.compile(r"^(?P<number>\d+(?:-\d+)?)(?P<separator>\s*(?:-|\.|_)\s*|\s+)")


_TRACK_IDS_SQL = """
    select private_path, track_id from library.local_track_files where private_path = any(%(paths)s::text[])
"""


# An edition's albums' playable files, by key, in path order: the stored paths only, no folder read.
_EDITION_TRACKS_SQL = """
    select albums.album_key, albums.title as album_title, files.private_path as path, tracks.title,
           case when tracks.track_number > 0 then tracks.track_number end as track_number,
           coalesce(nullif(tracks.disc_number, 0), 1) as disc_number,
           tracks.disc_number as tagged_disc_number, tracks.metadata ->> 'total_discs' as total_discs,
           tracks.duration_seconds
    from library.local_albums albums
    join library.local_tracks tracks on tracks.library_id = albums.library_id and tracks.album_id = albums.id
    join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
    where albums.library_id = %(library_id)s and albums.album_key = any(%(album_keys)s::text[])
    order by files.private_path
"""


def folder_sources(tracks: Iterable[Mapping[str, object]], groups: list[list[str]] | None = None) -> list[dict]:
    """The tracks' album folders as Combine lists them ({folder_path, tracks}), in path order: one per group of
    ``groups`` (the folder rule's album folders), or by default one per album folder, its disc and nested
    folders included. Each folder is named in its files' own letter case. Decided from the paths, nothing read."""
    from music_app.services.album_local_membership import physical_album_folder
    from music_app.services.album_separation import album_folder_groups

    keyed = [(physical_album_folder(track["path"]), track) for track in tracks if track.get("path")]
    if groups is None:
        folders = sorted({folder for folder, _track in keyed})
        groups = album_folder_groups({**track, "folder": folder} for folder, track in keyed) or [[f] for f in folders]
    sources = []
    for group in groups:
        members = set(group)
        group_tracks = [track for folder, track in keyed if folder in members]
        if not group_tracks:
            continue
        # The deepest folder every one of the group's files is in.
        split = [re.split(r"[\\/]", str(track["path"]))[:-1] for track in group_tracks]
        common = []
        for names in zip(*split):
            if len(set(names)) != 1:
                break
            common.append(names[0])
        separator = "\\" if "\\" in str(group_tracks[0]["path"]) else "/"
        sources.append({"folder_path": separator.join(common), "tracks": group_tracks})
    return sources


# Each edition album's stored match to the release: its quality, pairing and unpaired places, and the places of
# the release medium it holds part of. One keyed read for the edition's albums.
_EDITION_DECISIONS_SQL = """
    select decisions.album_key, decisions.match_quality, decisions.track_pairing,
           decisions.unpaired_release_positions, coalesce(decisions.disc_position, 1) as disc,
           (select coalesce(jsonb_agg((track ->> 'position')::integer order by (track ->> 'position')::integer),
                            '[]'::jsonb)
            from jsonb_array_elements(coalesce(releases.media, '[]'::jsonb)) media(medium),
                 jsonb_array_elements(coalesce(medium -> 'tracks', '[]'::jsonb)) tracks(track)
            where (medium ->> 'position')::integer = coalesce(decisions.disc_position, 1)) as medium_positions
    from library.local_album_musicbrainz_releases decisions
    join integration.musicbrainz_releases releases on releases.mbid = decisions.release_mbid
    where decisions.library_id = %(library_id)s and decisions.album_key = any(%(album_keys)s::text[])
      and decisions.release_mbid = %(release_mbid)s::uuid and decisions.state = 'release'
"""


def paired_positions(decisions: Iterable[Mapping[str, object]],
                     members: Iterable[Mapping[str, object]]) -> dict[str, int]:
    """Each file's paired place on its release medium, by path, for the albums whose match says it: a reordered
    match by its stored pairing; an exact one by the medium's places less those it lacks, in the files' disc and
    track order. An ambiguous match, one with an unconfirmed file, or one whose places and files differ in number
    gives none, so a disc numbered by them refuses."""
    tracks_by_album: dict[str, list[Mapping[str, object]]] = {}
    for member in members:
        tracks_by_album.setdefault(str(member["album_key"]), []).extend(member["tracks"])
    places: dict[str, int] = {}
    for decision in decisions:
        tracks = sorted(tracks_by_album.get(str(decision["album_key"]), ()),
                        key=lambda track: (int(track.get("disc_number") or 1), _track_number(track)))
        disc = int(decision["disc"])
        unpaired = [entry for entry in decision.get("unpaired_release_positions") or ()
                    if int(entry.get("release_disc") or 0) == disc]
        if decision.get("match_quality") == "reordered":
            by_track = {(int(entry["disc_number"]), int(entry["track_number"])): int(entry["release_position"])
                        for entry in decision.get("track_pairing") or () if int(entry["release_disc"]) == disc}
            found = {str(track["path"]): by_track.get((int(track.get("disc_number") or 1), _track_number(track)))
                     for track in tracks}
            if None not in found.values():
                places.update(found)
        elif decision.get("match_quality") == "order_exact" and not any("track_number" in entry for entry in unpaired):
            lacking = {int(entry["release_position"]) for entry in unpaired}
            held = [int(place) for place in decision.get("medium_positions") or () if int(place) not in lacking]
            if len(held) == len(tracks):
                places.update({str(track["path"]): place for track, place in zip(tracks, held)})
    return places


def folder_review_for(connection, library_id: int, discs: Iterable[Mapping[str, object]]) -> list[dict]:
    """An edition's albums' folders for review, in the edition's disc order (``discs``: edition_parts' ``discs``,
    [{album_key, disc_number}]): each of folder_sources' folders with its ``album_key`` and that album's
    ``disc_number`` in the edition. One keyed read of the stored track paths; no folder is read. The route
    signs each folder like a copy, under its own album key, and only path readers see the paths."""
    discs = [(str(disc["album_key"]), int(disc["disc_number"])) for disc in discs]
    if not discs:
        return []
    by_album: dict[str, list[dict]] = {key: [] for key, _disc in discs}
    titles: dict[str, str] = {}
    for row in connection.execute(_EDITION_TRACKS_SQL, {"library_id": int(library_id),
                                                        "album_keys": list(by_album)}).fetchall():
        if (key := str(row["album_key"])) in by_album:
            titles[key] = str(row["album_title"] or "")
            by_album[key].append({name: row[name] for name in (
                "path", "track_number", "disc_number", "title", "tagged_disc_number", "total_discs")})
    return [{**source, "album_key": key, "album_title": titles.get(key, ""), "disc_number": disc}
            for key, disc in sorted(discs, key=lambda part: part[1]) for source in folder_sources(by_album[key])]


# The albums these files are in now, read by path.
_CURRENT_ALBUM_SQL = """
    select distinct albums.album_key
    from library.local_track_files files
    join library.local_tracks tracks on tracks.id = files.track_id
    join library.local_albums albums on albums.id = tracks.album_id and albums.library_id = tracks.library_id
    where tracks.library_id = %(library_id)s and files.scan_cache_stale is false
      and files.private_path = any(%(paths)s::text[])
"""


def current_album_key(config, library_id: int, paths: Iterable[str]) -> str | None:
    """The one album these files are in now (an earlier tag save of an edition's Combine can change it), or None
    when they are in none or in several. One keyed read by path."""
    from music_app.services.postgres_connections import leased_connection

    paths = [str(path) for path in paths]
    if not paths:
        return None
    with leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()) as connection:
        keys = {str(row["album_key"]) for row in connection.execute(
            _CURRENT_ALBUM_SQL, {"library_id": int(library_id), "paths": paths}).fetchall()}
    return next(iter(keys)) if len(keys) == 1 else None


class AlbumCombineConflict(ValueError):
    """Nothing was moved: the request no longer matches the album, or a move would overwrite a file."""


def _changed():
    raise AlbumCombineConflict("The album's folders changed. Refresh Problematic Files before combining.")


def _naming(kept_names: Iterable[str]) -> tuple[int, str]:
    """The kept folder's number width and separator, the most common among its numbered files; "NN - " else."""
    widths: dict[tuple[int, str], int] = {}
    for name in kept_names:
        if match := _NUMBERED.match(name):
            number = match["number"].rsplit("-", 1)[-1]
            key = (len(number), match["separator"])
            widths[key] = widths.get(key, 0) + 1
    return max(widths, key=widths.get) if widths else (2, " - ")


def combined_file_name(track: Mapping[str, object], naming: tuple[int, str], *, multi_disc: bool) -> str:
    """A moved file's name in the kept folder: its number padded like the kept files, the kept files'
    separator, its title; a disc prefix ("2-07") on a multi-disc album. A file with no number or title keeps
    its own name."""
    path = str(track.get("path") or "")
    suffix = Path(path.replace("\\", "/")).suffix
    title = " ".join(_INVALID.sub(" ", str(track.get("title") or "")).split()).rstrip(". ")
    try:
        number = int(track.get("track_number") or 0)
        disc = int(track.get("disc_number") or 1)
    except (TypeError, ValueError):
        number = 0
    if number <= 0 or not title:
        return Path(path.replace("\\", "/")).name
    width, separator = naming
    position = f"{number:0{width}d}"
    if multi_disc:
        position = f"{disc or 1}-{position}"
    return f"{position}{separator}{title}{suffix}"


def plan_combine(folder_sources: list[Mapping[str, object]], keep_index: int) -> list[tuple[str, str]]:
    """(source, destination) for every music file of the folders not kept; refuses a destination that is taken
    on disk or by another moved file before anything moves."""
    kept = folder_sources[keep_index]
    kept_folder = Path(str(kept["folder_path"]))
    kept_names = [Path(str(track.get("path") or "").replace("\\", "/")).name for track in kept["tracks"]]
    naming = _naming(kept_names)
    discs = {int(track.get("disc_number") or 1) for source in folder_sources for track in source["tracks"]
             if str(track.get("disc_number") or "").isdigit()}
    taken = {name.casefold() for name in kept_names}
    plan = []
    for index, source in enumerate(folder_sources):
        if index == keep_index:
            continue
        for track in source["tracks"]:
            name = combined_file_name(track, naming, multi_disc=len(discs) > 1)
            destination = kept_folder / name
            if name.casefold() in taken or destination.exists():
                raise AlbumCombineConflict(
                    f'"{name}" is already in the folder "{kept_folder.name}". Nothing was moved.')
            taken.add(name.casefold())
            plan.append((str(track["path"]), str(destination)))
    return plan


@dataclass(frozen=True)
class EditionPlan:
    """The moves into the kept folder, the tags every file takes at its new path, and each disc's resulting
    track numbers (what the confirm dialog lists)."""
    moves: list[tuple[str, str]]
    tag_writes: dict[str, dict[str, object]]
    discs: list[dict[str, object]]
    previous: dict[str, dict[str, object]] = field(default_factory=dict)


def _track_number(track: Mapping[str, object]) -> int:
    try:
        return int(track.get("track_number") or 0)
    except (TypeError, ValueError):
        return 0


def plan_edition_combine(members: list[Mapping[str, object]], keep_index: int, edition: Mapping[str, object],
                         positions: Mapping[str, int] | None = None) -> EditionPlan:
    """The albums of one edition (``members``: folder_review_for's folders) as one album in the kept folder: every
    other folder's files move into it named "D-NN - Title" (no disc on a one-disc edition), and every file takes
    the edition's title, its album's disc and the disc count. A disc two albums hold (two halves) numbers each of
    its tracks by its paired place on the release (``positions``, by path). Refuses, before anything moves, a
    listing that no longer matches the edition, a track without a paired place or two at one place, and a name
    that is taken."""
    total = int(edition.get("total_discs") or 0)
    discs_by_key = {str(disc["album_key"]): int(disc["disc_number"]) for disc in edition.get("discs") or ()}
    listed = {str(member.get("album_key")) for member in members}
    if (listed != set(discs_by_key) or {discs_by_key[key] for key in listed} != set(range(1, total + 1))
            or any(int(member.get("disc_number") or 0) != discs_by_key[str(member["album_key"])] for member in members)):
        _changed()
    albums_by_disc: dict[int, set[str]] = {}
    for key, disc in discs_by_key.items():
        albums_by_disc.setdefault(disc, set()).add(key)
    kept = members[keep_index]
    kept_folder = Path(str(kept["folder_path"]))
    kept_names = [Path(str(track.get("path") or "").replace("\\", "/")).name for track in kept["tracks"]]
    naming = _naming(kept_names)
    title = str(edition.get("title") or "").strip()
    moving = {str(track["path"]) for index, member in enumerate(members) if index != keep_index
              for track in member["tracks"]}
    taken = {name.casefold() for name in kept_names}
    places: dict[tuple[int, int], str] = {}
    moves, tag_writes, previous = [], {}, {}
    for index, member in enumerate(members):
        disc = int(member["disc_number"])
        halves = len(albums_by_disc[disc]) > 1
        for track in member["tracks"]:
            path = str(track["path"])
            name = Path(path.replace("\\", "/")).name
            if not Path(path).exists():
                raise AlbumCombineConflict(f'"{name}" changed on disk since Problematic Files listed it. '
                                           "Refresh Problematic Files before combining. Nothing was moved.")
            number = _track_number(track)
            if halves:
                paired = (positions or {}).get(path)
                if not paired:
                    raise AlbumCombineConflict(f'"{name}" has no paired place on the release. Nothing was moved.')
                number = int(paired)
            if (disc, number) in places:
                raise AlbumCombineConflict(
                    f'"{name}" and "{places[(disc, number)]}" are at the same place on disc {disc}. '
                    "Nothing was moved.")
            places[(disc, number)] = name
            target = path
            if index != keep_index:
                moved_name = combined_file_name({**track, "track_number": number, "disc_number": disc}, naming,
                                                multi_disc=total > 1)
                destination = kept_folder / moved_name
                if os.path.normcase(str(destination)) != os.path.normcase(path):
                    # A file already at its place (a Combine whose tags were not all saved) stays.
                    if moved_name.casefold() in taken or (destination.exists() and str(destination) not in moving):
                        raise AlbumCombineConflict(
                            f'"{moved_name}" is already in the folder "{kept_folder.name}". Nothing was moved.')
                    target = str(destination)
                    moves.append((path, target))
                taken.add(moved_name.casefold())
            values: dict[str, object] = {"album": title, "disc_number": disc, "total_discs": total}
            if number != _track_number(track):
                values["track_number"] = number
            tag_writes[target] = values
            previous[target] = {"album": member.get("album_title"), "disc_number": track.get(
                "tagged_disc_number", track.get("disc_number")), "total_discs": track.get("total_discs"),
                "track_number": track.get("track_number")}
    discs = [{"disc_number": disc, "track_numbers": sorted(number for place_disc, number in places
                                                         if place_disc == disc)}
             for disc in sorted(albums_by_disc)]
    return EditionPlan(moves=moves, tag_writes=tag_writes, discs=discs, previous=previous)


def remove_if_empty(folder: Path, stop: Path) -> bool:
    """Removes the folder and its empty subfolders when no file is left in them; True when it is gone."""
    for directory, _subfolders, files in os.walk(folder, topdown=False):
        if files:
            return False
        if Path(directory) != stop:
            try:
                Path(directory).rmdir()
            except OSError:
                return False
    return not folder.exists()


def _name(path: object) -> str:
    """A file's or folder's name, never its path (Log History shows names only)."""
    return re.split(r"[\\/]", str(path or "").rstrip("\\/"))[-1]


_FIELD_LABELS = (("album", "Album"), ("disc_number", "Disc"), ("total_discs", "Discs"), ("track_number", "Track"))


def _shown(value: object) -> str:
    text = "" if value is None else str(value).strip()
    return f'"{text}"' if text else "(blank)"


def combine_moves_history_entry(album: str, plan: list[tuple[str, str]], kept_folder: str) -> dict[str, object]:
    """Log History's entry for a Combine's moves: the album, and each file's old and new name."""
    return {"action": "Combine moved files", "event_type": "album_combine_move", "source": "combine",
            "level": "info", "album": album, "file_count": len(plan),
            "file_names": [_name(destination) for _source, destination in plan],
            "message": f'Moved into "{_name(kept_folder)}": ' + "; ".join(
                f"{_name(source)} → {_name(destination)}" for source, destination in plan)}


def combine_tags_history_entry(album: Mapping[str, object]) -> dict[str, object]:
    """Log History's entry for one album's tag save of an edition's Combine (a ``tag_updates`` album): each
    file's changed tags, old → new, so a search on either value finds it."""
    previous = album.get("previous") or {}
    lines = []
    for path, updates in sorted((album.get("updates") or {}).items(), key=lambda item: _name(item[0])):
        before = previous.get(path) or {}
        changes = [f"{label} {_shown(before.get(name))} → {_shown(updates[name])}" for name, label in _FIELD_LABELS
                   if name in updates and _shown(before.get(name)) != _shown(updates[name])]
        if changes:
            lines.append(f"{_name(path)}: " + ", ".join(changes))
    return {"action": "Combine wrote tags", "event_type": "album_combine_tags", "source": "combine",
            "level": "info", "album": str(album.get("title") or ""), "file_count": len(album.get("updates") or {}),
            "file_names": [_name(path) for path in album.get("updates") or {}],
            "message": "; ".join(lines) or "No tag changed."}


class AlbumFolderCombineService:
    def __init__(self, config, *, load_detail: Callable[[str], Mapping[str, object] | None], references,
                 publish: Callable[..., Mapping[str, object]], refresh_entries: Callable[[dict[str, str]], dict],
                 root_for_path: Callable[[str], str | None], relocate: Callable[..., None],
                 track_ids: Callable[[list[str]], Mapping[str, int]], read_edition=None,
                 reservation_acquirer=None, append_history: Callable[[dict], object] | None = None, ratings=None,
                 roots: Sequence[Mapping[str, object]] = (), queue_drain: Callable[[], object] | None = None):
        self._config = config
        self._queue_drain = queue_drain
        # The configured library roots ({path, category}), naming the folders a rating choice lists.
        self._roots = tuple(roots)
        self._ratings = ratings
        self._append_history = append_history
        self._load_detail = load_detail
        self._references = references
        self._publish = publish
        self._refresh_entries = refresh_entries
        self._root_for_path = root_for_path
        self._reserve = reservation_acquirer or acquire_structural_tag_edit_reservation
        self._relocate = relocate
        self._track_ids = track_ids
        self._read_edition = read_edition

    def _move_and_publish(self, library_id: int, album_key: str, plan: list[tuple[str, str]],
                          kept_folder: str, album: str, *,
                          nothing_moved: Callable[[], None] | None = None) -> Mapping[str, object]:
        """The planned moves as one recorded relocation under the caller's reservation, then the whole Combine's one
        publication: the moved files' reread tags and covers (the relocation only repointed their rows). The
        journal drain is queued once after it, and also when it failed: the drain then publishes the moved rows. ``nothing_moved`` runs when the relocation stopped with every file
        back in its place, and only then."""
        track_ids = self._track_ids([source for source, _destination in plan])
        try:
            self._relocate(library_id=library_id, album_key=album_key, reserved=True, moves=[
                {"source": source, "target": destination, "track_id": track_ids.get(source)}
                for source, destination in plan])
        except FileStepFailed as error:
            if nothing_moved is not None:
                nothing_moved()
            reason = str(error)
            raise AlbumCombineConflict(
                reason if "nothing was moved" in reason.casefold() else f"{reason} Nothing was moved.") from error
        if self._append_history is not None:
            try:
                self._append_history(combine_moves_history_entry(album, plan, kept_folder))
            except Exception:
                pass  # The files moved; a history write never undoes that.
        try:
            return self._publish(root_id=self._root_for_path(kept_folder),
                                 active_file_entries=self._refresh_entries(dict(plan)), moves=())
        finally:
            if self._queue_drain is not None:
                self._queue_drain()

    def _putting_back(self, library_id: int, account_id: int | None, applied) -> Callable[[], None]:
        """What runs when the relocation stopped with every file back in its place: the rating choice goes too.
        Moved files (a failed publish, a crash) keep it, so the join that follows still carries the chosen
        rating."""
        def put_back():
            if applied is not None:
                try:
                    self._ratings.put_back(library_id=library_id, account_id=account_id, applied=applied)
                except Exception:
                    # The move's own error is the one the user reads.
                    logging.getLogger(__name__).exception("Combine moved nothing; its rating choice stayed")
        return put_back

    def _sources(self, library_id: int, album_key: str, keep_ref: object) -> tuple[list, int]:
        detail = self._load_detail(album_key) or {}
        # The listed tracks name no album or artist: the album's own, for the rows of a rating choice.
        named = {"album": detail.get("name"), "album_artist": detail.get("album_artist")}
        sources = [{**source, "tracks": [{**named, **track} for track in source.get("tracks") or ()]}
                   for source in detail.get("folder_sources") or () if isinstance(source, Mapping)]
        keep = next((index for index, source in enumerate(sources) if self._references.matches(
            keep_ref, library_id=library_id, album_key=album_key,
            paths=[track.get("path") for track in source.get("tracks") or ()])), None)
        if len(sources) < 2 or keep is None:
            _changed()
        return sources, keep

    def combine(self, *, library_id: int, album_key: str, keep_ref: object, account_id: int | None = None,
                rating_choice: object = None) -> dict[str, object]:
        sources, keep = self._sources(library_id, album_key, keep_ref)
        paths = {str(track["path"]) for source in sources for track in source["tracks"]}
        reservation = self._reserve(structural_tag_edit_resource_keys(album_key, paths))
        if reservation is None:
            _changed()
        try:
            # Read again under the reservation: the listing the user chose from is the one combined.
            sources, keep = self._sources(library_id, album_key, keep_ref)
            others = [Path(str(source["folder_path"])) for index, source in enumerate(sources) if index != keep]
            if any(next(folder.glob("*.cue"), None) is not None for folder in others):
                raise AlbumCombineConflict("A folder holds a CUE sheet; combine it by hand. Nothing was moved.")
            plan = plan_combine(sources, keep)
            # The folders share the album's rating: the rating to keep, before anything moves, as for an edition.
            from music_app.services.rating_choice import copies_of_one_album

            copies = copies_of_one_album(sources, self._roots)
            applied = None if self._ratings is None or account_id is None else self._ratings.apply_to_copies(
                library_id=library_id, account_id=account_id, album_key=album_key,
                title=str(next(iter(copies), {}).get("album") or ""), copies=copies, choice=rating_choice,
                source="combine")
            result = self._move_and_publish(library_id, album_key, plan, str(sources[keep]["folder_path"]),
                                            _name(sources[keep]["folder_path"]),
                                            nothing_moved=self._putting_back(library_id, account_id, applied))
            kept_folders = [str(folder) for folder in others if not remove_if_empty(folder, folder.parent)]
            return {"moved": len(plan), "kept_folders": kept_folders, "publication": dict(result or {})}
        finally:
            reservation.release()


    def _edition(self, library_id: int, album_key: str, keep_ref: object):
        """The edition the album holds part of, its albums' folders, their tracks' paired places, and the kept
        folder's index; refuses an album no longer in an edition and a choice that no longer matches."""
        read = self._read_edition(library_id, album_key) if self._read_edition is not None else None
        if read is None:
            raise AlbumCombineConflict("This album is no longer part of an edition other albums hold the rest of. "
                                       "Refresh Problematic Files before combining.")
        edition, members, positions = read
        keep = next((index for index, member in enumerate(members) if self._references.matches(
            keep_ref, library_id=library_id, album_key=str(member.get("album_key")),
            paths=[track.get("path") for track in member.get("tracks") or ()])), None)
        if len(members) < 2 or keep is None:
            _changed()
        return edition, members, positions, keep

    def combine_edition(self, *, library_id: int, album_key: str, keep_ref: object,
                        preview: bool = False, account_id: int | None = None,
                        rating_choice: object = None) -> dict[str, object]:
        """The albums of one edition as one album in the kept folder. ``preview`` answers the plan the confirm
        dialog lists and moves nothing. Otherwise, under the reservation and on a fresh read, every other folder's
        files move into the kept folder as one recorded relocation and their reread entries are published; the
        tags each album's files take (``tag_updates``: {album_key, title, paths, updates} by album) are the
        caller's to save next, one Edit Tags save per album. Combining again after those saves failed finds nothing left to move and returns the tags again."""
        edition, members, positions, keep = self._edition(library_id, album_key, keep_ref)
        plan = plan_edition_combine(members, keep, edition, positions)
        if preview:
            return {"title": edition.get("title"), "total_discs": edition.get("total_discs"),
                    "moved": len(plan.moves), "kept_folder": str(members[keep]["folder_path"]), "discs": plan.discs}
        paths = {str(track["path"]) for member in members for track in member["tracks"]}
        reservation = self._reserve(structural_tag_edit_resource_keys(album_key, paths | set(plan.tag_writes)))
        if reservation is None:
            _changed()
        try:
            edition, members, positions, keep = self._edition(library_id, album_key, keep_ref)
            others = sorted({Path(str(member["folder_path"])) for index, member in enumerate(members)
                             if index != keep} - {Path(str(members[keep]["folder_path"]))})
            if any(next(folder.glob("*.cue"), None) is not None for folder in others):
                raise AlbumCombineConflict("A folder holds a CUE sheet; combine it by hand. Nothing was moved.")
            plan = plan_edition_combine(members, keep, edition, positions)
            # The rating to keep, before anything moves (RatingChoiceRequired refuses with nothing changed); its
            # Log History entry commits with it. The files' rating tags stay as they are; a tag write would join
            # plan.tag_writes here.
            title = str(edition.get("title") or "")
            applied = None if self._ratings is None or account_id is None else self._ratings.apply(
                library_id=library_id, account_id=account_id, album_key=album_key, title=title,
                albums=_rated_albums(members, self._roots), choice=rating_choice)

            if plan.moves:
                self._move_and_publish(library_id, album_key, plan.moves, str(members[keep]["folder_path"]), title,
                                       nothing_moved=self._putting_back(library_id, account_id, applied))
            kept_folders = [str(folder) for folder in others if not remove_if_empty(folder, folder.parent)]
        finally:
            reservation.release()
        target_of = dict(plan.moves)
        by_album: dict[str, dict[str, object]] = {}
        for member in members:
            album = by_album.setdefault(str(member["album_key"]), {
                "album_key": str(member["album_key"]), "title": str(member.get("album_title") or ""), "updates": {},
                "previous": {}})
            for track in member["tracks"]:
                target = target_of.get(str(track["path"]), str(track["path"]))
                album["updates"][target] = {name: str(value) for name, value in plan.tag_writes[target].items()}
                album["previous"][target] = plan.previous.get(target, {})
        tag_updates = [{**album, "paths": list(album["updates"])} for album in by_album.values()]
        return {"moved": len(plan.moves), "kept_folders": kept_folders, "tag_updates": tag_updates}


def _rated_albums(members: list[Mapping[str, object]],
                  roots: Sequence[Mapping[str, object]] = ()) -> list[dict[str, object]]:
    """The edition's albums as the rating choice lists them, in the order Combine lists their folders: each
    album once, with its first folder's line (``library_folder_line``, never its disk path) and all its tracks."""
    from music_app.services.library_roots import library_folder_line

    albums: dict[str, dict[str, object]] = {}
    for member in members:
        album = albums.setdefault(str(member["album_key"]), {
            "album_key": str(member["album_key"]), "album": str(member.get("album_title") or ""),
            "folder": library_folder_line(member.get("folder_path"), roots), "tracks": 0})
        album["tracks"] += len(member.get("tracks") or ())
    return list(albums.values())


def album_combine_service(config, auth_policy_config, history_scope=None) -> AlbumFolderCombineService:
    """The service as the route runs it: the album's Problematic Files detail read by key, the copy reference
    signer, the Edits Queue's recorded relocation, the moved files' track ids read by path, the moved-file
    publication of the album move, its tag and cover reread of the moved files, and Log History under the
    request's ``history_scope``."""
    from music_app.services.cache import persist_moved_album_inventory_for_config
    from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.library_roots import get_library_roots, root_definition_for_path
    from music_app.services.move_executor import _refresh_cache_after_move
    from music_app.services.log_history import append_log_history
    from music_app.services.musicbrainz_file_steps import FileStepsPostgres, follow_file_step
    from music_app.services.postgres_connections import leased_connection
    from music_app.services.rating_choice import AlbumRatingChoice

    roots = get_library_roots(config)

    def root_for_path(path: str) -> str | None:
        root = root_definition_for_path(roots, Path(path))
        return str(root.get("id") or "").strip() or None if isinstance(root, dict) else None

    def refresh_entries(moves: dict[str, str]) -> dict:
        entries, new_paths = _refresh_cache_after_move(config=config, previous_file_cache={}, track_path_map=moves)
        return {path: entries[path] for path in new_paths}

    def track_ids(paths: list[str]) -> dict[str, int]:
        """The tracks of these files, one keyed read by path."""
        if not paths:
            return {}
        with leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()) as connection:
            rows = connection.execute(_TRACK_IDS_SQL, {"paths": list(paths)}).fetchall()
        return {str(row["private_path"]): int(row["track_id"]) for row in rows if row["track_id"] is not None}

    def read_edition(library_id: int, album_key: str):
        """The edition the album holds part of, its albums' folders and their tracks' paired places, read by key in
        one lease (three keyed statements); None when the album holds no part of an edition."""
        from music_app.services.musicbrainz_problem_labels import edition_parts

        with leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()) as connection:
            parts = edition_parts(connection, library_id, album_key)
            if parts is None:
                return None
            members = folder_review_for(connection, library_id, parts["discs"])
            decisions = connection.execute(_EDITION_DECISIONS_SQL, {
                "library_id": int(library_id), "album_keys": [str(disc["album_key"]) for disc in parts["discs"]],
                "release_mbid": str(parts["edition_ref"]["release_mbid"])}).fetchall()
            return parts, members, paired_positions(decisions, members)

    return AlbumFolderCombineService(
        config,
        load_detail=PostgresLibraryBrowseRepository(config).build_problematic_file_detail_payload,
        references=DuplicateCopyReferenceService(auth_policy_config),
        publish=lambda **values: persist_moved_album_inventory_for_config(config, **values),
        refresh_entries=refresh_entries,
        root_for_path=root_for_path,
        roots=roots,
        relocate=partial(FileStepsPostgres(config, roots=roots).relocate_many, publish=False),
        queue_drain=partial(follow_file_step, config),
        track_ids=track_ids,
        read_edition=read_edition,
        append_history=lambda entry: append_log_history(config, entry, scope=history_scope),
        ratings=AlbumRatingChoice({**config, **auth_policy_config}),
    )
