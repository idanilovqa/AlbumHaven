"""Edit Tags and embedded art for files tagged with APEv2: WavPack, Monkey's Audio, and TTA without an ID3 tag.

Owner decision (2026-12-11): WavPack (.wv) and TTA (.tta) albums enter the library. Mutagen has no
field-named ("easy") interface for APEv2, whose items have their own standard names ("Album Artist",
"Year", "Track", "Disc"); `ApeTagFile` gives Edit Tags the easy names it already writes. A TTA file
that already carries ID3 keeps it (mutagen's EasyTrueAudio); any other TTA file is written in its
APEv2 tag, never with a new ID3 tag put in front of its audio.
"""

from __future__ import annotations

from pathlib import Path

from mutagen.apev2 import BINARY, TEXT, APENoHeaderError, APEv2
from mutagen.monkeysaudio import MonkeysAudio
from mutagen.trueaudio import TrueAudio
from mutagen.wavpack import WavPack

# Easy name -> its APEv2 item name, then the other spellings taggers use (FFmpeg writes "album_artist"
# and "date"). A read takes the first one present; a write sets the item name and removes the others,
# so no stale spelling wins the next read. Any other name (ALBUMHAVENEXCEPTION) is its own item name.
_ITEMS: dict[str, tuple[str, ...]] = {
    "album": ("Album",),
    "albumartist": ("Album Artist", "album_artist", "albumartist"),
    "artist": ("Artist",),
    "title": ("Title",),
    "genre": ("Genre",),
    "date": ("Year", "date"),
    "tracknumber": ("Track", "tracknumber"),
    "discnumber": ("Disc", "discnumber"),
    "albumedition": ("Album Edition", "albumedition"),
    "albumrating": ("Album Rating", "albumrating"),
    "discsubtitle": ("DiscSubtitle",),
    "musicbrainz_albumtype": ("MUSICBRAINZ_ALBUMTYPE",),
    "organization": ("Label", "organization"),
    "catalognumber": ("CatalogNumber",),
    "barcode": ("Barcode",),
    "musicbrainz_albumid": ("MUSICBRAINZ_ALBUMID",),
    "musicbrainz_releasegroupid": ("MUSICBRAINZ_RELEASEGROUPID",),
    "composer": ("Composer",),
    "lyricist": ("Lyricist",),
    "musicbrainz_trackid": ("MUSICBRAINZ_TRACKID",),
    "musicbrainz_workid": ("MUSICBRAINZ_WORKID",),
}


def is_apev2_tagged(audio: object) -> bool:
    """Whether the file mutagen opened as `audio` keeps its tags in APEv2."""
    return isinstance(audio, (WavPack, MonkeysAudio)) or (isinstance(audio, TrueAudio) and audio.tags is None)


class ApeTagFile:
    """One file's APEv2 tag under the easy names (`get`, item assignment, `del`, `save`)."""

    def __init__(self, path: Path):
        self._path = path
        try:
            self.tags = APEv2(path)
        except APENoHeaderError:
            self.tags = APEv2()

    def get(self, key: str, default: object = None) -> object:
        for name in _ITEMS.get(key, (key,)):
            value = self.tags.get(name)
            if value is not None and value.kind == TEXT:
                return list(value)
        return default

    def __setitem__(self, key: str, values: list[str]) -> None:
        primary, *aliases = _ITEMS.get(key, (key,))
        for alias in aliases:
            self.tags.pop(alias, None)
        self.tags[primary] = list(values)

    def __delitem__(self, key: str) -> None:
        names = [name for name in _ITEMS.get(key, (key,)) if name in self.tags]
        if not names:
            raise KeyError(key)
        for name in names:
            del self.tags[name]

    def save(self) -> None:
        self.tags.save(self._path)


def apev2_front_cover(path: Path) -> bytes | None:
    """The picture in the file's APEv2 "Cover Art (Front)" item ("name\\0image bytes"), or None."""
    try:
        item = APEv2(path).get("Cover Art (Front)")
    except Exception:  # mutagen raises its own errors for a missing or damaged tag
        return None
    if item is None or item.kind != BINARY:
        return None
    return item.value.partition(b"\x00")[2] or None
