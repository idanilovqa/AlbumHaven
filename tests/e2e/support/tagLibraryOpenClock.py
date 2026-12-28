"""On GitHub's machines only: how long the tag library waits for Windows when it opens a file for writing.

Mutagen opens the file inside its own save(), so the app's clocks see the opening and the writing as one step. The
E2E launcher (isolatedLibraryApp.py) gives the library an `open` that makes the same call and notes its time as
`save.library.open` in the save's timing line. The app itself never does this."""
from __future__ import annotations

import builtins


def time_the_tag_library_opening_files() -> None:
    import mutagen._util as library

    from music_app.services.edit_tag_timings import persistence_stage

    def timed_open(file, mode="r", *args, **kwargs):
        if "+" not in mode:
            return builtins.open(file, mode, *args, **kwargs)
        with persistence_stage("save.library.open"):
            return builtins.open(file, mode, *args, **kwargs)

    library.open = timed_open
