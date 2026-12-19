from __future__ import annotations

import hashlib
import io
from pathlib import Path
from types import SimpleNamespace

from music_app.services.cover_state import (
    apply_cover_selection_for_tracks,
    resolve_authoritative_album_track_paths,
    serialize_cover_gallery_payload,
)
from music_app.services import covers as covers_module
from music_app.services.covers import Image, image_dimensions


def test_authoritative_track_resolution_uses_album_key_without_scanning_unrelated_tracks():
    from music_app.services.library_album_index import publish_library_albums

    published = False

    class UnrelatedAlbum:
        key = "other::album"

        @property
        def tracks(self):
            # The publisher indexes every album; a request never walks them.
            if published:
                raise AssertionError("Unrelated album tracks must not be scanned")
            return [SimpleNamespace(path="N:/Music/Other/Album/01.mp3")]

    target = SimpleNamespace(
        key="artist::target album",
        tracks=[
            SimpleNamespace(path="N:/Music/Artist/Target/01.mp3"),
            SimpleNamespace(path="N:/Music/Artist/Target/02.mp3"),
        ],
    )
    library_state: dict[str, object] = {}
    publish_library_albums(library_state, [UnrelatedAlbum(), target])
    published = True

    assert resolve_authoritative_album_track_paths(
        library_state,
        {"N:/Music/Artist/Target/01.mp3"},
        album_key="artist::target album",
    ) == {
        "N:/Music/Artist/Target/01.mp3",
        "N:/Music/Artist/Target/02.mp3",
    }


def _write_jpeg(path: Path, color: tuple[int, int, int], *, size: tuple[int, int] = (12, 12)) -> None:
    assert Image is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG", quality=95)
    path.write_bytes(buffer.getvalue())


def test_cover_gallery_serializes_authoritative_unicode_path_sort_key(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(album_root / "z.jpg", (220, 40, 40))
    _write_jpeg(album_root / "ß.jpg", (40, 40, 220))

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    assert [item["relative_path"] for item in payload["local_covers"]] == ["ß.jpg", "z.jpg"]
    assert [item["sort_relative_path"] for item in payload["local_covers"]] == ["ss.jpg", "z.jpg"]


def test_cover_gallery_excludes_managed_preview_files(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    cover_path = album_root / "cover.jpg"
    managed_previews = (
        album_root / ".album-haven" / "cover_variants" / "aa" / "legacy.jpg",
        album_root / ".album-haven" / "v1" / "cover_variants" / "bb" / "current.jpg",
    )
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(cover_path, (220, 40, 40))
    for managed_preview in managed_previews:
        _write_jpeg(managed_preview, (40, 40, 220), size=(480, 480))

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={
            str(track_path): {
                "cover_path": str(cover_path),
                "remote_cover_url": "https://images.example/cover.jpg",
            }
        },
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    assert [item["candidate_cover_path"] for item in payload["local_covers"]] == [str(cover_path)]


def test_cover_gallery_includes_active_cover_outside_album_folder(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    active_cover = (tmp_path / "covers" / "active.jpg").resolve()
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(active_cover, (220, 40, 40))

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {"cover_path": str(active_cover)}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    assert payload["local_covers"] == [
        {
            "candidate_cover_path": str(active_cover),
            "filename": active_cover.name,
            "relative_path": active_cover.name,
            "sort_relative_path": active_cover.name,
            "width": 12,
            "height": 12,
            "resolution": "12x12",
            "is_squareish": True,
            "is_active": True,
            "area": 144,
            "depth": 0,
        }
    ]


def test_cover_gallery_keeps_active_selected_non_square_art_under_local(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    active_cover = album_root / "cover.jpg"
    other_art = album_root / "booklet.jpg"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(active_cover, (220, 40, 40), size=(20, 12))
    _write_jpeg(other_art, (40, 40, 220), size=(20, 12))

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {"cover_path": str(active_cover)}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    assert payload["selected_source_cover_path"] == str(active_cover)
    assert [item["candidate_cover_path"] for item in payload["local_covers"]] == [str(active_cover)]
    assert [item["candidate_cover_path"] for item in payload["other_art"]] == [str(other_art)]


def test_cover_gallery_excludes_external_managed_active_preview(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    managed_preview = (
        tmp_path / ".album-haven" / "v1" / "cover_variants" / "aa" / "active.jpg"
    ).resolve()
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(managed_preview, (220, 40, 40))

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {"cover_path": str(managed_preview)}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    assert payload["local_covers"] == []


def test_cover_gallery_hashes_local_duplicates_without_hashlib_file_digest(
    tmp_path: Path,
    monkeypatch,
):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    active_cover = album_root / "cover.jpg"
    duplicate_cover = album_root / "folder.jpg"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(active_cover, (220, 40, 40))
    duplicate_cover.write_bytes(active_cover.read_bytes())
    monkeypatch.delattr(hashlib, "file_digest", raising=False)

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {"cover_path": str(active_cover)}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    candidates = {item["candidate_cover_path"]: item for item in payload["local_covers"]}
    assert candidates[str(duplicate_cover)]["duplicate_of_cover_path"] == str(active_cover)


def test_cover_gallery_lists_every_generated_backup(tmp_path: Path):
    # Owner 2026-11-16: every real file is a choice, byte-identical copies included.
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    active_cover = album_root / "image.jpg"
    original_cover = album_root / "cover.jpg"
    redundant_backup = album_root / "cover-existing-2.jpg"
    unique_backup = album_root / "cover-existing-3.jpg"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(active_cover, (20, 60, 120))
    _write_jpeg(original_cover, (120, 40, 40))
    redundant_backup.write_bytes(original_cover.read_bytes())
    _write_jpeg(unique_backup, (40, 120, 40))
    active_revision = hashlib.sha256(active_cover.read_bytes()).hexdigest()

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={
            str(track_path): {
                "cover_path": str(active_cover),
                "cover_revision": active_revision,
                "selected_local_cover_source_path": str(active_cover),
            }
        },
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    paths = {item["candidate_cover_path"] for item in payload["local_covers"]}
    assert paths == {str(active_cover), str(original_cover), str(redundant_backup), str(unique_backup)}


def test_cover_gallery_keeps_selected_generated_backup(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    active_cover = album_root / "cover.jpg"
    selected_backup = album_root / "cover-existing-2.jpg"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(active_cover, (120, 40, 40))
    selected_backup.write_bytes(active_cover.read_bytes())
    revision = hashlib.sha256(active_cover.read_bytes()).hexdigest()

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={
            str(track_path): {
                "cover_path": str(active_cover),
                "cover_revision": revision,
                "selected_local_cover_source_path": str(selected_backup),
            }
        },
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    assert payload["selected_source_cover_path"] == str(selected_backup)
    # Owner 2026-11-16: a selected cover is never hidden or replaced by an identical one; cover.jpg keeps its card.
    assert sorted((item["candidate_cover_path"], item["is_active"]) for item in payload["local_covers"]) == sorted([
        (str(active_cover), True), (str(selected_backup), False),
    ])


def test_cover_gallery_prefers_persisted_selected_local_source_when_duplicate_hashes_match(
    tmp_path: Path,
):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    active_cover = album_root / "cover.jpg"
    older_duplicate = album_root / "Art" / "Back.jpg"
    selected_source = album_root / "Art" / "newly-added.jpg"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(active_cover, (220, 40, 40))
    older_duplicate.parent.mkdir(parents=True)
    older_duplicate.write_bytes(active_cover.read_bytes())
    selected_source.write_bytes(active_cover.read_bytes())
    revision = hashlib.sha256(active_cover.read_bytes()).hexdigest()

    def candidate(path: Path, *, active: bool = False) -> dict[str, object]:
        return {
            "path": str(path),
            "filename": path.name,
            "relative_path": str(path.relative_to(album_root)),
            "width": 12,
            "height": 12,
            "resolution": "12x12",
            "is_squareish": True,
            "is_active": active,
            "area": 144,
            "depth": len(path.relative_to(album_root).parts),
            "sha256": revision,
        }

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={
            str(track_path): {
                "cover_path": str(active_cover),
                "cover_revision": revision,
                "selected_local_cover_source_path": str(selected_source),
            }
        },
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
        local_inventory={
            "available": True,
            "complete": True,
            "candidates": [
                candidate(active_cover, active=True),
                candidate(older_duplicate),
                candidate(selected_source),
            ],
        },
    )

    assert payload["active_cover_path"] == str(active_cover)
    assert payload["selected_source_cover_path"] == str(selected_source)


def test_cover_gallery_keeps_the_cover_jpg_on_disk_when_the_saved_revision_names_another_file(
    tmp_path: Path,
):
    # A saved revision names the picture cover.jpg held when it was saved. Once cover.jpg holds another
    # picture, that revision no longer identifies a source: the cover.jpg card stays, active and selected.
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    active_cover = album_root / "cover.jpg"
    earlier_cover = album_root / "cover-existing-1.jpg"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(active_cover, (20, 40, 220))
    _write_jpeg(earlier_cover, (220, 200, 40), size=(15, 15))
    active_hash = hashlib.sha256(active_cover.read_bytes()).hexdigest()
    stale_revision = hashlib.sha256(earlier_cover.read_bytes()).hexdigest()

    def candidate(path: Path, digest: str, edge: int) -> dict[str, object]:
        return {
            "path": str(path), "filename": path.name, "relative_path": path.name,
            "width": edge, "height": edge, "resolution": f"{edge}x{edge}", "is_squareish": True,
            "is_active": False, "area": edge * edge, "depth": 1, "sha256": digest,
        }

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={
            str(track_path): {
                "cover_path": str(active_cover),
                "cover_revision": stale_revision,
                "cover_selection_origin": "user",
            }
        },
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
        local_inventory={
            "available": True,
            "complete": True,
            "candidates": [
                candidate(earlier_cover, stale_revision, 15),
                candidate(active_cover, active_hash, 12),
            ],
        },
    )

    assert payload["selected_source_cover_path"] == str(active_cover)
    assert sorted(
        (item["candidate_cover_path"], item["is_active"], item.get("cover_revision"))
        for item in payload["local_covers"]
    ) == sorted([
        (str(earlier_cover), False, None),
        (str(active_cover), True, active_hash),
    ])


def test_cover_gallery_trusts_the_saved_revision_while_the_index_still_hashes_the_replaced_cover_jpg(
    tmp_path: Path,
):
    # A save copied the selected file to cover.jpg before the index re-hashed cover.jpg: the file on disk
    # matches the saved revision, so the selected file stays the source. Both files keep a card (owner 2026-11-16).
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    active_cover = album_root / "cover.jpg"
    selected_source = album_root / "front.jpg"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    _write_jpeg(selected_source, (20, 40, 220))
    active_cover.write_bytes(selected_source.read_bytes())
    revision = hashlib.sha256(selected_source.read_bytes()).hexdigest()

    def candidate(path: Path, digest: str) -> dict[str, object]:
        return {
            "path": str(path), "filename": path.name, "relative_path": path.name,
            "width": 12, "height": 12, "resolution": "12x12", "is_squareish": True,
            "is_active": False, "area": 144, "depth": 1, "sha256": digest,
        }

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {"cover_path": str(active_cover), "cover_revision": revision}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
        local_inventory={
            "available": True,
            "complete": True,
            "candidates": [candidate(active_cover, "0" * 64), candidate(selected_source, revision)],
        },
    )

    assert payload["selected_source_cover_path"] == str(selected_source)
    assert sorted((item["candidate_cover_path"], item["is_active"]) for item in payload["local_covers"]) == sorted([
        (str(active_cover), True), (str(selected_source), False),
    ])


def test_serialize_cover_gallery_payload_prefers_saved_remote_cover(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = (album_root / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    local_cover = (album_root / "cover.jpg").resolve()
    other_art = (album_root / "booklet.png").resolve()
    _write_jpeg(local_cover, (220, 40, 40))
    _write_jpeg(other_art, (40, 40, 220), size=(20, 12))

    remote_url = "https://images.example/cover.jpg"
    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={
            str(track_path): {
                "cover_path": str(local_cover),
                "remote_cover_url": remote_url,
                "remote_cover_thumbnail_url": "https://images.example/thumb.jpg",
                "remote_cover_source": "discogs",
                "remote_cover_source_label": "Discogs",
                "remote_cover_album_url": "https://discogs.example/release/1",
                "remote_cover_width": 1500,
                "remote_cover_height": 1500,
            }
        },
        image_extensions={".jpg", ".png"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: abs(width - height) / max(width, height) <= 0.18,
        task_payload={"id": "task-1"},
    )

    assert payload["ok"] is True
    assert payload["active_cover_path"] == str(local_cover)
    assert payload["task"] == {"id": "task-1"}
    assert payload["remote_cover"] == {
        "id": f"saved-remote:{hashlib.sha1(remote_url.encode('utf-8', 'ignore')).hexdigest()}",
        "url": remote_url,
        "thumbnail_url": "https://images.example/thumb.jpg",
        "source": "discogs",
        "source_label": "Discogs",
        "album_url": "https://discogs.example/release/1",
        "width": 1500,
        "height": 1500,
        "resolution": "1500x1500",
    }
    assert payload["local_covers"][0]["candidate_cover_path"] == str(local_cover)
    assert payload["local_covers"][0]["is_active"] is False
    assert payload["other_art"][0]["candidate_cover_path"] == str(other_art)


def test_serialize_cover_gallery_payload_assigns_revision_only_to_active_local_cover(
    tmp_path: Path,
):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = (album_root / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    active_cover = (album_root / "cover.jpg").resolve()
    inactive_cover = (album_root / "alternate.jpg").resolve()
    _write_jpeg(active_cover, (220, 40, 40))
    _write_jpeg(inactive_cover, (40, 40, 220))

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={
            str(track_path): {
                "cover_path": str(active_cover),
                "cover_revision": "authoritative-cover-revision",
            }
        },
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: abs(width - height) / max(width, height) <= 0.18,
    )

    candidates_by_path = {
        candidate["candidate_cover_path"]: candidate for candidate in payload["local_covers"]
    }
    assert candidates_by_path[str(active_cover)].get("cover_revision") == (
        "authoritative-cover-revision"
    )
    assert "cover_revision" not in candidates_by_path[str(inactive_cover)]


def test_serialize_cover_gallery_payload_excludes_generated_preview_assets(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = (album_root / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    active_cover = (album_root / "cover.jpg").resolve()
    generated_preview = (album_root / "album-haven-preview.jpg").resolve()
    generated_variant = (
        album_root / ".album-haven" / "cover_variants" / "ab" / "generated.jpg"
    ).resolve()
    _write_jpeg(active_cover, (220, 40, 40))
    _write_jpeg(generated_preview, (40, 40, 220))
    _write_jpeg(generated_variant, (40, 220, 40))

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {"cover_path": str(active_cover)}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: abs(width - height) / max(width, height) <= 0.18,
    )

    assert [candidate["candidate_cover_path"] for candidate in payload["local_covers"]] == [
        str(active_cover)
    ]


def test_serialize_cover_gallery_payload_allows_reserved_ancestor_outside_album_root(
    tmp_path: Path,
):
    album_root = (tmp_path / ".album-haven" / "Music" / "Artist" / "Album").resolve()
    track_path = (album_root / "song.mp3").resolve()
    active_cover = (album_root / "cover.jpg").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    _write_jpeg(active_cover, (220, 40, 40))

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {"cover_path": str(active_cover)}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: abs(width - height) / max(width, height) <= 0.18,
    )

    assert [candidate["candidate_cover_path"] for candidate in payload["local_covers"]] == [
        str(active_cover)
    ]


def test_serialize_cover_gallery_payload_includes_task_independent_candidate_snapshot(
    tmp_path: Path,
):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = (album_root / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    candidate = {
        "id": "candidate-1",
        "url": "https://images.example/cover.jpg",
        "source": "apple",
        "source_label": "Apple Music",
    }

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {"cover_path": None}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda _width, _height: True,
        task_payload=None,
        candidate_snapshot={
            "album_id": 41,
            "search_kind": "automatic",
            "status": "running",
            "revision": 7,
            "candidates": [candidate],
            "best_candidate_id": "candidate-1",
            "automatic_improvement_revision": 3,
            "seen_automatic_improvement_revision": 2,
        },
    )

    assert payload["task"] is None
    assert payload["candidate_snapshot"] == {
        "candidates": [candidate],
        "search_kind": "automatic",
        "status": "running",
        "revision": 7,
        "best_candidate_id": "candidate-1",
        "automatic_improvement_revision": 3,
        "seen_automatic_improvement_revision": 2,
        "unseen_automatic_improvement": True,
        "diagnostic": None,
    }


def test_serialize_cover_gallery_payload_fails_closed_for_malformed_candidate_snapshot(
    tmp_path: Path,
):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = (album_root / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    payload = serialize_cover_gallery_payload(
        album_root=album_root,
        track_paths={str(track_path)},
        file_cache={str(track_path): {"cover_path": None}},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda _width, _height: True,
        candidate_snapshot={
            "search_kind": "manual",
            "status": "completed",
            "revision": 4,
            "candidates": {"not": "an array"},
        },
    )

    assert payload["candidate_snapshot"]["candidates"] == []
    assert payload["candidate_snapshot"]["diagnostic"] == (
        "malformed_candidate_snapshot"
    )
    assert payload["candidate_snapshot"]["unseen_automatic_improvement"] is False


def test_apply_cover_selection_for_tracks_updates_cache_and_media_state(tmp_path: Path):
    track_path = (tmp_path / "Artist" / "Album" / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    next_cover = (track_path.parent / "cover.jpg").resolve()
    _write_jpeg(next_cover, (10, 180, 80))

    track = SimpleNamespace(
        path=str(track_path),
        cover_path=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
    )
    album = SimpleNamespace(
        key="album-1",
        name="Test Album",
        album_artist="Test Artist",
        artists=["Test Artist"],
        cover_path=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2001,
        release_date=None,
        edition="",
        album_rating=0,
        total_duration_seconds=0,
        tracks=[track],
        is_compilation=False,
    )
    library_state = {
        "albums": [album],
        "file_cache": {
            str(track_path): {
                "path": str(track_path),
                "title": "Song",
                "track_number": 1,
                "disc_number": 1,
                "disc_number_raw": "1",
                "artist": "Test Artist",
                "album": "Test Album",
                "album_artist": "Test Artist",
                "year": 2001,
                "edition": "",
                "album_rating": 0,
                "duration_seconds": 0,
                "cover_path": None,
                "remote_cover_url": None,
                "remote_cover_thumbnail_url": None,
                "remote_cover_source": None,
                "remote_cover_source_label": None,
                "remote_cover_album_url": None,
                "remote_cover_width": None,
                "remote_cover_height": None,
            }
        },
    }
    scheduled_updates: list[dict[str, dict[str, object]]] = []

    updated_albums, updated_problematic = apply_cover_selection_for_tracks(
        library_state=library_state,
        track_paths={str(track_path)},
        schedule_cache_updates_save=scheduled_updates.append,
        find_updated_albums=lambda track_paths: [{"key": "album-1", "track_paths": sorted(track_paths)}],
        find_problematic_album=lambda track_paths: {"key": "problem-1", "track_paths": sorted(track_paths)},
        cover_path=next_cover,
        remote_cover_url="https://images.example/cover.jpg",
        remote_cover_thumbnail_url="https://images.example/thumb.jpg",
        remote_cover_source="apple",
        remote_cover_source_label="Apple Music",
        remote_cover_album_url="https://music.example/album/1",
        remote_cover_width=1200,
        remote_cover_height=1200,
    )

    assert updated_albums == [{"key": "album-1", "track_paths": [str(track_path)]}]
    assert updated_problematic == {"key": "problem-1", "track_paths": [str(track_path)]}
    assert library_state["file_cache"][str(track_path)]["cover_path"] == str(next_cover)
    assert library_state["file_cache"][str(track_path)]["remote_cover_source_label"] == "Apple Music"
    assert album.cover_path == str(next_cover)
    assert album.remote_cover_width == 1200
    assert track.cover_path == str(next_cover)
    assert track.remote_cover_album_url == "https://music.example/album/1"
    assert scheduled_updates == [
        {
            str(track_path): library_state["file_cache"][str(track_path)],
        },
    ]


def test_image_dimensions_reuses_cached_result_for_unchanged_file(tmp_path: Path, monkeypatch):
    if Image is None:
        return

    cover_path = (tmp_path / "cover.jpg").resolve()
    _write_jpeg(cover_path, (90, 140, 220), size=(32, 32))

    original_open = covers_module.Image.open
    open_calls = 0

    def counting_open(*args, **kwargs):
        nonlocal open_calls
        open_calls += 1
        return original_open(*args, **kwargs)

    monkeypatch.setattr(covers_module.Image, "open", counting_open)

    assert image_dimensions(cover_path) == (32, 32)
    assert image_dimensions(cover_path) == (32, 32)
    assert open_calls == 1


def test_cover_gallery_names_the_backup_a_save_would_create(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    track_path = album_root / "song.mp3"
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    cover = album_root / "cover.jpg"
    _write_jpeg(cover, (10, 200, 40))
    _write_jpeg(album_root / "cover-existing-1.jpg", (90, 90, 90))

    def gallery():
        return serialize_cover_gallery_payload(
            album_root=album_root, track_paths={str(track_path)},
            file_cache={str(track_path): {"cover_path": str(cover)}},
            image_extensions={".jpg"}, image_dimensions=image_dimensions,
            is_squareish_cover=lambda width, height: width == height,
        )

    assert gallery()["cover_backup_name"] == "cover-existing-2.jpg"
    (album_root / "folder.jpg").write_bytes(cover.read_bytes())
    assert gallery()["cover_backup_name"] is None, "no backup when another file already holds the picture"


def test_cover_gallery_contract_reads_only_the_selected_album_at_production_library_size(tmp_path: Path, monkeypatch):
    from tests.py.bounded_interactions import OperationCounts, measure_in_process_proof
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    def run(album_count: int) -> OperationCounts:
        library_root = tmp_path / f"library-{album_count}"
        for index in range(album_count):
            _write_jpeg(library_root / f"Artist {index:04d}" / "Album" / "cover.jpg", (index % 255, 40, 40))
        album_root = (library_root / "Selected" / "Album").resolve()
        track_path = album_root / "CD1" / "01.flac"
        track_path.parent.mkdir(parents=True)
        track_path.write_bytes(b"track")
        (album_root / "CD2").mkdir()
        active_cover = album_root / "CD1" / "folder.jpg"
        _write_jpeg(active_cover, (220, 40, 40))
        _write_jpeg(album_root / "CD1" / "back.jpg", (40, 220, 40))
        _write_jpeg(album_root / "CD1" / "scans" / "booklet.jpg", (40, 40, 220))
        file_cache = {
            f"{library_root}/Other {index}/track.flac": {"cover_path": None}
            for index in range(album_count * 160)
        }
        file_cache[str(track_path)] = {"cover_path": str(active_cover)}
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers_module,)):
            payload = serialize_cover_gallery_payload(
                album_root=album_root,
                track_paths={str(track_path)},
                file_cache=file_cache,
                image_extensions={".jpg"},
                image_dimensions=image_dimensions,
                is_squareish_cover=lambda width, height: width == height,
            )
        assert sorted(item["filename"] for item in payload["local_covers"]) == ["back.jpg", "booklet.jpg", "folder.jpg"]
        return counts

    # BI-20 (audit 2026-12-09): the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets.
    small, production = measure_in_process_proof(
        interaction_id="py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_gallery",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 3, "stat_calls": 12, "open_calls": 3, "media_parses": 3},
        growth=("stat_calls", 0),
    )
    assert small == production


def test_indexed_cover_gallery_announces_a_backup_only_when_the_save_keeps_one(tmp_path: Path):
    # The announcement and the save compare the same bytes: a cover.jpg another album image already holds is
    # never announced as cover-existing-N, whether or not the index has hashed either file yet.
    from music_app.services.cover_state import _inventory_cover_backup_name

    album_root = (tmp_path / "Album").resolve()
    album_root.mkdir()
    cover = album_root / "cover.jpg"
    _write_jpeg(cover, (10, 200, 40))
    copy = album_root / "front.jpg"
    copy.write_bytes(cover.read_bytes())
    other = album_root / "back.jpg"
    _write_jpeg(other, (200, 10, 40))
    digest = hashlib.sha256(cover.read_bytes()).hexdigest()

    for cover_hash, copy_hash in ((None, None), (digest, None), (None, digest)):
        candidates = [
            {"path": str(cover), "sha256": cover_hash},
            {"path": str(copy), "sha256": copy_hash},
            {"path": str(other), "sha256": None},
        ]
        assert _inventory_cover_backup_name(candidates, album_root) is None, (cover_hash, copy_hash)

    unique = [{"path": str(cover), "sha256": None}, {"path": str(other), "sha256": None}]
    assert _inventory_cover_backup_name(unique, album_root) == "cover-existing-1.jpg"
