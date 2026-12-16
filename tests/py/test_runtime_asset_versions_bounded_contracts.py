"""Bounded-interaction contract for the runtime asset version rebuild.

Requests never hash the static tree; only this background rebuild, started when change
notifications were lost, reads every tracked asset once. Its work grows with the app's
own asset files (about 180 today), never with the music library.
"""
from __future__ import annotations

from pathlib import Path

from music_app.services.runtime_asset_versions import RuntimeAssetVersionCache
from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media

_REBUILD = "py:services/runtime_asset_versions.py#RuntimeAssetVersionCache._rebuild"


class _LostNotifications:
    def changes(self):
        return None

    def close(self):
        pass


def _static(root: Path, files: int) -> Path:
    (root / "js").mkdir(parents=True)
    (root / "app.js").write_text("app", encoding="utf-8")
    for index in range(files - 1):
        (root / "js" / f"m{index:04d}.js").write_text(str(index), encoding="utf-8")
    return root


def test_a_lost_notification_rebuild_reads_each_asset_once_off_the_request_path(tmp_path, monkeypatch):
    entry = _checked_in_entries()[_REBUILD]

    def run(files: int) -> OperationCounts:
        root = _static(tmp_path / str(files), files)
        cache = RuntimeAssetVersionCache(lambda _root: _LostNotifications())
        first = cache.get(root)
        counts = OperationCounts()
        try:
            with count_filesystem_and_media(monkeypatch, counts):
                interim = cache.get(root)  # Lost notifications: the request starts the rebuild.
                cache._rebuild_thread.join(10)
            assert not cache._rebuild_thread.is_alive()
            assert interim != first
            assert cache._digests is not None and len(cache._digests) == files
        finally:
            cache.close()
        return counts

    measure_scale_pair(
        interaction_id=_REBUILD,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
        run=run,
    )
