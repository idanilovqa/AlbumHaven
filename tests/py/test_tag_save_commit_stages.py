"""A tag save's postgres_commit names the time of its last steps: the titles it records, the caller's own
work before the commit, the albums it empties and the COMMIT itself."""
from __future__ import annotations

import pytest

from music_app.services import edit_tag_timings, saved_duplicate_results, scan_cache_persistence, user_titled_albums
from music_app.services.empty_local_album_retirement import retire_vacated_local_albums

PATH = "Music/Harbourline/01.flac"


class Connection:
    def __init__(self, stages):
        self._stages, self.commits = stages, []

    def __enter__(self):
        return self

    def __exit__(self, kind, *_exc):
        self.commits.append((kind, "commit" in self._stages))  # its stage is written when the commit ends
        return False


@pytest.fixture
def save(monkeypatch):
    monkeypatch.setattr(saved_duplicate_results, "write_saved_duplicate_results", lambda *_args: None)
    monkeypatch.setattr(user_titled_albums, "record_titles_set_by_a_save", lambda *_args, **_kwargs: 1)
    for name in ("_take_inventory_lock_for_a_save", "_partition_edited_physical_copies"):
        monkeypatch.setattr(scan_cache_persistence, name, lambda *_args, **_kwargs: None)
    monkeypatch.setattr(scan_cache_persistence, "_structural_tag_edit_groups",
                        lambda *_args: ([{PATH}], set(), set(), {PATH: {"album"}}, {}))

    def group(_self, *, before_commit, **_options):
        before_commit(None)
        return {}

    monkeypatch.setattr(scan_cache_persistence.PostgresScanCacheAdapter, "_persist_structural_tag_edit_group", group)

    def save(**options):
        with edit_tag_timings.collect_persistence_stages() as stages, scan_cache_persistence.edit_save_actor(None):
            save.connection = Connection(stages)
            adapter = scan_cache_persistence.PostgresScanCacheAdapter({}, connect=lambda _url: save.connection)
            monkeypatch.setattr(adapter, "_connect_to_database", lambda: save.connection)
            adapter._persist_structural_tag_edit_transaction(
                changed_paths={PATH}, previous_file_entries={PATH: {"path": PATH, "album": "Low Tide"}},
                updated_file_entries={PATH: {"path": PATH, "album": "High Tide"}}, changed_field_names={"album"},
                **options)
        return stages, save.connection.commits

    return save


def test_the_commit_the_titles_and_the_callers_hook_each_have_a_stage(save):
    stages, commits = save(before_commit=lambda _connection: None)
    assert {"titles", "hook", "commit"} <= set(stages)
    assert commits == [(None, False)]


def test_a_save_that_fails_leaves_its_transaction_with_the_error(save):
    def fail(_connection):
        raise RuntimeError("the intent is gone")

    with pytest.raises(RuntimeError, match="the intent is gone"):
        save(before_commit=fail)
    assert save.connection.commits == [(RuntimeError, False)]


def test_retiring_the_albums_a_save_empties_has_a_stage():
    class Answers:
        def execute(self, *_args):
            return self

        def fetchall(self):
            return []

    with edit_tag_timings.collect_persistence_stages() as stages:
        retire_vacated_local_albums(Answers(), [(1, 2)])
    assert set(stages) == {"vacated_albums"}
