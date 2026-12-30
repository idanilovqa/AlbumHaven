"""Puts a judged cover in an album: only where the app itself chose the current one, through the same guarded writers
the cover search and Cover Look Up use. A file that was there is kept, as a cover-existing copy or untouched."""
from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from music_app.services import state as state_service
from music_app.services.album_cover_candidate_snapshots_postgres import AlbumCoverCandidateSnapshotRepository
from music_app.services.artbox_same_picture import SamePictureRefused
from music_app.services.cache import persist_ordered_cover_selection_for_config
from music_app.services.cover_mutation import CoverMutationCommitUncertainError, CoverMutationFinalizationError
from music_app.services.cover_provider_candidates import SERVICE_SOURCE_LABELS
from music_app.services.cover_state import apply_cover_selection_for_tracks
from music_app.services.cover_workflow import (
    decode_image_bytes, holds_only_album_tracks, prepare_remote_cover_bytes_for_authoritative_write,
    resolve_album_write_root_from_track_paths, write_new_cover_file, write_prepared_remote_cover_bytes)
from music_app.services.cover_judgment_postgres import linked_cover_url
from music_app.services.covers import embedded_front_cover_bytes, find_cover_image, image_bytes_are_visually_similar
from music_app.services.local_cover_provenance import record_local_cover_provenance
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter, shared_scan_cache_connection

_LOGGER = logging.getLogger(__name__)
_LARGEST_FILE = 60_000_000
# As the writer of a cover.jpg names the one it replaces.
_KEPT_NAME = "cover-existing-1.jpg"


class AlbumFolderUnavailable(Exception):
    """The album's files are not reachable now: nothing is known about its cover."""


@dataclass(frozen=True)
class AlbumFiles:
    folder: Path | None  # None: the cover is only to look at, and nothing can be written.
    track_paths: frozenset[str]
    cover: Path | None


@dataclass(frozen=True)
class NewCover:
    """A downloaded picture to write, and where it came from."""

    raw: bytes
    source: str
    album_url: str | None = None
    label: str | None = None
    edition: str | None = None  # Which edition it is the cover of: its year with its country or label.


class CoverWriter:
    def __init__(self, config: dict[str, object], library_state: dict[str, object]) -> None:
        self._config = config
        self._library_state = library_state

    def files(self, album: Mapping[str, object]) -> AlbumFiles | None:
        """Where the album is and which cover it shows; None for one without a folder of its own."""
        context = AlbumCoverCandidateSnapshotRepository(self._config).resolve_album_track_context(
            album_id=int(album["album_id"]), album_key=None)
        if context is None:
            return None
        track_paths = {str(path) for path in context["track_paths"]}
        folder = resolve_album_write_root_from_track_paths(self._config, track_paths)
        if folder is None:
            return None
        if not folder.is_dir():
            raise AlbumFolderUnavailable
        if not holds_only_album_tracks(folder, track_paths, self._config):
            return None
        # An image beside the files is the album's cover too, also before a scan has listed it.
        return AlbumFiles(folder, frozenset(track_paths), self._saved(album) or self._image_in(folder))

    def shown(self, album: Mapping[str, object]) -> AlbumFiles | None:
        """The saved cover of an album without a folder of its own, only to look at. An image beside its files may be
        another album's."""
        saved = self._saved(album)
        return AlbumFiles(None, frozenset(), saved) if saved else None

    @staticmethod
    def _saved(album: Mapping[str, object]) -> Path | None:
        saved = Path(str(album["cover_path"])) if album["cover_path"] else None
        if saved is None or saved.is_file():
            return saved
        if not saved.parent.is_dir():
            raise AlbumFolderUnavailable
        return None

    def _image_in(self, folder: Path) -> Path | None:
        return find_cover_image(folder, self._config.get("IMAGE_EXTENSIONS") or {".jpg", ".jpeg", ".png", ".webp"})

    @staticmethod
    def read(cover: Path) -> bytes | None:
        try:
            return cover.read_bytes() if cover.stat().st_size <= _LARGEST_FILE else None
        except OSError:
            return None

    @staticmethod
    def embedded(files: AlbumFiles) -> bytes | None:
        """The front cover the album's files carry inside."""
        return embedded_front_cover_bytes(files.folder)

    @staticmethod
    def contradicts_embedded(files: AlbumFiles, raw: bytes) -> bool:
        """Whether the files carry another cover inside: then a name or an id alone does not settle which is right."""
        embedded = embedded_front_cover_bytes(files.folder)
        return bool(embedded) and not image_bytes_are_visually_similar(embedded, raw)

    def _unchanged(self, files: AlbumFiles, judged: bytes | None) -> None:
        """Refuses once the folder holds another cover than the one looked at, or one where there was none."""
        cover = files.cover or self._image_in(files.folder)
        if (cover is None) != (judged is None) or cover and self.read(cover) != judged:
            raise OrderedCoverSelectionConflict("The album's cover file is no longer the one that was checked.")

    def write_cover(self, album: Mapping[str, object], files: AlbumFiles, cover: NewCover, *, over: bytes | None) -> bool:
        """Makes the picture the album's cover.jpg. ``over``: the cover file it was judged against. False when it was
        refused: the album's cover is the owner's, or another one by now."""
        return self._write_cover(album, files, cover, over=over)

    def replace_cover(self, album: Mapping[str, object], files: AlbumFiles, cover: NewCover, *, over: bytes | None,
                      linked: NewCover | None = None) -> Path | None:
        """``write_cover`` in place of a wrong cover, whoever put it there, as long as it was not chosen in the app. The file
        that keeps the old picture; None when it was refused. ``linked``: the old cover has no file, and gets one."""
        kept: list[Path] = []

        def keep() -> None:
            if linked is not None:
                # The album's row is locked by now, so what is read here is what it shows.
                if linked_cover_url(self._config, album["album_id"]) != album["linked_url"]:
                    raise OrderedCoverSelectionConflict("The album shows another linked cover than the one that was checked.")
                prepared = prepare_remote_cover_bytes_for_authoritative_write(linked.raw)
                if not prepared:
                    raise ValueError("The cover to keep is not a readable picture.")
                kept.append(write_new_cover_file(files.folder, prepared, _KEPT_NAME))

        try:
            written = self._write_cover(album, files, cover, over=over, before=keep, over_unproven_user=album["cover_origin"] == "user")
        except (CoverMutationCommitUncertainError, CoverMutationFinalizationError):
            raise  # The new cover may be the saved one.
        except BaseException:
            for path in kept:
                path.unlink(missing_ok=True)
            raise
        if not written:
            for path in kept:
                path.unlink(missing_ok=True)
            return None
        if linked is not None:
            self._record_sources(album, {str(kept[0]): linked})
            return kept[0]
        # A cover.jpg was moved to a copy of its own by the writer, unless another file of the folder is one; a file of
        # another name stays where it is.
        for path in (files.cover, *sorted(files.folder.iterdir())):
            if path.is_file() and path.stat().st_size == len(over) and self.read(path) == over:
                return path
        return write_new_cover_file(files.folder, over, f"{Path(_KEPT_NAME).stem}{files.cover.suffix}")

    def _write_cover(self, album: Mapping[str, object], files: AlbumFiles, cover: NewCover, *, over: bytes | None,
                     before: Callable[[], None] = lambda: None, over_unproven_user: bool = False) -> bool:
        from music_app.services.cover_refresh_execution import _build_automatic_cover_write_guard

        prepared = prepare_remote_cover_bytes_for_authoritative_write(cover.raw)
        decoded = decode_image_bytes(prepared) if prepared else None
        if decoded is None:
            return False
        image, width, height = decoded
        image.close()

        def write_action():
            self._unchanged(files, over)
            before()
            return write_prepared_remote_cover_bytes(files.folder, prepared)

        write_action.selected_cover_path = files.folder / "cover.jpg"
        write_action.provisional_cover_revision = hashlib.sha256(prepared).hexdigest()
        write_action.prepared_cover_bytes = prepared
        write_action.local_cover_width, write_action.local_cover_height = width, height
        write_action.expected_cover_state = (album["cover_origin"], album["cover_revision"])
        if over_unproven_user:  # The saved origin says "user" and nothing proves a choice; a proven one is still refused.
            write_action.replace_legacy_user_selection = True
            write_action.legacy_selected_cover_revision = album["cover_revision"]
        write_action.show_committed = lambda path: self._show(
            files, Path(path), write_action.provisional_cover_revision, (width, height))
        try:
            with shared_scan_cache_connection(self._config):
                guard = _build_automatic_cover_write_guard(
                    config=self._config, folder=files.folder, track_paths=set(files.track_paths),
                    cache_lock=state_service._CACHE_LOCK)
                written = guard(write_action, cover_selection_origin="automatic")
        except OrderedCoverSelectionConflict:
            return False
        if not written:
            return False
        self._announce(album, {str(written): cover})
        return True

    def write_covers(self, album: Mapping[str, object], files: AlbumFiles, covers: Sequence[Path | NewCover], *,
                     over: bytes | None, behind: bool = False, anyones: bool = False, instead: bool = False,
                     noted: Callable | None = None) -> bool:
        """Fills the album's first artbox with several covers, in this order. No file is replaced. ``behind``: the
        current cover may be anyone's as long as it was not chosen in the app, and it stays the first. ``anyones``: it may
        be anyone's in the same way, and stays among them in another place. ``instead``: it may be anyone's in the same
        way, as it was judged, and is none of them any more; its file stays where it is. A ``Path`` is selected as the
        file it is, so with only such covers nothing is written into the folder.
        ``noted(connection, selected_covers)`` writes what the caller keeps of them in the same transaction."""
        new: dict[str, NewCover] = {}
        written: list[Path] = []
        paths: list[Path] = []
        try:
            self._unchanged(files, over)
            for cover in covers:
                if isinstance(cover, NewCover):
                    prepared = prepare_remote_cover_bytes_for_authoritative_write(cover.raw)
                    if not prepared:
                        raise ValueError("A cover is not a readable picture.")
                    # A try that was stopped may have left this very file: it is used, not written once more.
                    path = self._left_behind(files, prepared, paths)
                    if path is None:
                        path = write_new_cover_file(files.folder, prepared, "cover.jpg" if not paths else f"cover-{len(paths) + 1}.jpg")
                        written.append(path)
                    new[str(path)] = cover
                else:
                    path = cover
                paths.append(path)
            persist_ordered_cover_selection_for_config(
                self._config, track_paths=set(files.track_paths), album_root=files.folder,
                expected_album_id=int(album["album_id"]), expected_revision=0, mutation_id=str(uuid4()),
                references=[{"kind": "local", "path": str(path)} for path in paths],
                automatic_over=str(album["cover_path"] or ""), automatic_behind=behind, automatic_anyones=anyones,
                automatic_instead=(album["cover_origin"], album["cover_revision"]) if instead else None,
                automatic_noted=noted,
                commit_guard=self._commit_and_show(files, over, shows_new=not behind))
        except (CoverMutationCommitUncertainError, CoverMutationFinalizationError):
            raise  # The saved selection may name the new files.
        except BaseException as error:
            for path in written:
                path.unlink(missing_ok=True)
            if isinstance(error, (OrderedCoverSelectionConflict, SamePictureRefused)):
                return False
            raise
        self._announce(album, new)
        return True

    @staticmethod
    def _left_behind(files: AlbumFiles, prepared: bytes, taken: Sequence[Path]) -> Path | None:
        for path in sorted(files.folder.glob("cover*.jpg")):
            try:
                if path != files.cover and path not in taken and path.stat().st_size == len(prepared) and path.read_bytes() == prepared:
                    return path
            except OSError:
                continue
        return None

    # --- The live library ---

    def _commit_and_show(self, files: AlbumFiles, over: bytes | None, *, shows_new: bool) -> Callable:
        """``shows_new``: the album's first cover is another one now, and the app's."""
        def guard(commit: Callable[[], Mapping[str, object]]) -> None:
            def publish() -> Mapping[str, object]:
                # Once more under the album's lock: the wait for it may have been long, and no scan has seen a file
                # that was put in the cover's place meanwhile.
                if files.cover is not None:
                    self._unchanged(files, over)
                committed = commit()
                if shows_new:
                    self._show(files, Path(str(committed["selected_covers"][0]["path"])), committed.get("cover_revision"), (None, None))
                return committed
            # A scan running meanwhile takes the album's new cover over by itself; it is not stopped for this.
            state_service.run_authoritative_cover_commit_for_state(
                self._library_state, publish, should_supersede_scan=lambda _committed: False)
        return guard

    def _show(self, files: AlbumFiles, cover: Path, revision: object, dimensions: tuple[int | None, int | None]) -> None:
        """Under the runtime lock, which the caller holds: no file is read here."""
        apply_cover_selection_for_tracks(
            library_state=self._library_state, track_paths=set(files.track_paths), cover_path=cover,
            cover_revision=None if revision is None else str(revision), automatic_selection=True,
            local_cover_dimensions=dimensions, persist_cache_update=False, schedule_cache_updates_save=None,
            find_updated_albums=lambda _paths: [], find_problematic_album=lambda _paths: None)

    def _record_sources(self, album: Mapping[str, object], new: Mapping[str, NewCover]) -> None:
        try:
            record_local_cover_provenance(self._config, library_id=int(album["library_id"]), provenance={
                path: {"source": cover.source, "source_label": cover.label or SERVICE_SOURCE_LABELS.get(cover.source, cover.source),
                       "album_url": cover.album_url, "edition": cover.edition} for path, cover in new.items()})
        except Exception as error:
            # The cover is saved either way. Its source is recorded first of all: what may be done with the file hangs on it.
            _LOGGER.warning("The provider of a cover could not be recorded (%s).", type(error).__name__)

    def _announce(self, album: Mapping[str, object], new: Mapping[str, NewCover]) -> None:
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

        self._record_sources(album, new)
        state_service.invalidate_targeted_cover_projections(
            self._library_state, affected_album_keys=(str(album["album_key"]),),
            revision=PostgresScanCacheAdapter(self._config).load_inventory_mutation_revision())
        queue_journaled_relation_drain(self._config)
