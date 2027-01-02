"""Edit Tags for DSD Stream Files (.dsf), whose tags are an ID3v2 chunk at the file's end.

Mutagen opens a DSF file's ID3 chunk only as raw frames: its field-named ("easy") interface covers MP3 and
ID3-headed files, not DSF. `EasyDsf` puts mutagen's EasyID3 names over that same chunk, so Edit Tags writes
a DSF file exactly as it writes an MP3, and mutagen's DSF saves the chunk in place.
"""

from __future__ import annotations

from mutagen.dsf import DSF
from mutagen.easyid3 import EasyID3


class EasyDsf:
    """One DSF file's ID3 chunk under the easy names (`get`, item assignment, `del`, `save`)."""

    def __init__(self, audio: DSF):
        if audio.tags is None:
            audio.add_tags()
        self._audio = audio
        self.tags = EasyID3()
        # EasyID3 reads and writes the ID3 frames it wraps; these are the DSF file's own.
        self.tags._EasyID3__id3 = audio.tags

    def get(self, key: str, default: object = None) -> object:
        return self.tags.get(key, default)

    def __getitem__(self, key: str) -> object:
        return self.tags[key]

    def __setitem__(self, key: str, value: object) -> None:
        self.tags[key] = value

    def __delitem__(self, key: str) -> None:
        del self.tags[key]

    def save(self) -> None:
        self._audio.save()


def dsf_front_cover(path) -> bytes | None:
    """The front-cover picture in the file's ID3 chunk (else its first picture), or None."""
    try:
        tags = DSF(path).tags
    except Exception:  # mutagen raises its own errors for a damaged file
        return None
    pictures = tags.getall("APIC") if tags is not None else []
    picture = next((found for found in pictures if found.type == 3), pictures[0] if pictures else None)
    return bytes(picture.data) if picture is not None and picture.data else None
