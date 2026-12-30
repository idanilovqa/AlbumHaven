"""A single-cover save's first step and a tag save of the same album never deadlock.

The step gives up a saved selection of at most one cover: it holds the album's row and then wants the album's change
mark, through a trigger. A tag save marks the album as it changes its tracks and then writes the album's row. Every
other cover write runs under the inventory publication lock; so does this step.
"""
from itertools import count
from pathlib import Path
from statistics import median
from time import perf_counter, sleep

import psycopg
import pytest
from psycopg.types.json import Jsonb

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_index_two_writers_postgres import (  # noqa: F401 (live fixture)
    SETTLE_SECONDS, _settle, _Writer, library,
)

SELECTION_KEYS = ("selected_covers", "selected_covers_revision")
STEPS = ("prepare_single_cover_save", "demote_single_ordered_cover_selection")


def _choose_at_most_one_cover(library, count):  # noqa: F811
    covers = [{"selection_id": "slot-0", "kind": "local", "path": "/music/art.jpg"}][:count]
    with psycopg.connect(library.fixture.setup_url) as connection:
        connection.execute("update library.local_albums set metadata = metadata || %s where id = %s",
                           (Jsonb(dict(zip(SELECTION_KEYS, (covers, 1)))), library.first["id"]))
    library.clear_marks()


def _album(library):  # noqa: F811
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        return connection.execute(
            "select title, metadata from library.local_albums where id = %s", (library.first["id"],)).fetchone()


def _adapter_and_paths(library):  # noqa: F811
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        paths = {row["private_path"] for row in connection.execute(
            "select files.private_path from library.local_track_files files join library.local_tracks tracks"
            " on tracks.id = files.track_id where tracks.album_id = %s", (library.first["id"],))}
    return PostgresScanCacheAdapter(library.fixture.config, connect=isolatedPostgres._connect), paths


def _start(library, step):  # noqa: F811
    adapter, paths = _adapter_and_paths(library)
    return _Writer(lambda: getattr(adapter, step)(track_paths=paths))


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("count", [0, 1], ids=["no cover chosen", "one cover chosen"])
def test_live_a_cover_step_started_during_a_tag_save_never_deadlocks_with_it(library, step, count):  # noqa: F811
    _choose_at_most_one_cover(library, count)
    failures = []
    save = library.save()
    try:
        library.mark(save, library.first)
        writer = _start(library, step)
        _settle(library, writer, save)
        assert writer.is_alive(), "the step never waited for the save"
        try:
            save.execute("update library.local_albums set title = 'Saved' where id = %s", (library.first["id"],))
            save.commit()
        except psycopg.Error as error:
            failures.append(error)
            save.rollback()
    finally:
        save.close()
    writer.join(SETTLE_SECONDS * 3)

    assert not writer.is_alive() and not [*failures, *([writer.error] if writer.error else [])], (failures, writer.error)
    album = _album(library)
    assert album["title"] == "Saved" and not set(SELECTION_KEYS) & set(album["metadata"])


@pytest.mark.parametrize("step", STEPS)
def test_live_a_cover_step_with_nothing_to_give_up_never_waits_for_a_publication(library, step):  # noqa: F811
    publication = library.save()
    try:
        writer = _start(library, step)
        writer.join(SETTLE_SECONDS)
        assert not writer.is_alive() and writer.error is None, writer.error
    finally:
        publication.close()


def test_live_a_cover_save_waits_once_for_a_publication(library, capsys):  # noqa: F811
    """The step and the write after it, alone and behind a publication held for two seconds."""
    adapter, paths = _adapter_and_paths(library)
    pictures = count(1)

    def save():
        picture = next(pictures)
        started = perf_counter()
        adapter.prepare_single_cover_save(track_paths=paths)
        stepped = perf_counter()
        result = adapter.persist_cover_selection(
            track_paths=paths, selected_cover_path=Path(f"/music/new-{picture}.jpg"), cover_revision=f"new-{picture}",
            cover_selection_origin="user", explicit_selection=True, local_cover_width=1500, local_cover_height=1500)
        written = perf_counter()
        assert result["album_rows_updated"] == 1, result
        return (stepped - started) * 1000, (written - stepped) * 1000

    alone = []
    for _save in range(20):
        _choose_at_most_one_cover(library, 1)
        alone.append(save())
    _choose_at_most_one_cover(library, 1)
    publication = library.save()
    try:
        writer = _Writer(save)
        _settle(library, writer, publication)
        sleep(2)
        assert writer.is_alive(), "the save never waited for the publication"
        publication.commit()
    finally:
        publication.close()
    writer.join(SETTLE_SECONDS)

    assert not writer.is_alive() and writer.error is None, writer.error
    assert not set(SELECTION_KEYS) & set(_album(library)["metadata"])
    with capsys.disabled():
        print(f"\n[cover-wait] alone: step {median(step for step, _write in alone):.1f} ms, "
              f"write {median(write for _step, write in alone):.1f} ms; behind a publication of 2 s: "
              f"step {writer.result[0]:.0f} ms, write {writer.result[1]:.0f} ms")
