"""An album receives the saved covers of an album that joined it: a Cover Look Up opened before that is refused.

On real isolated PostgreSQL. Both albums have covers that Cover Look Up saved, or none; the save that was open says
which revision it saw, and a received choice must never look like that one.
"""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from music_app.services.album_part_carry_over import carry_on_join
from music_app.services.ordered_cover_references import OrderedCoverSelectionConflict
from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_shared_folder_cover_choice_postgres import _jpeg


def _album(fixture, title):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select id, album_key, cover_path, metadata from library.local_albums where title = %s", (title,)
        ).fetchone()


def _save(fixture, song, album_id, pictures, revision):
    """The save of Cover Look Up, opened on ``album_id`` when its covers had ``revision``."""
    adapter = PostgresScanCacheAdapter(
        {**fixture.config, "IMAGE_EXTENSIONS": {".jpg"},
         "_library_root_paths_snapshot": (Path(fixture.roots[0]["path"]),)}, connect=isolatedPostgres._connect)
    return adapter.persist_ordered_cover_selection(
        track_paths={song["path"]}, album_root=Path(song["path"]).parent, expected_album_id=album_id,
        expected_revision=revision, mutation_id=str(uuid4()),
        references=[{"kind": "local", "path": str(picture)} for picture in pictures])


def _pictures(song, *names):
    folder = Path(song["path"]).parent
    for number, name in enumerate(names):
        (folder / name).write_bytes(_jpeg(name, 600 + 100 * number))
    return [folder / name for name in names]


@pytest.mark.parametrize("saved", ["two covers", "an unchanged choice"])
def test_live_a_save_opened_before_the_covers_were_received_is_refused(watcher_repair_inventory, saved):  # noqa: F811
    fixture = watcher_repair_inventory
    joining = fixture.entry("Owner/Quiet Harbour/01.flac", album="Quiet Harbour")
    receiving = fixture.entry("Owner/Salt Road/01.flac", album="Salt Road")
    fixture.seed(joining, receiving)
    part, base = _album(fixture, "Quiet Harbour"), _album(fixture, "Salt Road")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        # Chosen before covers had an order, as the single choice stores it.
        connection.execute(
            """update library.local_albums set metadata = metadata || '{"cover_selection_origin": "user"}'
               where id = %s""", (part["id"],))
    pictures = _pictures(joining, "front.jpg", "back.jpg") if saved == "two covers" else []
    result = _save(fixture, joining, part["id"], pictures, 0)
    assert result["selected_covers_revision"] == len(pictures[:1]), "an unchanged choice is saved as revision 0"

    with isolatedPostgres._connect(fixture.setup_url) as connection:
        track = connection.execute(
            "update library.local_tracks set album_id = %s where album_id = %s returning id", (base["id"], part["id"])
        ).fetchone()
        carry_on_join(connection, [(track["id"], base["album_key"], part["id"], base["id"])])

    received = _album(fixture, "Salt Road")
    assert [cover["path"] for cover in received["metadata"]["selected_covers"]] == [str(path) for path in pictures]
    refused = None
    try:
        _save(fixture, receiving, base["id"], _pictures(receiving, "opened.jpg"), 0)
    except OrderedCoverSelectionConflict as error:
        refused = str(error)
    kept = _album(fixture, "Salt Road")
    assert (refused, kept["metadata"]["selected_covers"], kept["cover_path"]) == (
        "The cover selection changed. Reload before saving again.",
        received["metadata"]["selected_covers"], received["cover_path"])
    assert received["metadata"]["selected_covers_revision"] > result["selected_covers_revision"]
    assert "selected_covers_last_request" not in received["metadata"], "no save of this album has been made yet"
