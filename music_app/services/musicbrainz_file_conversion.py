"""An album whose songs are separate files in a rare lossless format (WavPack, Monkey's Audio, TTA, a DSD Stream
File): one Edits Queue row (kind 'files_convert') suggests converting them, file by file, to the library's "Convert
rare lossless formats to" choice. It waits for approval from its own dialog, never with Approve all.

An album held as one file, or as several long files, is not listed here: its split row (musicbrainz_one_file)
converts while it cuts. A disc image (".iso.wv") and a CD image (".mdf") are never single songs.

Nothing here touches a file: this builds the row and the new file names.
"""
from __future__ import annotations

import posixpath
from collections.abc import Mapping

CONVERT_KIND = "files_convert"
CONVERT_FIELD = "convert"
# The file step kind of a file-by-file conversion.
CONVERT_STEP = "convert"
# The formats converted file by file, by the end of the file name, each with the name its row and dialog show.
CONVERT_FORMATS = {".wv": "WavPack", ".ape": "Monkey's Audio", ".tta": "TTA", ".dsf": "DSD"}
_IMAGE_ENDINGS = (".iso.wv",)


def format_name(file_name: object) -> str | None:
    """The shown name of a file's rare lossless format, or None for a file that is not converted."""
    name = str(file_name or "").casefold()
    if name.endswith(_IMAGE_ENDINGS):
        return None
    return CONVERT_FORMATS.get(posixpath.splitext(name)[1])


def shown_formats(names: list[str]) -> str:
    """The formats of an album's files to convert, as one phrase: "WavPack", "TTA and WavPack"."""
    found = sorted(set(names))
    return found[0] if len(found) == 1 else f"{', '.join(found[:-1])} and {found[-1]}"


# The one switch for the conversion suggestion: while False no album gets its row, so nothing of the conversion
# (its row, its dialog, its approval, its step) can be reached. Set to True once the conversion is proven live.
CONVERT_ROWS_SHOWN = False


def conversion_rows(album: Mapping[str, object], *, source: str,
                    exceptions: Mapping[tuple, str]) -> list[dict[str, object]]:
    """The album's conversion row: its current value the formats of its files to convert, its proposed value how
    many there are. None for an album held as one file or as several long files (its split converts), for a song a
    CUE sheet plays, and for a row the user removed from the queue."""
    if not CONVERT_ROWS_SHOWN or album.get("one_file") or album.get("several_files"):
        return []
    formats = [name for track in album.get("tracks") or ()
               if not track.get("cue") and (name := format_name(track.get("file_name")))]
    if not formats:
        return []
    change = (CONVERT_FIELD, 0, 0, shown_formats(formats), str(len(formats)))
    if change in exceptions:
        return []
    return [{"field": CONVERT_FIELD, "disc_number": 0, "track_number": 0, "current_value": change[3],
             "proposed_value": change[4], "kind": CONVERT_KIND, "source": source, "extra": False, "mode": "review"}]


def new_file_name(file_name: str, made: str) -> str:
    """The converted file's name: the file's own, in the new format ("07 - Title.wv" becomes "07 - Title.flac")."""
    return f"{posixpath.splitext(str(file_name))[0]}.{made}"
