"""A scan publishes every CUE whose audio it indexed and records the one it cannot (real Postgres).

Owner, sandbox5 2026-12-09: a full scan failed in finalizing with "Valid CUE persistence requires an indexed
physical source." and Recent stayed empty. Every one of its 8 valid sheets plays an image rip whose album and
artist live only in the sheet. Read beside its sheet, such an image takes the sheet's album (CUE-ARTIST-01), so
the same scan persists the sheet's tracks. A sheet whose audio still has no album in the library cannot become
virtual tracks, since a CUE track belongs to its image's album: that one sheet is stored with the problem, the
rest of the scan publishes, and the pass that indexes the image's album persists the sheet.
"""

from __future__ import annotations

from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

_SHEET = """PERFORMER "Owner"
TITLE "{title}"
FILE "image.flac" WAVE
  TRACK 01 AUDIO
    TITLE "First"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Second"
    INDEX 01 00:10:00
"""


def _image_with_sheet(fixture, folder: str, *, album: str):
    image = fixture.entry(f"Owner/{folder}/image.flac", album=album)
    image["duration_seconds"] = 20
    Path(image["path"]).with_name("image.cue").write_text(_SHEET.format(title=folder), encoding="utf-8")
    return image


def _scan_candidates(fixture, entries):
    from music_app.services.library_indexing import discover_cue_sources

    return discover_cue_sources(
        Path(fixture.roots[0]["path"]),
        [Path(entry["path"]).with_name("image.cue") for entry in entries],
        metadata_by_path={entry["path"]: entry for entry in entries},
        supported_extensions={".flac"},
        root_id=fixture.roots[0]["id"],
    )


def _publish_scan(fixture, entries, monkeypatch):
    """A full scan's final publication: its inventory, then the CUE sheets its walk found (cache.py)."""
    from music_app.services import cache, gallery_projection_postgres

    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: fixture.adapter)
    # The queued whole-library gallery refresh runs off this thread; the scan's own publication is under test.
    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh",
                        lambda *_args, **_kwargs: None)
    cache.save_cache_to_disk_for_config(
        fixture.config, {entry["path"]: entry for entry in entries}, "watcher-repair", 1.0,
        observed_library_root_ids={root["id"] for root in fixture.roots},
        cue_candidates=_scan_candidates(fixture, [entry for entry in entries if entry["path"].endswith("image.flac")]),
    )


def _cue_state(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        programs = {
            row["source_identity"]: row
            for row in connection.execute("""
                select source_identity, is_valid, is_active, problems
                from library.cue_programs order by id
            """).fetchall()
        }
        tracks = connection.execute("""
            select program.source_identity, track.title, album.title as album
            from library.cue_track_segments segment
            join library.cue_programs program on program.id = segment.program_id and program.is_active
            join library.local_tracks track on track.id = segment.track_id
            join library.local_albums album on album.id = track.album_id
            order by program.source_identity, segment.program_ordinal
        """).fetchall()
        albums = {row["title"] for row in connection.execute("select title from library.local_albums").fetchall()}
    return programs, [tuple(row.values()) for row in tracks], albums


def test_live_a_full_scan_persists_a_cue_beside_its_image_in_the_same_scan(watcher_repair_inventory, monkeypatch):
    """Sandbox5 2026-12-09: every valid CUE of the owner's full scan, the 4-Tone test fixture included, found no
    album for its image. Each image (an untagged WAV or FLAC) was stored as an untagged loose file by a reader
    without CUE support, and its unchanged file was reused, so it never took its sheet's album. The real walk
    reads it again beside its sheet; its folder publishes as a progressive batch, then the final publication
    reconciles the sheet. The sheet's tracks persist in that same scan."""
    from music_app.services import library_indexing
    from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION, cue_album_tags

    fixture = watcher_repair_inventory
    root = Path(fixture.roots[0]["path"])
    image = root / "AlbumHaven-CUE-4-Tone-Fixture" / "AlbumHaven-CUE-4-Tone.flac"
    image.parent.mkdir(parents=True)
    image.write_bytes(b"synthetic audio")
    image.with_suffix(".cue").write_text(
        'PERFORMER "Album Haven Synthetic Test"\nTITLE "Four Tone"\nFILE "AlbumHaven-CUE-4-Tone.flac" WAVE\n'
        '  TRACK 01 AUDIO\n    TITLE "Thin Low Sine"\n    INDEX 01 00:00:00\n'
        '  TRACK 02 AUDIO\n    TITLE "Warm Harmonic Stack"\n    INDEX 01 00:10:00\n',
        encoding="utf-8",
    )

    def entry(album, artist):
        return {"path": str(image), "title": image.stem, "album": album, "artist": artist, "album_artist": artist,
                "artists": [artist], "release_date": None, "compilation_tag": None, "embedded_cue": None,
                "mtime": image.stat().st_mtime, "size": image.stat().st_size, "cover_path": None,
                "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION, "duration_seconds": 20,
                "track_number": 1, "disc_number": 1, "year": None, "edition": "", "exception_type": None,
                "library_root_id": fixture.roots[0]["id"], "library_root_category": "main_library"}

    # Published before as an untagged loose file: no album row holds it.
    stored = entry("", "Unknown Artist")
    fixture.seed(stored)

    # The image file has no tags of its own; the production reader fills its album and artist from the sheet.
    def read(path):
        tags = cue_album_tags(path)
        return entry(tags["album"][0], tags["albumartist"][0])

    monkeypatch.setattr(library_indexing, "read_metadata_for_file", read)
    scan_state = {"file_cache": {str(image): stored}}

    def publish_batch(root_id, folders, _complete, _changed):
        entries = {path: entry for folder in folders.values() for path, entry in folder.items()}
        if entries:
            fixture.adapter.persist_targeted_inventory_mutation(root_id=root_id, active_file_entries=entries)

    file_cache, _last_scan = library_indexing.scan_library_file_cache(
        scan_state, roots=[root], supported_extensions={".flac"}, image_extensions=set(), exception_overrides={},
        root_definitions=fixture.roots, on_entries_ready=publish_batch,
    )
    assert file_cache[str(image)]["album"] == "Four Tone"
    _publish_walked_scan(fixture, file_cache, scan_state["_cue_source_candidates"], monkeypatch)

    programs, tracks, _albums = _cue_state(fixture)
    sheet = "AlbumHaven-CUE-4-Tone-Fixture/AlbumHaven-CUE-4-Tone.cue"
    assert (programs[sheet]["is_valid"], programs[sheet]["is_active"], programs[sheet]["problems"]) == (True, True, [])
    assert tracks == [(sheet, "Thin Low Sine", "Four Tone"), (sheet, "Warm Harmonic Stack", "Four Tone")]


def _publish_walked_scan(fixture, file_cache, cue_candidates, monkeypatch):
    from music_app.services import cache, gallery_projection_postgres

    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda _config: fixture.adapter)
    monkeypatch.setattr(gallery_projection_postgres, "schedule_full_gallery_projection_refresh",
                        lambda *_args, **_kwargs: None)
    cache.save_cache_to_disk_for_config(
        fixture.config, file_cache, "watcher-repair", 1.0,
        observed_library_root_ids={root["id"] for root in fixture.roots}, cue_candidates=tuple(cue_candidates),
    )


def test_live_a_scan_publishes_its_cues_and_records_the_one_whose_audio_has_no_album(
    watcher_repair_inventory, monkeypatch,
):
    fixture = watcher_repair_inventory
    tagged = _image_with_sheet(fixture, "Tagged Rip", album="Tagged Rip")
    untagged = _image_with_sheet(fixture, "Untagged Rip", album="")
    plain = fixture.entry("Owner/Plain Album/01.flac", album="Plain Album")

    # The scan finishes: the image's album is written by the same publication that reconciles its sheet.
    _publish_scan(fixture, [tagged, untagged, plain], monkeypatch)

    programs, tracks, albums = _cue_state(fixture)
    assert {"Tagged Rip", "Plain Album"} <= albums
    assert tracks == [
        ("Owner/Tagged Rip/image.cue", "First", "Tagged Rip"),
        ("Owner/Tagged Rip/image.cue", "Second", "Tagged Rip"),
    ]
    # The sheet whose audio has no album is stored with its problem, never as album-less tracks.
    skipped = programs.get("Owner/Untagged Rip/image.cue")
    assert skipped is not None, "the skipped CUE left no per-item problem"
    assert (skipped["is_valid"], skipped["is_active"]) == (False, False)
    assert skipped["problems"] == ["The audio file this CUE sheet plays has no album in the library."]

    # The owner tags the image; the next scan persists the sheet it skipped.
    untagged["album"] = "Untagged Rip"
    _publish_scan(fixture, [tagged, untagged, plain], monkeypatch)

    programs, tracks, _albums = _cue_state(fixture)
    retried = programs["Owner/Untagged Rip/image.cue"]
    assert (retried["is_valid"], retried["is_active"], retried["problems"]) == (True, True, [])
    assert tracks == [
        ("Owner/Tagged Rip/image.cue", "First", "Tagged Rip"),
        ("Owner/Tagged Rip/image.cue", "Second", "Tagged Rip"),
        ("Owner/Untagged Rip/image.cue", "First", "Untagged Rip"),
        ("Owner/Untagged Rip/image.cue", "Second", "Untagged Rip"),
    ]
