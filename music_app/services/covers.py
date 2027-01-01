from __future__ import annotations
from collections import OrderedDict
from concurrent.futures import Future
import hashlib
import io
import os
from collections.abc import Iterable
from pathlib import Path, PurePath
from types import SimpleNamespace
import re
from threading import Lock, RLock

from config import DataDirectory, data_directory
from music_app.services.generated_preview_storage import is_managed_preview_path
from music_app.services.library_watch_suppression import suppress_library_watch_events

try:
    from PIL import Image, ImageFilter
except ImportError:
    Image = None
    ImageFilter = None

from music_app.services.runtime_shutdown import create_daemon_executor

_COVER_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
_PREFERRED_COVER_STEMS = ("cover", "folder", "front", "album", "art")
_LOW_QUALITY_COVER_STEMS = ("albumartsmall",)
# "Back Cover" and "Front Inside" are scans of other sides.
_OTHER_SIDE_TOKENS = {"back", "rear", "inside", "inner", "inlay", "tray", "spine", "booklet"}
_IMAGE_DIMENSIONS_CACHE_LOCK = Lock()
_IMAGE_DIMENSIONS_CACHE: dict[str, tuple[tuple[int, int] | None, tuple[int, int]]] = {}
_COVER_VARIANT_PREWARM_LOCK = RLock()
_COVER_VARIANT_PREWARM_INFLIGHT: dict[str, dict[str, object]] = {}
_COVER_VARIANT_ADMISSION_LOCK = Lock()
_COVER_VARIANT_ADMISSION_INFLIGHT: set[tuple[str, str, int, str]] = set()
_COVER_VARIANT_ADMISSION_WORKERS = 2
_COVER_VARIANT_BACKGROUND_WORKERS = 2
_COVER_VARIANT_BACKGROUND_CAPACITY = (
    _COVER_VARIANT_ADMISSION_WORKERS + _COVER_VARIANT_BACKGROUND_WORKERS
)
_COVER_VARIANT_BACKGROUND_PENDING: OrderedDict[
    tuple[str, str, int, str], tuple[Path, dict[str, object]]
] = OrderedDict()
_COVER_VARIANT_BACKGROUND_RUNNING: set[tuple[str, str, int, str]] = set()
_COVER_VARIANT_BACKGROUND_DRAINERS = 0
_COVER_VARIANT_FOREGROUND_WORKERS = 5
_COVER_VARIANT_INTERACTIVE_WORKERS = 1
_COVER_VARIANT_ADMISSION_EXECUTOR = create_daemon_executor(
    max_workers=_COVER_VARIANT_ADMISSION_WORKERS,
    thread_name_prefix="albumhaven-cover-variant-admission",
)
_COVER_VARIANT_PREWARM_EXECUTOR = create_daemon_executor(
    max_workers=_COVER_VARIANT_BACKGROUND_WORKERS,
    thread_name_prefix="albumhaven-cover-variant",
)
_COVER_VARIANT_FOREGROUND_EXECUTOR = create_daemon_executor(
    max_workers=_COVER_VARIANT_FOREGROUND_WORKERS,
    thread_name_prefix="albumhaven-cover-variant-demand",
)
_COVER_VARIANT_INTERACTIVE_EXECUTOR = create_daemon_executor(
    max_workers=_COVER_VARIANT_INTERACTIVE_WORKERS,
    thread_name_prefix="albumhaven-cover-variant-interactive",
)
_COVER_VARIANT_PRIORITY_BACKGROUND = "background"
_COVER_VARIANT_PRIORITY_FOREGROUND = "foreground"
_COVER_VARIANT_PRIORITY_INTERACTIVE = "interactive"
_COVER_VARIANT_PRIORITY_RANK = {
    _COVER_VARIANT_PRIORITY_BACKGROUND: 0,
    _COVER_VARIANT_PRIORITY_FOREGROUND: 1,
    _COVER_VARIANT_PRIORITY_INTERACTIVE: 2,
}
_COVER_VARIANT_CACHE_POLICY_VERSION = "opaque-png-jpeg-q95-444-v1"


def _resampling_bilinear():
    if Image is None:
        return None
    resampling = getattr(Image, "Resampling", Image)
    return getattr(resampling, "BILINEAR", getattr(Image, "BILINEAR", 2))


def _resampling_lanczos():
    if Image is None:
        return None
    resampling = getattr(Image, "Resampling", Image)
    return getattr(resampling, "LANCZOS", getattr(Image, "LANCZOS", _resampling_bilinear()))


def _decode_image_bytes(raw_bytes: bytes):
    if Image is None:
        return None
    try:
        img = Image.open(io.BytesIO(raw_bytes))
        img.load()
        return img
    except Exception:
        return None


def _image_visual_fingerprint(img) -> bytes | None:
    try:
        reduced = img.convert("RGB").resize((64, 64), _resampling_lanczos())
        if ImageFilter is not None:
            reduced = reduced.filter(ImageFilter.GaussianBlur(radius=1.0))
        return reduced.tobytes()
    except Exception:
        return None


def _maximum_visual_block_delta(
    existing_fingerprint: bytes,
    incoming_fingerprint: bytes,
) -> float:
    block_totals = [0] * 64
    for pixel_index in range(64 * 64):
        byte_index = pixel_index * 3
        block_index = ((pixel_index // 64) // 8) * 8 + ((pixel_index % 64) // 8)
        for channel_offset in range(3):
            block_totals[block_index] += abs(
                existing_fingerprint[byte_index + channel_offset]
                - incoming_fingerprint[byte_index + channel_offset]
            )
    return max(block_totals, default=0) / (8 * 8 * 3)


def _image_difference_hash(img) -> int | None:
    try:
        reduced = img.convert("L").resize((9, 8), _resampling_bilinear())
        get_flattened_data = getattr(reduced, "get_flattened_data", None)
        pixels = list(
            get_flattened_data()
            if callable(get_flattened_data)
            else reduced.getdata()
        )
        fingerprint = 0
        for y in range(8):
            row_offset = y * 9
            for x in range(8):
                fingerprint <<= 1
                if pixels[row_offset + x] > pixels[row_offset + x + 1]:
                    fingerprint |= 1
        return fingerprint
    except Exception:
        return None


def cover_stem(path: Path | None) -> str:
    if path is None:
        return ""
    return str(path.stem or "").strip().casefold()


def is_low_quality_cover_name(path: Path | None) -> bool:
    stem = cover_stem(path)
    return any(stem.startswith(prefix) for prefix in _LOW_QUALITY_COVER_STEMS)


def is_authoritative_cover_name(path: Path | None) -> bool:
    return cover_stem(path) == "cover"


def needs_remote_cover_refresh(path: Path | None) -> bool:
    if path is None:
        return True
    if is_low_quality_cover_name(path):
        return True
    return not is_authoritative_cover_name(path)


def measure_image_sharpness(image) -> float:
    if Image is None or image is None:
        return 0.0
    try:
        sample = image.convert("L")
        sample.thumbnail((256, 256), _resampling_bilinear())
        width, height = sample.size
        if width < 2 or height < 2:
            return 0.0
        pixels = list(sample.getdata())
        total_delta = 0.0
        comparisons = 0
        for y in range(height):
            row_offset = y * width
            for x in range(width - 1):
                total_delta += abs(pixels[row_offset + x] - pixels[row_offset + x + 1])
                comparisons += 1
        for y in range(height - 1):
            row_offset = y * width
            next_row_offset = (y + 1) * width
            for x in range(width):
                total_delta += abs(pixels[row_offset + x] - pixels[next_row_offset + x])
                comparisons += 1
        return float(total_delta / comparisons) if comparisons else 0.0
    except Exception:
        return 0.0


_EMBEDDED_ART_AUDIO_EXTENSIONS = frozenset(
    {".mp3", ".flac", ".m4a", ".mp4", ".aac", ".ogg", ".opus", ".wv", ".tta", ".ape", ".dsf"})
# WavPack, TTA and Monkey's Audio keep embedded art in an APEv2 "Cover Art (Front)" item.
_APEV2_ART_AUDIO_EXTENSIONS = frozenset({".wv", ".tta", ".ape"})
_EMBEDDED_ART_PROBE_LIMIT = 3


def _vorbis_pictures(values) -> list[object]:
    """The pictures an Ogg file's Vorbis comments hold (base64 FLAC picture blocks), skipping an unreadable one."""
    import base64
    import binascii

    from mutagen.flac import Picture, error as FlacError

    pictures = []
    for value in values:
        try:
            pictures.append(Picture(base64.b64decode(value)))
        except (binascii.Error, ValueError, FlacError):
            continue
    return pictures


def embedded_front_cover_bytes(folder: Path) -> bytes | None:
    """Return the front-cover picture embedded in the album's first tracks."""
    try:
        from mutagen import File as MutagenFile
    except Exception:
        return None
    try:
        tracks = sorted(
            (path for path in Path(folder).iterdir()
             if path.is_file() and path.suffix.casefold() in _EMBEDDED_ART_AUDIO_EXTENSIONS),
            key=lambda path: path.name.casefold(),
        )[:_EMBEDDED_ART_PROBE_LIMIT]
    except OSError:
        return None
    for track in tracks:
        try:
            audio = MutagenFile(track)
        except Exception:
            audio = None
        if audio is None and track.suffix.casefold() == ".mp3":
            # Tag-only reads still work when the MPEG stream itself is unreadable.
            try:
                from mutagen.id3 import ID3

                audio = SimpleNamespace(tags=ID3(track))
            except Exception:
                audio = None
        if audio is None:
            continue
        pictures = list(getattr(audio, "pictures", None) or [])
        tags = getattr(audio, "tags", None)
        if tags is not None and hasattr(tags, "getall"):
            pictures.extend(tags.getall("APIC"))
        elif tags is not None and hasattr(tags, "get"):
            pictures.extend(_vorbis_pictures(tags.get("metadata_block_picture") or ()))
        front = next((picture for picture in pictures if getattr(picture, "type", None) == 3), None)
        picture = front or (pictures[0] if pictures else None)
        if picture is not None and getattr(picture, "data", None):
            return bytes(picture.data)
        covers = tags.get("covr") if tags is not None and hasattr(tags, "get") else None
        if covers:
            return bytes(covers[0])
        if track.suffix.casefold() in _APEV2_ART_AUDIO_EXTENSIONS:
            from music_app.services.apev2_tag_file import apev2_front_cover

            if (cover := apev2_front_cover(track)) is not None:
                return cover
    return None


def images_are_visually_similar(existing_path: Path, raw_bytes: bytes) -> bool:
    if not existing_path.is_file():
        return False
    try:
        existing_bytes = existing_path.read_bytes()
    except Exception:
        return False
    return image_bytes_are_visually_similar(existing_bytes, raw_bytes)


def image_bytes_are_visually_similar(existing_bytes: bytes, raw_bytes: bytes) -> bool:
    existing_img = _decode_image_bytes(existing_bytes)
    incoming_img = _decode_image_bytes(raw_bytes)
    if existing_img is None or incoming_img is None:
        return False
    try:
        existing_fingerprint = _image_visual_fingerprint(existing_img)
        incoming_fingerprint = _image_visual_fingerprint(incoming_img)
        if not existing_fingerprint or not incoming_fingerprint:
            return False
        if existing_fingerprint == incoming_fingerprint:
            return True
        total_delta = 0
        for left, right in zip(existing_fingerprint, incoming_fingerprint):
            total_delta += abs(int(left) - int(right))
        average_delta = total_delta / max(1, len(existing_fingerprint))
        maximum_block_delta = _maximum_visual_block_delta(
            existing_fingerprint,
            incoming_fingerprint,
        )
        existing_hash = _image_difference_hash(existing_img)
        incoming_hash = _image_difference_hash(incoming_img)
        if existing_hash is None or incoming_hash is None:
            return False
        structural_delta = (existing_hash ^ incoming_hash).bit_count()
        return (
            average_delta <= 5.0
            and maximum_block_delta <= 6.0
            and structural_delta <= 4
        )
    finally:
        try:
            existing_img.close()
        except Exception:
            pass
        try:
            incoming_img.close()
        except Exception:
            pass


def _album_image_has_bytes(folder: Path, excluded: Path, data: bytes) -> bool:
    for root, directories, files in os.walk(folder):
        directories[:] = [name for name in directories if not is_managed_preview_path(Path(root) / name)]
        for name in files:
            path = Path(root) / name
            if path == excluded or path.suffix.lower() not in _COVER_IMAGE_EXTENSIONS:
                continue
            try:
                if path.stat().st_size == len(data) and path.read_bytes() == data:
                    return True
            except OSError:
                continue
    return False


def planned_cover_backup_name(folder: Path) -> str | None:
    """Name reserve_existing_cover_variant would give the current cover.jpg, or None when a save keeps no backup."""
    current_cover = folder / "cover.jpg"
    if not current_cover.is_file() or _album_image_has_bytes(folder, current_cover, current_cover.read_bytes()):
        return None
    index = 1
    while (folder / f"cover-existing-{index}.jpg").exists():
        index += 1
    return f"cover-existing-{index}.jpg"


UNPLANNED_COVER_RESERVE = object()


def plan_existing_cover_variant(folder: Path, raw_bytes: bytes) -> Path | None:
    """Choose the exact existing-workflow backup destination without writing it."""
    current_cover = folder / "cover.jpg"
    if not current_cover.is_file():
        return None
    current_bytes = current_cover.read_bytes()
    # Keep the replaced cover only when no other album image already holds its bytes.
    if current_bytes == raw_bytes or _album_image_has_bytes(folder, current_cover, current_bytes):
        return None
    index = 1
    while True:
        candidate = folder / f"cover-existing-{index}.jpg"
        if not os.path.lexists(candidate):
            return candidate
        index += 1


def reserve_existing_cover_variant(
    folder: Path, raw_bytes: bytes, *, reserved_path=UNPLANNED_COVER_RESERVE,
) -> Path | None:
    from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict

    while True:
        candidate = plan_existing_cover_variant(folder, raw_bytes)
        if reserved_path is not UNPLANNED_COVER_RESERVE and candidate != reserved_path:
            raise OrderedCoverSelectionConflict("The image backup destination changed. Retry the selection.")
        if candidate is None:
            return None
        current_bytes = (folder / "cover.jpg").read_bytes()
        try:
            with suppress_library_watch_events((candidate,)):
                with candidate.open("xb") as reserve_file:
                    reserve_file.write(current_bytes)
                    reserve_file.flush()
                    os.fsync(reserve_file.fileno())
        except FileExistsError:
            if reserved_path is not UNPLANNED_COVER_RESERVE:
                raise OrderedCoverSelectionConflict("The image backup destination changed. Retry the selection.")
            continue
        except Exception:
            candidate.unlink(missing_ok=True)
            raise
        return candidate


def _image_dimensions_signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (int(stat.st_mtime_ns), int(stat.st_size))


def normalize_cover_variant_size(value: object, *, maximum: int = 2048) -> int:
    try:
        normalized = int(str(value or "").strip())
    except (TypeError, ValueError):
        return 0
    if normalized <= 0:
        return 0
    return min(normalized, maximum)


def normalize_cover_variant_revision(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if len(normalized) != 64:
        return ""
    try:
        int(normalized, 16)
    except ValueError:
        return ""
    return normalized


def normalize_cover_variant_priority(value: object) -> str:
    normalized = str(value or "").strip().casefold()
    if normalized == _COVER_VARIANT_PRIORITY_BACKGROUND:
        return _COVER_VARIANT_PRIORITY_BACKGROUND
    if normalized == _COVER_VARIANT_PRIORITY_INTERACTIVE:
        return _COVER_VARIANT_PRIORITY_INTERACTIVE
    return _COVER_VARIANT_PRIORITY_FOREGROUND


def _image_has_visible_transparency(image) -> bool:
    image_mode = str(getattr(image, "mode", "") or "")
    image_info = getattr(image, "info", {}) or {}
    try:
        if "A" in image_mode:
            alpha_extrema = image.getchannel("A").getextrema()
            return bool(alpha_extrema and alpha_extrema[0] < 255)
        if "transparency" in image_info:
            alpha_extrema = image.convert("RGBA").getchannel("A").getextrema()
            return bool(alpha_extrema and alpha_extrema[0] < 255)
    except Exception:
        # If Pillow exposes transparency metadata but cannot measure it, retain
        # PNG rather than risk flattening visible transparency into JPEG.
        return "A" in image_mode or "transparency" in image_info
    return False


def _cover_variant_format(path: Path, image) -> tuple[str, str]:
    suffix = str(path.suffix or "").strip().casefold()
    if _image_has_visible_transparency(image):
        return (".png", "PNG")
    if suffix == ".webp":
        return (".webp", "WEBP")
    if suffix == ".png":
        return (".jpg", "JPEG")
    return (".jpg", "JPEG")


def build_cover_variant_path(source_path: Path, *, cache_root: Path, max_size: int, extension: str) -> Path:
    return build_cover_variant_base_path(
        source_path,
        cache_root=cache_root,
        max_size=max_size,
    ).with_suffix(extension)


def display_cover_variant_cache_root(
    source_path: Path,
    *,
    data_dir: object | None = None,
    storage_policy=None,
) -> Path:
    """Return display-preview storage, preferring fast app-local data."""
    if storage_policy is not None:
        return storage_policy.write_cache_root(source_path)
    if data_dir:
        return data_directory(DataDirectory.DISPLAY_COVER_CACHE, data_dir=data_dir)
    return Path(source_path).parent / ".album-haven"


def display_cover_variant_cache_roots(
    source_path: Path,
    *,
    data_dir: object | None = None,
    storage_policy=None,
) -> tuple[Path, ...]:
    if storage_policy is not None:
        roots = list(storage_policy.read_cache_roots(source_path))
        if data_dir:
            roots.append(data_directory(DataDirectory.DISPLAY_COVER_CACHE, data_dir=data_dir))
        return tuple(dict.fromkeys(roots))
    return (display_cover_variant_cache_root(source_path, data_dir=data_dir),)


def build_cover_variant_base_path(
    source_path: Path,
    *,
    cache_root: Path,
    max_size: int,
    revision: str | None = None,
) -> Path:
    normalized_revision = normalize_cover_variant_revision(revision)
    if normalized_revision:
        normalized_path = os.path.normcase(os.path.abspath(os.fspath(source_path)))
        cache_key_material = (
            f"{normalized_path}|revision:{normalized_revision}|{max_size}"
            f"|{_COVER_VARIANT_CACHE_POLICY_VERSION}"
        )
    else:
        signature = _image_dimensions_signature(source_path) or (0, 0)
        cache_key_material = f"{source_path.resolve()}|{signature[0]}|{signature[1]}|{max_size}"
        if source_path.suffix.casefold() == ".png":
            cache_key_material = f"{cache_key_material}|{_COVER_VARIANT_CACHE_POLICY_VERSION}"
    cache_key = hashlib.sha1(
        cache_key_material.encode("utf-8", "ignore")
    ).hexdigest()
    return cache_root / "cover_variants" / cache_key[:2] / cache_key


def _find_existing_cover_variant(variant_base_path: Path) -> Path | None:
    for extension in (".png", ".webp", ".jpg"):
        candidate = variant_base_path.with_suffix(extension)
        if candidate.exists():
            return candidate
    return None


_JPEG_DRAFT_MAX_SIZE = 480


def _render_cover_variant(
    source_path: Path,
    *,
    variant_base_path: Path,
    normalized_size: int,
) -> Path | None:
    with Image.open(source_path) as source_image:
        width, height = source_image.size
        if width <= 0 or height <= 0 or max(width, height) <= normalized_size:
            return None
        extension, save_format = _cover_variant_format(source_path, source_image)
        variant_path = variant_base_path.with_suffix(extension)
        existing_variant = _find_existing_cover_variant(variant_base_path)
        if existing_variant is not None:
            return existing_variant
        # JPEG draft decodes at a reduced scale: fast for gallery-sized variants, but the larger tier
        # (Album Details on a dense screen) is rendered from the full decode.
        if (
            str(source_path.suffix or "").strip().casefold() in {".jpg", ".jpeg"}
            and normalized_size <= _JPEG_DRAFT_MAX_SIZE
        ):
            source_image.draft("RGB", (normalized_size, normalized_size))
        source_image.load()
        rendered = source_image.copy()
        rendered.thumbnail((normalized_size, normalized_size), _resampling_lanczos())
        save_kwargs: dict[str, object] = {}
        if save_format == "JPEG":
            rendered = rendered.convert("RGB")
            save_kwargs = {"quality": 85}
            if source_path.suffix.casefold() == ".png":
                save_kwargs = {"quality": 95, "subsampling": 0}
            elif normalized_size > _JPEG_DRAFT_MAX_SIZE:
                # The larger tier is looked at closely, on a phone: full colour resolution, since
                # 4:2:0 subsampling smears coloured lettering and edges. Gallery tiles stay as before.
                save_kwargs = {"quality": 90, "subsampling": 0}
        elif save_format == "WEBP":
            rendered = rendered.convert("RGB")
            save_kwargs = {
                "quality": 85,
                "method": 4,
            }
        temp_path = variant_path.with_suffix(f"{variant_path.suffix}.tmp")
        rendered.save(temp_path, save_format, **save_kwargs)
        temp_path.replace(variant_path)
    return variant_path


def _queue_cover_variant_generation(
    source_path: Path,
    *,
    variant_base_path: Path,
    normalized_size: int,
    priority: str = _COVER_VARIANT_PRIORITY_BACKGROUND,
    on_published=None,
) -> Future[Path | None] | None:
    normalized_priority = normalize_cover_variant_priority(priority)
    inflight_key = str(variant_base_path)

    def _build() -> Path | None:
        try:
            existing_variant = _find_existing_cover_variant(variant_base_path)
            if existing_variant is not None:
                if on_published is not None:
                    on_published(source_path, existing_variant)
                return existing_variant
            if not source_path.exists() or not source_path.is_file():
                return None
            variant_base_path.parent.mkdir(parents=True, exist_ok=True)
            existing_variant = _find_existing_cover_variant(variant_base_path)
            if existing_variant is not None:
                if on_published is not None:
                    on_published(source_path, existing_variant)
                return existing_variant
            generated_variant = _render_cover_variant(
                source_path,
                variant_base_path=variant_base_path,
                normalized_size=normalized_size,
            )
            if generated_variant is not None and on_published is not None:
                on_published(source_path, generated_variant)
            return generated_variant
        except Exception:
            return None

    def _run_work(work: dict[str, object]) -> Path | None:
        result = work["result"]
        if not isinstance(result, Future):
            return None
        with _COVER_VARIANT_PREWARM_LOCK:
            if result.done():
                return result.result()
            work["started"] = True
        generated = _build()
        if not result.done():
            result.set_result(generated)
        return generated

    def _submit(work: dict[str, object], work_priority: str) -> bool:
        if work_priority == _COVER_VARIANT_PRIORITY_BACKGROUND:
            executor = _COVER_VARIANT_PREWARM_EXECUTOR
        elif work_priority == _COVER_VARIANT_PRIORITY_INTERACTIVE:
            executor = _COVER_VARIANT_INTERACTIVE_EXECUTOR
        else:
            executor = _COVER_VARIANT_FOREGROUND_EXECUTOR
        try:
            runner = executor.submit(_run_work, work)
            work["runner"] = runner
        except Exception:
            result = work["result"]
            if isinstance(result, Future) and not result.done():
                result.set_result(None)
            return False

        def _settle_abandoned_runner(completed: Future[Path | None]) -> None:
            with _COVER_VARIANT_PREWARM_LOCK:
                if work.get("runner") is not completed:
                    return
                shared_result = work.get("result")
                if not isinstance(shared_result, Future) or shared_result.done():
                    return
                if completed.cancelled() or completed.exception() is not None:
                    shared_result.set_result(None)

        runner.add_done_callback(_settle_abandoned_runner)
        return True

    with _COVER_VARIANT_PREWARM_LOCK:
        work = _COVER_VARIANT_PREWARM_INFLIGHT.get(inflight_key)
        if work is not None:
            result = work.get("result")
            if not isinstance(result, Future):
                return None
            current_priority = normalize_cover_variant_priority(work.get("priority"))
            if (
                _COVER_VARIANT_PRIORITY_RANK[normalized_priority]
                > _COVER_VARIANT_PRIORITY_RANK[current_priority]
                and not bool(work.get("started"))
            ):
                runner = work.get("runner")
                if isinstance(runner, Future):
                    work["runner"] = None
                    if runner.cancel():
                        work["priority"] = normalized_priority
                        _submit(work, normalized_priority)
                    else:
                        work["runner"] = runner
                        if runner.done() and not result.done():
                            try:
                                runner_failed = runner.cancelled() or runner.exception() is not None
                            except Exception:
                                runner_failed = True
                            if runner_failed:
                                result.set_result(None)
                else:
                    work["priority"] = normalized_priority
            return result

        result: Future[Path | None] = Future()
        work = {
            "priority": normalized_priority,
            "result": result,
            "runner": None,
            "started": False,
        }
        _COVER_VARIANT_PREWARM_INFLIGHT[inflight_key] = work

    def _clear_inflight(completed: Future[Path | None]) -> None:
        with _COVER_VARIANT_PREWARM_LOCK:
            current = _COVER_VARIANT_PREWARM_INFLIGHT.get(inflight_key)
            if current is work and current.get("result") is completed:
                _COVER_VARIANT_PREWARM_INFLIGHT.pop(inflight_key, None)

    result.add_done_callback(_clear_inflight)
    with _COVER_VARIANT_PREWARM_LOCK:
        _submit(work, normalize_cover_variant_priority(work.get("priority")))
    return result


def find_existing_cover_display_variant(
    source_path: Path,
    *,
    cache_root: Path,
    max_size: int,
    revision: str | None = None,
) -> Path | None:
    normalized_size = normalize_cover_variant_size(max_size)
    normalized_revision = normalize_cover_variant_revision(revision)
    if Image is None or normalized_size <= 0:
        return None
    if not normalized_revision and (
        not source_path.exists() or not source_path.is_file()
    ):
        return None
    variant_base_path = build_cover_variant_base_path(
        source_path,
        cache_root=cache_root,
        max_size=normalized_size,
        revision=normalized_revision,
    )
    return _find_existing_cover_variant(variant_base_path)


def display_variant_awaits_relocation(
    source_path: Path,
    *,
    storage_policy,
    max_size: int,
    revision: str | None = None,
) -> bool:
    """True while a running preview move has not yet moved this display preview."""
    root = storage_policy.relocation_source_root(source_path) if storage_policy is not None else None
    return root is not None and find_existing_cover_display_variant(
        source_path, cache_root=root, max_size=max_size, revision=revision,
    ) is not None


def resolve_cover_display_variant(
    source_path: Path,
    *,
    cache_root: Path,
    max_size: int,
    priority: str = _COVER_VARIANT_PRIORITY_FOREGROUND,
    revision: str | None = None,
    on_published=None,
) -> Path:
    normalized_size = normalize_cover_variant_size(max_size)
    if (
        Image is None
        or normalized_size <= 0
        or not source_path.exists()
        or not source_path.is_file()
    ):
        return source_path

    existing_variant = find_existing_cover_display_variant(
        source_path,
        cache_root=cache_root,
        max_size=normalized_size,
        revision=revision,
    )
    if existing_variant is not None:
        if on_published is not None:
            on_published(source_path, existing_variant)
        return existing_variant

    variant_base_path = build_cover_variant_base_path(
        source_path,
        cache_root=cache_root,
        max_size=normalized_size,
        revision=revision,
    )

    inflight = _queue_cover_variant_generation(
        source_path,
        variant_base_path=variant_base_path,
        normalized_size=normalized_size,
        priority=priority,
        on_published=on_published,
    )
    if inflight is not None:
        try:
            generated_variant = inflight.result()
        except Exception:
            generated_variant = None
        if generated_variant is not None and generated_variant.exists():
            return generated_variant
    return source_path


def _admit_cover_display_variant_generation(
    source_path: Path,
    *,
    cache_root: Path,
    normalized_size: int,
    normalized_priority: str,
    revision: str = "",
    on_published=None,
) -> Future[Path | None] | None:
    variant_base_path = build_cover_variant_base_path(
        source_path,
        cache_root=cache_root,
        max_size=normalized_size,
        revision=revision,
    )
    if _find_existing_cover_variant(variant_base_path) is not None:
        return

    return _queue_cover_variant_generation(
        source_path,
        variant_base_path=variant_base_path,
        normalized_size=normalized_size,
        priority=normalized_priority,
        on_published=on_published,
    )


def _settle_background_admission_drainer_locked(token: dict[str, bool]) -> None:
    global _COVER_VARIANT_BACKGROUND_DRAINERS
    if token.get("settled"):
        return
    token["settled"] = True
    _COVER_VARIANT_BACKGROUND_DRAINERS = max(
        0,
        _COVER_VARIANT_BACKGROUND_DRAINERS - 1,
    )


def _settle_background_admission_drainer(token: dict[str, bool]) -> None:
    with _COVER_VARIANT_ADMISSION_LOCK:
        _settle_background_admission_drainer_locked(token)


def _drain_background_cover_admissions(token: dict[str, bool]) -> None:
    try:
        while True:
            with _COVER_VARIANT_ADMISSION_LOCK:
                if not _COVER_VARIANT_BACKGROUND_PENDING:
                    _settle_background_admission_drainer_locked(token)
                    return
                admission_key, admission = (
                    _COVER_VARIANT_BACKGROUND_PENDING.popitem(last=False)
                )
                _COVER_VARIANT_BACKGROUND_RUNNING.add(admission_key)

            source_path, admission_kwargs = admission
            try:
                render_future = _admit_cover_display_variant_generation(
                    source_path,
                    **admission_kwargs,
                )
                if isinstance(render_future, Future):
                    render_future.result()
            except Exception:
                pass
            finally:
                with _COVER_VARIANT_ADMISSION_LOCK:
                    _COVER_VARIANT_BACKGROUND_RUNNING.discard(admission_key)
                    _COVER_VARIANT_ADMISSION_INFLIGHT.discard(admission_key)
    finally:
        _settle_background_admission_drainer(token)


def _reserve_background_admission_drainers_locked() -> list[dict[str, bool]]:
    global _COVER_VARIANT_BACKGROUND_DRAINERS
    tokens: list[dict[str, bool]] = []
    target_drainers = min(
        _COVER_VARIANT_ADMISSION_WORKERS,
        len(_COVER_VARIANT_BACKGROUND_RUNNING)
        + len(_COVER_VARIANT_BACKGROUND_PENDING),
    )
    while (
        _COVER_VARIANT_BACKGROUND_DRAINERS < target_drainers
    ):
        token = {"settled": False}
        _COVER_VARIANT_BACKGROUND_DRAINERS += 1
        tokens.append(token)
    return tokens


def _submit_background_admission_drainers(tokens: list[dict[str, bool]]) -> None:
    for token in tokens:
        try:
            runner = _COVER_VARIANT_ADMISSION_EXECUTOR.submit(
                _drain_background_cover_admissions,
                token,
            )
        except Exception:
            _settle_background_admission_drainer(token)
            continue

        def _settle_abandoned_drainer(
            completed: Future[object],
            *,
            drainer_token: dict[str, bool] = token,
        ) -> None:
            if completed.cancelled():
                _settle_background_admission_drainer(drainer_token)
                return
            try:
                failed = completed.exception() is not None
            except Exception:
                failed = True
            if failed:
                _settle_background_admission_drainer(drainer_token)

        runner.add_done_callback(_settle_abandoned_drainer)


def queue_cover_display_variant_generation(
    source_path: Path,
    *,
    cache_root: Path,
    max_size: int,
    priority: str = _COVER_VARIANT_PRIORITY_BACKGROUND,
    revision: str | None = None,
    on_published=None,
) -> None:
    normalized_size = normalize_cover_variant_size(max_size)
    normalized_priority = normalize_cover_variant_priority(priority)
    normalized_revision = normalize_cover_variant_revision(revision)
    if (
        Image is None
        or normalized_size <= 0
    ):
        return

    admission_kwargs = {
        "cache_root": cache_root,
        "normalized_size": normalized_size,
        "normalized_priority": normalized_priority,
        "revision": normalized_revision,
    }
    if on_published is not None:
        admission_kwargs["on_published"] = on_published
    if normalized_priority == _COVER_VARIANT_PRIORITY_BACKGROUND:
        admission_key = (
            os.path.normcase(os.path.abspath(os.fspath(source_path))),
            os.path.normcase(os.path.abspath(os.fspath(cache_root))),
            normalized_size,
            normalized_revision,
        )
        with _COVER_VARIANT_ADMISSION_LOCK:
            if admission_key not in _COVER_VARIANT_ADMISSION_INFLIGHT:
                if (
                    len(_COVER_VARIANT_ADMISSION_INFLIGHT)
                    >= _COVER_VARIANT_BACKGROUND_CAPACITY
                    and _COVER_VARIANT_BACKGROUND_PENDING
                ):
                    evicted_key, _evicted = (
                        _COVER_VARIANT_BACKGROUND_PENDING.popitem(last=False)
                    )
                    _COVER_VARIANT_ADMISSION_INFLIGHT.discard(evicted_key)
                if (
                    len(_COVER_VARIANT_ADMISSION_INFLIGHT)
                    < _COVER_VARIANT_BACKGROUND_CAPACITY
                ):
                    _COVER_VARIANT_ADMISSION_INFLIGHT.add(admission_key)
                    _COVER_VARIANT_BACKGROUND_PENDING[admission_key] = (
                        source_path,
                        admission_kwargs,
                    )
            drainer_tokens = _reserve_background_admission_drainers_locked()

        _submit_background_admission_drainers(drainer_tokens)
        return

    _admit_cover_display_variant_generation(
        source_path,
        **admission_kwargs,
    )


def image_dimensions(
    path: str | os.PathLike[str],
    *,
    raise_errors: bool = False,
) -> tuple[int, int]:
    if Image is None:
        return (0, 0)
    path = Path(path)
    normalized_path = str(path)
    signature = _image_dimensions_signature(path)
    with _IMAGE_DIMENSIONS_CACHE_LOCK:
        cached = _IMAGE_DIMENSIONS_CACHE.get(normalized_path)
        if cached and cached[0] == signature and (not raise_errors or cached[1] != (0, 0)):
            return cached[1]
    try:
        with Image.open(path) as img:
            width, height = img.size
            dimensions = (int(width or 0), int(height or 0))
    except Exception:
        if raise_errors:
            raise
        dimensions = (0, 0)
    with _IMAGE_DIMENSIONS_CACHE_LOCK:
        _IMAGE_DIMENSIONS_CACHE[normalized_path] = (signature, dimensions)
    return dimensions

def image_area(path: Path) -> int:
    width, height = image_dimensions(path)
    if width <= 0 or height <= 0:
        return 0
    return width * height


def image_sharpness(path: Path | None) -> float:
    if Image is None or path is None:
        return 0.0
    try:
        with Image.open(path) as img:
            return measure_image_sharpness(img)
    except Exception:
        return 0.0

def score_image(path: Path) -> tuple[float, int, int]:
    width, height = image_dimensions(path)
    if width <= 0 or height <= 0:
        return (9999.0, 0, 0)
    ratio_delta = abs((width / height) - 1.0)
    area = width * height
    return (ratio_delta, -area, len(path.name))


def _cover_name_tokens(path: Path) -> set[str]:
    return set(re.split(r"[^a-z0-9]+", cover_stem(path)))


def _local_cover_name_rank(path: Path) -> int:
    return 0 if _cover_name_tokens(path) & {"cover", "front"} else 1


def is_squareish_cover(width: int, height: int) -> bool:
    """Whether a picture is near enough to square for an album cover."""
    return width > 0 and height > 0 and abs(width - height) / max(width, height) <= 0.18


def is_scans_folder(folder: PurePath) -> bool:
    return folder.name.strip().casefold() == "scans"


def _front_scan(entries: Iterable[Path], image_extensions: set[str]) -> Path | None:
    """The front cover among the scans of an album folder with these ``entries``: named so, and near square."""
    scans = next((entry for entry in entries if is_scans_folder(entry) and entry.is_dir()), None)
    if scans is None:
        return None
    try:
        pictures = _folder_entries(scans)
    except OSError:
        return None  # An unreadable subfolder must not end the scan of its album.
    named = [
        path for path in pictures
        if path.suffix.lower() in image_extensions
        and _local_cover_name_rank(path) == 0
        and not _cover_name_tokens(path) & _OTHER_SIDE_TOKENS
        and path.is_file()
        and is_squareish_cover(*image_dimensions(path))
    ]
    return min(named, key=lambda path: ("front" not in _cover_name_tokens(path), *score_image(path)), default=None)


def _folder_entries(folder: Path) -> tuple[Path, ...]:
    try:
        return tuple(folder.iterdir())
    except FileNotFoundError:
        return ()


def find_cover_image(
    folder: Path, image_extensions: set[str], *, listing: tuple[Path, ...] | None = None,
) -> Path | None:
    """``listing`` is the folder's entries when the caller has already listed it."""
    return _find_cover_and_entries(folder, image_extensions, listing)[0]


def find_album_folder_cover(
    folder: Path, image_extensions: set[str], *, album_folder: Path | None = None, listing: tuple[Path, ...] | None = None,
) -> Path | None:
    """A picture in ``folder`` or, for a disc's folder, in its ``album_folder``; else the front scan in the album
    folder's "Scans"."""
    cover, entries = _find_cover_and_entries(folder, image_extensions, listing)
    if cover is None and album_folder is not None:
        cover, entries = _find_cover_and_entries(album_folder, image_extensions, None)
    return cover or _front_scan(entries, image_extensions)


def _find_cover_and_entries(
    folder: Path, image_extensions: set[str], listing: tuple[Path, ...] | None,
) -> tuple[Path | None, tuple[Path, ...]]:
    """The folder's picture, and its entries when they had to be read to know."""
    if folder is None or not folder.exists() or not folder.is_dir():
        return None, ()
    for stem in _PREFERRED_COVER_STEMS:
        for ext in _COVER_IMAGE_EXTENSIONS:
            candidate = folder / f"{stem}{ext}"
            if candidate.exists():
                return candidate, ()
    entries = _folder_entries(folder) if listing is None else listing
    candidates = [p for p in entries if p.is_file() and p.suffix.lower() in image_extensions]
    return min(candidates, key=lambda path: (_local_cover_name_rank(path), *score_image(path)), default=None), entries
