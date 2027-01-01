"""A user's pasted or downloaded cover, written inside the save's transaction.

The publication lock is what the server and the background worker share: the automatic cover writer checks for a
user's choice and writes its file under it. A user's file is therefore written under it too, never before, so the
automatic picture cannot land between the user's file and the user's commit, whichever process writes it.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from music_app.services import user_cover_choice
from music_app.services.cover_workflow import (
    LocalCoverPromotion,
    _atomic_replace_file_bytes,
    begin_prepared_remote_cover_promotion,
    complete_local_image_promotion,
    decode_image_bytes,
    encoded_like,
    find_matching_local_cover,
    rollback_local_image_promotion,
)


@dataclass(frozen=True)
class UserCoverFile:
    """What the save will leave on disk, worked out before any lock: nothing decodes under the publication lock."""

    album_root: Path
    prepared_bytes: bytes
    # The album file holding the same artwork, and whether the new copy is larger and so replaces it in place.
    local_match: tuple[Path, bool] | None
    path: Path
    final_bytes: bytes
    dimensions: tuple[int | None, int | None]

    @property
    def writes_file(self) -> bool:
        return self.local_match is None or self.local_match[1]

    @property
    def revision(self) -> str:
        """The revision of the exact bytes the file holds after the save (cover_revision_for_path after it)."""
        return hashlib.sha256(self.final_bytes).hexdigest()


def plan_user_cover_file(album_root: Path, prepared_bytes: bytes, *, reuse_matching_local: bool = True) -> UserCoverFile:
    """A save of art the album already has selects that file and replaces it only with a larger copy."""
    match = find_matching_local_cover(album_root, prepared_bytes) if reuse_matching_local else None
    path = match[0] if match else album_root / "cover.jpg"
    if match is None:
        final_bytes = prepared_bytes
    else:
        final_bytes = encoded_like(path, prepared_bytes) if match[1] else path.read_bytes()
    decoded = decode_image_bytes(final_bytes)
    if decoded is not None:
        decoded[0].close()
    return UserCoverFile(album_root, prepared_bytes, match, path, final_bytes,
                         decoded[1:] if decoded is not None else (None, None))


def save_user_cover_file(
    file: UserCoverFile,
    persist: Callable[..., object],
    *,
    library_state: dict[str, object],
    accepted_order: int | None = None,
) -> LocalCoverPromotion | None:
    """`persist(path, commit_guard=..., ...)` saves the selection; the file is written just before it commits, and put
    back when it does not. None when the writer's own guards left the album as it was.

    The caller holds the album's folder lock, which is taken before the publication lock."""
    chosen = None
    if not file.writes_file:
        # Only selected, like a click on that file: an automatic write that replaces it meanwhile is undone.
        chosen = user_cover_choice.expected_cover_file(
            file.path, file.final_bytes, accepted_order=accepted_order, dimensions=file.dimensions,
        )
    promotion: LocalCoverPromotion | None = None
    write_back: user_cover_choice.WriteBack | None = None

    def settle(connection) -> tuple[int, ...]:
        nonlocal write_back
        write_back = user_cover_choice.settle_chosen_image(connection, chosen)
        return write_back.album_ids if write_back is not None else ()

    def write_then_commit(commit: Callable[[], object]) -> object:
        nonlocal promotion
        written = begin_prepared_remote_cover_promotion(file.album_root, file.prepared_bytes, local_match=file.local_match)
        if written is None:
            raise ValueError("The cover image could not be processed.")
        try:
            result = user_cover_choice.commit_with_write_back(
                write_back, commit, replace_bytes=_atomic_replace_file_bytes)
        except BaseException:
            rollback_local_image_promotion(written)
            raise
        complete_local_image_promotion(written)
        promotion = written
        return result

    persist(
        file.path,
        cover_revision=file.revision,
        local_cover_dimensions=file.dimensions,
        # An existing file of the same artwork is only selected.
        cover_file_written=file.writes_file,
        commit_guard=write_then_commit,
        **({} if chosen is None else {"prepare_selection": settle}),
    )
    if write_back is not None and promotion is not None:
        from music_app.services.state import run_authoritative_cover_commit_for_state

        run_authoritative_cover_commit_for_state(
            library_state, partial(user_cover_choice.apply_write_back, library_state, write_back))
    return promotion
