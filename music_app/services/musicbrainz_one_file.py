"""An album held as one file that is its whole decided release (the matcher's 'whole_release_in_one_file'), or as
several long files each holding a run of its tracks ('release_in_several_files', the decision's ``file_runs``).

Two Edits Queue rows follow from it. The CUE sheet row (kind 'one_file_cue') applies by itself, for every format: the
writer writes a new external CUE sheet beside the file from the release's titles and lengths, never touching the
audio, so the album shows as its tracks at once. The app records what it wrote (0459), so Undo removes exactly that
sheet while it is unchanged, and the album is one file again. For the formats in SPLIT_FORMATS the split row (kind
'one_file_split') waits beside it for approval, before and after its sheet: Write to files cuts the file into the
release's tracks, writing its sheet first when there is none. Undoing the sheet leaves the split row as it is.

Several files are each handled as one file of their own run of the release's tracks: each gets its own rows, its
part number (1, 2, ... in file order; 0 is the album's only file) as the rows' track number, and its own sheet.

Nothing here touches a file: this builds the rows, the CUE text and the part names.
"""
from __future__ import annotations

import hashlib
import posixpath
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from music_app.services.cue_program import parse_cue_program

# A track row of an album (``every_track``) that is not left behind: a song an active CUE sheet plays, or one with a
# live file, or with no file at all. Left behind are a row whose only files are stale (moved away long ago) and a song
# kept for what the user gave it after its sheet went: neither is one of the album's songs, as the matcher counts them.
NOT_LEFT_BEHIND_SQL = """((not exists (select 1 from library.local_track_files left_file
                                 where left_file.track_id = every_track.id)
          and (every_track.evidence_source is distinct from 'cue_program'
               or exists (select 1 from library.cue_track_segments segment where segment.track_id = every_track.id)))
         or exists (select 1 from library.local_track_files live_file
                    where live_file.track_id = every_track.id and live_file.scan_cache_stale is false))"""
# The matcher's signal on an album decided as one file holding its whole release, under the release's exact title.
WHOLE_RELEASE_SIGNAL = "whole_release_in_one_file"
# The matcher's signal on an album decided as several files, each holding a run of the release's tracks, its
# lengths adding up; the decision's ``file_runs`` names each file's run.
SEVERAL_FILES_SIGNAL = "release_in_several_files"
CUE_KIND = "one_file_cue"
SPLIT_KIND = "one_file_split"
CUE_FIELD = "cue"
# A CUE sheet already beside the file under its name that the app does not play as the album (another FILE, or
# broken): written over it only once approved, its old bytes kept so Undo puts it back.
CUE_REPLACE_FIELD = "cue_replace"
SPLIT_FIELD = "split"
FIELDS = frozenset({CUE_FIELD, CUE_REPLACE_FIELD, SPLIT_FIELD})
# The formats a split cuts, by the end of the file name: the one place to extend. Each names how its parts are made
# (musicbrainz_one_file_steps): an MP3's frames are copied as they are; a rare lossless file (WavPack, also as a disc
# image ".iso.wv", Monkey's Audio, TTA, a DSD Stream File, an Alcohol 120% CD image) is converted by the shared
# converter (audio_conversion), its parts written in the library's "Convert rare lossless formats to" choice (FLAC or
# MP3); DSD becomes 24-bit PCM at half its decoded rate, with no volume change. FLAC and WAV stay whole.
SPLIT_FORMATS = {".mp3": "copy", ".iso.wv": "convert", ".wv": "convert", ".ape": "convert", ".tta": "convert",
                 ".dsf": "convert", ".mdf": "convert"}
# Why a new CUE sheet was not written: one is already there under its name. Its row then waits as a replacement.
CUE_EXISTS = "A CUE sheet for this file already exists."
# The file step kinds (0459) of a written CUE sheet and of a split.
CUE_STEP = "cue"
SPLIT_STEP = "split"
_FRAMES = 75


def shown_file_name_sql(path: str, album_id: str) -> str:
    """SQL: the name the rows of the file at ``path`` (an SQL expression) show, and their removal, Undo and undone
    marks use: its name, or when another file of the album ``album_id`` has the same name ("CD1/CDImage.flac" and
    "CD2/CDImage.flac"), its folder and name, so one never takes the other's away (``path_ends_with_sql``)."""
    name = f"regexp_replace({path}, '^.*[\\\\/]', '')"
    return f"""(case when exists (select 1 from library.local_tracks other_track
                               join library.local_track_files other_file on other_file.track_id = other_track.id
                               where other_track.album_id = {album_id} and other_file.private_path <> {path}
                                 and other_file.scan_cache_stale is false
                                 and regexp_replace(other_file.private_path, '^.*[\\\\/]', '') = {name})
                 then replace(regexp_replace({path}, '^(.*[\\\\/])?([^\\\\/]+[\\\\/][^\\\\/]*)$', '\\2'), '\\', '/')
                 else {name} end)"""


def path_ends_with_sql(path: str, shown: str) -> str:
    """SQL: whether the file at ``path`` is the one a row shows as ``shown`` (``shown_file_name_sql``): its name, or
    its folder and name."""
    return f"right('/' || replace({path}, '\\', '/'), length({shown}) + 1) = '/' || replace({shown}, '\\', '/')"


def part_format(how: str, chosen: str | None) -> str:
    """The format of a split's parts, "flac" or "mp3": an MP3 cut as it is stays MP3; a converted file takes the
    format its approval kept (or the setting's, ``chosen``), FLAC when none is given."""
    return "mp3" if how == "copy" else "mp3" if chosen == "mp3" else "flac"

def file_name(path: str) -> str:
    return posixpath.basename(str(path).replace("\\", "/"))


def extension(path: str) -> str:
    return posixpath.splitext(file_name(path))[1].casefold()


def split_format(path: str) -> str | None:
    """How a split makes the file's parts (SPLIT_FORMATS), or None for a file the app does not split."""
    name = file_name(path).casefold()
    return next((how for ending, how in SPLIT_FORMATS.items() if name.endswith(ending)), None)


def splits(path: str) -> bool:
    return split_format(path) is not None


def one_file_rows(album: Mapping[str, object], *, source: str,
                  exceptions: Mapping[tuple, str]) -> list[dict[str, object]]:
    """The album's CUE sheet and split rows, one of either per file. ``one_file`` ({file_name, track_count, fits,
    cue_present}) is set while the album is one file holding its whole decided release, and ``several_files`` (the
    same, each with its ``part``) while it is several files each holding a run of it (``file_parts``);
    ``written_cues`` ({part, file_part, file_name, track_count, replaced}) for each CUE sheet the app wrote for it
    that is recorded, so its row stays (written) with its Undo, and the file can still be split: the row of the file
    it plays (``file_part``, its place now), or, when that file is no longer one to write, a row of its own under the
    part it was written as. Each file gets its CUE sheet row, applied by itself, written over a sheet the app does
    not play already there (``cue_present``; written: ``replaced``), and a file the app can cut also its split row,
    waiting for approval (its Split). There is no CUE sheet row when the release's lengths do not fit the file
    (``fits`` false). A row the user removed from the queue (or undid) stays so, by the
    name it shows (``shown_name``: with its folder when another file of the album has its name), whatever its file's
    place in the runs. A written sheet is always listed, so its Undo stays
    reachable."""
    found: dict[int, Mapping[str, object]] = {}
    if isinstance(album.get("one_file"), Mapping):
        found[0] = album["one_file"]  # type: ignore[assignment]
    for entry in album.get("several_files") or ():
        found[int(entry["part"])] = entry
    written: dict[int, Mapping[str, object]] = {}
    apart: list[Mapping[str, object]] = []
    for entry in album.get("written_cues") or ():
        if not isinstance(entry, Mapping):
            continue
        now = entry.get("file_part")
        # Its file is still one of the album's files to write (the one file of an album that now shows as its
        # songs is no longer ``one_file``: its written sheet is what ties it to its rows).
        if now is not None and int(now) not in written:
            written[int(now)] = entry
        else:
            apart.append(entry)
    decided = {(key[0], key[3], key[4]) for key in exceptions if len(key) == 5 and key[1] == 0}
    rows = [row for part in sorted({*found, *written})
            for row in _file_rows(written.get(part) or found[part], written=part in written, part=part,
                                  source=source, decided=decided)]
    # A sheet whose file is no longer one of the album's files keeps only its own row, with its Undo.
    rows += [row for entry in apart
             for row in _file_rows(entry, written=True, part=int(entry.get("part") or 0), source=source,
                                   decided=decided, split=False)]
    return rows


def _file_rows(found: Mapping[str, object], *, written: bool, part: int, source: str,
               decided: set[tuple[str, str, str]], split: bool = True) -> list[dict[str, object]]:
    """One file's rows: its CUE sheet (applied by itself; none when the release's lengths do not fit the file), and
    for a file the app cuts its split, waiting, under the same key whether or not the sheet is written."""
    if not written and int(found.get("track_count") or 0) < 2:
        return []
    # Shown by its folder and name when another file of the album has its name (shown_file_name_sql).
    name, count = str(found.get("shown_name") or found["file_name"]), str(int(found["track_count"]))
    kinds = []
    if written or found.get("fits") is not False:
        kinds.append((CUE_REPLACE_FIELD if found.get("cue_present") or found.get("replaced") else CUE_FIELD,
                      CUE_KIND, "auto"))
    if split and splits(name):
        kinds.append((SPLIT_FIELD, SPLIT_KIND, "review"))
    return [{"field": field, "disc_number": 0, "track_number": part, "current_value": name, "proposed_value": count,
             "kind": kind, "source": source, "extra": False, "mode": mode}
            for field, kind, mode in kinds if (field, name, count) not in decided]


def run_tracks(tracks: list[Mapping[str, object]], run: Mapping[str, object]) -> list[dict[str, object]]:
    """The release's tracks (``release_tracks``) one file plays: ``count`` of them from ``release_position`` (from 1,
    counted within ``release_disc``'s tracks, as the decision's pairing counts). Empty when the release has no such
    run."""
    disc = [dict(track) for track in tracks if int(track["disc_number"]) == int(run.get("release_disc") or 1)]
    first, count = int(run.get("release_position") or 0) - 1, int(run.get("count") or 0)
    return disc[first:first + count] if first >= 0 and count > 0 and first + count <= len(disc) else []


def fits_file(tracks: list[Mapping[str, object]], duration_seconds: float) -> bool:
    """Whether the release's lengths fit the file: every length known, the last track starting inside it."""
    lengths = [int(track.get("length_ms") or 0) for track in tracks]
    return bool(lengths) and all(lengths) and \
        sum(round(length * _FRAMES / 1000) for length in lengths[:-1]) < float(duration_seconds or 0) * _FRAMES


def file_parts(runs: object, media: object) -> list[dict[str, object]]:
    """Each file of an album held as several files, as ``one_file_rows`` takes it: its part (1, 2, ... in the
    decision's order), file name, track count and whether its run fits it. ``runs`` are the decision's
    ``file_runs``, each with its file's ``file_name``, ``duration_seconds`` and ``cue_present``; ``media`` the
    release's (a Discogs release as ``discogs_remote`` reads it). Empty unless every run names tracks."""
    tracks = release_tracks(media)
    parts = []
    for part, run in enumerate(runs if isinstance(runs, list) else (), start=1):
        played = run_tracks(tracks, run) if isinstance(run, Mapping) and run.get("file_name") else []
        if not played:
            return []
        parts.append({"part": part, "local_track_id": run.get("local_track_id"), "file_name": str(run["file_name"]),
                      "shown_name": str(run.get("shown_name") or run["file_name"]),
                      "track_count": len(played), "fits": fits_file(played, float(run.get("duration_seconds") or 0)),
                      "cue_present": bool(run.get("cue_present"))})
    return parts


def release_tracks(media: object) -> list[dict[str, object]]:
    """The release's tracks in order, each with its disc, position, title, artist credit and length (ms, 0 unknown)."""
    from music_app.services.musicbrainz_correction_kinds import credited_album_artist

    tracks = []
    for medium in media if isinstance(media, list) else ():
        for track in medium.get("tracks") or ():
            artist = credited_album_artist(list(track.get("artist_credit") or []))
            tracks.append({"disc_number": int(medium.get("position") or 1),
                           "track_number": int(track.get("position") or len(tracks) + 1),
                           "title": str(track.get("title") or ""), "artist": artist,
                           "length_ms": int(track.get("length") or 0)})
    return tracks


def plan_songs(plan: Mapping[str, object]) -> list[dict[str, object]]:
    """The songs one file plays, from its plan (the corrections store's ``one_file_plan``): each with the file's
    ``path``, its disc and track number on the release, ``title``, ``artist``, ``length_ms`` (0 unknown) and its
    ``start`` in CUE frames. A start is exact (``best_guess`` False) as the plan's approval kept it, or as the sheet
    the app wrote has it. Otherwise it is the release's lengths added up, a best guess, and None from the first song
    whose start those lengths do not give, or for every song but the first when they do not fit the file. Reads no
    file and measures nothing: a caller that writes files takes ``song_starts`` instead."""
    tracks = [dict(track) for track in plan.get("tracks") or ()]
    count = len(tracks)
    kept = (plan.get("approved") or {}).get("approved_starts")
    written = list((plan.get("written") or {}).get("tracks") or [])
    if kept is not None and valid_starts(list(kept), count):
        starts, guesses = list(kept), [False] * count
    elif len(written) == count and valid_starts([track.get("start") for track in written], count):
        starts = [int(track["start"]) for track in written]
        guesses = [bool(track.get("best_guess")) for track in written]
    else:
        fits = fits_file(tracks, float(plan.get("duration_seconds") or 0))
        starts, guesses, at = [], [True] * count, 0
        for index, track in enumerate(tracks):
            starts.append(at if index == 0 or (fits and at is not None) else None)
            length = int(track.get("length_ms") or 0)
            at = at + round(length * _FRAMES / 1000) if at is not None and length else None
    return [{"path": plan.get("path"), "disc_number": track["disc_number"], "track_number": track["track_number"],
             "title": track["title"], "artist": track["artist"], "length_ms": int(track.get("length_ms") or 0),
             "start": start, "best_guess": guess}
            for track, start, guess in zip(tracks, starts, guesses)]


def valid_starts(starts: object, count: int) -> bool:
    """Whether ``starts`` are a start in CUE frames for each of ``count`` songs: from 0, rising (0467 checks the
    first; this checks the order, which SQL does not express simply)."""
    return (isinstance(starts, (list, tuple)) and len(starts) == count > 0 and starts[0] == 0
            and all(isinstance(start, int) for start in starts)
            and all(earlier < later for earlier, later in zip(starts, starts[1:])))


@dataclass(frozen=True)
class SongStarts:
    """Each song's start in CUE frames (empty when none fits) and, per song, whether it is a best guess: a cut where
    no gap was found. ``refusal`` is HIDDEN_TRACK or NOT_MEASURED when that is why there are none."""

    starts: list[int]
    best_guess: list[bool]
    refusal: str | None = None


def song_starts(plan: Mapping[str, object], tracks: list[Mapping[str, object]], *,
                sheet: Callable[[], list[int] | None], levels: Callable[[], object | None]) -> SongStarts:
    """Where the album's songs start, for its CUE sheet, its split and its Split dialog alike, the first that fits:
    the starts its approval kept (as its dialog showed them); those of the sheet the app wrote; the INDEX 01 starts
    of a sheet already beside the file (``sheet``), the audio before the first song joining it (``first_song_starts``);
    the release's songs fitted to the file's measured loudness (``levels``, one_file_gaps.find_cuts), whose cuts where
    no gap was found are best guesses. ``levels`` is asked at most once."""
    from music_app.services.one_file_gaps import find_cuts

    count = len(tracks)
    kept = (plan.get("approved") or {}).get("approved_starts")
    if kept is not None and valid_starts(list(kept), count):
        return SongStarts(list(kept), [False] * count)
    written = list((plan.get("written") or {}).get("tracks") or [])
    if len(written) == count and valid_starts([track.get("start") for track in written], count):
        return SongStarts([int(track["start"]) for track in written], [bool(track.get("best_guess")) for track in written])
    measured: list[object] = []

    def measured_once():
        if not measured:
            measured.append(levels())
        return measured[0]

    found = sheet()
    if found is not None and len(found) == count:
        joined = first_song_starts(found, measured_once)
        if joined == HIDDEN_TRACK:
            return SongStarts([], [], HIDDEN_TRACK)
        if not isinstance(joined, str) and valid_starts(joined, count):
            return SongStarts(joined, [False] * count)
    if (fitted := measured_once()) is None:
        return SongStarts([], [], NOT_MEASURED)
    cuts = find_cuts(fitted, [int(track.get("length_ms") or 0) for track in tracks])
    starts = [cut.start_frame for cut in cuts.cuts]
    if not cuts.fits or not valid_starts(starts, count):
        return SongStarts([], [])
    return SongStarts(starts, [cut.uncertain for cut in cuts.cuts])


# Audio this short before the first song's INDEX 01 is no song of its own (CUE frames: 2 s).
_LEAD_IN_FRAMES = 2 * _FRAMES


HIDDEN_TRACK = "hidden_track"
NOT_MEASURED = "not_measured"


def first_song_starts(starts: list[int], levels: Callable[[], object | None]) -> list[int] | str:
    """The songs' starts for a split, with the audio before the first one's INDEX 01 given to the first song (start 0)
    when it is shorter than 2 s or silent, so they start from 0 as ``valid_starts`` requires; HIDDEN_TRACK when it
    holds music no song plays, NOT_MEASURED when the file cannot be measured. ``levels`` gives the file's measured
    loudness (``one_file_gaps.Levels``), asked only for a longer lead-in. Starts from 0 are as they are. Sheet starts
    pass through here before anything checks or keeps them."""
    from music_app.services.one_file_gaps import sounds_before

    if not starts or starts[0] == 0:
        return list(starts)
    if starts[0] < _LEAD_IN_FRAMES:
        return [0, *starts[1:]]
    measured = levels()
    if measured is None:
        return NOT_MEASURED
    return HIDDEN_TRACK if sounds_before(measured, starts[0]) else [0, *starts[1:]]


def _quoted(value: object) -> str:
    # A CUE value is one quoted line: quotes and line breaks cannot be held, so they become plain characters.
    return '"' + " ".join(str(value or "").replace('"', "'").split()) + '"'


def _timestamp(frame: int) -> str:
    minutes, remainder = divmod(int(frame), 60 * _FRAMES)
    seconds, frames = divmod(remainder, _FRAMES)
    return f"{minutes:02d}:{seconds:02d}:{frames:02d}"


def render_release_cue(*, audio_name: str, album_title: str, album_artist: str,
                       tracks: list[Mapping[str, object]], starts: list[int]) -> bytes:
    """A CUE sheet playing ``audio_name`` as the release's tracks: UTF-8 with a BOM and CRLF lines, as players read
    it. Refused (ValueError) unless it parses back with no problem as exactly these tracks."""
    file_type = "MP3" if extension(audio_name) == ".mp3" else "WAVE"
    lines = [f"PERFORMER {_quoted(album_artist)}", f"TITLE {_quoted(album_title)}",
             f"FILE {_quoted(audio_name)} {file_type}"]
    for number, (track, start) in enumerate(zip(tracks, starts), start=1):
        lines.append(f"  TRACK {number:02d} AUDIO")
        lines.append(f"    TITLE {_quoted(track['title'])}")
        lines.append(f"    PERFORMER {_quoted(track.get('artist') or album_artist)}")
        lines.append(f"    INDEX 01 {_timestamp(start)}")
    text = "\r\n".join(lines) + "\r\n"
    program = parse_cue_program(text, source_name=posixpath.splitext(audio_name)[0] + ".cue")
    if program.problems or len(program.tracks) != len(tracks):
        raise ValueError("The CUE sheet could not be written.")
    return b"\xef\xbb\xbf" + text.encode("utf-8")


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def cue_path_for(audio_path: str) -> str:
    """The CUE sheet beside the file, under its name."""
    stem, _extension = posixpath.splitext(str(audio_path).replace("\\", "/"))
    path = stem + ".cue"
    return path.replace("/", "\\") if "\\" in str(audio_path) else path


def part_names(tracks: list[Mapping[str, object]], suffix: str) -> list[str]:
    """Each part's file name, as Combine names a moved file ("07 - Title.mp3"; "2-07 - Title.mp3" on a multi-disc
    release), made safe for the file system. ``suffix`` is the parts' format (".mp3", ".flac"), whatever the split
    file is."""
    from music_app.services.album_folder_combine import combined_file_name

    multi_disc = len({int(track["disc_number"]) for track in tracks}) > 1
    return [combined_file_name({"path": f"part{suffix}", "title": track["title"],
                                "track_number": track["track_number"], "disc_number": track["disc_number"]},
                               (2, " - "), multi_disc=multi_disc) for track in tracks]
