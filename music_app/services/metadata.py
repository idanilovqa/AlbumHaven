from __future__ import annotations
from collections.abc import Iterator, Mapping, Set as AbstractSet
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
import os
from typing import TYPE_CHECKING
import re
import time
try:
    from mutagen import File as MutagenFile, MutagenError
except ImportError:
    MutagenFile = None
try:
    from mutagen.id3 import ID3, TXXX, Encoding
except ImportError:
    ID3 = TXXX = Encoding = None
try:
    from mutagen.easyid3 import EasyID3
except ImportError:
    EasyID3 = None
from music_app.services.edit_tag_timings import file_write_step
from music_app.services.utils import (
    safe_int, clamp_rating_10, misread_utf8_reading, repair_display_text, title_case_tag_value,
)
from music_app.services.file_write_access import clear_read_only_flag
from music_app.services.storage_devices import file_identity
from music_app.services.artist_credits import track_artist_credit_members
from music_app.services.music_identity_matching import same_artist_credit_spelling

if TYPE_CHECKING:
    from music_app.services.cue_program import CueProgram


def preload_tag_formats() -> None:
    """Import the format modules mutagen.File loads on its first call, its easy and plain variants alike.

    The start-up warm-up runs this so the first tag save or file read after a start does not pay for it."""
    if MutagenFile is None:
        return
    from io import BytesIO

    for easy in (True, False):
        MutagenFile(BytesIO(b""), easy=easy)


NON_ALBUM_EXCEPTION_VALUES = {
    "interview": "Interview",
    "non-album rarity": "Non-album rarity",
    "non album rarity": "Non-album rarity",
    "custom collection": "Custom Collection",
}
NON_ALBUM_EXCEPTION_TAG_NAMES = [
    "albumhavenexception",
    "album haven exception",
    "album_haven_exception",
]
FILE_METADATA_SCHEMA_VERSION = 9
# What each reader version changed in a file entry. A version that only adds
# or re-derives the listed fields names them, and an unchanged file stored by an
# older reader takes just those fields from its fresh read; "fields": None means
# the version changed derivations broadly and the fresh read replaces the
# entry. A version computable from stored values says requires_file_read False
# and gives "derive" (entry -> changed fields), so unchanged files upgrade
# without being opened. A version whose new fields only the file holds, and
# whose absence every reader treats as "not read yet", says "filled_on_read":
# an unchanged entry becomes current without them, so its derivations still
# apply without a read, and the next read of that file fills them. Versions
# 3-6 changed album, edition, disc, artist and compilation derivations and are
# full re-reads.
FILE_METADATA_SCHEMA_CHANGES: dict[int, dict[str, object]] = {
    3: {"fields": None, "requires_file_read": True},
    4: {"fields": None, "requires_file_read": True},
    5: {"fields": None, "requires_file_read": True},
    6: {"fields": None, "requires_file_read": True},
    # Unreadable "??" credits fall back to the album artist; UTF-8 bytes in
    # Latin-1 frames are decoded. Both derive from the stored text.
    7: {
        "fields": ("album_artist", "artist", "artists", "text_corrections"),
        "requires_file_read": False,
        "derive": lambda entry: derive_readable_artist_credits(entry),
    },
    # Embedded CUE text exists only in the media tags.
    8: {"fields": ("embedded_cue",), "requires_file_read": False, "filled_on_read": True},
    # Technical audio properties come from Mutagen's already-open scan object.
    9: {
        "fields": ("codec", "bitrate", "sample_rate", "bit_depth"),
        "requires_file_read": False,
        "filled_on_read": True,
    },
}
FIELDS_FILLED_ON_READ = tuple(
    field
    for change in FILE_METADATA_SCHEMA_CHANGES.values()
    if change.get("filled_on_read")
    for field in change["fields"]
)
_OLDEST_UPGRADABLE_SCHEMA_VERSION = 2

if EasyID3 is not None:
    EasyID3.RegisterTXXXKey("albumrating", "Album Rating")
    EasyID3.RegisterTXXXKey("albumedition", "Album Edition")
# Tags a save can write that the inventory never reads: Edit Tags takes their old values from the file itself.
FILE_ONLY_TAG_FIELDS = frozenset({"composer", "lyricist", "musicbrainz_recording_id", "musicbrainz_work_id"})
# The formats these tags are proven to be written to and read back from: no other file is proposed them.
FILE_ONLY_TAG_SUFFIXES = frozenset({".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wv"})
_FULL_TAG_TEXT_ALIASES = {
    "talb": "album",
    "tpe2": "albumartist",
    "tpe1": "artist",
    "tit2": "title",
    "tcon": "genre",
    "tdrc": "date",
    "tdor": "originaldate",
    "trck": "tracknumber",
    "tpos": "discnumber",
    "tit3": "subtitle",
    "tsst": "discsubtitle",
    "tso2": "albumartistsort",
    "\xa9alb": "album",
    "aart": "albumartist",
    "\xa9art": "artist",
    "\xa9nam": "title",
    "\xa9gen": "genre",
    "\xa9day": "date",
    "soaa": "albumartistsort",
}
_FULL_TAG_PAIR_ALIASES = {
    "trkn": "tracknumber",
    "disk": "discnumber",
}


def file_metadata_schema_is_current(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    value = entry.get("metadata_schema_version")
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value == FILE_METADATA_SCHEMA_VERSION
        and "release_date" in entry
        and "compilation_tag" in entry
    )


def _upgradable_schema_changes(entry: object) -> list[dict[str, object]] | None:
    version = entry.get("metadata_schema_version") if isinstance(entry, dict) else None
    if not isinstance(version, int) or isinstance(version, bool):
        return None
    # A current-version entry that is still not current lacks keys the reader
    # writes; only a fresh read can supply them.
    if version < _OLDEST_UPGRADABLE_SCHEMA_VERSION or version >= FILE_METADATA_SCHEMA_VERSION:
        return None
    changes = [FILE_METADATA_SCHEMA_CHANGES[step] for step in range(version + 1, FILE_METADATA_SCHEMA_VERSION + 1)]
    return None if any(change["fields"] is None for change in changes) else changes


def schema_upgrade_requires_file_read(entry: object) -> bool:
    """Whether an unchanged file's stored entry needs its tags read to become current."""
    if file_metadata_schema_is_current(entry):
        return False
    changes = _upgradable_schema_changes(entry)
    return changes is None or any(change["requires_file_read"] for change in changes)


def upgrade_stored_file_entry(entry: dict[str, object], fresh: dict[str, object] | None = None) -> dict[str, object]:
    """Bring an unchanged file's older entry to the current reader version.

    Only fields a newer version introduced are taken from ``fresh`` (a current
    read of the same unchanged file); without a usable stored version the
    fresh read replaces the entry. Without ``fresh``, fields filled on read
    stay absent ("not read yet").
    """
    if file_metadata_schema_is_current(entry):
        return dict(entry)
    changes = _upgradable_schema_changes(entry)
    if changes is None:
        if fresh is None:
            raise ValueError("A stored entry without a known reader version needs a fresh read.")
        return dict(fresh)
    upgraded = dict(entry)
    for change in changes:
        if "derive" in change:
            upgraded.update(change["derive"](upgraded))
        elif fresh is not None:
            upgraded.update({field: fresh.get(field) for field in change["fields"]})
        elif change["requires_file_read"]:
            raise ValueError("This reader version needs a fresh read of the file.")
    upgraded["metadata_schema_version"] = FILE_METADATA_SCHEMA_VERSION
    return upgraded


def stored_upgrade_changed_tags(stored: dict[str, object], upgraded: dict[str, object]) -> bool:
    """Whether a file-free upgrade changed what the entry says, not only its reader version (an absent key reads
    as None, as every reader treats it)."""
    return any(
        upgraded.get(key) != stored.get(key)
        for key in set(stored) | set(upgraded)
        if key != "metadata_schema_version"
    )


def repair_stored_entry_without_read(entry: object) -> dict[str, object] | None:
    """The stored entry upgraded without opening its file when that changes its tags (a "??" credit falls back to
    the album artist), else None: a current entry, one that needs a read, or a version-only upgrade."""
    if not isinstance(entry, dict) or schema_upgrade_requires_file_read(entry) or file_metadata_schema_is_current(entry):
        return None
    upgraded = upgrade_stored_file_entry(entry)
    return upgraded if stored_upgrade_changed_tags(entry, upgraded) else None


def normalize_exception_value(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return NON_ALBUM_EXCEPTION_VALUES.get(text.casefold(), text)


def normalize_custom_collection_name(value: object) -> str:
    return str(value or "").strip()

def _decode_ape_text(value: bytes) -> str:
    for encoding in ("utf-8", "latin-1"):
        try:
            return value.decode(encoding, errors="replace").replace("\x00", "; ").strip()
        except Exception:
            continue
    return ""


def read_apev2_tags(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            return _read_apev2_tags_from(handle)
    except Exception:
        return {}


def _read_apev2_tags_from(handle) -> dict[str, object]:
    """The APEv2 tags of an open file; ``handle`` is the caller's and stays open."""
    try:
        handle.seek(0, 2)
        file_size = handle.tell()
        # An APEv2 footer ends the file or precedes the 128-byte ID3v1 tag.
        # Probe those 160 bytes before reading the 64 KB tag window: a
        # scan does this for every file and most files have no APE tag.
        probe_size = min(file_size, 160)
        handle.seek(file_size - probe_size)
        if b"APETAGEX" not in handle.read(probe_size):
            return {}
        read_size = min(file_size, 65536)
        handle.seek(file_size - read_size)
        tail = handle.read(read_size)

        footer_index = tail.rfind(b"APETAGEX")
        if footer_index < 0 or footer_index + 32 > len(tail):
            return {}

        footer = tail[footer_index:footer_index + 32]
        tag_size = int.from_bytes(footer[12:16], "little", signed=False)
        item_count = int.from_bytes(footer[16:20], "little", signed=False)
        if tag_size < 32 or item_count <= 0:
            return {}

        tag_start = footer_index - tag_size + 32
        if tag_start < 0:
            return {}

        tags: dict[str, object] = {}
        position = tag_start
        for _ in range(item_count):
            if position + 8 > footer_index:
                break
            value_size = int.from_bytes(tail[position:position + 4], "little", signed=False)
            position += 8

            key_start = position
            while position < footer_index and tail[position] != 0:
                position += 1
            if position >= footer_index:
                break
            key = tail[key_start:position].decode("ascii", errors="ignore").strip().lower()
            position += 1

            if not key or position + value_size > len(tail):
                break
            value = _decode_ape_text(tail[position:position + value_size])
            position += value_size
            if value:
                tags[key] = value
        return tags
    except Exception:
        return {}


def _full_tag_aliases(tags: dict[str, object]) -> dict[str, object]:
    aliases: dict[str, object] = {}
    for source_key, target_key in _FULL_TAG_TEXT_ALIASES.items():
        value = tags.get(source_key)
        if value is not None:
            aliases[target_key] = value
    for source_key, target_key in _FULL_TAG_PAIR_ALIASES.items():
        value = tags.get(source_key)
        values = value if isinstance(value, list) else [value]
        normalized_values: list[str] = []
        for item in values:
            if not isinstance(item, tuple) or not item:
                continue
            number = safe_int(item[0])
            total = safe_int(item[1]) if len(item) > 1 else None
            if number is None:
                continue
            normalized_values.append(f"{number}/{total}" if total else str(number))
        if normalized_values:
            aliases[target_key] = normalized_values
    return aliases


# A codec's name by the first of mutagen's mime types for the file that names one; any other is its extension.
_CODEC_NAMES = {
    "audio/mpeg": "MP3",
    "audio/mp3": "MP3",
    "audio/flac": "FLAC",
    "audio/x-wavpack": "WavPack",
    "audio/x-tta": "TTA",
    "audio/ape": "APE",
    "audio/ogg; codecs=opus": "Opus",
    "audio/dsf": "DSD",
}
_AVERAGE_BITRATE_CODECS = frozenset({"WavPack", "TTA", "APE", "Opus"})


# Why no audio was found in a file that opened and holds bytes (``audio_read_problem`` of its entry). Tag keys are
# lower case, so no tag can carry this one.
_READ_PROBLEM = "AUDIO_READ_PROBLEM"
# Whose errors are about a tag, met before the audio was looked at. By module: an APE stream's own error is a
# subclass of its tag's.
_TAG_ERROR_MODULES = ("mutagen.apev2", "mutagen.id3")


# The watcher's pause between the two looks that must agree before it reads a file.
_SETTLED_AFTER_SECONDS = 0.1


def _audio_read_problem(handle, opened: os.stat_result, error: Exception | None) -> dict[str, object] | None:
    """What a failed read says about the file; None when it says nothing: an empty file, a tag no reader
    understands before audio nobody looked at, a drive or share that went away during the read, or a file still
    being written, whose size or time has moved since ``opened`` (its next change has it read again)."""
    if error is not None:
        cause: BaseException | None = error
        while cause is not None:
            if isinstance(cause, OSError) or any(isinstance(item, OSError) for item in cause.args):
                return None
            cause = cause.__cause__ or cause.__context__
        if not isinstance(error, MutagenError) or type(error).__module__.startswith(_TAG_ERROR_MODULES):
            return None
    try:
        # The drive still answers: a read that failed with it proves nothing.
        if opened.st_size == 0:
            return None
        handle.seek(0)
        if not handle.read(1):
            return None
        # Asked of the open file, after the pause a writer needs to show itself: the entry's reader looks at the
        # path before the read, and a second look at the path is one more than a scan or the watcher may take.
        time.sleep(_SETTLED_AFTER_SECONDS)
        settled = os.fstat(handle.fileno())
    except (OSError, ValueError):
        return None
    if (opened.st_size, opened.st_mtime_ns) != (settled.st_size, settled.st_mtime_ns):
        return None
    return {"cause": type(error).__name__ if error is not None else "UnknownFormat"}


def read_tags(path: Path) -> dict[str, object]:
    if path.suffix.casefold() == ".mdf":
        return _cd_image_tags(path)
    if MutagenFile is None:
        return read_apev2_tags(path)
    from music_app.services.art_free_tag_reader import art_free_view

    # One open per file: the art-free view, mutagen and the APE probe all read this handle (each seeks
    # first), and only this function closes it.
    try:
        handle = open(path, "rb")
    except OSError:
        handle = None
    view = None
    opened = None
    read_problem = None
    try:
        data: dict[str, object] = {}
        if handle is None:
            source = path  # mutagen reports the unreadable file as it always has
        else:
            opened = os.fstat(handle.fileno())
            view = art_free_view(handle, path)
            if view is None:
                handle.seek(0)
            source = view if view is not None else handle
        audio_full = MutagenFile(source)
        if audio_full is None and opened is not None:
            read_problem = _audio_read_problem(handle, opened, None)
        if audio_full is not None and getattr(audio_full, "tags", None):
            for key, value in audio_full.tags.items():
                data[str(key).lower()] = value
            for key, value in _full_tag_aliases(data).items():
                data.setdefault(key, value)
        info = getattr(audio_full, "info", None)
        if info and getattr(info, "length", None):
            data["duration_seconds"] = int(info.length)
        if info:
            data["codec"] = next(
                (_CODEC_NAMES[mime] for mime in getattr(audio_full, "mime", ()) or () if mime in _CODEC_NAMES),
                path.suffix.lstrip(".").upper() or None)
            data["bitrate"] = getattr(info, "bitrate", None)
            if data["codec"] in _AVERAGE_BITRATE_CODECS and info.length:
                # Mutagen reads no bitrate for these; theirs is the file's average.
                data["bitrate"] = round(path.stat().st_size * 8 / info.length)
            data["sample_rate"] = getattr(info, "sample_rate", None)
            data["bit_depth"] = getattr(info, "bits_per_sample", None)
        if data.get("duration_seconds") == 0 and opened is not None:
            # Under a second of sound: stored as length 0, which the Edits Queue lists as a broken file too.
            read_problem = _audio_read_problem(handle, opened, None)
            if read_problem is not None:
                read_problem["cause"] = "UnderOneSecond"
        for key, value in _apev2_tags(handle, path).items():
            data.setdefault(key, value)
    except Exception as error:
        data = _apev2_tags(handle, path)
        if opened is not None:
            read_problem = _audio_read_problem(handle, opened, error)
    finally:
        if view is not None:
            view.close()  # non-owning: the handle stays open until the line below
        if handle is not None:
            handle.close()
    if "duration_seconds" not in data and path.suffix.casefold() == ".wv":
        data.update(_wavpack_stream(path))
    if read_problem is not None and not data.get("duration_seconds"):
        data[_READ_PROBLEM] = {**read_problem, "tags_read": bool(data)}
    return data


def audio_read_problem_of(path: Path) -> dict[str, object] | None:
    """Why no audio can be read from a file, as a scan records it; None when there is nothing to say. Raises
    ``OSError`` when the file cannot be reached, before or after the read."""
    with path.open("rb") as handle:
        handle.read(1)
    problem = read_tags(path).get(_READ_PROBLEM)
    path.stat()
    return problem


def _wavpack_stream(path: Path) -> dict[str, object]:
    """The duration and codec of a WavPack file mutagen gave no length (its stream inside a disc image)."""
    from music_app.services.playback_own_lossless import wavpack_length_seconds

    length = wavpack_length_seconds(path)
    return {"duration_seconds": int(length), "codec": "WavPack"} if length else {}


def _apev2_tags(handle, path: Path) -> dict[str, object]:
    return _read_apev2_tags_from(handle) if handle is not None else read_apev2_tags(path)

_LOST_CHARACTER_ARTIST = re.compile(r"^[\s?/&,;.\-]*\?[\s?/&,;.\-]*$")


def _has_lost_characters(text: str) -> bool:
    """Whether the credit, or one of its NUL-separated values, is only "?"."""
    return any(_LOST_CHARACTER_ARTIST.match(part) for part in text.split("; "))


def repair_artist_text(value: object) -> str | None:
    """An artist credit as the user meant it, or None when it is unreadable.

    Two tagging accidents are common. A tool that wrote non-Latin text into a
    Latin-1 ID3 frame replaced every character with "?" ("天門" became "??");
    nothing of the name survives, so the credit is unreadable and callers fall
    back to the album artist. A tool that wrote UTF-8 bytes into a frame
    declared Latin-1 left them intact ("Ã©" for "é"); re-reading those bytes as
    UTF-8 recovers the name. Genuine Latin-1 text ("Björk") is not valid UTF-8
    once encoded, so it is left as it is. Values a tag separated with NUL
    arrive joined with "; " (_tag_text); an unreadable one among them is
    dropped ("??; 天門" is "天門").
    """
    text = "; ".join(
        part for part in str(value or "").split("; ") if not _LOST_CHARACTER_ARTIST.match(part)
    ).strip()
    if not text:
        return None
    if all(ord(character) < 0x100 for character in text):
        return (misread_utf8_reading(text) or text).strip() or None
    return text


TEXT_CORRECTION_LOST_CHARACTERS = "lost_characters"
TEXT_CORRECTION_DECODED = "decoded"
TRACK_ARTIST_UNREADABLE_REASON = "Track artist unreadable — using album artist"


def text_correction_reason(field: str, kind: object) -> str:
    """The Problematic Files reason for one display correction."""
    if kind != TEXT_CORRECTION_LOST_CHARACTERS:
        return "Encoding problem"
    return TRACK_ARTIST_UNREADABLE_REASON if field == "artist" else "Undecoded characters"


def derive_readable_artist_credits(entry: dict[str, object]) -> dict[str, object]:
    raw_album_artist = str(entry.get("album_artist") or "").strip()
    stored = entry.get("artists")
    raw_credits = [str(artist or "").strip() for artist in (stored if isinstance(stored, list) else [entry.get("artist")])]
    raw_credits = [artist for artist in raw_credits if artist]
    repaired_credits = [repair_artist_text(artist) for artist in raw_credits]
    credits = [artist for artist in repaired_credits if artist]
    track_artist = " & ".join(credits) if credits else None
    album_artist = repair_artist_text(raw_album_artist) or track_artist or "Unknown Artist"
    track_artist = track_artist or album_artist
    # Each tag value is split by the rule a tag edit applies to the edited text, with the same owner
    # (the entry's album_artist), so a scan and an edit credit one file alike (owner, 2026-12-15).
    members: list[str] = []
    for credit in credits:
        for member in track_artist_credit_members(credit, album_artist):
            if not any(same_artist_credit_spelling(member, existing) for existing in members):
                members.append(member)
    derived = {"album_artist": album_artist, "artist": track_artist, "artists": members or [track_artist]}
    # What the tags say versus what the app shows, kept so the correction can
    # be listed in Problematic Files and, when the library asks, written back.
    # A placeholder is absence, never a correction to write into tags.
    corrections = {}
    raw_track_artist = " & ".join(raw_credits)
    if raw_track_artist and raw_track_artist != track_artist != "Unknown Artist":
        corrections["artist"] = {
            "original": raw_track_artist, "corrected": track_artist,
            "kind": TEXT_CORRECTION_LOST_CHARACTERS if any(map(_has_lost_characters, raw_credits)) else TEXT_CORRECTION_DECODED,
        }
    if raw_album_artist and raw_album_artist != album_artist != "Unknown Artist":
        corrections["album_artist"] = {
            "original": raw_album_artist, "corrected": album_artist,
            "kind": TEXT_CORRECTION_LOST_CHARACTERS if _has_lost_characters(raw_album_artist) else TEXT_CORRECTION_DECODED,
        }
    # Always present: stored entries merge, so only an explicit null clears it.
    derived["text_corrections"] = corrections or None
    return derived


def entry_with_original_tag_text(entry: dict[str, object]) -> dict[str, object]:
    """The entry as its tags read before any display correction."""
    corrections = entry.get("text_corrections")
    if not isinstance(corrections, dict):
        return entry
    return {**entry, **{
        field: correction["original"] for field, correction in corrections.items()
        if isinstance(correction, dict) and correction.get("original")
    }}


def _tag_text(item: object) -> str:
    """One tag value as stripped text, without NUL.

    Postgres text and JSON cannot store NUL; as in APEv2 values, an inner NUL
    separates values.
    """
    text = item.decode("utf-8", errors="ignore") if isinstance(item, bytes) else str(item)
    return "; ".join(part.strip() for part in text.split("\x00") if part.strip())


def first_tag(tags: dict[str, object], keys: list[str]) -> str | None:
    for key in keys:
        value = tags.get(key)
        if isinstance(value, list) and value:
            return _tag_text(value[0])
        if isinstance(value, (bytes, str)):
            return _tag_text(value)
        text_values = getattr(value, "text", None)
        if isinstance(text_values, (list, tuple)):
            for item in text_values:
                text = _tag_text(item)
                if text:
                    return text
            continue
        if text_values is not None:
            text = _tag_text(text_values)
            if text:
                return text
        if value is not None and not isinstance(value, (dict, tuple)):
            text = _tag_text(value)
            if text:
                return text
    return None


def artist_tag_values(tags: dict[str, object], keys: list[str]) -> list[str]:
    for key in keys:
        value = tags.get(key)
        values = value if isinstance(value, (list, tuple)) else getattr(value, "text", None)
        if not isinstance(values, (list, tuple)):
            text = first_tag(tags, [key])
            if text:
                return [text]
            continue
        artists: list[str] = []
        for item in values:
            text = _tag_text(item)
            if text and text not in artists:
                artists.append(text)
        if artists:
            return artists
    return []


def first_custom_tag(tags: dict[str, object], logical_names: list[str]) -> str | None:
    wanted = {name.strip().lower() for name in logical_names if str(name).strip()}
    for key, value in tags.items():
        raw_key = str(key).strip().lower()
        normalized = raw_key.replace('_', ' ').replace('-', ' ').strip()
        candidates = {raw_key, normalized}
        if ':' in raw_key:
            prefix, suffix = raw_key.split(':', 1)
            candidates.add(suffix.strip())
            candidates.add(suffix.replace('_', ' ').replace('-', ' ').strip())
        if not (candidates & wanted):
            continue

        if isinstance(value, list) and value:
            item = value[0]
        else:
            item = value
        return _tag_text(item) or None
    return None

def extract_year(tags: dict[str, object]) -> int | None:
    for key in ["date", "year", "originaldate", "tdrc", "tyer", "tdor", "tory"]:
        raw = first_tag(tags, [key])
        if raw:
            digits = "".join(ch for ch in raw if ch.isdigit() or ch == "-")
            year_text = digits[:4]
            if year_text.isdigit():
                return int(year_text)
    return None


def extract_release_date(tags: dict[str, object]) -> str | None:
    for key in ["date", "originaldate", "tdrc", "tdor", "year", "tyer", "tory"]:
        raw = first_tag(tags, [key])
        if not raw:
            continue
        match = re.search(r"(\d{4})(?:[-/.](\d{1,2}))?(?:[-/.](\d{1,2}))?", raw)
        if not match:
            continue
        year = match.group(1)
        month = match.group(2)
        day = match.group(3)
        if month and day:
            return f"{year}-{month.zfill(2)}-{day.zfill(2)}"
        if month:
            return f"{year}-{month.zfill(2)}"
        return year
    return None

def _extract_digits_rating(raw: object) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        if not raw:
            return None
        raw = raw[0]
    if isinstance(raw, bool):
        return None
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8", errors="ignore")
        except Exception:
            raw = str(raw)
    text = str(raw).strip()
    fraction_match = re.fullmatch(r"(\d+)\s*/\s*10", text)
    labeled_match = re.fullmatch(r"rating\s*[:=]\s*(\d+)", text, flags=re.IGNORECASE)
    if fraction_match:
        value = int(fraction_match.group(1))
        return value if 1 <= value <= 10 else None
    if labeled_match:
        value = int(labeled_match.group(1))
        return value if 1 <= value <= 10 else None
    if not re.fullmatch(r"\d+", text):
        return None
    value = int(text)
    if 1 <= value <= 10:
        return value
    if 10 < value <= 100:
        value = round(value / 10)
    elif 100 < value <= 255:
        value = round(value / 25.5)
    else:
        return None
    return value if 1 <= value <= 10 else None

def _extract_from_popm(popm_value: object) -> int | None:
    if popm_value is None:
        return None
    items = popm_value if isinstance(popm_value, list) else [popm_value]
    for item in items:
        rating_attr = getattr(item, "rating", None)
        if rating_attr is not None:
            return clamp_rating_10(round(int(rating_attr) / 25.5))
        text = str(item)
        match = re.search(r"rating\s*=\s*(\d+)", text, flags=re.IGNORECASE)
        if match:
            return clamp_rating_10(round(int(match.group(1)) / 25.5))
        nums = [int(x) for x in re.findall(r"\d+", text)]
        plausible = [n for n in nums if 0 <= n <= 255]
        if plausible:
            return clamp_rating_10(round(max(plausible) / 25.5))
    return None

def extract_album_rating(tags: dict[str, object]) -> int | None:
    direct_candidates = [
        "album rating", "albumrating", "album_rating", "album rate", "rating",
        "wm/albumrating", "albumscore", "score", "rate", "rtng",
        "----:com.apple.itunes:album rating", "----:com.apple.itunes:albumrating",
        "txxx:album rating", "txxx:albumrating", "txxx:rating", "txxx:album_rating", "txxx:album rate",
    ]
    for key in direct_candidates:
        if key in tags:
            value = _extract_digits_rating(tags.get(key))
            if value is not None:
                return value
    for key, value in tags.items():
        normalized = str(key).strip().lower()
        if "album" in normalized and "rating" in normalized:
            extracted = _extract_digits_rating(value)
            if extracted is not None:
                return extracted
    for key in ["popm", "popm:"]:
        if key in tags:
            extracted = _extract_from_popm(tags.get(key))
            if extracted is not None:
                return extracted
    return None


def build_text_repairs_for_entry(entry: dict[str, object]) -> dict[str, str]:
    repairs: dict[str, str] = {}
    for field in ("album", "album_artist", "artist", "title"):
        raw_value = entry.get(field)
        if raw_value is None:
            continue
        raw_text = str(raw_value)
        repaired = repair_display_text(raw_text)
        if repaired and repaired != raw_text:
            repaired = title_case_tag_value(repaired)
            repairs[field] = repaired
    return repairs


@lru_cache(maxsize=1)
def _register_mp4_keys() -> None:
    """Before the first easy open, not at import: a start does not pay for mutagen's format modules."""
    from mutagen.easymp4 import EasyMP4Tags

    EasyMP4Tags.RegisterTextKey("composer", "\xa9wrt")
    EasyMP4Tags.RegisterFreeformKey("lyricist", "LYRICIST")
    EasyMP4Tags.RegisterFreeformKey("musicbrainz_workid", "MusicBrainz Work Id")


def name_m4a_edition() -> None:
    """Give an M4A's "Album Edition" the easy name an MP3's has. Called before a file is opened with easy names, not
    on import: the format modules load with the first file or the start-up warm-up (preload_tag_formats)."""
    from mutagen.easymp4 import EasyMP4Tags

    EasyMP4Tags.RegisterFreeformKey("albumedition", "Album Edition")


def _open_tag_file(path: Path, *, easy: bool):
    """The file's tags as Edit Tags writes them: mutagen's, its APEv2 tag under the same easy names, or a DSF
    file's ID3 chunk under them."""
    from music_app.services.apev2_tag_file import ApeTagFile, is_apev2_tagged
    from music_app.services.dsf_tag_file import DSF, EasyDsf

    if easy:
        _register_mp4_keys()
        name_m4a_edition()
    audio = MutagenFile(path, easy=easy)
    if is_apev2_tagged(audio):
        return ApeTagFile(path)
    return EasyDsf(audio) if easy and isinstance(audio, DSF) else audio


class TagVerificationError(RuntimeError):
    """The file was saved but does not hold a requested value (ID3 stores the year 200 as "0200")."""


def apply_text_repairs_to_file(path: Path, repairs: dict[str, str]) -> tuple[bool, list[str]]:
    # Ratings live only in the app (edit_tags_album_rating): no save, repair or retry writes a rating tag.
    if "album_rating" in (repairs or {}):
        raise ValueError("A rating is never written into a file; it is kept in the app.")
    if MutagenFile is None or not repairs:
        return False, []

    with file_write_step("open_tags"):
        audio = _open_tag_file(path, easy=True)
    if audio is None:
        return False, []

    if getattr(audio, "tags", None) is None:
        try:
            audio.add_tags()
        except Exception:
            pass

    tag_map = {
        "album": "album",
        "album_artist": "albumartist",
        "artist": "artist",
        "title": "title",
        "genre": "genre",
        "year": "date",
        "track_number": "tracknumber",
        "edition": "albumedition",
        "disc_subtitle": "discsubtitle",
        "album_type": "musicbrainz_albumtype",
        "label": "organization",
        "catalog_number": "catalognumber",
        "barcode": "barcode",
        "musicbrainz_release_id": "musicbrainz_albumid",
        "musicbrainz_release_group_id": "musicbrainz_releasegroupid",
        "composer": "composer",
        "lyricist": "lyricist",
        "musicbrainz_recording_id": "musicbrainz_trackid",
        "musicbrainz_work_id": "musicbrainz_workid",
    }

    changed_fields: list[str] = []
    requested_standard_fields: list[str] = []
    standard_fields_changed = False
    requested_disc_fields = [
        field for field in ("disc_number", "total_discs") if field in repairs
    ]
    if requested_disc_fields:
        existing_values = audio.get("discnumber", [])
        existing_disc, _, existing_total = (
            str(existing_values[0]).strip() if existing_values else ""
        ).partition("/")
        expected_disc = str(repairs.get("disc_number", existing_disc) or "").strip()
        expected_total = str(repairs.get("total_discs", existing_total) or "").strip()
        expected_value = (
            f"{expected_disc}/{expected_total}" if expected_total else expected_disc
        )
        if (str(existing_values[0]).strip() if existing_values else "") != expected_value:
            if expected_value:
                audio["discnumber"] = [expected_value]
            else:
                try:
                    del audio["discnumber"]
                except KeyError:
                    pass
            standard_fields_changed = True
        requested_standard_fields.extend(requested_disc_fields)
    for field, value in repairs.items():
        if field == "exception_type" or field in requested_disc_fields:
            continue
        tag_name = tag_map.get(field)
        if not tag_name:
            continue
        expected_value = str(value or "").strip()
        requested_standard_fields.append(field)
        try:
            existing = audio.get(tag_name, [])
            existing_value = str(existing[0]).strip() if existing else ""
            if existing_value == expected_value:
                continue
            if expected_value:
                audio[tag_name] = [expected_value]
            else:
                try:
                    del audio[tag_name]
                except KeyError:
                    pass
            standard_fields_changed = True
        except Exception as exc:
            raise RuntimeError(
                f"Could not assign {field} tag for {path}: {exc}"
            ) from exc

    if standard_fields_changed:
        try:
            with file_write_step("save"):
                clear_read_only_flag(path)
                audio.save()
        except Exception as exc:
            raise RuntimeError(f"Could not save tags for {path}: {exc}") from exc

    if requested_standard_fields:
        try:
            with file_write_step("read_back", file_unchanged=not standard_fields_changed):
                verified_audio = _open_tag_file(path, easy=True)
                if verified_audio is None:
                    raise RuntimeError("the file is no longer one with tags")
        except Exception as exc:
            raise RuntimeError(f"Could not reopen tags for {path}: {exc}") from exc
        mismatches: list[str] = []
        for field in requested_standard_fields:
            expected_value = str(repairs.get(field) or "").strip()
            try:
                if field in ("disc_number", "total_discs"):
                    actual = verified_audio.get("discnumber", [])
                    actual_disc, _, actual_total = (
                        str(actual[0]).strip() if actual else ""
                    ).partition("/")
                    actual_value = (
                        actual_disc if field == "disc_number" else actual_total
                    )
                else:
                    actual = verified_audio.get(tag_map[field], [])
                    actual_value = str(actual[0]).strip() if actual else ""
            except Exception as exc:
                raise RuntimeError(
                    f"Could not read back {field} tag for {path}: {exc}"
                ) from exc
            if actual_value != expected_value:
                mismatches.append(
                    f"{field} expected {expected_value!r}, got {actual_value!r}"
                )
        if mismatches:
            raise TagVerificationError(
                f"Tag verification failed for {path}: " + "; ".join(mismatches)
            )
        changed_fields.extend(requested_standard_fields)

    exception_value = normalize_exception_value(repairs.get("exception_type"))
    if "exception_type" in repairs:
        try:
            with file_write_step("open_tags", file_unchanged=not standard_fields_changed):
                audio_full = _open_tag_file(path, easy=False)
            if audio_full is not None:
                tags = getattr(audio_full, "tags", None)
                if tags is None and hasattr(audio_full, "add_tags"):
                    try:
                        audio_full.add_tags()
                        tags = getattr(audio_full, "tags", None)
                    except Exception:
                        tags = getattr(audio_full, "tags", None)
                exception_changed = False
                if tags is not None:
                    # Any ID3 tag (an MP3's, or the one a DSF or WAV file holds in a chunk) takes a TXXX frame.
                    if TXXX is not None and isinstance(tags, ID3):
                        existing = tags.getall("TXXX:AlbumHavenException") if hasattr(tags, "getall") else []
                        existing_value = ""
                        if existing:
                            existing_text = getattr(existing[0], "text", None) or []
                            existing_value = str(existing_text[0]).strip() if existing_text else ""
                        if existing_value != exception_value:
                            if hasattr(tags, "delall"):
                                tags.delall("TXXX:AlbumHavenException")
                            if exception_value:
                                tags.add(TXXX(encoding=Encoding.UTF8 if Encoding is not None else 3, desc="AlbumHavenException", text=[exception_value]))
                            exception_changed = True
                    else:
                        key_name = "ALBUMHAVENEXCEPTION"
                        current_values = audio_full.tags.get(key_name, []) if getattr(audio_full, "tags", None) is not None else []
                        current_value = str(current_values[0]).strip() if current_values else ""
                        if current_value != exception_value:
                            if exception_value:
                                audio_full.tags[key_name] = [exception_value]
                            else:
                                try:
                                    del audio_full.tags[key_name]
                                except Exception:
                                    pass
                            exception_changed = True
                if exception_changed:
                    with file_write_step("save", file_unchanged=not standard_fields_changed):
                        clear_read_only_flag(path)
                        audio_full.save()
                    changed_fields.append("exception_type")
        except Exception as exc:
            raise RuntimeError(
                f"Could not save exception_type tag for {path}: {exc}"
            ) from exc

    if not changed_fields:
        return False, []

    return True, changed_fields


def read_editable_tag_values(path: Path, fields: set[str]) -> dict[str, str]:
    """Read exact physical Edit Tags values without display fallbacks."""
    if MutagenFile is None:
        raise RuntimeError("Mutagen is required to read editable tags.")
    tag_map = {
        "album": "album",
        "album_artist": "albumartist",
        "artist": "artist",
        "title": "title",
        "genre": "genre",
        "year": "date",
        "track_number": "tracknumber",
        "edition": "albumedition",
        "album_rating": "albumrating",
        "disc_subtitle": "discsubtitle",
        "album_type": "musicbrainz_albumtype",
        "label": "organization",
        "catalog_number": "catalognumber",
        "barcode": "barcode",
        "musicbrainz_release_id": "musicbrainz_albumid",
        "musicbrainz_release_group_id": "musicbrainz_releasegroupid",
        "composer": "composer",
        "lyricist": "lyricist",
        "musicbrainz_recording_id": "musicbrainz_trackid",
        "musicbrainz_work_id": "musicbrainz_workid",
        "isrc": "isrc",
    }
    requested_fields = {str(field) for field in fields}
    unsupported = requested_fields.difference(tag_map).difference(
        {"disc_number", "total_discs"}
    )
    if unsupported:
        raise ValueError(
            "Unsupported editable physical fields: " + ", ".join(sorted(unsupported))
        )
    try:
        audio = _open_tag_file(path, easy=True)
    except Exception as exc:
        raise RuntimeError(f"Could not open tags for {path}: {exc}") from exc
    if audio is None:
        raise RuntimeError(f"Could not open tags for {path}")
    values: dict[str, str] = {}
    for field in requested_fields:
        try:
            if field in ("disc_number", "total_discs"):
                raw_values = audio.get("discnumber", [])
                disc_number, _, total_discs = (
                    str(raw_values[0]).strip() if raw_values else ""
                ).partition("/")
                values[field] = (
                    disc_number if field == "disc_number" else total_discs
                )
            else:
                raw_values = audio.get(tag_map[field], [])
                values[field] = str(raw_values[0]).strip() if raw_values else ""
        except Exception as exc:
            raise RuntimeError(f"Could not read {field} tag for {path}: {exc}") from exc
    return values

def without_nul_characters(value: object) -> object:
    """Remove NUL from tag text: Postgres rejects it in text and jsonb.

    One malformed tag must not stop a scan or watcher catch-up from publishing
    the rest of its library root.
    """
    if isinstance(value, str):
        if "\x00" not in value:
            return value
        # NUL separates multiple tag values (as in _decode_tag_bytes).
        return "; ".join(part for part in value.split("\x00") if part.strip())
    if isinstance(value, list):
        return [without_nul_characters(item) for item in value]
    if isinstance(value, tuple):
        return tuple(without_nul_characters(item) for item in value)
    if isinstance(value, dict):
        return {without_nul_characters(key): without_nul_characters(item) for key, item in value.items()}
    return value


def read_metadata_for_file(path: Path) -> dict[str, object]:
    return without_nul_characters(_read_metadata_for_file(path))


_ARTIST_TAG_KEYS = ["albumartist", "album artist", "album_artist", "wm/albumartist", "tpe2", "tpe1", "artist"]
_CUE_SHEET_BYTE_LIMIT = 512 * 1024
_CUE_SHEETS_PER_FOLDER = 8
_KNOWN_CUE_SHEETS: ContextVar[Mapping[str, tuple[Path, ...]] | None] = ContextVar("known_cue_sheets", default=None)


@contextmanager
def known_cue_sheets(sheets_by_folder: Mapping[str, tuple[Path, ...]]) -> Iterator[None]:
    """Reads in this context take a listed folder's CUE sheets from ``sheets_by_folder``
    (folder path as listed, to its sheets) instead of listing the folder again per file."""
    token = _KNOWN_CUE_SHEETS.set(sheets_by_folder)
    try:
        yield
    finally:
        _KNOWN_CUE_SHEETS.reset(token)


def folder_image(sheet_folder: Path, file_refs: tuple[str, ...], audio_extensions: AbstractSet[str]) -> Path | None:
    """The folder's only audio file, when a one-file CUE sheet's FILE line names no file in its folder; else None."""
    if len(file_refs) != 1 or (sheet_folder / Path(file_refs[0].replace("\\", "/")).name).is_file():
        return None
    try:
        found = [item for item in sheet_folder.iterdir()
                 if item.suffix.casefold() in audio_extensions and item.is_file()]
    except OSError:
        return None
    return found[0] if len(found) == 1 else None


def sheet_image(sheet_folder: Path, program: "CueProgram", audio_extensions: AbstractSet[str]) -> Path | None:
    """The audio file a one-file CUE sheet plays when its FILE line names no file in its folder (the image was
    renamed after the sheet was written): the folder's only audio file, when the sheet can be that file's
    (``cue_sheet_fit``, by the file's own tags). A CUE sheet always wins over its image, so such a sheet still gives
    the image its tracks; with no audio file or several, or beside another album's file, it plays nothing."""
    from music_app.services.cue_sheet_fit import sheet_fits

    image = folder_image(sheet_folder, program.files, audio_extensions)
    if image is None:
        return None
    tags = read_tags(image)
    names = [first_tag(tags, ["album", "talb"]), first_tag(tags, _ARTIST_TAG_KEYS), first_tag(tags, ["artist", "tpe1"])]
    return image if sheet_fits(program, image, tagged_names=names, seconds=safe_int(tags.get("duration_seconds"))) else None


def external_sheet_playing(path: Path):
    """The external CUE sheet in ``path``'s folder that plays it, with its parsed program, or None: the one place
    that decides "this sheet belongs to this image". A sheet plays the file its FILE line names, or the folder's
    one audio file when that line names no file there and the sheet fits it (``sheet_image``). Sheets are read in
    name order, at most ``_CUE_SHEETS_PER_FOLDER`` of them and each within ``_CUE_SHEET_BYTE_LIMIT``."""
    from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
    from music_app.services.cue_program import decode_cue_text, parse_cue_program

    listed = (_KNOWN_CUE_SHEETS.get() or {}).get(str(path.parent))
    try:
        sheets = sorted(
            (item for item in path.parent.iterdir() if item.suffix.casefold() == ".cue" and item.is_file())
            if listed is None
            else (item for item in listed if item.suffix.casefold() == ".cue"),
            key=lambda item: item.name.casefold(),
        )[:_CUE_SHEETS_PER_FOLDER]
    except OSError:
        return None
    for sheet in sheets:
        try:
            if sheet.stat().st_size > _CUE_SHEET_BYTE_LIMIT:
                continue
            program = parse_cue_program(decode_cue_text(sheet.read_bytes()), source_name=sheet.name)
        except OSError:
            continue
        if any(
            Path(str(reference).replace("\\", "/")).name.casefold() == path.name.casefold()
            for reference in program.files
        ) or sheet_image(sheet.parent, program, {*LIBRARY_AUDIO_EXTENSIONS, path.suffix.casefold()}) == path:
            return sheet, program
    return None


def cue_album_tags(path: Path) -> dict[str, list[str]]:
    """Album tags a CUE sheet in the same folder gives the audio file it plays.

    Image rips (one FLAC/APE/WAV per disc) usually carry the artist, album, date and genre only
    in the .cue, not in the audio file. Returns {} when no CUE sheet here plays this file (``external_sheet_playing``).
    """
    found = external_sheet_playing(path)
    if found is None:
        return {}
    _sheet, program = found
    remarks = {
        str(item[1]).casefold(): " ".join(str(part) for part in item[2:]).strip()
        for item in program.provenance
        if len(item) >= 3 and item[0] == "REM"
    }
    tags: dict[str, list[str]] = {}
    if program.album_title:
        tags["album"] = [program.album_title]
    if program.performer:
        tags["albumartist"] = [program.performer]
        tags["artist"] = [program.performer]
    if remarks.get("date"):
        tags["date"] = [remarks["date"]]
    if remarks.get("genre"):
        tags["genre"] = [remarks["genre"]]
    return tags


# The entry fields a CUE sheet can give an image file (`_with_cue_album_tags`).
_CUE_ALBUM_ENTRY_FIELDS = ("album", "album_artist", "artist", "artists", "genre", "year", "release_date",
                           "text_corrections")


def entry_awaits_cue_album_tags(entry: Mapping[str, object]) -> bool:
    """Whether a stored entry lacks the album or artist a CUE sheet beside its file would give it.

    An image indexed before its sheet was read (added later, or by a reader without CUE support) keeps an
    unchanged size and mtime, so only a read of it beside the sheet brings the sheet's album and artist.
    """
    return not entry.get("album") or str(entry.get("album_artist") or "") in ("", "Unknown Artist")


def with_cue_album_fields(stored: dict[str, object], fresh: Mapping[str, object]) -> dict[str, object]:
    """`stored` (an unchanged file's current entry) with the album fields a read beside its CUE sheet gave."""
    return {**stored, **{field: fresh.get(field) for field in _CUE_ALBUM_ENTRY_FIELDS}}


# An image's album is the album the folder's tagged audio names (the copy the image is of); these few files
# are read for it, in name order.
_IMAGE_FOLDER_TAG_PROBES = 3
_IMAGE_FOLDER_TAGS = (("album", ["album", "talb"]), ("albumartist", _ARTIST_TAG_KEYS),
                      ("artist", ["artist", "tpe1"]), ("date", ["date", "tdrc", "year", "tyer"]),
                      ("genre", ["genre", "tcon"]))


def _image_folder_tags(image: Path) -> dict[str, list[str]]:
    """A CD image's album tags (an image holds none): the album, artists, date and genre of the first tagged
    audio file in its folder, else the folder's name as the album and its parent's as the artist."""
    from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS

    try:
        siblings = sorted((item for item in image.parent.iterdir()
                           if item.suffix.casefold() in LIBRARY_AUDIO_EXTENSIONS
                           and item.suffix.casefold() != ".mdf" and item.is_file()),
                          key=lambda item: item.name.casefold())
    except OSError:
        siblings = []
    for sibling in siblings[:_IMAGE_FOLDER_TAG_PROBES]:
        tags = read_tags(sibling)
        if first_tag(tags, ["album", "talb"]):
            return {name: [value] for name, keys in _IMAGE_FOLDER_TAGS if (value := first_tag(tags, keys))}
    return {"album": [image.parent.name], "albumartist": [image.parent.parent.name],
            "artist": [image.parent.parent.name]}


def _cd_image_tags(path: Path) -> dict[str, object]:
    """An Alcohol 120% image's tags (``cd_image``): its folder's album tags, its audio tracks as a cuesheet, its
    length and CD-DA properties and its MusicBrainz disc ID; or why it cannot be read."""
    from music_app.services import cd_image

    tags: dict[str, object] = dict(_image_folder_tags(path))
    try:
        image = cd_image.read_cd_image(path)
    except cd_image.CdImageError as error:
        return {**tags, "cd_image_problem": str(error)}
    sheet = cd_image.cue_sheet(image, file_name=path.name, album=first_tag(tags, ["album"]) or path.stem,
                               performer=first_tag(tags, ["albumartist", "artist"]) or "")
    return {**tags, "cuesheet": [sheet], "musicbrainz_disc_id": cd_image.musicbrainz_disc_id(image),
            # Whole seconds, as every file's length; its sectors are its exact CUE frames (1/75 s each).
            "duration_seconds": image.audio_sectors // cd_image.SECTORS_PER_SECOND,
            "cd_image_frames": image.audio_sectors, "codec": "CD-DA",
            "sample_rate": cd_image.CD_SAMPLE_RATE, "bit_depth": 16, "bitrate": cd_image.CD_SAMPLE_RATE * 32}


def _with_cue_album_tags(path: Path, tags: dict[str, object]) -> dict[str, object]:
    """Fill the album, artist, date and genre an image file lacks from its CUE sheet.

    Tags written in the audio file itself still win; only missing values come from the CUE.
    """
    if first_tag(tags, ["album", "talb"]) and first_tag(tags, _ARTIST_TAG_KEYS):
        return tags
    filled = dict(tags)
    for key, value in cue_album_tags(path).items():
        if not first_tag(filled, [key]):
            filled[key] = value
    return filled


CD_IMAGE_FIELDS = ("musicbrainz_disc_id", "cd_image_frames", "cd_image_problem")


def _read_metadata_for_file(path: Path) -> dict[str, object]:
    # The time before the read: a file written meanwhile keeps the older one, so the write's own publication wins
    # and the next scan reads it again. Taken afterwards, old tags would pass for the written file's (FTC-TAGS-061).
    stat = path.stat()
    tags = _with_cue_album_tags(path, read_tags(path))
    album_name = first_tag(tags, ["album", "talb"]) or ""
    credits = derive_readable_artist_credits({
        "album_artist": first_tag(tags, ["albumartist", "album artist", "album_artist", "albumartistsort", "wm/albumartist", "tpe2", "tpe1", "artist"]),
        "artists": artist_tag_values(tags, ["artist", "artists", "albumartist", "tpe1", "tpe2"]),
    })
    album_artist, track_artist, track_artists = credits["album_artist"], credits["artist"], credits["artists"]
    corrections = dict(credits.get("text_corrections") or {})
    if not first_tag(tags, ["albumartist", "album artist", "album_artist", "albumartistsort", "wm/albumartist", "tpe2"]):
        # The album artist came from the track artist; a write would add a tag.
        corrections.pop("album_artist", None)
    text_corrections = corrections or None
    track_title = first_tag(tags, ["title", "tit2"]) or path.stem
    genre = first_tag(tags, ["genre", "tcon", "\xa9gen"])
    track_number_raw = first_tag(tags, ["tracknumber", "track number", "track", "trck"])
    track_number = safe_int(track_number_raw)
    # The album's track total, for completeness (owner, 2026-11-24): "n/m", else TRACKTOTAL / TOTALTRACKS.
    total_tracks = safe_int(str(track_number_raw or "").partition("/")[2]) or safe_int(
        first_tag(tags, ["tracktotal", "totaltracks", "total tracks"])
        or first_custom_tag(tags, ["tracktotal", "totaltracks", "total tracks"])
    )
    disc_number_raw = first_tag(tags, ["discnumber", "disc number", "disc", "tpos"]) or first_custom_tag(tags, ["discnumber", "disc number", "tpos"])
    disc_value, _, total_discs_value = str(disc_number_raw or "").partition("/")
    disc_number = safe_int(disc_value)
    total_discs = safe_int(total_discs_value)
    disc_subtitle = first_tag(tags, ["discsubtitle", "disc subtitle", "disctitle", "disc title", "tsst"]) or first_custom_tag(tags, ["discsubtitle", "disc subtitle", "disctitle", "disc title", "tsst"])
    duration_seconds = safe_int(tags.get("duration_seconds"))
    year = extract_year(tags)
    release_date = extract_release_date(tags)
    # The field Edit Tags writes first: another program's EDITION or VERSION never hides it.
    written_edition = ["album edition", "albumedition", "com.apple.itunes:album edition"]
    edition = (first_tag(tags, written_edition) or first_custom_tag(tags, written_edition)
               or first_tag(tags, ["edition", "version"]) or first_custom_tag(tags, ["edition"]))
    album_type = first_tag(tags, ["musicbrainz_albumtype", "musicbrainz album type", "albumtype", "album type"]) or first_custom_tag(tags, ["musicbrainz_albumtype", "musicbrainz album type", "albumtype", "album type"])
    embedded_cue = first_custom_tag(tags, ["cuesheet", "cue sheet"])
    album_rating = extract_album_rating(tags)
    compilation_flag = first_tag(tags, ["compilation", "tcmp", "cpil"])
    is_compilation = {
        "1": True, "true": True, "yes": True,
        "0": False, "false": False, "no": False,
    }.get(str(compilation_flag or "").strip().casefold())
    exception_type = normalize_exception_value(first_custom_tag(tags, NON_ALBUM_EXCEPTION_TAG_NAMES))
    # The identity the index stores for this file (migration 0358), from this same stat: only new or changed
    # files are read here, so an unchanged file costs nothing extra.
    identity = file_identity(path, stat)
    return {
        "path": str(path), "mtime": stat.st_mtime, "size": stat.st_size,
        "file_volume_id": identity[0] if identity else None,
        "file_object_id": identity[1] if identity else None,
        "album": album_name, "album_artist": album_artist, "title": track_title,
        "genre": genre,
        "track_number": track_number, "disc_number": disc_number, "disc_number_raw": disc_number_raw,
        "total_discs": total_discs, "total_tracks": total_tracks if total_tracks and total_tracks > 0 else None,
        "disc_subtitle": disc_subtitle or None, "artist": track_artist,
        "artists": track_artists,
        "duration_seconds": duration_seconds, "year": year, "release_date": release_date, "edition": edition, "album_type": album_type, "album_rating": album_rating,
        "exception_type": exception_type or None,
        "is_compilation": is_compilation,
        "compilation_tag": is_compilation,
        "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
        "codec": tags.get("codec"),
        "bitrate": tags.get("bitrate"),
        "sample_rate": tags.get("sample_rate"),
        "bit_depth": tags.get("bit_depth"),
        "text_corrections": text_corrections,
        "audio_read_problem": tags.get(_READ_PROBLEM),
        "embedded_cue": embedded_cue,
        # A CD image's (``_cd_image_tags``): absent for every other file.
        **{key: tags[key] for key in CD_IMAGE_FIELDS if key in tags},
    }
