from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

_LOGGER = logging.getLogger(__name__)


def clear_read_only_flag(path: Path | str) -> bool:
    """Clear Windows' read-only flag on the one file about to be written.

    Owner-approved (2026-12-02): files copied from CDs or archives often keep the
    flag, which makes a cover save or a tag edit fail with "Access is denied".
    Only the file being written is touched, at the moment it is written; nothing
    else in the library changes. Elsewhere "read-only" is a permission choice, so
    this does nothing outside Windows.
    """
    try:
        info = os.stat(path)
    except OSError:
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    if not attributes & getattr(stat, "FILE_ATTRIBUTE_READONLY", 0):
        return False
    os.chmod(path, info.st_mode | stat.S_IWRITE)
    _LOGGER.info("Cleared the read-only flag to write path=%s", path)
    return True
