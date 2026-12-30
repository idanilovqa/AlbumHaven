"""What MusicBrainz says of a folder whose songs have neither an artist nor an album tag (Delivery 2, 0952).

Alone such a song names nothing to ask about; together the folder's songs are compared as an album without a known
artist is (``resolve_album_releases``, ``artistless_decisions``). Their names, the disc folders and the folder's own
name stand in for the tags. A name every song of the folder repeats ("01 - Quiet Opera - Disk 1 - Prelude") is the
work's, not the song's. A folder's names are hints alone: the release found gives the album and the artist.

Where no release fits a folder whole, it and the untagged folders beside it are compared as the discs of one box.
The rules read and write nothing themselves; ``UntaggedFolderProcessor``, at the end, is their lane.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import timedelta
from pathlib import PurePosixPath

from music_app.services.folder_named_albums import shared_start
from music_app.services.filename_evidence import (
    comparable_title,
    is_placeholder,
    names_no_artist_folder,
    parse_album_folder,
    parse_file_name,
    title_missing,
)
from music_app.services.musicbrainz_album_credit_match import credit_names_artist
from music_app.services.musicbrainz_loose_tracks import title_for_name
from music_app.services.musicbrainz_release_identity import artistless_decisions, credit_text, resolve_album_releases

JOB_KIND = "musicbrainz_untagged_folder"
# Raised when the rules below change what is decided, so every folder is asked about again.
UNTAGGED_FOLDER_MATCHER_VERSION = 1
# Fewer songs than this prove no release by themselves: a person approves it.
CERTAIN_SONGS = 4
# The folders and songs one box may have.
MAX_BOX_FOLDERS, MAX_BOX_SONGS = 40, 800
# The folders above the songs whose names are asked with, and the most names one folder is asked about with.
_FOLDERS_ABOVE, _MAX_READINGS = 3, 6
_VARIOUS = "Various Artists"
NOTHING = {"state": "none", "reason": "no_release", "release_group_mbid": None, "release_mbid": None, "album": None,
            "album_artist": None, "songs": []}
_ANSWERED = "complete"
_DISC_NAME = re.compile(r"^(?:cd|disc|disk)[\s_]*(\d{1,2})\b", re.IGNORECASE)
# "01-Quiet Opera": its place among the works beside it.
_WORK_NUMBER = re.compile(r"^\d{1,3}\s*[-–—._ ]\s*(?=[^\W\d])")
_PARTS = re.compile(r"\s+[-–—]\s+")


def folder_album(folder: Mapping[str, object]) -> dict[str, object]:
    """The folder as the matcher takes an album: ``tracks`` (``id`` the file's), the ``names`` it may go by, the
    ``artist`` its own name gives and whether that name says so itself (``artist_named``), and its ``year``.
    ``folder``: its ``path`` under the library root and its ``songs`` (``track_file_id``, ``name``, the file's path in
    the folder, and the tags ``title``, ``track_number``, ``disc_number``, ``duration_seconds``)."""
    tracks = [_track(song) for song in folder["songs"]]
    shared = _shared_names(tracks)
    hints = parse_album_folder(str(folder["path"]))
    named = parse_album_folder(PurePosixPath(str(folder["path"])).name)["artist_hint"]
    names = list(dict.fromkeys(name for name in (hints["album"], *reversed(shared)) if name))
    artist = shared[0] if len(shared) > 1 else hints["artist_hint"]
    return {"tracks": tracks, "names": names, "artist": artist, "artist_named": bool(named or len(shared) > 1),
            "year": hints["year"], "above": _names_above(str(folder["path"]))}


def _names_above(path: str) -> list[str]:
    """The names of the album's folder and those around it, the nearest first: a work, its cycle and its composer, in
    whatever order they are there. Collections and folders that name nothing are left out."""
    names = (_WORK_NUMBER.sub("", part.replace("_", " ")).strip() for part in reversed(PurePosixPath(path).parts))
    return [name for name in names if not names_no_artist_folder(name)][:_FOLDERS_ABOVE]


def _track(song: Mapping[str, object]) -> dict[str, object]:
    path = PurePosixPath(str(song["name"]))
    parsed = parse_file_name(path.name) or {}
    disc_folder = _DISC_NAME.match(path.parent.name)
    title = str(song.get("title") or "")
    tagged = not title_missing(title, path.name)
    named = title if tagged else comparable_title(str(parsed.get("title") or ""))
    return {"id": song["track_file_id"], "title": named, "tagged": tagged,
            "track_number": song.get("track_number") or parsed.get("number"),
            "disc_number": song.get("disc_number") or (int(disc_folder.group(1)) if disc_folder else None)
            or parsed.get("disc"),
            "duration_seconds": song.get("duration_seconds") or 0, "derived": [] if tagged else ["title"]}


def _shared_names(tracks: list[dict[str, object]]) -> list[str]:
    """Take what every untagged title of the folder starts with, up to its last " - ", out of the titles: the artist
    and the work, or the work alone; "Disk 1" among it is the song's disc."""
    read = [track for track in tracks if not track["tagged"] and track["title"]]
    parts = [_PARTS.split(str(track["title"])) for track in read]
    if len(read) < 2:
        return []
    shared, discs, left = shared_start(parts)
    for place, track in enumerate(read):
        track["title"] = " - ".join(left[place])
        if discs:
            track["disc_number"] = track["disc_number"] or discs[place]
    return shared[:2]


def match_folder(folder: Mapping[str, object], client) -> tuple[str, dict[str, object]]:
    """The provider's classification ("complete" also where nothing was found) and the decision: its ``state``
    ("certain", "review" or "none"), a ``reason``, the release with the ``album`` and ``album_artist`` it gives, and
    ``songs``, one entry a file with its ``disc``, ``number``, ``title`` and ``artist`` there; ``untitled``: the file
    has no title tag, and the title is the release's by the rules a tag follows, read against the file's name."""
    album = folder_album(folder)
    if len(album["tracks"]) < 2:
        return _ANSWERED, {**NOTHING, "reason": "one_song"}
    found = dict(NOTHING)
    for name, artist in _readings(album):
        classification, decision = _ask(album, name, artist, client)
        if classification != _ANSWERED or decision["state"] == "certain":
            return classification, decision
        if found["state"] == "none":
            found = decision
    return _ANSWERED, found


def _readings(album: Mapping[str, object]) -> list[tuple[str, str]]:
    """The album and artist names to ask with: the folder's own first, then those its songs repeat, then each folder
    name as the album of one further out; any artist's release of the first name last."""
    names = album["names"] or [""]
    artist = album["artist"] or _VARIOUS
    above = [(name, outer) for place, name in enumerate(album["above"]) for outer in album["above"][place + 1:]]
    readings = list(dict.fromkeys([(names[0], artist), *((name, artist) for name in names[1:2]), *above]))
    return list(dict.fromkeys([*readings[:_MAX_READINGS - 1], (names[0], _VARIOUS)]))


def match_box(folders: Sequence[Mapping[str, object]], parent: str, client,
              ) -> tuple[str, dict[object, dict[str, object]]]:
    """The folders beside each other under ``parent`` as the discs of one release, in the order of their names: a
    decision for each folder's ``id``, or none at all. Only a release they hold whole counts."""
    ordered = sorted(folders, key=lambda folder: _natural(str(folder["path"])))
    if not 2 <= len(ordered) <= MAX_BOX_FOLDERS or sum(len(folder["songs"]) for folder in ordered) > MAX_BOX_SONGS:
        return _ANSWERED, {}
    tracks, owner, disc = [], {}, 0
    for folder in ordered:
        own = folder_album(folder)["tracks"]
        numbers = {number: disc + place for place, number in enumerate(
            sorted({int(track["disc_number"] or 1) for track in own}), start=1)}
        disc += len(numbers)
        tracks.extend({**track, "disc_number": numbers[int(track["disc_number"] or 1)]} for track in own)
        owner.update((track["id"], folder["id"]) for track in own)
    hints = parse_album_folder(parent)
    box = {"tracks": tracks, "artist": None, "artist_named": False, "year": hints["year"]}
    name, *outer = _names_above(parent) or [""]
    for artist in (*outer[:1], _VARIOUS):
        classification, decision = _ask(box, hints["album"] or name, artist, client)
        if classification != _ANSWERED or decision["state"] == "certain":
            break
    if classification != _ANSWERED or decision["state"] != "certain":
        return classification, {}
    return _ANSWERED, {folder["id"]: {**decision, "reason": "box", "songs": [
        song for song in decision["songs"] if owner[song["track_file_id"]] == folder["id"]]} for folder in ordered}


def _natural(text: str) -> list[object]:
    return [(0, int(part), "") if part.isdigit() else (1, 0, part.casefold())
            for part in re.split(r"(\d+)", text) if part]


def _ask(album: Mapping[str, object], name: str, artist: str, client) -> tuple[str, dict[str, object]]:
    # The matcher skips an album without a title; one no name is known of is found by its songs alone.
    asked = {"id": 0, "title": name or "Unknown Album", "year": album["year"], "tracks": [
        {key: value for key, value in track.items() if key != "tagged"} for track in album["tracks"]]}
    context = {"local_name": artist, "albums": [asked]}
    outcome = resolve_album_releases(context, client=client)
    if outcome.get("classification") != _ANSWERED:
        return str(outcome.get("classification")), dict(NOTHING)
    outcome = artistless_decisions(context, outcome)
    result = next(iter(outcome.get("albums") or []), {})
    release = (outcome.get("releases") or {}).get(result.get("release_mbid") or "")
    if result.get("state") != "release" or not release:
        return _ANSWERED, dict(NOTHING)
    group = (outcome.get("release_groups") or {}).get(result.get("release_group_mbid")) or {}
    return _ANSWERED, _decision(album, result, release, group)


def _decision(album: Mapping[str, object], result: Mapping[str, object], release: Mapping[str, object],
              group: Mapping[str, object]) -> dict[str, object]:
    credit = release.get("artist_credit") or []
    title, artist = str(group.get("title") or release.get("title") or "").strip(), credit_text(credit).strip()
    songs = list(_songs(album, result, release, artist))
    if not title or not artist or len(songs) < 2 or len(songs) * 2 <= len(album["tracks"]):
        return dict(NOTHING)
    reason = _short_of_certain(album, result, credit, len(songs))
    return {"state": "review" if reason else "certain", "reason": reason or "whole_release",
            "release_group_mbid": result.get("release_group_mbid"), "release_mbid": result["release_mbid"],
            "album": title, "album_artist": artist, "songs": songs}


def _songs(album: Mapping[str, object], result: Mapping[str, object], release: Mapping[str, object],
           artist: str) -> Iterable[dict[str, object]]:
    own = {track["id"]: track for track in album["tracks"]}
    listed = {(int(medium.get("position") or 1), int(track.get("position") or 0)): track
              for medium in release.get("media") or [] for track in medium.get("tracks") or []}
    for pair in (result.get("edition") or {}).get("track_pairing") or []:
        place = (int(pair.get("release_disc") or 1), int(pair.get("release_position") or 0))
        if pair.get("joined") or place not in listed:
            continue
        song, track = listed[place], own[pair["local_track_id"]]
        title = " ".join(str(song.get("title") or "").split())
        yield {"track_file_id": track["id"], "disc": place[0], "number": place[1], "untitled": not track["tagged"],
               "title": title if track["tagged"] else title_for_name(track["title"], title),
               "artist": credit_text(song.get("artist_credit") or []).strip() or artist}


def _short_of_certain(album: Mapping[str, object], result: Mapping[str, object], credit: list[dict[str, object]],
                      placed: int) -> str | None:
    """Why the release found waits for a person, None where it is certain: every song has its place in a release the
    folder holds whole, each length is known on both sides and agrees, the names are the songs' own, and an artist the
    names give is the one credited."""
    tracks, edition, signals = album["tracks"], result.get("edition") or {}, set(result.get("signals") or ())
    if len(tracks) < CERTAIN_SONGS:
        return "few_songs"
    if placed != len(tracks):
        return "song_without_place"
    position = result.get("disc_position")
    if edition.get("unpaired_release_positions") \
            or position and {track["disc_number"] for track in tracks} != {position}:
        return "songs_missing"
    if "durations" not in signals or any(
            pair.get("length_delta_s") is None for pair in edition.get("track_pairing") or []):
        return "lengths_unknown"
    if "track_list" not in signals or any(is_placeholder("title", track["title"]) for track in tracks):
        return "names_unknown"
    if album["artist_named"] and not credit_names_artist(str(album["artist"]), credit):
        return "artist_differs"
    return None


# -- the lane: one job a folder ----------------------------------------------------------------------------------------
_SCAN_WAIT = timedelta(minutes=1)


class UntaggedFolderProcessor:
    """One job a step: claim, read the folder's songs by key, ask MusicBrainz where they changed, store what is found
    and group the songs as it says. No file is written here. With no job left, the folders asked longest ago are queued
    again (``queue_due``)."""

    def __init__(self, *, jobs, client, now) -> None:
        self._jobs, self._client, self._now = jobs, client, now

    def process_next(self, *, worker_id: str, min_priority: int | None = None) -> dict[str, object]:
        """With ``min_priority`` only the folders just decided on, and nothing is queued."""
        from music_app.services.enrichment_job_leases import RENEWED_LEASE
        from music_app.services.musicbrainz_refused_data import CLASSIFICATION, REFUSED, refusal_text

        def claim():
            return self._jobs.claim_due_job(worker_id=worker_id, now=self._now(), lease_duration=RENEWED_LEASE,
                                            min_priority=min_priority)

        job = claim()
        if not job and min_priority is None and self._jobs.queue_due(observed_at=self._now()):
            job = claim()
        if not job:
            if min_priority is None and self._jobs.regroup_placeholder_albums():
                return {"processed": True, "state": "succeeded", "classification": "placeholder_albums"}
            if min_priority is None and self._jobs.regroup_songs_without_artist():
                return {"processed": True, "state": "succeeded", "classification": "songs_without_artist"}
            return {"processed": False}
        job_id = int(job["id"])

        def finish(state: str, classification: str, **retry) -> dict[str, object]:
            self._jobs.finish(job_id=job_id, worker_id=worker_id, state=state, classification=classification,
                              observed_at=self._now(), **retry)
            return {"processed": True, "state": state, "classification": classification}

        folder = self._jobs.load(int(job["untagged_folder_id"]))
        try:
            return self._ask(folder, job, finish)
        except REFUSED as error:
            # This folder's match alone is left out; it is asked again when its songs change or after the usual time.
            logging.getLogger(__name__).warning("The match of untagged folder %s was refused by the database and left "
                                                "out: %s.", folder["id"], refusal_text(error))
            self._jobs.asked(folder, observed_at=self._now())
            return finish("exhausted", CLASSIFICATION, safe_error=refusal_text(error))

    def _ask(self, folder: dict[str, object] | None, job: Mapping[str, object], finish) -> dict[str, object]:
        """The claimed folder: asked where it changed, what is found stored, its songs grouped, its job finished."""
        from music_app.services.musicbrainz_enrichment import retry_delay

        if not folder:
            return finish("succeeded", "folder_gone")
        if not folder["songs"]:
            finished = finish("succeeded", "no_untagged_song")
            self._jobs.forget(folder)
            return finished
        if folder["named"]:  # An album by its folder's and files' names: matched as every other album is.
            if not self._jobs.group_by_names(folder):
                return finish("retry_wait", "scan_running", retry_at=self._now() + _SCAN_WAIT, attempted=False)
            finished = finish("succeeded", "named_by_folder")
            self._jobs.ask_again_if_marked(folder)
            return finished
        if not folder["compared"]:
            classification = self._match(folder)
            if classification != _ANSWERED:
                delay = retry_delay(classification, attempt_count=int(job.get("attempt_count") or 1))
                if delay is None:
                    self._jobs.asked(folder, observed_at=self._now())
                    return finish("exhausted", classification)
                return finish("retry_wait", classification, retry_at=self._now() + delay)
        if not self._jobs.group_songs(int(folder["id"])):
            return finish("retry_wait", "scan_running", retry_at=self._now() + _SCAN_WAIT, attempted=False)
        finished = finish("succeeded", "matched")
        if job.get("reason") == "untagged_folder_backfill":
            logging.getLogger(__name__).info("Folders of untagged songs: %d compared, %d waiting.",
                                             *self._jobs.compared_counts())
        # Marked again since it was read, by its own regrouping or by a file changed meanwhile: looked at once more.
        self._jobs.ask_again_if_marked(folder)
        return finished

    def _match(self, folder: Mapping[str, object]) -> str:
        if folder["others"]:  # A song of a folder with tagged songs is a loose track of its own.
            self._jobs.store(folder, {**NOTHING, "reason": "tagged_neighbours"}, observed_at=self._now())
            return _ANSWERED
        classification, decision = match_folder(folder, self._client)
        if classification != _ANSWERED:
            return classification
        if decision["state"] != "certain":
            box = self._jobs.box_folders(folder)
            classification, found = match_box(box, str(folder["parent"]), self._client) if box else (_ANSWERED, {})
            if classification != _ANSWERED:
                return classification
            for other in box if found else ():
                if other["id"] != folder["id"]:
                    self._jobs.store(other, found[other["id"]], observed_at=self._now())
                    self._jobs.group_later(other)
            decision = found.get(folder["id"], decision)
        self._jobs.store(folder, decision, observed_at=self._now())
        return _ANSWERED
