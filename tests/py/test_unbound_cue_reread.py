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
    """Answers each of the re-read's queries with the given rows; the album query by the image's path, and the
    length a lone image's track holds after its re-read by ``timed``."""

    def __init__(self, sheets=(), albums_by_path=None, untimed=(), *, timed=None):
        self._sheets, self._albums, self._untimed, self._timed = list(sheets), albums_by_path or {}, list(untimed), timed

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=None):
        if sql is unbound_cue_reread._UNBOUND_SHEETS_SQL:
            return _Rows(self._sheets)
        if sql is unbound_cue_reread._IMAGE_ALBUM_SQL:
            album = self._albums.get(params["path"])
            return _Rows([] if album is None else [album])
        if sql is unbound_cue_reread._UNTIMED_IMAGES_SQL:
            return _Rows(self._untimed)
        if sql is unbound_cue_reread._TIMED_SQL:
            return _Rows([{"duration_seconds": self._timed}])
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


# A lone WavPack disc image (an ".iso.wv" rip, no sheet beside it) indexed before its stream was read from its first
# block has no length: it is read again alone. The file is a stand-in; its bytes are never read here.


def _image(folder: Path, name: str = "Disc.iso.wv") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    image = folder / name
    image.write_bytes(b"stand-in")
    return image


def test_a_lone_untimed_wavpack_image_is_listed_to_be_read_again_alone(tmp_path):
    image = _image(tmp_path / "Lone")
    connection = _Connection(untimed=[{"album_id": 900301, "private_path": str(image), "root_id": "root-1"}])

    assert unbound_cue_reread.candidates(connection) == [
        {"album_id": 900301, "sheet_path": None, "image_path": str(image), "root_id": "root-1"}]


def test_an_untimed_image_its_folders_sheet_plays_is_still_read_with_its_sheet(tmp_path):
    image = _image(tmp_path / "Sheeted")
    sheet = image.parent / "Disc.cue"
    sheet.write_text('FILE "Disc.iso.wv" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n', encoding="utf-8")
    connection = _Connection(untimed=[{"album_id": 7, "private_path": str(image), "root_id": "root-1"}])

    assert unbound_cue_reread.candidates(connection) == [
        {"album_id": 7, "sheet_path": str(sheet), "image_path": str(image), "root_id": "root-1"}]


def test_a_lone_image_is_reconciled_alone_and_counts_as_timed_once_its_length_is_stored(tmp_path):
    image = _image(tmp_path / "Lone")
    requests, lines = [], []
    found = [{"album_id": 900301, "sheet_path": None, "image_path": str(image), "root_id": "root-1"}]

    totals = unbound_cue_reread.reread(found, reconcile=requests.append,
                                       connect=lambda: _Connection(timed=2142), report=lines.append)

    assert [(request.root_id, request.paths) for request in requests] == [("root-1", frozenset({image}))]
    assert totals == {"split": 0, "timed": 1, "missing": 0, "not_split": 0, "not_timed": 0}
    assert lines == ["[1/1] album 900301: timed"]


def test_a_lone_image_still_without_a_length_after_its_read_is_reported_not_timed(tmp_path):
    image = _image(tmp_path / "Lone")
    found = [{"album_id": 900302, "sheet_path": None, "image_path": str(image), "root_id": "root-1"}]

    totals = unbound_cue_reread.reread(found, reconcile=lambda _request: None,
                                       connect=lambda: _Connection(timed=None), report=lambda _line: None)

    assert totals["not_timed"] == 1 and totals["timed"] == 0


def test_a_lone_image_gone_from_disk_is_reported_missing_and_never_read(tmp_path):
    requests = []
    found = [{"album_id": 900303, "sheet_path": None, "image_path": str(tmp_path / "Gone.iso.wv"), "root_id": "r"}]

    totals = unbound_cue_reread.reread(found, reconcile=requests.append,
                                       connect=lambda: _Connection(), report=lambda _line: None)

    assert requests == [] and totals["missing"] == 1
