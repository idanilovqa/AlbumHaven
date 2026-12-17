"""Which images the one-time CUE re-read lists, from the stored rows' shapes (no database)."""
from __future__ import annotations

from pathlib import Path

from music_app.services import unbound_cue_reread

SHEET = 'PERFORMER "Owner"\nTITLE "{album}"\nFILE "{album}.by.uploader.flac" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n'


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Connection:
    """Answers each of the re-read's queries with the given rows; the album query by the image's path."""

    def __init__(self, sheets, albums_by_path, untimed=()):
        self._sheets, self._albums, self._untimed = sheets, albums_by_path, list(untimed)

    def execute(self, sql, params=None):
        if sql is unbound_cue_reread._UNBOUND_SHEETS_SQL:
            return _Rows(self._sheets)
        if sql is unbound_cue_reread._IMAGE_ALBUM_SQL:
            album = self._albums.get(params["path"])
            return _Rows([] if album is None else [album])
        if sql is unbound_cue_reread._UNTIMED_IMAGES_SQL:
            return _Rows(self._untimed)
        assert sql in (unbound_cue_reread._DOUBLED_IMAGES_SQL, unbound_cue_reread._SHORT_PREGAP_IMAGES_SQL)
        return _Rows([])


def _renamed(root: Path, folder: str) -> dict[str, object]:
    (root / folder).mkdir()
    sheet = SHEET.format(album=folder).encode()
    (root / folder / f"{folder}.cue").write_bytes(sheet)
    (root / folder / f"{folder}.flac").write_bytes(b"fLaC")
    return {"library_id": 1, "source_identity": f"{folder}/{folder}.cue", "source_bytes": sheet,
            "problems": ["CUE FILE reference is missing."], "root_path": str(root), "root_id": "root-1"}


def test_an_image_whose_track_has_no_album_is_not_listed(tmp_path):
    # Its track has no album (untagged, a non-album exception): a re-read would store the sheet again with
    # CUE_AUDIO_WITHOUT_ALBUM, never its tracks.
    connection = _Connection(
        [_renamed(tmp_path, "Concert"), _renamed(tmp_path, "Loose")],
        {str(tmp_path / "Concert" / "Concert.flac"): {"album_id": 7, "root_id": "root-1"},
         str(tmp_path / "Loose" / "Loose.flac"): {"album_id": None, "root_id": "root-1"}})

    found = unbound_cue_reread.candidates(connection)

    assert [(row["album_id"], Path(row["image_path"]).name) for row in found] == [(7, "Concert.flac")]
