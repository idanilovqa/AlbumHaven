"""What became of a change's old files, in words: the one place that holds these sentences, for the Edits Queue's
"Old file" line and Log History. The rest of the app knows only a state and a reason."""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.recycle_bin import (
    IN_BIN, IN_USE, NO_BIN, NO_ROOM, NOT_MOVED, REFUSED, SWITCHED_OFF, TOO_LARGE, UNKNOWN, UNSUPPORTED)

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


def old_files_text(files: Iterable[Mapping[str, object]]) -> str:
    """The sentences for a change's old files ({name, state, reason}): one per outcome, naming the file when it is the
    only one with that outcome. A file somebody else took away or replaced has none: the app claims nothing about it."""
    by_outcome: dict[tuple[str, str | None], list[str]] = {}
    for file in files:
        reason = file.get("reason")
        by_outcome.setdefault((str(file["state"]), None if reason is None else str(reason)), []).append(
            str(file["name"]))
    return " ".join(filter(None, (_sentence(state, reason, names) for (state, reason), names in by_outcome.items())))


def _sentence(state: str, reason: str | None, names: list[str]) -> str:
    several = len(names) > 1
    subject = f"The {len(names)} old files" if several else f"“{names[0]}”"
    was = "were" if several else "was"
    if state == IN_BIN:
        return f"{subject} {was} moved to the Recycle Bin."
    if state == NOT_MOVED:
        if reason == IN_USE:
            return (f"{subject} could not be moved to the Recycle Bin yet: {_REASONS[IN_USE][several]} "
                    "The app will try again.")
        stays = "The old files stay in their folder." if several else "The old file stays in its folder."
        return f"{subject} could not be moved to the Recycle Bin: {_REASONS[str(reason)][several]} {stays}"
    if state == UNKNOWN:
        return f"It is not known whether {subject[0].lower() + subject[1:]} {was} moved to the Recycle Bin."
    return ""
