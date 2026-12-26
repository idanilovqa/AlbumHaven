"""What became of a change's old files, in words: the one place that holds these sentences, for the Edits Queue's
"Old file" line and Log History. The rest of the app knows only a state and a reason."""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.recycle_bin import (
    IN_BIN, IN_USE, NO_BIN, NO_ROOM, NOT_MOVED, REFUSED, SWITCHED_OFF, TOO_LARGE, UNKNOWN, UNSUPPORTED)

WAITING = "waiting"
# What is said of a file that waits: it is on its way now, or goes with the next start of the helper.
BEING_MOVED, AT_SIGN_IN = "being_moved", "at_sign_in"
# Whether the helper starts by itself at the Windows sign-in: only then may a waiting file be promised for it.
STARTS_AT_SIGN_IN = False

# After "could not be moved to the Recycle Bin: ", for one file and for several.
_REASONS = {
    TOO_LARGE: ("it is too large for it.", "they are too large for it."),
    NO_ROOM: ("there is not enough room in it.",) * 2,
    SWITCHED_OFF: ("it is switched off for this drive.",) * 2,
    NO_BIN: ("this drive has none.",) * 2,
    IN_USE: ("the file is in use.", "the files are in use."),
    REFUSED: ("Windows refused it.", "Windows refused them."),
    UNSUPPORTED: ("this system is not supported yet.",) * 2,
}


def waiting_said(being_moved: bool) -> str | None:
    """How a file that waits is told now (``old_files_text``'s ``waiting``), or None: nothing is known to say."""
    return BEING_MOVED if being_moved else AT_SIGN_IN if STARTS_AT_SIGN_IN else None


def old_files_text(files: Iterable[Mapping[str, object]], *, waiting: str | None = None) -> str:
    """The sentences for a change's old files ({name, state, reason}): one per outcome, naming the file when it is the
    only one with that outcome. A file somebody else took away or replaced has none: the app claims nothing about it.
    Nor has one that waits, unless ``waiting`` says how: a stored text (Log History) would outlive it."""
    by_outcome: dict[tuple[str, str | None], list[str]] = {}
    for file in files:
        reason = file.get("reason")
        by_outcome.setdefault((str(file["state"]), None if reason is None else str(reason)), []).append(
            str(file["name"]))
    return " ".join(filter(None, (_sentence(state, reason, names, waiting) for (state, reason), names in by_outcome.items())))


def _sentence(state: str, reason: str | None, names: list[str], waiting: str | None) -> str:
    several = len(names) > 1
    subject = f"The {len(names)} old files" if several else f"“{names[0]}”"
    was, is_ = ("were", "are") if several else ("was", "is")
    if state == IN_BIN:
        return f"{subject} {was} moved to the Recycle Bin."
    if state == NOT_MOVED:
        stays = "The old files stay in their folder." if several else "The old file stays in its folder."
        return f"{subject} could not be moved to the Recycle Bin: {_REASONS[str(reason)][several]} {stays}"
    if state == UNKNOWN:
        return f"It is not known whether {subject[0].lower() + subject[1:]} {was} moved to the Recycle Bin."
    if state == WAITING and waiting == BEING_MOVED:
        return f"{subject} {is_} being moved to the Recycle Bin."
    if state == WAITING and waiting == AT_SIGN_IN:
        return f"{subject} {'go' if several else 'goes'} to the Recycle Bin at the next Windows sign-in."
    return ""
