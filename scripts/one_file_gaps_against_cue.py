"""Trial tool: how close the cuts found in a one-file album come to a good CUE sheet's own track starts.

Read only. For each album the sheet is set aside: the file is decoded once (one_file_gaps.measure_levels), its cuts
are found from the release's lengths alone, and each found start is compared with the sheet's INDEX 01 for the
same track. Track 1 always starts at 0 and is not counted. Differences are in CUE frames (1/75 s): positive when the
found cut is later than the sheet's.

Input: a JSON Lines file, one album per line: {"audio": <path>, "cue": <path>, "lengths_ms": [<release lengths>]}.
Output names no file: each album is its line number, with its plan's methods and its differences, then the summary
over every boundary (median, 95th percentile and worst of the absolute differences). A cut found in silence yet more
than 2 s from the sheet (a pause inside a song taken for the gap, never marked a guess) is counted apart, with how
far each was from the place its release length expected.

    python scripts/one_file_gaps_against_cue.py albums.jsonl
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from music_app.services.one_file_gaps import Cut  # noqa: E402


def boundary_differences(found: Sequence[int], reference: Sequence[int]) -> list[int]:
    """Each boundary's found start minus the sheet's (track 2 onwards); empty when the track counts differ."""
    if len(found) != len(reference):
        return []
    return [int(mine) - int(theirs) for mine, theirs in zip(found[1:], reference[1:])]


def summary(differences: Sequence[int]) -> dict[str, object]:
    """Median, 95th percentile (nearest rank) and worst of the absolute differences, in frames and seconds."""
    if not differences:
        return {"boundaries": 0}
    ordered = sorted(abs(value) for value in differences)
    middle = len(ordered) // 2
    median = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    p95 = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]
    worst = ordered[-1]
    return {"boundaries": len(ordered), "median_frames": median, "p95_frames": p95, "worst_frames": worst,
            "median_seconds": round(median / 75, 2), "p95_seconds": round(p95 / 75, 2),
            "worst_seconds": round(worst / 75, 2)}


FAR_FRAMES = 2 * 75


def far_silence_cuts(cuts: Sequence[Cut], differences: Sequence[int]) -> list[dict[str, int]]:
    """The cuts found in silence more than 2 s from the sheet: each boundary's difference from the sheet and its
    distance from its expected place, in frames."""
    return [{"boundary": number, "from_sheet": difference, "from_expected": cut.offset_frames}
            for number, (cut, difference) in enumerate(zip(cuts[1:], differences), start=2)
            if cut.method == "silence" and abs(difference) > FAR_FRAMES]


def sheet_starts(cue_path: Path) -> list[int]:
    from music_app.services.cue_program import decode_cue_text, parse_cue_program

    program = parse_cue_program(decode_cue_text(cue_path.read_bytes()), source_name=cue_path.name)
    return [int(track.start_frame or 0) for track in program.tracks if track.mode == "AUDIO"]


def main(argv: Sequence[str] | None = None) -> int:
    from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
    from music_app.services.one_file_gaps import find_cuts, measure_levels, starts

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("albums", type=Path, help="JSON Lines: audio, cue, lengths_ms per album")
    arguments = parser.parse_args(argv)
    ffmpeg = resolve_ffmpeg_executable()
    if not ffmpeg:
        print("FFmpeg is not available.", file=sys.stderr)
        return 2
    every: list[int] = []
    far: list[dict[str, int]] = []
    # The sheet is written without anyone looking at the cuts first, so the albums with any uncertain cut count.
    uncertain_albums = fitted = 0
    lines = arguments.albums.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate((line for line in lines if line.strip()), start=1):
        album = json.loads(line)
        try:
            reference = sheet_starts(Path(album["cue"]))
            plan = find_cuts(measure_levels(Path(album["audio"]), ffmpeg_executable=ffmpeg), album["lengths_ms"])
        except (OSError, RuntimeError, ValueError) as error:
            print(f"album {number}: not measured ({type(error).__name__})", flush=True)
            continue
        if not plan.fits:
            print(f"album {number}: does not fit", flush=True)
            continue
        fitted += 1
        uncertain = sum(cut.uncertain for cut in plan.cuts[1:])
        uncertain_albums += bool(uncertain)
        differences = boundary_differences(starts(plan), reference)
        if not differences and len(reference) > 1:
            print(f"album {number}: {len(reference)} sheet tracks, {len(plan.cuts)} release tracks", flush=True)
            continue
        every.extend(differences)
        far.extend(far_cuts := far_silence_cuts(plan.cuts, differences))
        methods = ",".join(cut.method for cut in plan.cuts[1:])
        print(f"album {number}: methods {methods}; uncertain {uncertain}; differences {differences}; {json.dumps(summary(differences))}"
              + (f"; silence cuts over 2 s from the sheet: {json.dumps(far_cuts)}" if far_cuts else ""), flush=True)
    print(f"all: {json.dumps(summary(every))}")
    print(f"silence cuts over 2 s from the sheet: {len(far)}; from their expected place (frames): "
          f"{[cut['from_expected'] for cut in far]}")
    print(f"albums with at least one uncertain cut: {uncertain_albums} of {fitted} that fit")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
