"""Overlapping roots by directory identity (design 2026-12-08, section 6).

Two roots that are one folder, or one inside the other, under different paths (a mapped drive and its UNC share,
a link onto another root's folder) are rejected when saved, even though their paths differ.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from music_app.services import library_roots


def _link(link: Path, target: Path) -> Path:
    """A folder link: a junction on Windows (no privilege needed), a symlink elsewhere."""
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)
    return link


def _settings(*paths: Path) -> dict[str, object]:
    return {
        "main_library_roots": [{"id": f"root-{index}", "path": str(path)} for index, path in enumerate(paths)],
        "hoarding_library_roots": [],
        "new_arrivals_roots": [],
    }


def _overlaps(*paths: Path) -> list[tuple[str, str]]:
    roots = [{"id": f"root-{index}", "path": str(path)} for index, path in enumerate(paths)]
    return [(later["id"], earlier["id"]) for later, earlier in library_roots.overlapping_library_roots(roots)]


def test_one_folder_under_two_paths_overlaps(tmp_path):
    music = tmp_path / "Music"
    music.mkdir()
    link = _link(tmp_path / "Mapped", music)
    # Lexically different: the path check alone passes them.
    assert _overlaps(music, link) == [("root-1", "root-0")]


def test_a_root_inside_another_through_a_link_overlaps_both_ways(tmp_path):
    music = tmp_path / "Music"
    (music / "Rock").mkdir(parents=True)
    link = _link(tmp_path / "Mapped", music)
    assert _overlaps(music, link / "Rock") == [("root-1", "root-0")]
    assert _overlaps(link / "Rock", music) == [("root-1", "root-0")]


def test_separate_folders_do_not_overlap(tmp_path):
    (tmp_path / "Music").mkdir()
    (tmp_path / "Hoard").mkdir()
    assert _overlaps(tmp_path / "Music", tmp_path / "Hoard") == []


def test_saving_overlapping_roots_is_refused_with_a_readable_error(tmp_path):
    music = tmp_path / "Music"
    music.mkdir()
    link = _link(tmp_path / "Mapped", music)
    payload = _settings(music, tmp_path / "Other")
    (tmp_path / "Other").mkdir()
    payload["hoarding_library_roots"] = [{"id": "hoard", "path": str(link)}]
    with pytest.raises(ValueError, match="cannot be the same folder or nest under another path"):
        # Resolution follows a symlink root, so the identity check is what catches a junction or share.
        library_roots._validated_root_identities(
            library_roots._normalize_library_root_settings_payload(payload, fallback_main_root=None)
        )


def test_reading_saved_roots_never_stats_them(tmp_path, monkeypatch):
    (tmp_path / "Music").mkdir()
    monkeypatch.setattr(os, "stat", lambda *_a, **_k: pytest.fail("reading settings must not stat roots"))
    library_roots.read_persisted_library_root_settings(_settings(tmp_path / "Music"))


def test_the_check_stats_each_root_and_its_parents_once(tmp_path, monkeypatch):
    roots = [tmp_path / f"Root{index}" for index in range(4)]
    for root in roots:
        root.mkdir()
    real_stat = os.stat
    calls: list[str] = []
    monkeypatch.setattr(os, "stat", lambda path, *a, **k: calls.append(str(path)) or real_stat(path, *a, **k))
    _overlaps(*roots)
    assert len(calls) == sum(1 + len(root.parents) for root in roots)
