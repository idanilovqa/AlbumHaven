"""Alcohol 120% audio-CD images: an .mdf holding the disc's sectors and an .mds describing them.

The library reads such an image as the CD it is, its audio tracks shown as
separate tracks of one image and never split into files. The .mds table of contents gives each track's mode,
start sector, length and place in the .mdf; the audio is raw CD-DA (44.1 kHz, 16-bit, stereo, little-endian,
588 samples per 2352-byte sector). Its tracks enter the library as a CUE program of the image (`cue_sheet`),
the way a cuesheet in an image's tags does: no .cue file is written. A data track (a mixed-mode or Enhanced
CD) is never indexed. The disc ID MusicBrainz looks a CD up by (`musicbrainz_disc_id`) comes from the same
table of contents.

Layout (as libmirage reads it): an 88-byte header ("MEDIA DESCRIPTOR"), whose 32-bit field at 80 points to
the session blocks (24 bytes each); a session block points to its 80-byte track blocks, each pointing to an
8-byte extra block (pregap and length in sectors). Points 0xA0-0xA2 are lead-in entries, not tracks.
"""

from __future__ import annotations

import base64
import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

MDS_SIGNATURE = b"MEDIA DESCRIPTOR"
AUDIO_SECTOR_BYTES = 2352
SUBCHANNEL_SECTOR_BYTES = 2448
SECTORS_PER_SECOND = 75
CD_SAMPLE_RATE = 44_100
_MDS_HEADER = struct.Struct("<16s2sHH")
_SESSION_BLOCK = struct.Struct("<iiHBBHHII")
_TRACK_BLOCK = struct.Struct("<BBBBBBBBBBBBIH18xIQII24x")
_EXTRA_BLOCK = struct.Struct("<II")
_SESSIONS_OFFSET = 80
_DATA_CONTROL = 0x04
_AUDIO_MODE = 0x09
# MusicBrainz's disc ID counts an Enhanced CD's audio session to the data session's start less its lead-out
# and lead-in (libdiscid: 11400 sectors).
_ENHANCED_CD_GAP = 11_400
_LEADIN_SECTORS = 150


class CdImageError(ValueError):
    """Why an image cannot be read, in words shown to the person browsing the library."""


@dataclass(frozen=True, slots=True)
class CdTrack:
    number: int
    session: int
    audio: bool
    start_sector: int
    sectors: int
    sector_size: int
    offset: int


@dataclass(frozen=True, slots=True)
class CdImage:
    tracks: tuple[CdTrack, ...]

    @property
    def audio_tracks(self) -> tuple[CdTrack, ...]:
        return tuple(track for track in self.tracks if track.audio)

    @property
    def audio_sectors(self) -> int:
        audio = self.audio_tracks
        return audio[-1].start_sector + audio[-1].sectors - audio[0].start_sector

    @property
    def audio_bytes(self) -> tuple[int, int]:
        """Where the audio tracks' sectors start and end in the .mdf (they are stored in order, back to back)."""
        first = self.audio_tracks[0]
        return first.offset, first.offset + self.audio_sectors * first.sector_size


def descriptor_for(image: Path) -> Path | None:
    """The .mds beside an .mdf, by the same name (its extension in either case); None when there is none. Looked
    up by name, never by listing the folder: playback reads it on every start."""
    for suffix in (".mds", ".MDS"):
        candidate = image.with_suffix(suffix)
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            return None
    return None


def parse_mds(data: bytes) -> CdImage:
    """The tracks an .mds describes. Raises CdImageError for a descriptor that is not one, or holds no audio."""
    if len(data) < 88 or not data.startswith(MDS_SIGNATURE):
        raise CdImageError("Its .mds file is not an Alcohol 120% media descriptor.")
    _signature, _version, _medium, session_count = _MDS_HEADER.unpack_from(data, 0)
    (sessions_offset,) = struct.unpack_from("<I", data, _SESSIONS_OFFSET)
    tracks: list[CdTrack] = []
    try:
        for session_index in range(session_count):
            (_start, _end, session_number, block_count, _nontrack, _first, _last, _unused,
             blocks_offset) = _SESSION_BLOCK.unpack_from(data, sessions_offset + session_index * _SESSION_BLOCK.size)
            for block_index in range(block_count):
                (mode, _subchannels, adr_control, _tno, point, *_msf, extra_offset, sector_size, start_sector,
                 offset, _files, _footer) = _TRACK_BLOCK.unpack_from(data, blocks_offset + block_index * _TRACK_BLOCK.size)
                if not 1 <= point <= 99:
                    continue
                _pregap, sectors = _EXTRA_BLOCK.unpack_from(data, extra_offset) if extra_offset else (0, 0)
                tracks.append(CdTrack(
                    number=point, session=session_number,
                    audio=(mode & 0x0F) == _AUDIO_MODE and not (adr_control & _DATA_CONTROL),
                    start_sector=start_sector, sectors=sectors, sector_size=sector_size, offset=offset))
    except struct.error:
        raise CdImageError("Its .mds file is cut short.") from None
    tracks.sort(key=lambda track: track.number)
    # A track without a stored length runs to the next track's start.
    tracks = [
        track if track.sectors or following is None
        else CdTrack(**{**_fields(track), "sectors": following.start_sector - track.start_sector})
        for track, following in zip(tracks, [*tracks[1:], None])
    ]
    image = CdImage(tuple(tracks))
    audio = image.audio_tracks
    if not audio:
        raise CdImageError("The disc holds no audio tracks.")
    if any(track.sectors <= 0 for track in audio):
        raise CdImageError("Its .mds file gives an audio track no length.")
    first = audio[0]
    if first.sector_size not in (AUDIO_SECTOR_BYTES, SUBCHANNEL_SECTOR_BYTES):
        raise CdImageError(f"Its audio sectors are {first.sector_size} bytes, not CD audio's 2352 or 2448.")
    if any(track.sector_size != first.sector_size
           or track.offset != first.offset + (track.start_sector - first.start_sector) * first.sector_size
           for track in audio):
        raise CdImageError("Its audio tracks are not stored one after another.")
    return image


def _fields(track: CdTrack) -> dict[str, object]:
    return {name: getattr(track, name) for name in CdTrack.__slots__}


def read_cd_image(image: Path) -> CdImage:
    """The image's table of contents, checked against the .mdf's size. Raises CdImageError."""
    descriptor = descriptor_for(image)
    if descriptor is None:
        raise CdImageError("Its .mds descriptor is missing.")
    try:
        parsed = parse_mds(descriptor.read_bytes())
        size = image.stat().st_size
    except OSError as error:
        raise CdImageError(f"The image could not be read ({error.strerror or error}).") from None
    if parsed.audio_bytes[1] > size:
        raise CdImageError("The .mdf file is shorter than its table of contents.")
    if parsed.audio_tracks[0].sector_size != AUDIO_SECTOR_BYTES:
        raise CdImageError("Its audio is stored with subchannel data (2448-byte sectors), which playback cannot "
                           "read yet.")
    return parsed


def cd_image_length_seconds(image: Path) -> float | None:
    """The length of an image's audio tracks, from their sector counts; None when it cannot be read."""
    try:
        return read_cd_image(image).audio_sectors / SECTORS_PER_SECOND
    except CdImageError:
        return None


def cue_sheet(image: CdImage, *, file_name: str, album: str, performer: str) -> str:
    """The image's audio tracks as a CUE sheet on its raw audio (frames from the first audio sector)."""
    first = image.audio_tracks[0].start_sector

    def quoted(value: str) -> str:
        return '"' + value.replace('"', "'") + '"'

    lines = [f"PERFORMER {quoted(performer)}", f"TITLE {quoted(album)}", f"FILE {quoted(file_name)} WAVE"]
    for track in image.audio_tracks:
        minutes, frames = divmod(track.start_sector - first, 60 * SECTORS_PER_SECOND)
        seconds, frames = divmod(frames, SECTORS_PER_SECOND)
        lines += [f"  TRACK {track.number:02d} AUDIO", f"    TITLE {quoted(f'Track {track.number:02d}')}",
                  f"    INDEX 01 {minutes:02d}:{seconds:02d}:{frames:02d}"]
    return "\n".join(lines) + "\n"


def musicbrainz_disc_id(image: CdImage) -> str:
    """MusicBrainz's disc ID (https://musicbrainz.org/doc/Disc_ID_Calculation): an Enhanced CD's data session
    is left out, as libdiscid reads a disc; a data track first (mixed mode) counts."""
    tracks = list(image.tracks)
    leadout = tracks[-1].start_sector + tracks[-1].sectors
    while len(tracks) > 1 and not tracks[-1].audio and tracks[-1].session > tracks[0].session:
        leadout = tracks[-1].start_sector - _ENHANCED_CD_GAP
        tracks.pop()
    offsets = [leadout + _LEADIN_SECTORS] + [track.start_sector + _LEADIN_SECTORS for track in tracks]
    text = f"{tracks[0].number:02X}{tracks[-1].number:02X}" + "".join(
        f"{offset:08X}" for offset in [*offsets, *[0] * (100 - len(offsets))])
    digest = base64.b64encode(hashlib.sha1(text.encode("ascii")).digest()).decode("ascii")
    return digest.replace("+", ".").replace("/", "_").replace("=", "-")
