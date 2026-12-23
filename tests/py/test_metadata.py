from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from music_app.services import metadata


@pytest.mark.parametrize("compilation_tag", ["TCMP", "compilation", "cpil"])
def test_explicit_compilation_tag_preserves_various_artist_owner_with_two_track_artists(
    monkeypatch, tmp_path, compilation_tag
):
    from music_app.services.library import build_albums_from_file_cache

    entries = {}
    for number, artist in enumerate(["Belle Stars", "Watcher Compilation Performer"], start=1):
        path = tmp_path / f"{number:02d}.mp3"
        path.touch()
        tags = {
            "album": ["Rain Man"], "albumartist": ["Various Artists"],
            "artist": [artist], "title": [f"Soundtrack Track {number}"],
            "tracknumber": [str(number)], "date": ["1988"], compilation_tag: ["1"],
        }
        if compilation_tag == "TCMP":
            from mutagen.id3 import TCMP

            tags[compilation_tag] = TCMP(encoding=3, text=["1"])
        monkeypatch.setattr(metadata, "MutagenFile", lambda _path, tags=tags: SimpleNamespace(tags=tags))
        entry = metadata.read_metadata_for_file(path)
        assert entry.get("is_compilation") is True
        entries[str(path)] = entry

    albums = build_albums_from_file_cache(entries)
    assert len(albums) == 1
    assert albums[0].album_artist == "Various Artists"
    assert albums[0].is_compilation is True
    assert len(albums[0].tracks) == 2


@pytest.mark.parametrize("flag, expected", [("0", False), (False, False), (True, True), ("", None), ("unknown", None), (None, None)])
def test_compilation_flag_preserves_false_and_unknown_semantics(monkeypatch, tmp_path, flag, expected):
    path = tmp_path / "track.mp3"
    path.touch()
    tags = {"album": ["Split Release"], "albumartist": ["Various Artists"], "artist": ["First Artist"]}
    if flag is not None:
        tags["cpil"] = [flag]
    monkeypatch.setattr(metadata, "MutagenFile", lambda _path: SimpleNamespace(tags=tags))
    assert metadata.read_metadata_for_file(path)["is_compilation"] is expected


@pytest.mark.parametrize("flag", [None, "0"])
def test_two_artist_split_inference_remains_without_positive_compilation_tag(monkeypatch, tmp_path, flag):
    from music_app.services.library import build_albums_from_file_cache

    entries = {}
    for number, artist in enumerate(["Jordsjø", "Breidablik"], start=1):
        path = tmp_path / f"{number}.mp3"
        path.touch()
        tags = {"album": ["Split Release"], "albumartist": ["Various Artists"], "artist": [artist]}
        if flag is not None:
            tags["TCMP"] = [flag]
        monkeypatch.setattr(metadata, "MutagenFile", lambda _path, tags=tags: SimpleNamespace(tags=tags))
        entries[str(path)] = metadata.read_metadata_for_file(path)
    albums = build_albums_from_file_cache(entries)
    assert len(albums) == 1
    assert albums[0].album_artist == "Jordsjø / Breidablik"


@pytest.mark.parametrize("subtitle_tag", ["subtitle", "discsubtitle", "TSST", "TIT3", "TXXX:part"])
def test_track_and_disc_subtitles_do_not_split_album_editions(monkeypatch, tmp_path, subtitle_tag):
    from music_app.services.library import build_albums_from_file_cache

    entries = {}
    for number, subtitle in enumerate(["First Movement", "Second Movement"], start=1):
        path = tmp_path / f"{number:02d}.mp3"
        path.touch()
        tags = {
            "album": ["Fixture Album"], "albumartist": ["Fixture Artist"],
            "artist": ["Fixture Artist"], "title": [f"Track {number}"],
            "tracknumber": [str(number)], "date": ["2001"],
            subtitle_tag: [subtitle],
        }
        monkeypatch.setattr(metadata, "MutagenFile", lambda _path, tags=tags: SimpleNamespace(tags=tags))
        entry = metadata.read_metadata_for_file(path)
        assert entry["edition"] is None
        assert metadata.read_tags(path)[subtitle_tag.lower()] == [subtitle]
        entries[str(path)] = entry

    albums = build_albums_from_file_cache(entries)
    assert len(albums) == 1
    assert len(albums[0].tracks) == 2


def test_scan_reads_separate_disc_total_and_title(monkeypatch, tmp_path):
    path = tmp_path / "bonus.mp3"
    path.touch()
    tags = {
        "album": ["Fixture Album"],
        "albumartist": ["Fixture Artist"],
        "artist": ["Fixture Artist"],
        "title": ["Bonus Track"],
        "tracknumber": ["1/3"],
        "TPOS": ["2/2"],
        "TSST": ["Bonus"],
    }
    monkeypatch.setattr(metadata, "MutagenFile", lambda _path: SimpleNamespace(tags=tags))

    entry = metadata.read_metadata_for_file(path)

    assert entry["disc_number"] == 2
    assert entry["disc_number_raw"] == "2/2"
    assert entry["total_discs"] == 2
    assert entry["disc_subtitle"] == "Bonus"


def test_scan_drops_nul_from_tag_text(monkeypatch, tmp_path):
    path = tmp_path / "nul.mp3"
    path.touch()
    tags = {
        "album": ["Fixture Album\x00"],
        "albumartist": ["Fixture Artist"],
        "artist": ["First\x00", "Second"],
        "title": ["Song"],
        "musicbrainz_albumtype": ["album\x00compilation\x00"],
    }
    monkeypatch.setattr(metadata, "MutagenFile", lambda _path: SimpleNamespace(tags=tags))

    entry = metadata.read_metadata_for_file(path)

    assert entry["album"] == "Fixture Album"
    assert entry["album_type"] == "album; compilation"
    assert entry["artists"] == ["First", "Second"]
    assert entry["artist"] == "First & Second"
    assert not any("\x00" in str(value) for value in entry.values())


@pytest.mark.parametrize(
    ("album_artist", "album_name", "track_frames"),
    [
        (
            "Art Zoyd",
            "Génération sans futur",
            [
                {"TIT3": ["La Ville"], "TXXX:part": ["La Ville"]},
                {"TIT3": ["Speedy Gonzalez"], "TXXX:part": ["Speedy Gonzalez"]},
            ],
        ),
        (
            "I Monster",
            "Neveroddoreven",
            [
                {"TIT3": ["Glamour Puss Mix"]},
                {"TIT3": ["Sticky Black Vinyl Mix"]},
            ],
        ),
        (
            "Annot Rhül",
            "Leviathan",
            [
                {"TXXX:part": ["Part I"]},
                {"TXXX:part": ["Part II"]},
            ],
        ),
    ],
)
def test_track_part_regressions_collapse_to_one_release(
    monkeypatch,
    tmp_path,
    album_artist,
    album_name,
    track_frames,
):
    from music_app.services.library import build_albums_from_file_cache

    entries = {}
    for number, frames in enumerate(track_frames, start=1):
        path = tmp_path / f"{number:02d}.mp3"
        path.touch()
        tags = {
            "album": [album_name],
            "albumartist": [album_artist],
            "artist": [album_artist],
            "title": [f"Track {number}"],
            "tracknumber": [str(number)],
            "date": ["2001"],
            **frames,
        }
        monkeypatch.setattr(
            metadata,
            "MutagenFile",
            lambda _path, tags=tags: SimpleNamespace(tags=tags),
        )
        entries[str(path)] = metadata.read_metadata_for_file(path)

    albums = build_albums_from_file_cache(entries)
    assert len(albums) == 1
    assert albums[0].edition is None
    assert len(albums[0].tracks) == len(track_frames)


@pytest.mark.parametrize("edition_tag", ["edition", "album edition", "albumedition", "version", "VERSION"])
def test_explicit_and_legacy_editions_still_split_albums(monkeypatch, tmp_path, edition_tag):
    from music_app.services.library import build_albums_from_file_cache

    entries = {}
    for number, edition in enumerate(["Original", "Deluxe"], start=1):
        path = tmp_path / f"{number:02d}.mp3"
        path.touch()
        tags = {
            "album": ["Fixture Album"], "albumartist": ["Fixture Artist"],
            "artist": ["Fixture Artist"], "title": [f"Track {number}"],
            "tracknumber": [str(number)], "date": ["2001"],
            edition_tag: [edition], "discsubtitle": ["Disc subtitle"],
        }
        monkeypatch.setattr(metadata, "MutagenFile", lambda _path, tags=tags: SimpleNamespace(tags=tags))
        entry = metadata.read_metadata_for_file(path)
        assert entry["edition"] == edition
        assert metadata.read_tags(path)[edition_tag.lower()] == [edition]
        entries[str(path)] = entry

    albums = build_albums_from_file_cache(entries)
    assert len(albums) == 2
    assert {album.edition for album in albums} == {"Original", "Deluxe"}


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ({}, False),
        ({"metadata_schema_version": None}, False),
        ({"metadata_schema_version": 0}, False),
        ({"metadata_schema_version": False}, False),
        ({"metadata_schema_version": True}, False),
        ({"metadata_schema_version": "1"}, False),
        ({"metadata_schema_version": 1}, False),
        ({"metadata_schema_version": 2}, False),
        ({"metadata_schema_version": 2, "release_date": None}, False),
        ({"metadata_schema_version": 3, "release_date": None}, False),
        ({"metadata_schema_version": 3, "release_date": "2004-07-16"}, False),
        ({"metadata_schema_version": 4, "release_date": None}, False),
        ({"metadata_schema_version": 4, "release_date": "2004-07-16"}, False),
        ({"metadata_schema_version": 5, "release_date": None}, False),
        ({"metadata_schema_version": 5, "release_date": "2004-07-16"}, False),
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": None}, False),
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": "2004-07-16"}, False),
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": None, "is_compilation": False}, False),
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": None, "embedded_cue": None}, False),
        # The CUE (8) and technical audio (9) fields are filled on the file's next read; absent is "not read yet".
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": None, "compilation_tag": False, "embedded_cue": None}, True),
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": "2004-07-16", "compilation_tag": True, "embedded_cue": "FILE image.flac WAVE"}, True),
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": None, "compilation_tag": None}, True),
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": None, "compilation_tag": False}, True),
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": "2004-07-16", "compilation_tag": True}, True),
        ({"metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION, "release_date": "2004-07-16", "compilation_tag": True,
          "embedded_cue": None, "codec": "FLAC", "bitrate": 900_000, "sample_rate": 44_100, "bit_depth": 16}, True),
    ],
)
def test_file_metadata_schema_is_current_requires_exact_non_bool_version(
    entry,
    expected,
):
    assert metadata.file_metadata_schema_is_current(entry) is expected


def test_fields_filled_on_read_are_the_cue_and_technical_audio_fields():
    assert metadata.FIELDS_FILLED_ON_READ == ("embedded_cue", "codec", "bitrate", "sample_rate", "bit_depth")


def _generate_tagged_mp3(path: Path, *, album_rating: int) -> None:
    try:
        import imageio_ffmpeg
        from mutagen.id3 import ID3, TALB, TCON, TIT2, TPE1, TPE2, TXXX
    except ImportError as exc:  # pragma: no cover - required project test dependencies
        pytest.skip(f"generated ID3 integration dependencies unavailable: {exc}")

    ffmpeg = shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.1:sample_rate=44100",
            "-codec:a",
            "libmp3lame",
            "-q:a",
            "9",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
        creationflags=0x08000000 if os.name == "nt" else 0,
    )
    if result.returncode != 0:
        pytest.fail(result.stderr.strip() or "ffmpeg failed to generate parser fixture")

    tags = ID3(path)
    tags.add(TALB(encoding=3, text=["Calling All Dawns"]))
    tags.add(TIT2(encoding=3, text=["Kia Hora Te Marino"]))
    tags.add(TPE1(encoding=3, text=["Christopher Tin"]))
    tags.add(TPE2(encoding=3, text=["Christopher Tin"]))
    tags.add(TCON(encoding=3, text=["Classical Crossover"]))
    tags.add(TXXX(encoding=3, desc="Album Rating", text=[str(album_rating)]))
    tags.save(path)


class _FakeEasyAudio(dict):
    def __init__(self, save_events: list[str]):
        super().__init__()
        self.tags = {}
        self._save_events = save_events

    def add_tags(self):
        self.tags = {}

    def save(self):
        self._save_events.append("easy.save")


class _FakeId3Frame:
    def __init__(self, *, text: list[str]):
        self.text = text


class _FakeId3Tags:
    __module__ = "mutagen.id3"

    def __init__(self):
        self._frames: dict[str, list[object]] = {}

    def getall(self, key: str):
        return list(self._frames.get(key, []))

    def delall(self, key: str):
        self._frames.pop(key, None)

    def add(self, frame):
        self._frames["TXXX:AlbumHavenException"] = [_FakeId3Frame(text=list(getattr(frame, "text", []) or []))]


class _FakeFullAudio:
    def __init__(self, save_events: list[str]):
        self.tags = _FakeId3Tags()
        self._save_events = save_events

    def add_tags(self):
        self.tags = _FakeId3Tags()

    def save(self):
        self._save_events.append("full.save")


def test_read_tags_opens_mutagen_once_and_normalizes_full_mp4_tags(monkeypatch):
    calls = []
    audio = SimpleNamespace(
        tags={
            "\xa9alb": ["Fixture Album"],
            "aART": ["Fixture Album Artist"],
            "\xa9ART": ["Fixture Track Artist"],
            "\xa9nam": ["Fixture Track"],
            "\xa9day": ["2026-07-23"],
            "trkn": [(3, 9)],
            "disk": [(1, 2)],
            "----:com.apple.iTunes:Album Rating": [b"9"],
        },
        info=SimpleNamespace(length=183.9),
    )

    def fake_mutagen_file(path, easy=False):
        calls.append((path, easy))
        return audio

    monkeypatch.setattr(metadata, "MutagenFile", fake_mutagen_file)
    monkeypatch.setattr(metadata, "read_apev2_tags", lambda _path: {})
    track_path = Path("C:/Music/fixture.m4a")

    tags = metadata.read_tags(track_path)

    assert calls == [(track_path, False)]
    assert tags["album"] == ["Fixture Album"]
    assert tags["albumartist"] == ["Fixture Album Artist"]
    assert tags["artist"] == ["Fixture Track Artist"]
    assert tags["title"] == ["Fixture Track"]
    assert tags["date"] == ["2026-07-23"]
    assert tags["tracknumber"] == ["3/9"]
    assert tags["discnumber"] == ["1/2"]
    assert tags["----:com.apple.itunes:album rating"] == [b"9"]
    assert tags["duration_seconds"] == 183


def test_read_tags_prefers_current_id3_values_over_legacy_ape_tags(monkeypatch, tmp_path):
    track_path = tmp_path / "fixture.mp3"
    track_path.touch()
    audio = SimpleNamespace(
        tags={
            "TALB": SimpleNamespace(text=["Approved Album"]),
            "TPE2": SimpleNamespace(text=["Approved Album Artist"]),
            "TPE1": SimpleNamespace(text=["Approved Track Artist"]),
            "TIT2": SimpleNamespace(text=["Approved Track"]),
        },
        info=SimpleNamespace(length=180.0),
    )
    monkeypatch.setattr(metadata, "MutagenFile", lambda _path: audio)
    monkeypatch.setattr(
        metadata,
        "read_apev2_tags",
        lambda _path: {
            "album": ["Legacy Album"],
            "albumartist": ["Legacy Album Artist"],
            "artist": ["Legacy Track Artist"],
            "title": ["Legacy Track"],
        },
    )

    entry = metadata.read_metadata_for_file(track_path)

    assert entry["album"] == "Approved Album"
    assert entry["album_artist"] == "Approved Album Artist"
    assert entry["artist"] == "Approved Track Artist"
    assert entry["title"] == "Approved Track"


def test_full_tag_aliases_preserve_easy_id3_names_used_by_metadata_extraction():
    frames = {
        "talb": SimpleNamespace(text=["Fixture Album"]),
        "tpe2": SimpleNamespace(text=["Fixture Album Artist"]),
        "tpe1": SimpleNamespace(text=["Fixture Track Artist"]),
        "tit2": SimpleNamespace(text=["Fixture Track"]),
        "tcon": SimpleNamespace(text=["Progressive Rock"]),
        "tdrc": SimpleNamespace(text=["2026-07-23"]),
        "tdor": SimpleNamespace(text=["2025"]),
        "trck": SimpleNamespace(text=["3/9"]),
        "tpos": SimpleNamespace(text=["1/2"]),
        "tit3": SimpleNamespace(text=["Deluxe Edition"]),
        "tsst": SimpleNamespace(text=["Bonus Disc"]),
        "tso2": SimpleNamespace(text=["Album Artist, Fixture"]),
    }

    aliases = metadata._full_tag_aliases(frames)

    assert aliases == {
        "album": frames["talb"],
        "albumartist": frames["tpe2"],
        "artist": frames["tpe1"],
        "title": frames["tit2"],
        "genre": frames["tcon"],
        "date": frames["tdrc"],
        "originaldate": frames["tdor"],
        "tracknumber": frames["trck"],
        "discnumber": frames["tpos"],
        "subtitle": frames["tit3"],
        "discsubtitle": frames["tsst"],
        "albumartistsort": frames["tso2"],
    }


def test_first_tag_treats_an_empty_text_sequence_as_absent():
    tags = {
        "albumartist": SimpleNamespace(text=[""]),
        "artist": SimpleNamespace(text=["Ayreon"]),
    }

    assert metadata.first_tag(tags, ["albumartist", "artist"]) == "Ayreon"


def test_first_tag_preserves_a_real_multi_value_text_sequence():
    tags = {
        "artist": SimpleNamespace(text=["Ayreon", "Arjen Anthony Lucassen"]),
    }

    assert metadata.first_tag(tags, ["artist"]) == "Ayreon"


def test_read_metadata_preserves_multi_value_track_artist_credit(monkeypatch, tmp_path):
    from music_app.services.library import build_albums_from_file_cache
    from music_app.services import scan_cache_persistence

    track_path = tmp_path / "01 - America Is Waiting.mp3"
    track_path.touch()
    monkeypatch.setattr(
        metadata,
        "read_tags",
        lambda _path: {
            "album": SimpleNamespace(text=["My Life in the Bush of Ghosts"]),
            "albumartist": SimpleNamespace(text=["Brian Eno & David Byrne"]),
            "artist": SimpleNamespace(text=["Brian Eno", "David Byrne"]),
            "title": SimpleNamespace(text=["America Is Waiting"]),
            "tracknumber": SimpleNamespace(text=["1"]),
        },
    )

    entry = metadata.read_metadata_for_file(track_path)
    albums = build_albums_from_file_cache({str(track_path): entry})

    assert entry["artist"] == "Brian Eno & David Byrne"
    assert entry["artists"] == ["Brian Eno", "David Byrne"]
    assert albums[0].artists == ["Brian Eno", "David Byrne"]
    assert albums[0].tracks[0].artist == "Brian Eno & David Byrne"

    artist_rows, _album_rows, _featured_rows, track_rows, _file_rows = (
        scan_cache_persistence._inventory_rows_from_albums(
            {str(track_path): entry},
            albums,
        )
    )

    assert {row["name"] for row in artist_rows} == {"Brian Eno", "David Byrne"}
    assert track_rows[0]["metadata"].obj["artists"] == ["Brian Eno", "David Byrne"]


def test_read_metadata_falls_back_from_empty_album_artist_text_to_track_artist(
    monkeypatch,
    tmp_path: Path,
):
    track_path = tmp_path / "01 - The Day That the World Breaks Down.mp3"
    track_path.touch()
    monkeypatch.setattr(
        metadata,
        "read_tags",
        lambda _path: {
            "album": SimpleNamespace(text=["The Source"]),
            "albumartist": SimpleNamespace(text=[""]),
            "artist": SimpleNamespace(text=["Ayreon"]),
            "title": SimpleNamespace(text=["The Day That the World Breaks Down"]),
        },
    )

    parsed = metadata.read_metadata_for_file(track_path)

    assert parsed["album_artist"] == "Ayreon"
    assert parsed["artist"] == "Ayreon"


def test_read_metadata_preserves_a_missing_album_tag_as_blank(monkeypatch, tmp_path: Path):
    track_path = tmp_path / "Album Folder" / "02 - Albumless.mp3"
    track_path.parent.mkdir()
    track_path.touch()
    monkeypatch.setattr(
        metadata,
        "read_tags",
        lambda _path: {
            "artist": SimpleNamespace(text=["Mono"]),
            "title": SimpleNamespace(text=["Albumless"]),
            "tracknumber": SimpleNamespace(text=["2"]),
        },
    )

    parsed = metadata.read_metadata_for_file(track_path)

    assert parsed["album"] == ""


def test_apply_text_repairs_saves_easy_tags_before_custom_exception_tag(monkeypatch):
    save_events: list[str] = []
    easy_audio = _FakeEasyAudio(save_events)
    full_audio = _FakeFullAudio(save_events)

    def fake_mutagen_file(path, easy=False):
        return easy_audio if easy else full_audio

    monkeypatch.setattr(metadata, "MutagenFile", fake_mutagen_file)
    monkeypatch.setattr(
        metadata,
        "TXXX",
        lambda encoding, desc, text: type("FakeTXXX", (), {"encoding": encoding, "desc": desc, "text": text})(),
    )
    monkeypatch.setattr(metadata, "Encoding", type("FakeEncoding", (), {"UTF8": 3}))

    changed, changed_fields = metadata.apply_text_repairs_to_file(
        Path("C:/Music/test.mp3"),
        {"title": "New Title", "exception_type": "Non-album rarity"},
    )

    assert changed is True
    assert changed_fields == ["title", "exception_type"]
    assert save_events == ["easy.save", "full.save"]


def test_apply_text_repairs_writes_genre_through_the_standard_tag_path(monkeypatch):
    save_events: list[str] = []
    easy_audio = _FakeEasyAudio(save_events)
    monkeypatch.setattr(metadata, "MutagenFile", lambda _path, easy=False: easy_audio)

    changed, changed_fields = metadata.apply_text_repairs_to_file(
        Path("C:/Music/test.mp3"),
        {"genre": "Art Rock"},
    )

    assert changed is True
    assert changed_fields == ["genre"]
    assert easy_audio["genre"] == ["Art Rock"]
    assert save_events == ["easy.save"]


def test_apply_text_repairs_round_trips_every_exposed_physical_field(tmp_path: Path):
    track_path = tmp_path / "all-fields.mp3"
    _generate_tagged_mp3(track_path, album_rating=4)

    from mutagen.id3 import ID3, TIT3

    original_tags = ID3(track_path)
    original_tags.add(TIT3(encoding=3, text=["Track Subtitle"]))
    original_tags.save(track_path)

    repairs = {
        "artist": "Edited Artist",
        "album_artist": "Edited Album Artist",
        "album": "Edited Album",
        "title": "Edited Track",
        "genre": "Progressive Folk",
        "year": "2026",
        "track_number": "7",
        "disc_number": "2",
        "edition": "Anniversary Edition",
        "album_rating": "8",
    }

    changed, changed_fields = metadata.apply_text_repairs_to_file(track_path, repairs)

    assert changed is True
    assert set(changed_fields) == set(repairs)

    physical_tags = ID3(track_path)
    assert [str(value) for value in physical_tags.getall("TXXX:Album Edition")[0].text] == [
        "Anniversary Edition"
    ]
    assert [str(value) for value in physical_tags.getall("TIT3")[0].text] == [
        "Track Subtitle"
    ]

    parsed = metadata.read_metadata_for_file(track_path)
    assert {
        "artist": parsed["artist"],
        "album_artist": parsed["album_artist"],
        "album": parsed["album"],
        "title": parsed["title"],
        "genre": parsed["genre"],
        "year": str(parsed["year"]),
        "track_number": str(parsed["track_number"]),
        "disc_number": str(parsed["disc_number"]),
        "edition": parsed["edition"],
        "album_rating": str(parsed["album_rating"]),
    } == repairs

    blank_repairs = {
        "album": "",
        "genre": "",
        "edition": "",
        "album_rating": "",
    }
    changed, changed_fields = metadata.apply_text_repairs_to_file(
        track_path,
        blank_repairs,
    )

    assert changed is True
    assert set(changed_fields) == set(blank_repairs)
    parsed = metadata.read_metadata_for_file(track_path)
    assert parsed["album"] == ""
    assert parsed["genre"] is None
    assert parsed["edition"] is None
    assert parsed["album_rating"] is None


def test_apply_text_repairs_raises_when_reopened_value_does_not_match(monkeypatch):
    save_events: list[str] = []
    writable_audio = _FakeEasyAudio(save_events)
    stale_audio = _FakeEasyAudio(save_events)
    stale_audio["title"] = ["Old Title"]
    opened = iter((writable_audio, stale_audio))
    monkeypatch.setattr(metadata, "MutagenFile", lambda _path, easy=False: next(opened))

    with pytest.raises(RuntimeError, match="title"):
        metadata.apply_text_repairs_to_file(
            Path("C:/Music/test.mp3"),
            {"title": "New Title"},
        )


@pytest.mark.parametrize(
    ("raw_rating", "expected"),
    [
        (1, 1),
        (7, 7),
        (10, 10),
        ("7", 7),
        (b"7", 7),
        (["7"], 7),
        (80, 8),
        ("80", 8),
        (204, 8),
        ("8/10", 8),
        ("rating: 8", 8),
    ],
)
def test_extract_album_rating_preserves_supported_normalized_file_tag_formats(
    raw_rating,
    expected,
):
    assert metadata.extract_album_rating({"album_rating": raw_rating}) == expected


@pytest.mark.parametrize(
    "raw_rating",
    [
        None,
        "",
        "undefined",
        "null",
        0,
        "0",
        -7,
        256,
        1000,
        "8 10",
        [],
    ],
)
def test_extract_album_rating_strictly_rejects_invalid_cached_values(raw_rating):
    assert metadata.extract_album_rating({"album_rating": raw_rating}) is None


def test_read_metadata_for_generated_mp3_parses_real_id3_album_rating_txxx(
    tmp_path: Path,
):
    track_path = tmp_path / "01 - Kia Hora Te Marino.mp3"
    _generate_tagged_mp3(track_path, album_rating=9)

    parsed = metadata.read_metadata_for_file(track_path)

    assert parsed["album"] == "Calling All Dawns"
    assert parsed["album_artist"] == "Christopher Tin"
    assert parsed["genre"] == "Classical Crossover"
    assert parsed["album_rating"] == 9
    assert parsed["metadata_schema_version"] == metadata.FILE_METADATA_SCHEMA_VERSION == 10
    assert parsed["codec"] == "MP3"
    assert parsed["bitrate"] > 0
    assert parsed["sample_rate"] == 44_100
    assert parsed["bit_depth"] is None

def test_read_editable_tag_values_returns_exact_blanks_and_requested_fields(monkeypatch):
    audio = {
        "artist": ["Folkstone"],
        "albumartist": ["Folkstone"],
        "title": ["Track"],
        "tracknumber": ["03/12"],
        "albumrating": ["9"],
    }
    monkeypatch.setattr(metadata, "MutagenFile", lambda _path, easy=True: audio)

    values = metadata.read_editable_tag_values(
        Path("X:/SyntheticMusic/Fictional Artist/track.mp3"),
        {"album", "artist", "track_number", "album_rating"},
    )

    assert values == {
        "album": "",
        "artist": "Folkstone",
        "track_number": "03/12",
        "album_rating": "9",
    }


def test_apply_text_repairs_round_trips_release_structure_fields(tmp_path: Path):
    track_path = tmp_path / "release-fields.mp3"
    _generate_tagged_mp3(track_path, album_rating=4)

    repairs = {
        "disc_number": "3",
        "total_discs": "4",
        "disc_subtitle": "Act III",
        "album_type": "Compilation",
        "label": "Decca Records",
        "catalog_number": "452 496-2",
        "barcode": "028945249629",
        "musicbrainz_release_id": "52c82ec2-c9e1-4906-bcce-47451d5b4519",
        "musicbrainz_release_group_id": "4724dbc4-9f8a-3050-863f-5d12e871dc4b",
        "composer": "Wolfgang Amadeus Mozart",
    }

    changed, changed_fields = metadata.apply_text_repairs_to_file(track_path, repairs)

    assert changed is True
    assert set(changed_fields) == set(repairs)
    assert metadata.read_editable_tag_values(track_path, set(repairs)) == repairs
    assert metadata.read_metadata_for_file(track_path)["album_type"] == "Compilation"

    from mutagen.id3 import ID3

    physical_tags = ID3(track_path)
    assert [str(value) for value in physical_tags.getall("TPOS")[0].text] == ["3/4"]
    assert [str(value) for value in physical_tags.getall("TSST")[0].text] == ["Act III"]


def test_read_metadata_strips_nul_from_every_tag_value(monkeypatch, tmp_path):
    from music_app.services import metadata

    track = tmp_path / "01 - Track.flac"
    track.write_bytes(b"fixture")
    monkeypatch.setattr(metadata, "read_tags", lambda _path: {
        "title": "Bad\x00Title", "album": "Album\x00", "artist": "Artist\x00Name", "albumartist": "Artist\x00Name",
        "tracknumber": "1",
    })
    entry = metadata.read_metadata_for_file(track)
    assert entry["title"] == "Bad; Title"
    assert entry["album"] == "Album"
    assert all("\x00" not in str(value) for value in entry.values())
    assert all("\x00" not in name for name in entry["artists"])


def test_read_metadata_exposes_embedded_cue_text_through_the_existing_adapter(monkeypatch, tmp_path):
    from music_app.services import metadata

    track = tmp_path / "image.flac"
    track.write_bytes(b"fixture")
    cue_text = 'FILE "image.flac" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00'
    monkeypatch.setattr(metadata, "read_tags", lambda _path: {
        "title": "Image", "album": "Album", "artist": "Artist", "cuesheet": [cue_text],
    })

    assert metadata.read_metadata_for_file(track)["embedded_cue"] == cue_text


def test_unchanged_file_from_an_older_reader_takes_only_a_versions_declared_fields(monkeypatch):
    current = metadata.FILE_METADATA_SCHEMA_VERSION
    monkeypatch.setattr(metadata, "FILE_METADATA_SCHEMA_VERSION", current + 1)
    monkeypatch.setitem(metadata.FILE_METADATA_SCHEMA_CHANGES, current + 1, {
        "fields": ("label",), "requires_file_read": True,
    })
    stored = {"album": "Stored Album", "cover_path": "cover.jpg", "metadata_schema_version": current}
    fresh = {"album": "Read Album", "label": "Label", "metadata_schema_version": current + 1}
    assert metadata.schema_upgrade_requires_file_read(stored) is True

    assert metadata.upgrade_stored_file_entry(stored, fresh) == {
        **stored, "label": "Label", "metadata_schema_version": current + 1,
    }


def test_historical_reader_versions_replace_the_whole_entry():
    stored = {"album": "Unknown Album", "cover_path": "cover.jpg", "metadata_schema_version": 2}
    fresh = {"album": "Read Album", "metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION}
    assert metadata.upgrade_stored_file_entry(stored, fresh) == fresh


def test_a_derivation_only_reader_version_upgrades_without_reading(monkeypatch):
    current = metadata.FILE_METADATA_SCHEMA_VERSION
    monkeypatch.setattr(metadata, "FILE_METADATA_SCHEMA_VERSION", current + 1)
    monkeypatch.setitem(metadata.FILE_METADATA_SCHEMA_CHANGES, current + 1, {
        "fields": ("title_sort",), "requires_file_read": False,
        "derive": lambda entry: {"title_sort": str(entry["title"]).casefold()},
    })
    stored = {"title": "Fugata", "metadata_schema_version": current, "release_date": None, "compilation_tag": None}

    assert metadata.schema_upgrade_requires_file_read(stored) is False
    assert metadata.upgrade_stored_file_entry(stored) == {
        **stored, "title_sort": "fugata", "metadata_schema_version": current + 1,
    }


@pytest.mark.parametrize("version", [None, 1, "6", metadata.FILE_METADATA_SCHEMA_VERSION + 1])
def test_unknown_reader_versions_are_replaced_by_a_fresh_read(version):
    stored = {"title": "Old", "metadata_schema_version": version}
    fresh = {"title": "New", "metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION}
    assert metadata.schema_upgrade_requires_file_read(stored) is True
    assert metadata.upgrade_stored_file_entry(stored, fresh) == fresh

@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("??", None, id="lost-japanese"),
        pytest.param("? ? / ?", None, id="lost-with-separators"),
        pytest.param("? and the Mysterians", "? and the Mysterians", id="real-name-with-question-mark"),
        pytest.param("Bj\u00f6rk", "Bj\u00f6rk", id="genuine-latin-1"),
        pytest.param("\u00e5\u00a4\u00a9\u00e9\u2013\u20ac", "\u00e5\u00a4\u00a9\u00e9\u2013\u20ac", id="not-latin-1-bytes"),
        pytest.param("\u00c3\u00a9milie Simon", "\u00e9milie Simon", id="utf-8-in-latin-1-frame"),
        pytest.param("\u00e5\u00a4\u00a9\u00e9\u0096\u0080", "\u5929\u9580", id="japanese-utf-8-in-latin-1-frame"),
        # NUL-separated tag values arrive joined with "; "; a lost value among them is dropped.
        pytest.param("??; \u5929\u9580", "\u5929\u9580", id="lost-value-before-nul-separated-name"),
        pytest.param("\u5929\u9580; ??", "\u5929\u9580", id="lost-value-after-nul-separated-name"),
        pytest.param("Air;  Beck", "Air;  Beck", id="separated-names-unchanged"),
    ],
)
def test_repair_artist_text_recovers_or_rejects_damaged_credits(raw, expected):
    assert metadata.repair_artist_text(raw) == expected


def test_lost_character_track_artist_uses_the_album_artist(tmp_path):
    from mutagen.id3 import ID3, TALB, TIT2, TPE1, TPE2

    path = tmp_path / "01 - Main Theme.mp3"
    path.write_bytes((b"\xff\xfb\x90\x64" + bytes(413)) * 400)
    tags = ID3()
    tags.add(TPE1(encoding=0, text=["??"]))
    tags.add(TPE2(encoding=3, text=["\u5929\u9580"]))
    tags.add(TALB(encoding=0, text=["She and Her Cat"]))
    tags.add(TIT2(encoding=0, text=["Main Theme"]))
    tags.save(path)

    entry = metadata.read_metadata_for_file(path)

    assert entry["album_artist"] == "\u5929\u9580"
    assert entry["artist"] == "\u5929\u9580"
    assert entry["artists"] == ["\u5929\u9580"]
    assert entry["text_corrections"] == {"artist": {"original": "??", "corrected": "\u5929\u9580", "kind": "lost_characters"}}


def test_a_lost_value_beside_a_nul_separated_name_is_never_an_artist(monkeypatch, tmp_path):
    path = tmp_path / "01 - Main Theme.mp3"
    path.touch()
    tags = {"albumartist": ["??\x00天門"], "artist": ["??\x00天門"], "title": ["Main Theme"]}
    monkeypatch.setattr(metadata, "MutagenFile", lambda _path: SimpleNamespace(tags=tags))

    entry = metadata.read_metadata_for_file(path)

    assert (entry["album_artist"], entry["artist"], entry["artists"]) == ("天門", "天門", ["天門"])
    assert entry["text_corrections"] == {
        "artist": {"original": "??; 天門", "corrected": "天門", "kind": "lost_characters"},
        "album_artist": {"original": "??; 天門", "corrected": "天門", "kind": "lost_characters"},
    }


def test_stored_v6_nul_joined_lost_credits_upgrade_to_the_readable_name():
    # Reader version 6 with NUL handling (main #161) stored NUL-separated values joined with "; ".
    stored = {
        "album_artist": "??; 天門", "artist": "??; 天門", "artists": ["??; 天門"],
        "title": "Main Theme", "metadata_schema_version": 6, "release_date": None, "compilation_tag": None,
    }
    assert metadata.schema_upgrade_requires_file_read(stored) is False
    upgraded = metadata.upgrade_stored_file_entry(stored)
    assert (upgraded["album_artist"], upgraded["artist"], upgraded["artists"]) == ("天門", "天門", ["天門"])


def test_stored_v6_lost_featured_credit_is_dropped_without_opening_the_file(monkeypatch):
    def no_file_io(*_args, **_kwargs):
        raise AssertionError("a stored v6 entry must upgrade without file I/O")

    for name in ("read_metadata_for_file", "read_tags", "cue_album_tags", "MutagenFile", "Path"):
        monkeypatch.setattr(metadata, name, no_file_io)
    stored = {
        "path": "Album Artist/Album/01.mp3", "album_artist": "Album Artist", "artist": "??", "artists": ["??"],
        "title": "Intro", "metadata_schema_version": 6, "release_date": None, "compilation_tag": None,
    }

    assert metadata.schema_upgrade_requires_file_read(stored) is False
    upgraded = metadata.upgrade_stored_file_entry(stored)

    assert (upgraded["album_artist"], upgraded["artist"], upgraded["artists"]) == (
        "Album Artist", "Album Artist", ["Album Artist"],
    )
    assert upgraded["text_corrections"] == {
        "artist": {"original": "??", "corrected": "Album Artist", "kind": "lost_characters"},
    }
    assert upgraded["metadata_schema_version"] == metadata.FILE_METADATA_SCHEMA_VERSION
    assert metadata.file_metadata_schema_is_current(upgraded) is True
    # The CUE and audio fields stay "not read yet" until the file's next read.
    assert not set(metadata.FIELDS_FILLED_ON_READ) & set(upgraded)


def test_stored_v6_upgrade_derives_credits_and_reads_only_declared_scan_fields():
    stored = {
        "album_artist": "\u5929\u9580", "artist": "??", "artists": ["??"], "title": "Main Theme",
        "metadata_schema_version": 6, "release_date": None, "compilation_tag": None,
    }
    assert metadata.schema_upgrade_requires_file_read(stored) is False
    upgraded = metadata.upgrade_stored_file_entry(stored, {
        "title": "Fresh title must not replace stored title",
        "embedded_cue": "FILE image.flac WAVE",
        "metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION,
    })
    assert upgraded == {
        **stored, "artist": "\u5929\u9580", "artists": ["\u5929\u9580"],
        "metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION,
        "embedded_cue": "FILE image.flac WAVE",
        "codec": None, "bitrate": None, "sample_rate": None, "bit_depth": None,
        "text_corrections": {"artist": {"original": "??", "corrected": "\u5929\u9580", "kind": "lost_characters"}},
    }
    assert metadata.entry_with_original_tag_text(upgraded)["artist"] == "??"


@pytest.mark.parametrize(
    ("credits", "expected"),
    [
        pytest.param({"album_artist": "Air", "artists": ["Air"]}, None, id="readable"),
        pytest.param(
            {"album_artist": "\u00c3\u00a9milie Simon", "artists": ["\u00c3\u00a9milie Simon"]},
            {
                "artist": {"original": "\u00c3\u00a9milie Simon", "corrected": "\u00e9milie Simon", "kind": "decoded"},
                "album_artist": {"original": "\u00c3\u00a9milie Simon", "corrected": "\u00e9milie Simon", "kind": "decoded"},
            },
            id="decoded",
        ),
        # Both credits lost: the display is a placeholder, never written to tags.
        pytest.param({"album_artist": "??", "artists": ["??"]}, None, id="placeholder-is-not-a-correction"),
    ],
)
def test_display_corrections_record_what_the_tags_say(credits, expected):
    assert metadata.derive_readable_artist_credits(credits).get("text_corrections") == expected


def test_a_read_records_the_lost_track_artist_but_never_adds_an_album_artist_tag(tmp_path):
    from mutagen.id3 import ID3, TALB, TIT2, TPE1

    path = tmp_path / "01 - Theme.mp3"
    path.write_bytes((b"\xff\xfb\x90\x64" + bytes(413)) * 400)
    tags = ID3()
    tags.add(TPE1(encoding=0, text=["\u00c3\u00a9milie Simon"]))
    tags.add(TALB(encoding=0, text=["Mue"]))
    tags.add(TIT2(encoding=0, text=["Theme"]))
    tags.save(path)

    entry = metadata.read_metadata_for_file(path)

    assert entry["album_artist"] == "\u00e9milie Simon"
    assert set(entry["text_corrections"]) == {"artist"}


def _silent_wav(path):
    import wave

    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(8000)
        output.writeframes(b"\x00\x00" * 800)


def test_untagged_cue_image_takes_artist_album_date_and_genre_from_its_cue_sheet(tmp_path):
    # Owner 2026-11-17: image rips keep their tags in the .cue, so the app must read them there.
    from music_app.services.metadata import read_metadata_for_file

    image = tmp_path / "image.wav"
    _silent_wav(image)
    (tmp_path / "album.cue").write_bytes((
        'REM GENRE "Rock"\nREM DATE 1996\nPERFORMER "ДДТ"\nTITLE "Рождённый в СССР"\n'
        'FILE "image.wav" WAVE\n  TRACK 01 AUDIO\n    TITLE "Один"\n    INDEX 01 00:00:00\n'
    ).encode("cp1251"))

    metadata = read_metadata_for_file(image)

    assert metadata["album"] == "Рождённый в СССР"
    assert metadata["album_artist"] == "ДДТ"
    assert metadata["artist"] == "ДДТ"
    assert metadata["year"] == 1996
    assert metadata["genre"] == "Rock"


def test_cue_sheet_never_overrides_tags_written_in_the_audio_file_or_another_files_sheet(tmp_path, monkeypatch):
    from music_app.services import metadata as metadata_module

    image = tmp_path / "image.wav"
    _silent_wav(image)
    (tmp_path / "album.cue").write_text(
        'PERFORMER "Cue Artist"\nTITLE "Cue Album"\nFILE "image.wav" WAVE\n'
        '  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n', encoding="utf-8")
    real_read_tags = metadata_module.read_tags
    monkeypatch.setattr(metadata_module, "read_tags", lambda path: {
        **real_read_tags(path), "album": ["Tagged Album"], "albumartist": ["Tagged Artist"],
    })
    tagged = metadata_module.read_metadata_for_file(image)
    assert (tagged["album"], tagged["album_artist"]) == ("Tagged Album", "Tagged Artist")

    other = tmp_path / "other.wav"
    _silent_wav(other)
    monkeypatch.setattr(metadata_module, "read_tags", real_read_tags)
    assert metadata_module.cue_album_tags(other) == {}, "a CUE sheet only describes the files it plays"


@pytest.mark.parametrize("tags, expected", [
    ({"tracknumber": ["2/12"]}, 12),
    ({"tracknumber": ["3"], "TRACKTOTAL": ["9"]}, 9),
    ({"tracknumber": ["3"], "totaltracks": ["7"]}, 7),
    ({"tracknumber": ["4/0"]}, None),
    ({"tracknumber": ["5"]}, None),
])
def test_scan_reads_the_album_track_total(monkeypatch, tmp_path, tags, expected):
    """Owner (2026-11-24): an album is complete when its numbers run 1..N and match the track total where a
    tag carries one ("n/m", TRACKTOTAL or TOTALTRACKS)."""
    path = tmp_path / "song.mp3"
    path.touch()
    tags = {"album": ["Fixture Album"], "albumartist": ["Fixture Artist"], "title": ["Song"], **tags}
    monkeypatch.setattr(metadata, "MutagenFile", lambda _path: SimpleNamespace(tags=tags))

    entry = metadata.read_metadata_for_file(path)

    assert entry["total_tracks"] == expected
    assert entry["track_number"] == int(tags["tracknumber"][0].split("/")[0])


def test_file_free_repair_returns_only_entries_whose_tags_the_upgrade_changes():
    from music_app.services.metadata import repair_stored_entry_without_read, stored_upgrade_changed_tags

    base = {"path": "a.mp3", "album_artist": "Album Artist", "title": "Song", "metadata_schema_version": 6,
            "release_date": None, "compilation_tag": None}
    lost = {**base, "artist": "??", "artists": ["??"]}
    clean = {**base, "artist": "Album Artist", "artists": ["Album Artist"]}

    repaired = repair_stored_entry_without_read(lost)
    assert repaired["artists"] == ["Album Artist"] and repaired["text_corrections"]["artist"]["original"] == "??"
    # A version-only upgrade (text_corrections None reads as the absent key) is no tag change.
    assert repair_stored_entry_without_read(clean) is None
    assert stored_upgrade_changed_tags(clean, {**clean, "metadata_schema_version": 9, "text_corrections": None}) is False
    # An entry that needs a read, or is current, is never repaired without one.
    assert repair_stored_entry_without_read({**lost, "metadata_schema_version": 5}) is None
    assert repair_stored_entry_without_read({**repaired}) is None


# Credits as entries stored before scans split them: (stored artist value, album artist).
_STORED_WHOLE_CREDITS = [
    ("Owner feat. Guest", "Owner"), ("Owner FEAT Guest", "Owner"), ("Owner feat Guest", "Owner"),
    ("Owner Feat. Guest", "Owner"), ("Owner   featuring    Guest", "Owner"), ("Owner with Guest", "Owner"),
    ("Owner vs Guest", "Owner"), ("Owner x Guest", "Owner"), ("Owner;Guest", "Owner"), ("Guest;Owner", "Owner"),
    ("Jason Derulo; Adam Levine", "Maroon 5"), ("Guest feat. Owner", "Owner"), ("Other feat. Guest", "Owner"),
    ("25 / 17", "25 / 17"), ("25/17", "Owner"), ("25 /17", "Owner"), ("Ногу Свело! feat 25 / 17", "Ногу Свело!"),
    ("Charlotte Wessels / Simone Simons", "Charlotte Wessels"), ("Jordsjø / Breidablik", "Jordsjø / Breidablik"),
    ("Alpha / Beta", "Gamma"), ("To/Die/For", "To"), ("Fire & Ash", "Fire"), ("Earth, Wind & Fire", "Earth"),
    ("Me and That Man", "Me"), ("Owner", "Owner"), ("Xavier Reedham", "Owner"), ("Max Rowanson", "Max"),
    ("Owner featuringGuest", "Owner"), ("Owner feat. Guest / Partner", "Owner"), ("Björk", "Owner"), ("Beyoncé feat. Jay-Z", "Beyoncé"),
]


def _stored_whole(credit, owner, *values):
    return {"album_artist": owner, "artist": credit, "artists": list(values or (credit,)), "title": "Song",
            "metadata_schema_version": 9, "release_date": None, "compilation_tag": None}


@pytest.mark.parametrize(("credit", "owner"), _STORED_WHOLE_CREDITS)
def test_the_reader_10_step_splits_a_stored_credit_exactly_as_a_fresh_read_does(credit, owner):
    from music_app.services.artist_credits import credit_may_split

    # A stored entry holds readable text: its read already repaired it (reader 7).
    assert metadata.repair_artist_text(credit) == credit
    stored = _stored_whole(credit, owner)
    fresh_artists = metadata.derive_readable_artist_credits(stored)["artists"]
    upgraded = metadata.upgrade_stored_file_entry(stored)

    assert upgraded["artists"] == fresh_artists
    # Both directions: whatever a fresh read changes passes the filter, and what the filter skips no read changes.
    if fresh_artists != [credit]:
        assert credit_may_split(credit)
    if not credit_may_split(credit):
        assert fresh_artists == [credit] and metadata.split_stored_artist_credits(stored) == {}
    # Only the artists list moves: the tag's own text and its corrections stay as stored.
    assert {key: value for key, value in upgraded.items() if key not in {"artists", "metadata_schema_version"}} == {
        key: value for key, value in stored.items() if key not in {"artists", "metadata_schema_version"}
    }


def test_the_reader_10_step_splits_several_stored_values_only_when_one_carries_a_separator():
    # Without a separator several values stay exactly as stored: dropping duplicates alone is no part of the step.
    several = _stored_whole("Guest & Owner", "Owner", "Guest", "owner", "Guest")
    assert metadata.split_stored_artist_credits(several) == {}
    assert metadata.repair_stored_entry_without_read(several) is None
    # With one, the values split as a read splits them, which also drops a member spelled twice.
    marked = _stored_whole("Owner feat. Guest & Owner", "Owner", "Owner feat. Guest", "owner", "Guest")
    upgraded = metadata.upgrade_stored_file_entry(marked)["artists"]
    assert upgraded == metadata.derive_readable_artist_credits(marked)["artists"] == ["Owner", "Guest"]


@pytest.mark.parametrize("version", range(1, metadata.FILE_METADATA_SCHEMA_VERSION + 2))
def test_the_oldest_read_free_version_is_where_a_stored_entry_stops_needing_a_read(version):
    entry = {"metadata_schema_version": version, "release_date": None, "compilation_tag": None}
    needs_read = version < metadata.OLDEST_READ_FREE_SCHEMA_VERSION or version > metadata.FILE_METADATA_SCHEMA_VERSION
    assert metadata.schema_upgrade_requires_file_read(entry) is needs_read


def test_the_reader_10_step_keeps_the_tag_text_and_corrections_of_an_entry_read_after_the_rule():
    corrections = {"album_artist": {"original": "Owner", "corrected": "Owner", "kind": "decoded"}}
    whole = {**_stored_whole("Owner feat. Guest", "Owner"), "text_corrections": corrections}
    upgraded = metadata.upgrade_stored_file_entry(whole)
    assert upgraded == {**whole, "artists": ["Owner", "Guest"],
                        "metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION}

    corrections = {"artist": {"original": "Owner feat. Guest", "corrected": "Owner feat. Guest", "kind": "decoded"}}
    split = {**_stored_whole("Owner feat. Guest", "Owner", "Owner", "Guest"), "text_corrections": corrections}
    upgraded = metadata.upgrade_stored_file_entry(split)
    assert upgraded == {**split, "metadata_schema_version": metadata.FILE_METADATA_SCHEMA_VERSION}
    assert metadata.stored_upgrade_changed_tags(split, upgraded) is False
    assert metadata.repair_stored_entry_without_read(split) is None


@pytest.mark.parametrize("entries", [1_000, 10_000])
def test_the_reader_10_step_splits_only_credits_with_a_separator(monkeypatch, entries):
    calls = []
    split = metadata._split_artist_credits
    monkeypatch.setattr(metadata, "_split_artist_credits", lambda *args: calls.append(args) or split(*args))
    marked = 25
    stored = [
        _stored_whole(f"Artist {index} feat. Guest" if index < marked else f"Artist {index}", f"Artist {index}")
        for index in range(entries)
    ]

    changed = [entry for entry in stored if metadata.stored_upgrade_changed_tags(entry, metadata.upgrade_stored_file_entry(entry))]

    assert len(calls) == marked
    assert len(changed) == marked
