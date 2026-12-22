from __future__ import annotations

from pathlib import Path

from music_app.services.root_change_reconciliation import reconcile_root_changes


def _run(added, removed, *, readable=lambda _path: True, stop=lambda: False):
    calls = []
    count = reconcile_root_changes(
        added, removed,
        reconcile_target=lambda root_id, target, whole_root: calls.append(("target" if not whole_root else "root", root_id, Path(target).name)),
        reconcile_unreachable_root=lambda root_id: calls.append(("unreachable", root_id)),
        folder_is_readable=readable, stop_requested=stop,
        replay_journal=lambda: calls.append(("replay",)),
        drain_journal=lambda: calls.append(("drain",)),
    )
    return calls, count


def test_an_added_root_publishes_folder_by_folder_then_covers_the_root(tmp_path):
    root = tmp_path / "Hoard"
    for name in ("b-artist", "A-artist"):
        (root / name).mkdir(parents=True)
    (root / "loose.flac").write_bytes(b"")

    calls, count = _run([{"id": "hoard", "path": str(root)}], [])

    # Each folder directly under the root first (its albums appear as it is read), the root's own files last.
    # The save's journal replays first, so each folder publishes its own albums rather than deferring.
    assert calls == [("replay",), ("target", "hoard", "A-artist"), ("target", "hoard", "b-artist"), ("root", "hoard", "Hoard"),
                     ("drain",)]
    assert count == 3


def test_every_added_roots_folders_publish_before_any_whole_root_pass(tmp_path):
    hoard, arrivals = tmp_path / "Hoard", tmp_path / "Arrivals"
    (hoard / "Hoard Album").mkdir(parents=True)
    (arrivals / "Arrival Album").mkdir(parents=True)

    calls, _ = _run([{"id": "hoard", "path": str(hoard)}, {"id": "arrivals", "path": str(arrivals)}], [])

    assert calls == [("replay",), ("target", "hoard", "Hoard Album"), ("target", "arrivals", "Arrival Album"),
                     ("root", "hoard", "Hoard"), ("root", "arrivals", "Arrivals"), ("drain",)]


def test_a_removed_root_only_drains_its_journaled_albums():
    assert _run([], [{"id": "old", "path": "C:/Old"}]) == ([("replay",), ("drain",)], 0)


def test_an_unreadable_added_root_is_marked_unreachable_and_shutdown_stops_between_folders(tmp_path):
    calls, _ = _run([{"id": "gone", "path": str(tmp_path / "missing")}], [], readable=lambda _path: False)
    assert calls == [("replay",), ("unreachable", "gone"), ("drain",)]

    root = tmp_path / "Root"
    (root / "one").mkdir(parents=True)
    (root / "two").mkdir()
    seen = []
    calls, count = _run([{"id": "root", "path": str(root)}], [], stop=lambda: len(seen.append(1) or seen) > 1)
    assert calls == [("replay",), ("target", "root", "one")] and count == 1


def test_no_root_change_replays_nothing():
    assert _run([], []) == ([], 0)
