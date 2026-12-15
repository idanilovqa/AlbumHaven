from __future__ import annotations
from tests.py.cover_unit_safety import cover_unit_transports

import base64
from copy import deepcopy
import io
from pathlib import Path
from threading import Event, Thread

import pytest

from music_app.services import cover_workflow
from music_app.services import library_roots as library_roots_module
from music_app.services.cover_state import serialize_cover_gallery_payload
from music_app.services.cover_workflow import (
    delete_local_cover_and_choose_next,
    download_remote_cover_to_folder,
    resolve_album_context,
    resolve_album_root_from_track_paths,
    save_pasted_image_as_authoritative_cover,
    validate_local_cover_source,
    write_remote_cover_bytes_as_authoritative_cover,
)
from music_app.services.cover_remote_image_downloads import RemoteImageFetchResult
from music_app.services.covers import Image, image_dimensions, score_image
from music_app.services.library_roots import normalize_library_root_settings
from music_app.services.library_roots import save_library_root_settings
from tests.py.runtime_testing import configure_test_app_paths


@pytest.fixture
def config(tmp_path, monkeypatch):
    paths = configure_test_app_paths(tmp_path, monkeypatch)
    return {
        "DATA_DIR": paths["data_dir"],
        "MUSIC_DIR": paths["music_dir"],
        "TESTING": True,
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/app",
        "PERSISTENCE_BACKENDS": {"library_roots": "postgres"},
    }


def test_cover_workflow_tests_do_not_use_flask_fixture_or_app_context():
    source = Path(__file__).read_text(encoding="utf-8")

    assert "tests.py." + "flask_fixtures" not in source
    assert "app." + "app_context(" not in source


class FakePostgresLibraryRootSettingsStore:
    _settings_by_config_id: dict[int, dict[str, object]] = {}
    load_call_count = 0

    def __init__(self, config):
        self._config = config

    @classmethod
    def reset(cls) -> None:
        cls._settings_by_config_id = {}
        cls.load_call_count = 0

    def load_settings(self):
        type(self).load_call_count += 1
        return deepcopy(self._current_settings())

    def save_settings(self, raw_payload):
        settings = normalize_library_root_settings(
            raw_payload,
            fallback_main_root=Path(self._config["MUSIC_DIR"]).expanduser().resolve(strict=False),
        )
        self._settings_by_config_id[id(self._config)] = settings
        return deepcopy(settings)

    def _current_settings(self):
        config_id = id(self._config)
        if config_id not in self._settings_by_config_id:
            self._settings_by_config_id[config_id] = normalize_library_root_settings(
                {},
                fallback_main_root=Path(self._config["MUSIC_DIR"]).expanduser().resolve(strict=False),
            )
        return self._settings_by_config_id[config_id]


@pytest.fixture(autouse=True)
def postgres_library_root_fakes(monkeypatch):
    FakePostgresLibraryRootSettingsStore.reset()
    monkeypatch.setattr(
        library_roots_module,
        "PostgresLibraryRootSettingsStore",
        FakePostgresLibraryRootSettingsStore,
    )


def _write_jpeg(path: Path, color: tuple[int, int, int], *, size: tuple[int, int] = (12, 12)) -> None:
    assert Image is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="JPEG", quality=95)
    path.write_bytes(buffer.getvalue())


def test_older_failed_cover_promotion_cannot_rollback_newer_committed_cover(tmp_path: Path):
    album_root = (tmp_path / "Generated" / "Kaipa" / "Kaipa").resolve()
    prior_cover = album_root / "cover.jpg"
    older_selection = album_root / "Front.jpg"
    newer_selection = album_root / "Folder.jpg"
    _write_jpeg(prior_cover, (180, 40, 40))
    _write_jpeg(older_selection, (40, 180, 220))
    _write_jpeg(newer_selection, (220, 180, 40))
    newer_bytes = newer_selection.read_bytes()

    older_promotion = cover_workflow.begin_local_image_promotion(
        older_selection,
        album_root,
    )
    assert prior_cover.read_bytes() == older_selection.read_bytes()
    newer_promotion = cover_workflow.begin_local_image_promotion(
        newer_selection,
        album_root,
    )
    assert prior_cover.read_bytes() == newer_bytes

    # The newer selection has committed. A delayed persistence failure from the
    # older selection must not restore bytes that predate the newer commit.
    cover_workflow.rollback_local_image_promotion(older_promotion)

    assert prior_cover.read_bytes() == newer_bytes
    assert newer_promotion.cover_path == prior_cover


def test_serialized_same_album_cover_promotions_run_in_order_and_release_lock(
    tmp_path: Path,
):
    album_root = (tmp_path / "Generated" / "Kaipa" / "Kaipa").resolve()
    canonical_cover = album_root / "cover.jpg"
    first_selection = album_root / "Art" / "Front.jpg"
    second_selection = album_root / "Art" / "Back.jpg"
    _write_jpeg(canonical_cover, (180, 40, 40))
    _write_jpeg(first_selection, (40, 180, 220))
    _write_jpeg(second_selection, (220, 180, 40))
    first_bytes = first_selection.read_bytes()
    second_bytes = second_selection.read_bytes()
    lock_key = str(album_root.resolve(strict=False)).casefold()
    first_acquired = Event()
    allow_first_completion = Event()
    first_completed = Event()
    second_started = Event()
    second_acquired = Event()
    second_completed = Event()
    promotions: list[cover_workflow.LocalCoverPromotion] = []
    worker_errors: list[BaseException] = []

    def select_first_cover() -> None:
        promotion = None
        try:
            promotion = cover_workflow.begin_local_image_promotion(
                first_selection,
                album_root,
                serialize_selection=True,
            )
            promotions.append(promotion)
            first_acquired.set()
            if not allow_first_completion.wait(2):
                raise AssertionError("first promotion was not released by the test")
        except BaseException as exc:
            worker_errors.append(exc)
        finally:
            if promotion is not None:
                cover_workflow.complete_local_image_promotion(promotion)
            first_completed.set()

    def select_second_cover() -> None:
        promotion = None
        try:
            second_started.set()
            promotion = cover_workflow.begin_local_image_promotion(
                second_selection,
                album_root,
                serialize_selection=True,
            )
            promotions.append(promotion)
            second_acquired.set()
        except BaseException as exc:
            worker_errors.append(exc)
        finally:
            if promotion is not None:
                cover_workflow.complete_local_image_promotion(promotion)
            second_completed.set()

    first_worker = Thread(target=select_first_cover)
    second_worker = Thread(target=select_second_cover)
    first_worker.start()
    try:
        assert first_acquired.wait(1), worker_errors
        assert canonical_cover.read_bytes() == first_bytes
        second_worker.start()
        assert second_started.wait(1)

        for _attempt in range(100):
            with cover_workflow._LOCAL_COVER_SELECTION_LOCKS_GUARD:
                lock_entry = cover_workflow._LOCAL_COVER_SELECTION_LOCKS.get(lock_key)
            if lock_entry is not None and lock_entry[1] == 2:
                break
            assert not second_completed.wait(0.01)
        else:
            pytest.fail("second same-album promotion did not queue on the selection lock")

        assert not second_acquired.is_set()
        assert canonical_cover.read_bytes() == first_bytes

        allow_first_completion.set()
        assert first_completed.wait(1)
        assert second_completed.wait(1)
    finally:
        allow_first_completion.set()
        first_worker.join(timeout=2)
        if second_worker.ident is not None:
            second_worker.join(timeout=2)

    assert not first_worker.is_alive()
    assert not second_worker.is_alive()
    assert worker_errors == []
    assert len(promotions) == 2
    assert promotions[1].prior_cover_bytes == first_bytes
    assert canonical_cover.read_bytes() == second_bytes
    with cover_workflow._LOCAL_COVER_SELECTION_LOCKS_GUARD:
        assert lock_key not in cover_workflow._LOCAL_COVER_SELECTION_LOCKS


def test_local_cover_promotion_atomically_replaces_canonical_for_concurrent_readers(
    tmp_path: Path,
    monkeypatch,
):
    album_root = (tmp_path / "Generated" / "Kaipa" / "Kaipa").resolve()
    canonical_cover = album_root / "cover.jpg"
    selected_cover = album_root / "Art" / "Front.jpg"
    _write_jpeg(canonical_cover, (180, 40, 40), size=(512, 512))
    _write_jpeg(selected_cover, (40, 180, 220), size=(512, 512))
    old_bytes = canonical_cover.read_bytes()
    new_bytes = selected_cover.read_bytes()
    replace_started = Event()
    allow_replace = Event()
    reader_stop = Event()
    observed: list[bytes | None] = []
    promotion_result: list[object] = []
    original_replace = cover_workflow.os.replace

    def gated_replace(source, destination):
        if Path(destination) == canonical_cover:
            replace_started.set()
            assert allow_replace.wait(2)
        return original_replace(source, destination)

    def read_canonical() -> None:
        while not reader_stop.is_set():
            try:
                observed.append(canonical_cover.read_bytes())
            except FileNotFoundError:
                observed.append(None)

    def promote() -> None:
        promotion_result.append(
            cover_workflow.begin_local_image_promotion(selected_cover, album_root)
        )

    monkeypatch.setattr(cover_workflow.os, "replace", gated_replace)
    reader = Thread(target=read_canonical)
    worker = Thread(target=promote)
    reader.start()
    worker.start()
    try:
        assert replace_started.wait(1), "promotion must reach an atomic canonical replacement"
        for _index in range(20):
            observed.append(canonical_cover.read_bytes())
        reader_stop.set()
        reader.join(timeout=2)
        assert not reader.is_alive()
        allow_replace.set()
        worker.join(timeout=2)
        assert not worker.is_alive()
        observed.append(canonical_cover.read_bytes())
    finally:
        reader_stop.set()
        reader.join(timeout=2)
        allow_replace.set()
        worker.join(timeout=2)

    assert promotion_result
    cover_workflow.complete_local_image_promotion(promotion_result[0])
    assert old_bytes in observed
    assert new_bytes in observed
    assert set(observed) <= {old_bytes, new_bytes}


def test_local_cover_promotion_rollback_atomically_restores_prior_bytes(
    tmp_path: Path,
    monkeypatch,
):
    album_root = (tmp_path / "Generated" / "Kaipa" / "Kaipa").resolve()
    canonical_cover = album_root / "cover.jpg"
    selected_cover = album_root / "Art" / "Front.jpg"
    _write_jpeg(canonical_cover, (180, 40, 40), size=(32, 32))
    _write_jpeg(selected_cover, (40, 180, 220), size=(32, 32))
    old_bytes = canonical_cover.read_bytes()
    new_bytes = selected_cover.read_bytes()
    canonical_replace_observations: list[tuple[bool, bytes]] = []
    original_replace = cover_workflow.os.replace

    def observe_replace(source, destination):
        if Path(destination) == canonical_cover:
            canonical_replace_observations.append(
                (canonical_cover.is_file(), Path(source).read_bytes())
            )
        return original_replace(source, destination)

    monkeypatch.setattr(cover_workflow.os, "replace", observe_replace)

    promotion = cover_workflow.begin_local_image_promotion(selected_cover, album_root)
    assert canonical_cover.read_bytes() == new_bytes
    cover_workflow.rollback_local_image_promotion(promotion)

    assert canonical_cover.read_bytes() == old_bytes
    assert canonical_replace_observations == [
        (True, new_bytes),
        (True, old_bytes),
    ]


def test_local_cover_promotion_preserves_distinct_previous_cover(
    tmp_path: Path,
):
    album_root = (tmp_path / "Generated" / "Kaipa" / "Kaipa").resolve()
    canonical_cover = album_root / "cover.jpg"
    selected_cover = album_root / "Art" / "Front.jpg"
    _write_jpeg(canonical_cover, (180, 40, 40), size=(32, 32))
    _write_jpeg(selected_cover, (40, 180, 220), size=(32, 32))
    for index in range(1, 100):
        (album_root / f"cover-existing-{index}.jpg").write_bytes(
            f"occupied-{index}".encode("ascii")
        )

    previous_bytes = canonical_cover.read_bytes()
    promotion = cover_workflow.begin_local_image_promotion(selected_cover, album_root)

    assert promotion.reserve_artifact == album_root / "cover-existing-100.jpg"
    assert promotion.reserve_artifact.read_bytes() == previous_bytes
    assert canonical_cover.read_bytes() == selected_cover.read_bytes()
    cover_workflow.complete_local_image_promotion(promotion)


def test_external_cover_snapshot_without_serialization_preserves_read_failure_without_lock_release(
    tmp_path: Path,
    monkeypatch,
):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    cover_path = album_root / "cover.jpg"
    cover_path.parent.mkdir(parents=True)
    cover_path.write_bytes(b"prior-cover-bytes")
    snapshot_error = OSError("cover snapshot read failed")
    release_error = AssertionError("lock release must not run without a lock")
    release_calls = []
    original_read_bytes = Path.read_bytes

    def fail_cover_snapshot(path):
        if path == cover_path:
            raise snapshot_error
        return original_read_bytes(path)

    def fail_lock_release(lock_key, selection_lock):
        release_calls.append((lock_key, selection_lock))
        raise release_error

    monkeypatch.setattr(Path, "read_bytes", fail_cover_snapshot)
    monkeypatch.setattr(
        cover_workflow,
        "_release_local_cover_selection_lock",
        fail_lock_release,
    )

    with pytest.raises(Exception) as exc_info:
        cover_workflow.begin_external_cover_write_promotion(
            album_root,
            serialize_selection=False,
        )

    assert exc_info.value is snapshot_error
    assert release_calls == []


def _image_bytes(color: tuple[int, int, int], *, image_format: str = "PNG", size: tuple[int, int] = (12, 12)) -> bytes:
    assert Image is not None
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=image_format)
    return buffer.getvalue()


def _resized_patterned_jpeg_bytes(
    *,
    size: tuple[int, int],
    quality: int,
) -> bytes:
    assert Image is not None
    source = Image.new("RGB", (173, 179), (18, 28, 48))
    pixels = source.load()
    for y in range(source.height):
        for x in range(source.width):
            if (x // 11 + y // 13) % 3 == 0:
                pixels[x, y] = (32, 148, 216)
            elif abs(x - y) <= 3 or abs((source.width - x) - y) <= 3:
                pixels[x, y] = (232, 118, 42)
    resized = source.resize(size)
    buffer = io.BytesIO()
    resized.save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def test_remote_cover_save_does_not_reserve_a_larger_reencoded_copy_of_same_art(
    tmp_path: Path,
):
    """Byte-distinct reencodings retain the original for later reselection."""
    album_root = (tmp_path / "Generated" / "Kaipa" / "Kaipa").resolve()
    canonical_cover = album_root / "cover.jpg"
    canonical_cover.parent.mkdir(parents=True, exist_ok=True)
    canonical_cover.write_bytes(
        _resized_patterned_jpeg_bytes(size=(173, 179), quality=18)
    )
    incoming_bytes = _resized_patterned_jpeg_bytes(
        size=(1038, 1074),
        quality=95,
    )
    previous_bytes = canonical_cover.read_bytes()

    written = write_remote_cover_bytes_as_authoritative_cover(
        album_root,
        incoming_bytes,
    )

    assert written == canonical_cover
    assert (album_root / "cover-existing-1.jpg").read_bytes() == previous_bytes
    assert image_dimensions(canonical_cover) == (1038, 1074)


def test_remote_cover_save_reserves_distinct_low_detail_artwork(tmp_path: Path):
    album_root = (tmp_path / "Generated" / "Artist" / "Minimal Album").resolve()
    canonical_cover = album_root / "cover.jpg"
    canonical_cover.parent.mkdir(parents=True, exist_ok=True)
    canonical_cover.write_bytes(
        _image_bytes((100, 100, 100), image_format="JPEG", size=(300, 300))
    )

    written = write_remote_cover_bytes_as_authoritative_cover(
        album_root,
        _image_bytes((114, 114, 114), image_format="PNG", size=(1800, 1800)),
    )

    assert written == canonical_cover
    assert image_dimensions(album_root / "cover-existing-1.jpg") == (300, 300)


def test_remote_cover_save_reserves_subtle_localized_artwork_change(tmp_path: Path):
    album_root = (tmp_path / "Generated" / "Artist" / "Minimal Variant").resolve()
    canonical_cover = album_root / "cover.jpg"
    canonical_cover.parent.mkdir(parents=True, exist_ok=True)
    canonical_cover.write_bytes(
        _image_bytes((100, 100, 100), image_format="JPEG", size=(300, 300))
    )
    incoming = Image.new("RGB", (1800, 1800), (100, 100, 100))
    incoming.paste((114, 114, 114), (720, 720, 1080, 1080))
    incoming_buffer = io.BytesIO()
    incoming.save(incoming_buffer, format="PNG")

    written = write_remote_cover_bytes_as_authoritative_cover(
        album_root,
        incoming_buffer.getvalue(),
    )

    assert written == canonical_cover
    assert image_dimensions(album_root / "cover-existing-1.jpg") == (300, 300)


def test_resolve_album_context_uses_saved_library_roots_and_disc_parent(config):
    arrivals_root = (Path(config["DATA_DIR"]) / "ArrivalsRoot").resolve()
    album_disc = (arrivals_root / "Artist" / "Album" / "Disc 1").resolve()
    track_path = (album_disc / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(config["MUSIC_DIR"]),
                "layout_mode": "artist",
            }],
            "new_arrivals_roots": [{
                "id": "arrivals-1",
                "path": str(arrivals_root),
            }],
        },
    )

    context = resolve_album_context(config, {"tracks": [{"path": str(track_path)}]})

    assert context is not None
    assert context.album_root == (arrivals_root / "Artist" / "Album").resolve()
    assert context.track_paths == {str(track_path)}


@pytest.mark.parametrize(
    ("category", "layout_mode"),
    [
        ("new_arrivals_roots", None),
        ("hoarding_library_roots", None),
        ("main_library_roots", "genre/artist"),
    ],
)
def test_resolve_album_context_allows_album_directly_under_any_configured_root(
    config,
    category: str,
    layout_mode: str | None,
):
    library_root = (Path(config["DATA_DIR"]) / category).resolve()
    album_root = (library_root / "Album").resolve()
    track_path = (album_root / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    root_entry = {
        "id": f"{category}-1",
        "path": str(library_root),
    }
    if layout_mode:
        root_entry["layout_mode"] = layout_mode
    settings = {
        "main_library_roots": [{
            "id": "main-1",
            "path": str(config["MUSIC_DIR"]),
            "layout_mode": "artist",
        }],
        category: [root_entry],
    }
    save_library_root_settings(
        config,
        settings,
    )

    context = resolve_album_context(config, {"tracks": [{"path": str(track_path)}]})

    assert context is not None
    assert context.album_root == album_root
    assert context.track_paths == {str(track_path)}


def test_resolve_album_context_rejects_tracks_outside_configured_library_roots(config, tmp_path: Path):
    outside_track = (tmp_path / "outside" / "Artist" / "Album" / "song.mp3").resolve()
    outside_track.parent.mkdir(parents=True, exist_ok=True)
    outside_track.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(config["MUSIC_DIR"]),
                "layout_mode": "artist",
            }],
        },
    )

    context = resolve_album_context(config, {"tracks": [{"path": str(outside_track)}]})

    assert context is None
    assert not (outside_track.parent / "cover.jpg").exists()


def test_resolve_album_root_rejects_mixed_valid_and_unsafe_track_paths(config):
    valid_track = (config["MUSIC_DIR"] / "Artist" / "Album" / "one.mp3").resolve()
    outside_track = (config["MUSIC_DIR"].parent / "Outside" / "Artist" / "Album" / "two.mp3").resolve()
    valid_track.parent.mkdir(parents=True, exist_ok=True)
    outside_track.parent.mkdir(parents=True, exist_ok=True)
    valid_track.write_bytes(b"track")
    outside_track.write_bytes(b"track")
    traversal_track = config["MUSIC_DIR"] / ".." / "Outside" / "Artist" / "Album" / "two.mp3"

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(config["MUSIC_DIR"]),
                "layout_mode": "artist",
            }],
        },
    )

    assert resolve_album_root_from_track_paths(config, {str(valid_track), str(traversal_track)}) is None
    assert resolve_album_context(
        config,
        {"tracks": [{"path": str(valid_track)}, {"path": str(traversal_track)}]},
    ) is None


def test_resolve_album_root_rejects_cross_root_common_parent(config, tmp_path: Path):
    main_root = (tmp_path / "ConfiguredA").resolve()
    sibling_root = (tmp_path / "ConfiguredB").resolve()
    first_track = (main_root / "Artist" / "Album" / "one.mp3").resolve()
    second_track = (sibling_root / "Artist" / "Album" / "two.mp3").resolve()
    for track_path in (first_track, second_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [
                {
                    "id": "main-1",
                    "path": str(main_root),
                    "layout_mode": "artist",
                },
                {
                    "id": "main-2",
                    "path": str(sibling_root),
                    "layout_mode": "artist",
                },
            ],
        },
    )

    assert resolve_album_root_from_track_paths(config, {str(first_track), str(second_track)}) is None
    assert resolve_album_context(
        config,
        {"tracks": [{"path": str(first_track)}, {"path": str(second_track)}]},
    ) is None


def test_resolve_album_root_fails_closed_when_commonpath_raises_for_multiple_dirs(
    config,
    monkeypatch,
    tmp_path: Path,
):
    main_root = (tmp_path / "ConfiguredA").resolve()
    sibling_root = (tmp_path / "ConfiguredB").resolve()
    first_track = (main_root / "Artist" / "Album" / "one.mp3").resolve()
    second_track = (sibling_root / "Artist" / "Album" / "two.mp3").resolve()
    for track_path in (first_track, second_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [
                {
                    "id": "main-1",
                    "path": str(main_root),
                    "layout_mode": "artist",
                },
                {
                    "id": "main-2",
                    "path": str(sibling_root),
                    "layout_mode": "artist",
                },
            ],
        },
    )

    commonpath_calls: list[list[str]] = []

    def fake_commonpath(paths):
        commonpath_calls.append(list(paths))
        raise ValueError("Paths don't have the same drive")

    monkeypatch.setattr(cover_workflow.os.path, "commonpath", fake_commonpath)

    assert resolve_album_root_from_track_paths(config, {str(first_track), str(second_track)}) is None
    assert len(commonpath_calls) == 1


def test_resolve_album_root_rejects_same_root_mixed_album_folders(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    first_track = (library_root / "Artist" / "First Album" / "one.mp3").resolve()
    second_track = (library_root / "Artist" / "Second Album" / "two.mp3").resolve()
    for track_path in (first_track, second_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )

    assert resolve_album_root_from_track_paths(config, {str(first_track), str(second_track)}) is None
    assert resolve_album_context(
        config,
        {"tracks": [{"path": str(first_track)}, {"path": str(second_track)}]},
    ) is None


def test_resolve_album_root_rejects_nested_artist_common_ancestor_even_when_layout_depth_allows_it(
    config,
    tmp_path: Path,
):
    library_root = (tmp_path / "Library").resolve()
    artist_root = (library_root / "Folk Metal" / "Аркона").resolve()
    first_track = (artist_root / "Возрождение" / "one.mp3").resolve()
    second_track = (artist_root / "Кобь" / "two.mp3").resolve()
    for track_path in (first_track, second_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )

    track_paths = {str(first_track), str(second_track)}
    assert resolve_album_root_from_track_paths(config, track_paths) is None
    assert resolve_album_context(
        config,
        {"tracks": [{"path": path} for path in track_paths]},
    ) is None


def test_resolve_album_root_keeps_multitrack_same_album_folder(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Artist" / "Album").resolve()
    first_track = album_root / "one.mp3"
    second_track = album_root / "two.mp3"
    for track_path in (first_track, second_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )

    assert resolve_album_root_from_track_paths(config, {str(first_track), str(second_track)}) == album_root


def test_resolve_album_context_keeps_missing_copy_when_same_album_copy_survives(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Artist" / "Album").resolve()
    deleted_track = album_root / "deleted.flac"
    surviving_track = album_root / "surviving.mp3"
    surviving_track.parent.mkdir(parents=True, exist_ok=True)
    surviving_track.write_bytes(b"track")
    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )

    context = resolve_album_context(config, {
        "tracks": [{"path": str(deleted_track)}, {"path": str(surviving_track)}],
    })

    assert context is not None
    assert context.album_root == album_root
    assert context.track_paths == {str(deleted_track), str(surviving_track)}


def test_resolve_album_context_rejects_album_when_no_track_copy_survives(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    deleted_track = library_root / "Artist" / "Album" / "deleted.flac"
    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )

    assert resolve_album_context(config, {
        "tracks": [{"path": str(deleted_track)}],
    }) is None


def test_resolve_album_context_rejects_existing_directory_as_missing_track(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Artist" / "Album").resolve()
    directory_path = album_root / "not-a-track"
    surviving_track = album_root / "surviving.mp3"
    directory_path.mkdir(parents=True)
    surviving_track.write_bytes(b"track")
    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )

    assert resolve_album_context(config, {
        "tracks": [{"path": str(directory_path)}, {"path": str(surviving_track)}],
    }) is None


def test_resolve_album_root_loads_library_roots_once_for_all_tracks(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Artist" / "Album").resolve()
    track_paths = {
        album_root / f"{track_number:02d}.mp3"
        for track_number in range(1, 19)
    }
    for track_path in track_paths:
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )
    FakePostgresLibraryRootSettingsStore.load_call_count = 0

    assert resolve_album_root_from_track_paths(
        config,
        {str(track_path) for track_path in track_paths},
    ) == album_root
    assert FakePostgresLibraryRootSettingsStore.load_call_count == 1


def test_resolve_album_root_rejects_single_track_directly_under_library_root(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    track_path = (library_root / "loose-track.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )

    assert resolve_album_root_from_track_paths(config, {str(track_path)}) is None
    assert resolve_album_context(config, {"tracks": [{"path": str(track_path)}]}) is None


def test_resolve_album_root_accepts_album_at_root_direct_album_folder(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Album").resolve()
    track_path = (album_root / "song.mp3").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "album-at-root",
            }],
        },
    )

    assert resolve_album_root_from_track_paths(config, {str(track_path)}) == album_root
    assert resolve_album_context(config, {"tracks": [{"path": str(track_path)}]}).album_root == album_root


def test_resolve_album_root_keeps_single_tagged_release_inside_cd_named_collection_folder(
    config,
    tmp_path: Path,
):
    library_root = (tmp_path / "Library").resolve()
    collection_root = (library_root / "Astor Piazzolla").resolve()
    album_root = (collection_root / "CD01").resolve()
    track_path = (album_root / "01.mp3").resolve()
    sibling_cover = (collection_root / "CD02" / "cover.jpg").resolve()
    track_path.parent.mkdir(parents=True, exist_ok=True)
    sibling_cover.parent.mkdir(parents=True, exist_ok=True)
    track_path.write_bytes(b"track")
    sibling_cover.write_bytes(b"unrelated")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )

    assert resolve_album_root_from_track_paths(config, {str(track_path)}) == album_root


def test_resolve_album_root_keeps_disc_folder_when_sibling_probe_fails(
    config,
    tmp_path: Path,
    monkeypatch,
):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Artist" / "Album" / "Disc 1").resolve()
    track_path = (album_root / "01.mp3").resolve()
    track_path.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )
    original_iterdir = Path.iterdir

    def fail_for_album_root(path):
        if path == album_root.parent:
            raise OSError("drive unavailable")
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", fail_for_album_root)

    assert resolve_album_root_from_track_paths(config, {str(track_path)}) == album_root


def test_single_track_cd_album_gallery_excludes_sibling_album_cover(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Genre" / "Astor Piazzolla" / "Wallet Box" / "CD01").resolve()
    track_path = (album_root / "01.mp3").resolve()
    album_cover = (album_root / "front.jpg").resolve()
    sibling_cover = (album_root.parent / "CD02" / "front.jpg").resolve()
    track_path.parent.mkdir(parents=True)
    sibling_cover.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    album_cover.write_bytes(_image_bytes((220, 40, 40), image_format="JPEG"))
    sibling_cover.write_bytes(_image_bytes((40, 40, 220), image_format="JPEG"))
    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "genre/artist",
            }],
        },
    )

    context = resolve_album_context(config, {"tracks": [{"path": str(track_path)}]})
    payload = serialize_cover_gallery_payload(
        album_root=context.album_root,
        track_paths=context.track_paths,
        file_cache={},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    assert [candidate["candidate_cover_path"] for candidate in payload["local_covers"]] == [str(album_cover)]


def test_single_track_cd_album_rejects_sibling_album_cover_selection(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Genre" / "Astor Piazzolla" / "Wallet Box" / "CD01").resolve()
    track_path = (album_root / "01.mp3").resolve()
    sibling_cover = (album_root.parent / "CD02" / "front.jpg").resolve()
    track_path.parent.mkdir(parents=True)
    sibling_cover.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    sibling_cover.write_bytes(_image_bytes((40, 40, 220), image_format="JPEG"))
    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "genre/artist",
            }],
        },
    )

    context = resolve_album_context(config, {"tracks": [{"path": str(track_path)}]})

    with pytest.raises(ValueError, match="outside the album folder"):
        validate_local_cover_source(config, context.album_root, str(sibling_cover))


def test_late_cd_sibling_is_excluded_when_gallery_serializes(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    track_root = (library_root / "Artist" / "Album" / "CD01").resolve()
    track_path = (track_root / "01.mp3").resolve()
    album_cover = (track_root / "front.jpg").resolve()
    sibling_cover = (track_root.parent / "CD02" / "front.jpg").resolve()
    track_root.mkdir(parents=True)
    track_path.write_bytes(b"track")
    album_cover.write_bytes(_image_bytes((220, 40, 40), image_format="JPEG"))
    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )
    context = resolve_album_context(config, {"tracks": [{"path": str(track_path)}]})
    assert context.album_root == track_root.parent
    sibling_cover.parent.mkdir()
    sibling_cover.write_bytes(_image_bytes((40, 40, 220), image_format="JPEG"))

    payload = serialize_cover_gallery_payload(
        album_root=context.album_root,
        track_paths=context.track_paths,
        file_cache={},
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )

    assert [candidate["candidate_cover_path"] for candidate in payload["local_covers"]] == [str(album_cover)]


def test_late_cd_sibling_cannot_be_selected(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    track_root = (library_root / "Artist" / "Album" / "CD01").resolve()
    track_path = (track_root / "01.mp3").resolve()
    sibling_cover = (track_root.parent / "CD02" / "front.jpg").resolve()
    track_root.mkdir(parents=True)
    track_path.write_bytes(b"track")
    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )
    context = resolve_album_context(config, {"tracks": [{"path": str(track_path)}]})
    assert context.album_root == track_root.parent
    sibling_cover.parent.mkdir()
    sibling_cover.write_bytes(_image_bytes((40, 40, 220), image_format="JPEG"))

    with pytest.raises(ValueError, match="outside the album folder"):
        validate_local_cover_source(
            config,
            context.album_root,
            str(sibling_cover),
            track_paths=context.track_paths,
        )


def test_album_spanning_two_edition_folders_accepts_art_from_either(config, tmp_path: Path):
    """Owner (11-09): Holy War groups the 2002 and 2014 editions as one album; Cover Look Up shows the art of
    both folders, so Save accepts it. Art in the artist folder stays outside the album."""
    library_root = (tmp_path / "Library").resolve()
    first = (library_root / "Dragonland" / "2002 - Holy War" / "01.mp3").resolve()
    second = (library_root / "Dragonland" / "2014 - Holy War (Deluxe Edition)" / "01.mp3").resolve()
    edition_art = (first.parent / "Covers" / "Front.jpg").resolve()
    artist_art = (library_root / "Dragonland" / "artist.jpg").resolve()
    for track in (first, second):
        track.parent.mkdir(parents=True, exist_ok=True)
        track.write_bytes(b"track")
    edition_art.parent.mkdir(parents=True)
    edition_art.write_bytes(_image_bytes((200, 40, 40), image_format="JPEG"))
    artist_art.write_bytes(_image_bytes((40, 200, 40), image_format="JPEG"))
    save_library_root_settings(
        config,
        {"main_library_roots": [{"id": "main-1", "path": str(library_root), "layout_mode": "artist"}]},
    )
    track_paths = {str(first), str(second)}

    assert validate_local_cover_source(config, second.parent, str(edition_art), track_paths=track_paths) == edition_art
    with pytest.raises(ValueError, match="outside the album folder"):
        validate_local_cover_source(config, second.parent, str(artist_art), track_paths=track_paths)


def test_resolve_album_root_accepts_non_numeric_album_subfolders(config, tmp_path: Path):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Artist" / "Album").resolve()
    first_track = (album_root / "Disc One" / "one.mp3").resolve()
    second_track = (album_root / "Bonus Tracks" / "two.mp3").resolve()
    for track_path in (first_track, second_track):
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "artist",
            }],
        },
    )

    assert resolve_album_root_from_track_paths(config, {str(first_track), str(second_track)}) == album_root
    assert resolve_album_context(
        config,
        {"tracks": [{"path": str(first_track)}, {"path": str(second_track)}]},
    ).album_root == album_root


def test_validate_local_cover_source_rejects_outside_path(config, tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    inside_cover = (album_root / "cover.jpg").resolve()
    outside_cover = (tmp_path / "outside.jpg").resolve()
    inside_cover.parent.mkdir(parents=True, exist_ok=True)
    inside_cover.write_bytes(b"cover")
    outside_cover.write_bytes(b"outside")
    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(tmp_path),
                "layout_mode": "artist",
            }],
        },
    )

    assert validate_local_cover_source(config, album_root, str(inside_cover)) == inside_cover
    with pytest.raises(ValueError, match="outside the album folder"):
        validate_local_cover_source(config, album_root, str(outside_cover))


def test_validate_local_cover_source_rejects_managed_preview(config, tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    managed_preview = (
        album_root / ".album-haven" / "v1" / "cover_variants" / "aa" / "aabb.jpg"
    )
    managed_preview.parent.mkdir(parents=True)
    managed_preview.write_bytes(b"preview")
    save_library_root_settings(
        config,
        {
            "main_library_roots": [
                {"id": "main-1", "path": str(tmp_path), "layout_mode": "artist"}
            ]
        },
    )

    with pytest.raises(ValueError, match="managed preview"):
        validate_local_cover_source(config, album_root, str(managed_preview))


def test_best_remaining_local_cover_ignores_managed_preview(tmp_path: Path):
    album_root = tmp_path / "Artist" / "Album"
    regular = album_root / "booklet.jpg"
    managed_preview = (
        album_root / ".album-haven" / "cover_variants" / "aa" / "aabb.jpg"
    )
    _write_jpeg(regular, (220, 40, 40), size=(32, 20))
    _write_jpeg(managed_preview, (40, 40, 220), size=(480, 480))

    chosen = cover_workflow.choose_best_remaining_local_cover(
        album_root,
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
        score_image=score_image,
    )

    assert chosen == regular


def test_validate_local_cover_source_requires_configured_library_root(config, tmp_path: Path):
    configured_root = (tmp_path / "configured").resolve()
    album_root = (tmp_path / "unconfigured" / "Artist" / "Album").resolve()
    source_cover = (album_root / "cover.jpg").resolve()
    source_cover.parent.mkdir(parents=True, exist_ok=True)
    source_cover.write_bytes(b"cover")

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(configured_root),
                "layout_mode": "artist",
            }],
        },
    )

    with pytest.raises(ValueError, match="outside the configured library roots"):
        validate_local_cover_source(config, album_root, str(source_cover))


def test_write_remote_cover_bytes_as_authoritative_cover_reserves_existing_cover_and_writes_jpeg(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    current_cover = album_root / "cover.jpg"
    _write_jpeg(current_cover, (220, 60, 60), size=(16, 16))

    written = write_remote_cover_bytes_as_authoritative_cover(
        album_root,
        _image_bytes((30, 160, 220), image_format="PNG", size=(24, 24)),
    )

    assert written == current_cover
    assert image_dimensions(current_cover) == (24, 24)
    assert image_dimensions(album_root / "cover-existing-1.jpg") == (16, 16)


def test_authoritative_cover_replace_is_hidden_from_library_watcher(
    tmp_path: Path,
    monkeypatch,
):
    from music_app.services.library_watch_suppression import (
        is_library_watch_event_suppressed,
    )

    album_root = tmp_path / "Artist" / "Album"
    target = album_root / "cover.jpg"
    real_replace = cover_workflow.os.replace
    observed = []

    def checked_replace(source, destination):
        observed.append(is_library_watch_event_suppressed(destination))
        return real_replace(source, destination)

    monkeypatch.setattr(cover_workflow.os, "replace", checked_replace)
    written = write_remote_cover_bytes_as_authoritative_cover(
        album_root,
        _image_bytes((30, 160, 220), image_format="PNG", size=(24, 24)),
    )

    assert written == target
    assert observed == [True]


class _LifecycleConvertedImage:
    def __init__(
        self,
        *,
        encoded_bytes: bytes = b"encoded-jpeg-bytes",
        save_error: BaseException | None = None,
        close_error: BaseException | None = None,
    ):
        self.encoded_bytes = encoded_bytes
        self.save_error = save_error
        self.close_error = close_error
        self.close_calls = 0

    def save(self, target, *, format, quality):
        assert format == "JPEG"
        assert quality == 95
        if self.save_error is not None:
            raise self.save_error
        target.write(self.encoded_bytes)

    def close(self):
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error


class _LifecycleSourceImage:
    def __init__(
        self,
        converted_image=None,
        *,
        convert_error: BaseException | None = None,
        close_error: BaseException | None = None,
    ):
        self.converted_image = converted_image
        self.convert_error = convert_error
        self.close_error = close_error
        self.close_calls = 0

    def convert(self, mode):
        assert mode == "RGB"
        if self.convert_error is not None:
            raise self.convert_error
        return self.converted_image

    def close(self):
        self.close_calls += 1
        if self.close_error is not None:
            raise self.close_error


def _decode_as(monkeypatch, source_image):
    monkeypatch.setattr(
        cover_workflow,
        "decode_image_bytes",
        lambda raw_bytes: (source_image, 24, 24),
    )


def test_prepare_remote_cover_bytes_closes_source_and_converted_images_after_encoding(monkeypatch):
    converted_image = _LifecycleConvertedImage()
    source_image = _LifecycleSourceImage(converted_image)
    _decode_as(monkeypatch, source_image)

    prepared_bytes = cover_workflow.prepare_remote_cover_bytes_for_authoritative_write(
        b"remote-image-bytes",
    )

    assert prepared_bytes == b"encoded-jpeg-bytes"
    assert source_image.close_calls == 1
    assert converted_image.close_calls == 1


def test_prepare_remote_cover_bytes_closes_source_without_masking_convert_failure(monkeypatch):
    convert_error = RuntimeError("convert failed")
    source_image = _LifecycleSourceImage(convert_error=convert_error)
    _decode_as(monkeypatch, source_image)

    with pytest.raises(RuntimeError) as exc_info:
        cover_workflow.prepare_remote_cover_bytes_for_authoritative_write(
            b"remote-image-bytes",
        )

    assert exc_info.value is convert_error
    assert source_image.close_calls == 1


def test_prepare_remote_cover_bytes_closes_both_images_without_masking_save_failure(monkeypatch):
    save_error = RuntimeError("save failed")
    converted_image = _LifecycleConvertedImage(save_error=save_error)
    source_image = _LifecycleSourceImage(converted_image)
    _decode_as(monkeypatch, source_image)

    with pytest.raises(RuntimeError) as exc_info:
        cover_workflow.prepare_remote_cover_bytes_for_authoritative_write(
            b"remote-image-bytes",
        )

    assert exc_info.value is save_error
    assert converted_image.close_calls == 1
    assert source_image.close_calls == 1


def test_prepare_remote_cover_bytes_cleanup_failures_do_not_mask_save_failure(monkeypatch):
    save_error = RuntimeError("save failed")
    converted_image = _LifecycleConvertedImage(
        save_error=save_error,
        close_error=RuntimeError("converted close failed"),
    )
    source_image = _LifecycleSourceImage(
        converted_image,
        close_error=RuntimeError("source close failed"),
    )
    _decode_as(monkeypatch, source_image)

    with pytest.raises(RuntimeError) as exc_info:
        cover_workflow.prepare_remote_cover_bytes_for_authoritative_write(
            b"remote-image-bytes",
        )

    assert exc_info.value is save_error
    assert converted_image.close_calls == 1
    assert source_image.close_calls == 1


def test_save_pasted_image_as_authoritative_cover_preserves_distinct_previous_cover(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    current_cover = album_root / "cover.jpg"
    _write_jpeg(current_cover, (220, 60, 60), size=(16, 16))
    pasted_bytes = _image_bytes((30, 160, 220), image_format="PNG", size=(24, 24))
    data_url = f"data:image/png;base64,{base64.b64encode(pasted_bytes).decode('ascii')}"

    previous_bytes = current_cover.read_bytes()
    promotion = save_pasted_image_as_authoritative_cover(data_url, album_root)

    assert promotion.cover_path == current_cover
    assert promotion.reserve_artifact == album_root / "cover-existing-1.jpg"
    assert image_dimensions(current_cover) == (24, 24)
    assert (album_root / "cover-existing-1.jpg").read_bytes() == previous_bytes


def test_download_remote_cover_to_folder_reports_write_returned_no_file(tmp_path: Path):
    fetch_calls: list[dict[str, object]] = []

    def fake_fetch_remote_image(image_url: str, *, user_agent: str, service: str, context: str):
        fetch_calls.append({
            "image_url": image_url,
            "user_agent": user_agent,
            "service": service,
            "context": context,
        })
        return RemoteImageFetchResult(b"image-bytes", "image/jpeg", "ok", image_url)

    written, detail = download_remote_cover_to_folder(
        tmp_path,
        " https://images.example/cover.jpg ",
        "AlbumHavenTests/1.0",
        fetch_remote_image_func=fake_fetch_remote_image,
        write_cover_func=lambda *_args, **_kwargs: None,
    )

    assert written is None
    assert fetch_calls == [{
        "image_url": "https://images.example/cover.jpg",
        "user_agent": "AlbumHavenTests/1.0",
        "service": "manual-remote",
        "context": f"manual-cover-download:{tmp_path.name}",
    }]
    assert detail == {
        "source": "manual-remote",
        "url": "https://images.example/cover.jpg",
        "folder": str(tmp_path),
        "written_path": None,
        "reason": "write_returned_no_file",
    }


def test_download_remote_cover_to_folder_reports_invalid_image_as_write_returned_no_file(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()

    def fake_fetch_remote_image(image_url: str, *, user_agent: str, service: str, context: str):
        return RemoteImageFetchResult(b"not-an-image", "image/jpeg", "ok", image_url)

    written, detail = download_remote_cover_to_folder(
        album_root,
        "https://images.example/not-an-image.jpg",
        "AlbumHavenTests/1.0",
        fetch_remote_image_func=fake_fetch_remote_image,
    )

    assert written is None
    assert not (album_root / "cover.jpg").exists()
    assert detail == {
        "source": "manual-remote",
        "url": "https://images.example/not-an-image.jpg",
        "folder": str(album_root),
        "written_path": None,
        "reason": "write_returned_no_file",
    }


def test_delete_local_cover_and_choose_next_promotes_best_remaining_square_cover(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    active_cover = (album_root / "cover.jpg").resolve()
    better_cover = (album_root / "folder.jpg").resolve()
    other_art = (album_root / "booklet.png").resolve()
    _write_jpeg(active_cover, (220, 60, 60), size=(12, 12))
    _write_jpeg(better_cover, (30, 160, 220), size=(40, 40))
    _write_jpeg(other_art, (30, 30, 180), size=(40, 20))

    next_cover = delete_local_cover_and_choose_next(
        album_root=album_root,
        source_path=active_cover,
        active_cover_path=active_cover,
        image_extensions={".jpg", ".png"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: abs(width - height) / max(width, height) <= 0.18
        if width > 0 and height > 0
        else False,
        score_image=score_image,
    )

    assert not active_cover.exists()
    assert next_cover == better_cover


def test_delete_local_cover_and_choose_next_skips_generated_preview_assets(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    active_cover = (album_root / "cover.jpg").resolve()
    generated_preview = (album_root / "album-haven-preview.jpg").resolve()
    generated_variant = (
        album_root / ".album-haven" / "cover_variants" / "ab" / "generated.jpg"
    ).resolve()
    remaining_cover = (album_root / "folder.jpg").resolve()
    _write_jpeg(active_cover, (220, 60, 60), size=(12, 12))
    _write_jpeg(generated_preview, (30, 160, 220), size=(100, 100))
    _write_jpeg(generated_variant, (160, 30, 220), size=(120, 120))
    _write_jpeg(remaining_cover, (30, 220, 160), size=(40, 40))

    next_cover = delete_local_cover_and_choose_next(
        album_root=album_root,
        source_path=active_cover,
        active_cover_path=active_cover,
        image_extensions={".jpg"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: abs(width - height) / max(width, height) <= 0.18,
        score_image=score_image,
    )

    assert not active_cover.exists()
    assert generated_preview.exists()
    assert generated_variant.exists()
    assert next_cover == remaining_cover


def test_delete_local_cover_and_choose_next_preserves_active_cover_when_non_active_image_is_deleted(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    active_cover = (album_root / "cover.jpg").resolve()
    non_active_cover = (album_root / "alternate.jpg").resolve()
    _write_jpeg(active_cover, (220, 60, 60), size=(12, 12))
    _write_jpeg(non_active_cover, (30, 160, 220), size=(40, 40))

    next_cover = delete_local_cover_and_choose_next(
        album_root=album_root,
        source_path=non_active_cover,
        active_cover_path=active_cover,
        image_extensions={".jpg", ".png"},
        image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: abs(width - height) / max(width, height) <= 0.18
        if width > 0 and height > 0
        else False,
        score_image=score_image,
    )

    assert not non_active_cover.exists()
    assert active_cover.exists()
    assert next_cover == active_cover


def test_album_copy_roots_name_every_other_folder_holding_the_album(config, monkeypatch, tmp_path: Path):
    """Owner 2026-11-21 (Art Zoyd, Phase IV): one album with a copy in two library roots listed only one folder."""
    first_root = (tmp_path / "ConfiguredA").resolve()
    second_root = (tmp_path / "ConfiguredB").resolve()
    first_album = first_root / "Artist" / "Album"
    second_album = second_root / "Artist" / "Album"
    disc_album = first_root / "Artist" / "Double"
    tracks = {
        first_album / "01.mp3", first_album / "02.mp3",
        second_album / "01.mp3", second_album / "02.mp3",
    }
    disc_tracks = {disc_album / "CD1" / "01.mp3", disc_album / "CD2" / "01.mp3"}
    for track_path in tracks | disc_tracks:
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    save_library_root_settings(config, {"main_library_roots": [
        {"id": "main-1", "path": str(first_root), "layout_mode": "artist"},
        {"id": "main-2", "path": str(second_root), "layout_mode": "artist"},
    ]})
    configured_roots = cover_workflow.get_library_roots(config)
    # The caller's one root-settings read serves every folder; the lookup reads none itself.
    monkeypatch.setattr(cover_workflow, "get_library_roots", lambda _config: pytest.fail("roots re-read"))

    assert cover_workflow.resolve_album_copy_roots(
        first_album, {str(path) for path in tracks}, configured_roots,
    ) == [second_album]
    # Disc folders under the album folder are already listed with it.
    assert cover_workflow.resolve_album_copy_roots(
        disc_album, {str(path) for path in disc_tracks}, configured_roots,
    ) == []


def test_local_cover_source_may_be_any_folder_holding_the_album(config, tmp_path: Path):
    """A listed file of the album's other copy can be chosen; a file of another album cannot."""
    first_root = (tmp_path / "ConfiguredA").resolve()
    second_root = (tmp_path / "ConfiguredB").resolve()
    first_album = first_root / "Artist" / "Album"
    second_album = second_root / "Artist" / "Album"
    other_album = second_root / "Artist" / "Other"
    tracks = {first_album / "01.mp3", second_album / "01.mp3", other_album / "01.mp3"}
    for track_path in tracks:
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
    _write_cover_jpeg(second_album / "cover.jpg")
    _write_cover_jpeg(other_album / "cover.jpg")
    save_library_root_settings(config, {"main_library_roots": [
        {"id": "main-1", "path": str(first_root), "layout_mode": "artist"},
        {"id": "main-2", "path": str(second_root), "layout_mode": "artist"},
    ]})
    album_tracks = {str(first_album / "01.mp3"), str(second_album / "01.mp3")}

    assert validate_local_cover_source(
        config, first_album, str(second_album / "cover.jpg"), track_paths=album_tracks,
    ) == second_album / "cover.jpg"
    assert cover_workflow.album_source_root_for(
        first_album, second_album / "cover.jpg", track_paths=album_tracks,
        configured_roots=cover_workflow.get_library_roots(config),
    ) == second_album
    with pytest.raises(ValueError, match="outside the album folder"):
        validate_local_cover_source(
            config, first_album, str(other_album / "cover.jpg"), track_paths=album_tracks,
        )


def _write_cover_jpeg(path: Path) -> None:
    assert Image is not None
    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), (200, 30, 30)).save(buffer, format="JPEG")
    path.write_bytes(buffer.getvalue())


@pytest.mark.parametrize("folder_name", ["CD{}", "Часть {}", "Part {}", "Teil {}", "Диск {}"])
def test_resolve_album_root_uses_album_folder_above_disc_part_folders(config, tmp_path: Path, folder_name: str):
    library_root = (tmp_path / "Library").resolve()
    album_root = (library_root / "Folk Rock" / "Artist" / "2009 - Album").resolve()
    track_paths = set()
    for disc_number in range(1, 5):
        track_path = album_root / folder_name.format(disc_number) / f"{disc_number:02d}.mp3"
        track_path.parent.mkdir(parents=True, exist_ok=True)
        track_path.write_bytes(b"track")
        track_paths.add(str(track_path))

    save_library_root_settings(
        config,
        {
            "main_library_roots": [{
                "id": "main-1",
                "path": str(library_root),
                "layout_mode": "genre/artist",
            }],
        },
    )

    assert resolve_album_root_from_track_paths(config, track_paths) == album_root
    assert cover_workflow.resolve_album_write_root_from_track_paths(config, track_paths) == album_root
def test_replaced_pasted_cover_remains_in_gallery_and_can_be_reselected(tmp_path):
    album_root = tmp_path / "Album"
    current = album_root / "cover.jpg"
    _write_jpeg(current, (220, 60, 60), size=(32, 32))
    original = current.read_bytes()
    image = _image_bytes((30, 160, 220), image_format="PNG", size=(32, 32))
    save_pasted_image_as_authoritative_cover(
        "data:image/png;base64," + base64.b64encode(image).decode("ascii"), album_root,
    )
    replacement = current.read_bytes()
    payload = serialize_cover_gallery_payload(
        album_root=album_root, track_paths=set(), file_cache={},
        image_extensions={".jpg"}, image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height,
    )
    previous = next(Path(row["candidate_cover_path"]) for row in payload["local_covers"]
                    if Path(row["candidate_cover_path"]).read_bytes() == original)
    promotion = cover_workflow.begin_local_image_promotion(previous, album_root)
    cover_workflow.complete_local_image_promotion(promotion)
    assert current.read_bytes() == original
    assert any(path.read_bytes() == replacement for path in album_root.glob("cover-existing-*.jpg"))


def test_gallery_does_not_report_empty_when_local_inventory_is_unreadable(tmp_path, monkeypatch):
    from music_app.services import cover_state

    def unavailable(_directory):
        raise OSError("Library unavailable")

    monkeypatch.setattr(cover_state.os, "scandir", unavailable)
    with pytest.raises(OSError, match="Library unavailable"):
        serialize_cover_gallery_payload(
            album_root=tmp_path, track_paths=set(), file_cache={},
            image_extensions={".jpg"}, image_dimensions=image_dimensions,
            is_squareish_cover=lambda width, height: width == height,
        )


def test_remote_progress_gallery_does_not_read_local_inventory(tmp_path, monkeypatch):
    from music_app.services import cover_state

    def unexpected_scan(*_args, **_kwargs):
        pytest.fail("remote progress must not rescan local artwork")

    monkeypatch.setattr(cover_state, "iter_local_cover_candidates", unexpected_scan)
    payload = serialize_cover_gallery_payload(
        album_root=tmp_path, track_paths=set(), file_cache={},
        image_extensions={".jpg"}, image_dimensions=image_dimensions,
        is_squareish_cover=lambda width, height: width == height, include_local=False,
        candidate_snapshot={"candidates": [{"id": "saved"}], "revision": 1},
    )
    assert payload["local_inventory_complete"] is False
    assert "local_covers" not in payload
    assert "other_art" not in payload
    assert payload["candidate_snapshot"]["candidates"] == [{"id": "saved"}]


def test_disc_album_accepts_the_shared_album_folder_cover_but_not_a_sibling_disc(config, tmp_path: Path):
    # UI-2 (owner): Album/cover.jpg beside CD1..CD4 is listed by Cover Look Up for an album holding one disc,
    # so Save must accept it; another disc's art stays out.
    library_root = (tmp_path / "Library").resolve()
    album_folder = (library_root / "Artist" / "Box Set").resolve()
    track_path = (album_folder / "CD1" / "01.mp3").resolve()
    shared_cover = (album_folder / "cover.jpg").resolve()
    sibling_cover = (album_folder / "CD2" / "front.jpg").resolve()
    artist_cover = (library_root / "Artist" / "artist.jpg").resolve()
    track_path.parent.mkdir(parents=True)
    sibling_cover.parent.mkdir(parents=True)
    track_path.write_bytes(b"track")
    (album_folder / "CD2" / "01.mp3").write_bytes(b"track")
    for image in (shared_cover, sibling_cover, artist_cover):
        image.write_bytes(_image_bytes((40, 40, 220), image_format="JPEG"))
    save_library_root_settings(
        config,
        {"main_library_roots": [{"id": "main-1", "path": str(library_root), "layout_mode": "artist"}]},
    )
    context = resolve_album_context(config, {"tracks": [{"path": str(track_path)}]})

    assert validate_local_cover_source(
        config, context.album_root, str(shared_cover), track_paths=context.track_paths,
    ) == shared_cover
    for outside in (sibling_cover, artist_cover):
        with pytest.raises(ValueError, match="outside the album folder"):
            validate_local_cover_source(config, context.album_root, str(outside), track_paths=context.track_paths)


def test_part_folders_with_any_name_save_the_album_folder_cover(config, tmp_path: Path):
    # Owner (11-09): Последнее Испытание keeps its tracks in "Часть 1".."Часть 4" and cover.jpg in the album folder.
    # Cover Look Up listed that cover, but saving it said it was outside the album folder.
    from music_app.services.cover_workflow import resolve_album_write_root_from_track_paths

    library_root = (tmp_path / "Library").resolve()
    album_folder = (library_root / "Artist" / "2009 - Album").resolve()
    tracks = [(album_folder / f"Часть {part}" / f"0{part} - Song.mp3").resolve() for part in (1, 2)]
    cover = (album_folder / "cover.jpg").resolve()
    for track in tracks:
        track.parent.mkdir(parents=True)
        track.write_bytes(b"track")
    cover.write_bytes(_image_bytes((40, 40, 220), image_format="JPEG"))
    artist_cover = (library_root / "Artist" / "artist.jpg").resolve()
    artist_cover.write_bytes(_image_bytes((40, 40, 220), image_format="JPEG"))
    save_library_root_settings(
        config,
        {"main_library_roots": [{"id": "main-1", "path": str(library_root), "layout_mode": "artist"}]},
    )
    track_paths = {str(track) for track in tracks}

    album_root = resolve_album_write_root_from_track_paths(config, track_paths)

    assert album_root == album_folder
    assert validate_local_cover_source(config, album_root, str(cover), track_paths=track_paths) == cover
    with pytest.raises(ValueError, match="outside the album folder"):
        validate_local_cover_source(config, album_root, str(artist_cover), track_paths=track_paths)


def test_a_folder_holding_other_albums_is_never_the_album_folder_for_saving(config, tmp_path: Path):
    # Owner (12-07): an album with tracks in two folders of a folder that also holds other albums' folders
    # listed and accepted every other album's art. That folder is not its album folder.
    from music_app.services.cover_workflow import resolve_album_write_root_from_track_paths

    library_root = (tmp_path / "Library").resolve()
    shared = (library_root / "Artist" / "Unreleased" / "Not on albums").resolve()
    tracks = [(shared / name / "01 - Song.mp3").resolve() for name in ("Covers", "Various")]
    other_album = (shared / "2009 - New Songs" / "01 - Song.flac").resolve()
    for track in (*tracks, other_album):
        track.parent.mkdir(parents=True)
        track.write_bytes(b"track")
    other_cover = shared / "2009 - New Songs" / "cover.jpg"
    other_cover.write_bytes(_image_bytes((40, 40, 220), image_format="JPEG"))
    save_library_root_settings(
        config,
        {"main_library_roots": [{"id": "main-1", "path": str(library_root), "layout_mode": "artist"}]},
    )
    config["SUPPORTED_EXTENSIONS"] = {".mp3", ".flac"}
    track_paths = {str(track) for track in tracks}

    album_root = resolve_album_write_root_from_track_paths(config, track_paths)

    assert album_root == shared / "Covers"
    with pytest.raises(ValueError, match="outside the album folder"):
        validate_local_cover_source(config, album_root, str(other_cover), track_paths=track_paths)


@pytest.mark.skipif(__import__("os").path.normcase("A") != "a", reason="paths differ only by case on Windows")
def test_a_saved_cover_reads_back_as_the_file_cover_look_up_lists(config, tmp_path: Path):
    # Owner (12-05, 12-07): an image the first artbox's saved selection holds is numbered in its Cover Look Up,
    # even when the second artbox holds it too. A saved path spelled differently from the file (another letter
    # case, as older saves stored it) named another reference than the card's, so its number never showed.
    from music_app.routes.api_cover_helpers import serialize_ordered_cover_selection_for_read

    library_root = (tmp_path / "Library").resolve()
    album_folder = library_root / "Artist" / "2002 - Album"
    album_folder.mkdir(parents=True)
    track = album_folder / "01 - Song.mp3"
    track.write_bytes(b"track")
    files = [album_folder / name for name in ("cover.jpg", "cover-existing-1.jpg")]
    for path in files:
        path.write_bytes(_image_bytes((40, 40, 220), image_format="JPEG"))
    save_library_root_settings(
        config,
        {"main_library_roots": [{"id": "main-1", "path": str(library_root), "layout_mode": "artist"}]},
    )
    selection = {"selected_covers_revision": 2, "selected_covers": [
        {"selection_id": "first", "kind": "local", "path": str(files[0])},
        {"selection_id": "second", "kind": "local", "path": str(files[1]).upper()},
    ]}

    published = serialize_ordered_cover_selection_for_read(config, {str(track)}, selection, remote_read=True)

    assert [item.get("path") for item in published] == [str(files[0]), str(files[1])]
    assert not any(item.get("unavailable") for item in published)


def test_delete_local_cover_contract_reselects_within_the_album_at_production_library_size(tmp_path: Path, monkeypatch):
    from music_app.services import covers as covers_module
    from tests.py.bounded_interactions import OperationCounts, measure_in_process_proof
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    def write_jpeg(path: Path, size: tuple[int, int]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        buffer = io.BytesIO()
        Image.new("RGB", size, (200, 40, 40)).save(buffer, format="JPEG")
        path.write_bytes(buffer.getvalue())

    def run(album_count: int) -> OperationCounts:
        library_root = tmp_path / f"library-{album_count}"
        for index in range(album_count):
            write_jpeg(library_root / f"Artist {index:04d}" / "Album" / "cover.jpg", (8, 8))
        album_root = (library_root / "Selected" / "Album").resolve()
        active = album_root / "cover.jpg"
        write_jpeg(active, (16, 16))
        write_jpeg(album_root / "back.jpg", (16, 8))
        write_jpeg(album_root / "scans" / "front.jpg", (12, 12))
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers_module,)):
            chosen = delete_local_cover_and_choose_next(
                album_root=album_root,
                source_path=active,
                active_cover_path=active,
                image_extensions={".jpg"},
                image_dimensions=image_dimensions,
                is_squareish_cover=lambda width, height: width == height,
                score_image=score_image,
            )
        assert chosen == album_root / "scans" / "front.jpg"
        return counts

    # BI-20 (audit 2026-12-09): the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets.
    small, production = measure_in_process_proof(
        interaction_id="py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_local_delete",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 1, "stat_calls": 9, "open_calls": 0, "media_parses": 2},
        growth=("stat_calls", 0),
    )
    assert small == production


def test_album_root_resolution_contract_probes_only_the_selected_disc_folder_at_production_library_size(config, tmp_path: Path, monkeypatch):
    from tests.py.bounded_interactions import OperationCounts, measure_in_process_proof
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    def run(album_count: int) -> OperationCounts:
        main_root = (tmp_path / f"main-{album_count}").resolve()
        for index in range(album_count):
            sibling = main_root / f"Artist {index:04d}" / "Album" / "01.mp3"
            sibling.parent.mkdir(parents=True)
            sibling.write_bytes(b"track")
        track_path = main_root / "Selected" / "Album" / "CD1" / "01.mp3"
        track_path.parent.mkdir(parents=True)
        track_path.write_bytes(b"track")
        (main_root / "Selected" / "Album" / "CD2").mkdir()
        save_library_root_settings(config, {
            "main_library_roots": [{"id": "main", "path": str(main_root), "layout_mode": "artist"}],
        })
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts):
            album_root = resolve_album_root_from_track_paths(config, {str(track_path)})
        assert album_root == track_path.parent
        return counts

    # BI-20 (audit 2026-12-09): the route's registered contract is the real-Postgres one
    # (test_route_library_sql_scans_postgres); this proof on doubles keeps its own budgets.
    small, production = measure_in_process_proof(
        interaction_id="py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_start",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 1, "stat_calls": 14, "open_calls": 0},
        growth=("stat_calls", 0),
    )
    assert small == production


def test_track_folder_check_reads_the_configured_roots_once_however_many_tracks(monkeypatch, tmp_path):
    # Freeze guard (BI-05): the check read the library roots from Postgres once per track of the album.
    # It now reads none itself: it checks every track against the caller's one read.
    from music_app.services import cover_workflow

    album = tmp_path / "Music" / "Artist" / "Album"
    album.mkdir(parents=True)
    tracks = {str(album / f"{index:02d}.flac") for index in range(6)}

    monkeypatch.setattr(cover_workflow, "get_library_roots", lambda _config: pytest.fail("roots re-read"))
    monkeypatch.setattr(cover_workflow, "_is_valid_album_root", lambda *_args, **_kwargs: False)

    configured_roots = [{"path": str(tmp_path / "Music")}]
    assert cover_workflow._is_in_album_track_folder(album / "cover.jpg", tracks, configured_roots) is False


def _album_files(album_root: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in album_root.rglob("*") if path.is_file()}


def _patterned_png_bytes(size: tuple[int, int]) -> bytes:
    assert Image is not None
    buffer = io.BytesIO()
    Image.open(io.BytesIO(_resized_patterned_jpeg_bytes(size=size, quality=95))).save(buffer, format="PNG")
    return buffer.getvalue()


# Owner 2026-12-06: "when downloading we might want to check if such cover already exist (image hash). if user is
# trying to save card that already exist we can scroll to existing cover and highlight it in green. If cover is
# bigger in size - override".
def test_a_saved_download_of_art_the_album_has_at_no_larger_size_selects_that_file_and_writes_nothing(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    (album_root / "Art").mkdir(parents=True)
    existing = album_root / "Art" / "Front.jpg"
    existing.write_bytes(_resized_patterned_jpeg_bytes(size=(600, 620), quality=90))
    (album_root / "cover.jpg").write_bytes(_image_bytes((200, 30, 30), image_format="JPEG", size=(500, 500)))
    before = _album_files(album_root)
    incoming = _resized_patterned_jpeg_bytes(size=(300, 310), quality=60)

    promotion = cover_workflow.begin_prepared_remote_cover_promotion(album_root, incoming, reuse_matching_local=True)
    cover_workflow.complete_local_image_promotion(promotion)

    assert promotion.cover_path == existing
    assert promotion.matched_existing is True and promotion.wrote_cover is False
    assert promotion.reserve_artifact is None
    assert _album_files(album_root) == before, "no file is written, renamed or backed up"


def test_a_saved_larger_download_of_art_the_album_has_replaces_that_file_in_place(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    album_root.mkdir(parents=True)
    existing = album_root / "front.png"
    existing.write_bytes(_patterned_png_bytes((300, 310)))
    other = album_root / "cover.jpg"
    other.write_bytes(_image_bytes((200, 30, 30), image_format="JPEG", size=(500, 500)))
    other_bytes = other.read_bytes()
    incoming = _resized_patterned_jpeg_bytes(size=(900, 930), quality=90)

    promotion = cover_workflow.begin_prepared_remote_cover_promotion(album_root, incoming, reuse_matching_local=True)
    cover_workflow.complete_local_image_promotion(promotion)

    assert promotion.cover_path == existing
    assert promotion.matched_existing is True and promotion.wrote_cover is True
    assert image_dimensions(existing) == (900, 930)
    with Image.open(existing) as image:
        assert image.format == "PNG", "the file keeps its name and its kind"
    assert other.read_bytes() == other_bytes
    assert sorted(path.name for path in album_root.iterdir()) == ["cover.jpg", "front.png"], "no backup copy"


def test_a_saved_download_of_new_art_becomes_cover_jpg_and_backs_up_the_previous_one(tmp_path: Path):
    album_root = (tmp_path / "Artist" / "Album").resolve()
    album_root.mkdir(parents=True)
    previous = album_root / "cover.jpg"
    previous_bytes = _image_bytes((200, 30, 30), image_format="JPEG", size=(500, 500))
    previous.write_bytes(previous_bytes)
    incoming = _resized_patterned_jpeg_bytes(size=(600, 620), quality=90)

    promotion = cover_workflow.begin_prepared_remote_cover_promotion(album_root, incoming, reuse_matching_local=True)
    cover_workflow.complete_local_image_promotion(promotion)

    assert promotion.cover_path == previous
    assert promotion.matched_existing is False
    assert previous.read_bytes() == incoming
    assert (album_root / "cover-existing-1.jpg").read_bytes() == previous_bytes
