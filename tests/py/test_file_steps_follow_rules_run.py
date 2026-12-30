"""Run-only: the checks of the file steps fail where a step queues the gallery alone, as before."""
import pytest

from music_app.services import musicbrainz_file_steps as steps
from tests.py import test_file_steps_follow_rules_postgres as checks
from tests.py.test_file_steps_follow_rules_postgres import library, watcher_repair_inventory  # noqa: F401


@pytest.mark.parametrize("check", ["test_a_song_moved_to_another_folder_leaves_nothing_built_behind",
                                   "test_a_broken_file_taken_out_leaves_nothing_built_behind"])
def test_red(library, monkeypatch, check):  # noqa: F811
    monkeypatch.setattr(steps, "follow_file_step", lambda _config: None)
    with pytest.raises(AssertionError, match="the Rules, which name files by path, are read again"):
        getattr(checks, check)(library, monkeypatch)
