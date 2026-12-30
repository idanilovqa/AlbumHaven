"""The writer's file steps on real files and a throwaway database: what is built of the library beforehand answers, after
a file was moved or taken out, as if it were built anew."""
from __future__ import annotations

from pathlib import Path

import pytest

from music_app.services import library_browse_postgres as browse, replaced_files_postgres
from music_app.services.musicbrainz_file_steps import FileStepsPostgres
from tests.e2e.support import isolatedPostgres
from tests.py.test_folder_move_keeps_records_postgres import _records, _song, library, watcher_repair_inventory  # noqa: F401


def _answers(pages):
    with isolatedPostgres._connect(pages._database_url) as connection:
        aliases = pages._load_relation_alias_maps(connection=connection)
        fingerprint = browse._duplicate_inventory_fingerprint(connection)["fingerprint"]
    return {"rules": pages.build_utility_rules_payload(), "aliases": aliases}, fingerprint


def _follows(library, monkeypatch, step):  # noqa: F811
    """``step`` with the Rules, the alias maps and the absent duplicates built beforehand."""
    for name in ("_UTILITY_PROJECTION_CACHE", "_UTILITY_PROJECTION_GENERATIONS", "_UTILITY_PROJECTION_REWARM"):
        monkeypatch.setattr(browse, name, {})
    entries = [_song(library, "Ember", number, "Ember") for number in range(1, 4)]
    library.seed(*entries)
    records = _records(library)
    path = entries[-1]["path"]
    with isolatedPostgres._connect(library.setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute("insert into library.ignored_versions (library_id, version_key) values (%s, %s)",
                           (library_id, records[path]["album_key"]))
        connection.execute("insert into library.ignored_repairs (library_id, repair_key) values (%s, %s)",
                           (library_id, f"{path}::problem-file::mojibake"))
    pages = browse.PostgresLibraryBrowseRepository(library.config, connect=isolatedPostgres._connect)
    _built, fingerprint = _answers(pages)
    rules = (pages._database_url, "rules")
    assert rules in browse._UTILITY_PROJECTION_CACHE, "built beforehand"

    step(FileStepsPostgres(library.config, roots=library.roots, check=lambda _move: None), library_id,
         records[path], path)

    with isolatedPostgres._connect(library.setup_url) as connection:
        assert not connection.execute("select 1 from library.local_track_files where private_path = %s"
                                      " and scan_cache_stale is false", (path,)).fetchall(), "the file left its place"
    assert rules not in browse._UTILITY_PROJECTION_CACHE, "the Rules, which name files by path, are read again"
    kept, now = _answers(pages)
    assert now != fingerprint, "a known absent duplicate is looked up again"
    browse.invalidate_postgres_utility_projection_cache(database_url=pages._database_url)
    assert kept == _answers(pages)[0], "as if built anew"


def test_a_song_moved_to_another_folder_leaves_nothing_built_behind(library, monkeypatch):  # noqa: F811
    parent = Path(library.roots[0]["path"]) / "Scores"
    parent.mkdir(parents=True)

    def move(steps, library_id, record, path):
        assert steps.relocate(library_id=library_id, album_key=record["album_key"], move={
            "track_id": record["song"], "source": path, "parent_path": str(parent), "folder_name": "Northern Tales",
            "file_name": "03.flac"}) is None

    _follows(library, monkeypatch, move)


def test_a_broken_file_taken_out_leaves_nothing_built_behind(library, monkeypatch):  # noqa: F811
    monkeypatch.setattr(replaced_files_postgres, "move_to_bin", lambda _config, _file: ("in_bin", None))

    def remove(steps, library_id, record, path):
        assert steps.remove_broken(library_id=library_id, album_key=record["album_key"],
                                   track={"path": path, "disc_number": 1, "track_number": 3}) is None

    _follows(library, monkeypatch, remove)


@pytest.mark.parametrize("step", ["split or conversion", "combined folders"])
def test_the_other_steps_have_the_rules_read_again(monkeypatch, step):
    from music_app.services import gallery_projection_postgres, library_roots
    from music_app.services.album_folder_combine import album_combine_service
    from music_app.services.musicbrainz_one_file_steps import OneFileSteps

    url, drained = "postgresql://unused", []
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", drained.append)
    for name in ("_UTILITY_PROJECTION_GENERATIONS", "_UTILITY_PROJECTION_REWARM"):
        monkeypatch.setattr(browse, name, {})
    monkeypatch.setattr(browse, "_UTILITY_PROJECTION_CACHE", {(url, "rules"): {}, (url, "relation-alias-maps"): {}})
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": url}

    if step == "combined folders":
        monkeypatch.setattr(library_roots, "get_library_roots", lambda _config: [])
        service = album_combine_service(config, {"hmac": {"secret": "s" * 32, "key_version": 1}})
    else:
        service = OneFileSteps(config)
    service._queue_drain()

    assert drained == [config] and set(browse._UTILITY_PROJECTION_CACHE) == {(url, "relation-alias-maps")}
