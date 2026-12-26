"""The sentences on a change's old files (services/replaced_file_texts), each in full."""
from __future__ import annotations

import pytest

from music_app.services import recycle_bin, replaced_file_texts
from music_app.services.replaced_file_texts import old_files_text

NAME = "Tidewater Hours.ape"


def _file(state, reason=None, name=NAME):
    return {"name": name, "state": state, "reason": reason}


@pytest.mark.parametrize("state,reason,said", [
    ("in_bin", None, "“Tidewater Hours.ape” was moved to the Recycle Bin."),
    ("unknown", None, "It is not known whether “Tidewater Hours.ape” was moved to the Recycle Bin."),
    ("not_moved", "in_use", "“Tidewater Hours.ape” could not be moved to the Recycle Bin yet: the file is in use. "
                            "The app will try again."),
    # Taken away or replaced by somebody else: nothing is claimed.
    ("gone", None, ""), ("kept", None, ""),
    *(("not_moved", reason, "“Tidewater Hours.ape” could not be moved to the Recycle Bin: "
       f"{why} The old file stays in its folder.") for reason, why in {
           "too_large": "it is too large for it.", "no_room": "there is not enough room in it.",
           "switched_off": "it is switched off for this drive.", "no_bin": "this drive has none.",
           "refused": "Windows refused it.",
           "unsupported": "this system is not supported yet."}.items()),
])
def test_one_old_file(state, reason, said):
    assert old_files_text([_file(state, reason)]) == said


def test_every_reason_the_app_knows_has_its_words():
    known = {getattr(recycle_bin, name) for name in (
        "TOO_LARGE", "NO_ROOM", "SWITCHED_OFF", "NO_BIN", "IN_USE", "REFUSED", "UNSUPPORTED")}
    assert set(replaced_file_texts._REASONS) == known


def test_several_old_files_are_told_by_outcome():
    files = [_file("in_bin", name=f"{number}.ape") for number in range(1, 9)]
    assert old_files_text([*files, _file("in_bin")]) == "The 9 old files were moved to the Recycle Bin."
    assert old_files_text([*files, _file("not_moved", "in_use")]) == (
        "The 8 old files were moved to the Recycle Bin. “Tidewater Hours.ape” could not be moved to the Recycle Bin "
        "yet: the file is in use. The app will try again.")
    assert old_files_text([_file("not_moved", "in_use", name=f"{number}.ape") for number in range(3)]) == (
        "The 3 old files could not be moved to the Recycle Bin yet: the files are in use. The app will try again.")
    assert old_files_text([_file("unknown"), _file("unknown", name="2.ape")]) == \
        "It is not known whether the 2 old files were moved to the Recycle Bin."
