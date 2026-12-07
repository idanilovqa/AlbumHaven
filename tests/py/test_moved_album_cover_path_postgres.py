"""KNOWN-STALE-COVER-PATH: an album whose tracks and chosen cover move to another folder shows its own cover.

Album A shared a folder with album B, and the user chose A's cover there. Outside the app, A's track and its
chosen file then move to A's own folder, and B gets its own picture at the old path. The watcher's pass must not
leave A's cover pointing at the old location, where it would show B's picture.

The relink needs proof: the file the pass finds in A's new folder holds exactly the bytes A recorded as its
choice (cover_revision). Without that proof nothing is inferred and the stored choice is left as it is.
Generated images and a throwaway database only.
"""
import asyncio
import json
import shutil
import uuid
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_shared_folder_cover_choice_postgres import _Logger, _jpeg, _sha


def _albums(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {
            row["title"]: row
            for row in connection.execute(
                "select id, title, album_key, cover_path, metadata from library.local_albums"
                " where title in ('Chosen Album', 'Other Album')"
            ).fetchall()
        }


def _choose_with_the_local_select_route(fixture, config, album, paths, source):
    """The real Cover Look Up local select, as the route's thread runs it."""
    from music_app.routes import api_wave_d_asgi_routes as routes
    from music_app.services.cover_workflow import CoverAlbumContext, resolve_album_root_from_track_paths
    from music_app.services.library import build_albums_from_file_cache as build_albums
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    entries = PostgresLibraryBrowseRepository(config).build_track_file_entries_by_paths(set(paths))
    state = {"file_cache": entries, "albums": build_albums(entries, set()), "cover_generation": 0, "scan_generation": 0}
    context = CoverAlbumContext(album_root=resolve_album_root_from_track_paths(config, paths), track_paths=set(paths))
    inventory = asyncio.run(routes._selected_cover_inventory_state(config, state, set(paths)))
    response = routes._utilities_cover_lookup_local_select_response(
        inventory, context, {"key": album["album_key"]}, config, str(source), _Logger(), state, None, perf_counter(),
    )
    assert response.status_code == 200, json.loads(response.body)


def _choose_as_an_ordered_save_recorded_it(fixture, album, source, revision):
    """The album row an ordered Cover Look Up Save leaves: one local primary, its bytes' revision."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """
            update library.local_albums
            set cover_path = %(path)s,
                metadata = metadata || jsonb_build_object(
                    'selected_covers', jsonb_build_array(jsonb_build_object(
                        'selection_id', %(selection_id)s::text, 'kind', 'local', 'path', %(path)s::text)),
                    'selected_covers_revision', 1,
                    'cover_selection_origin', 'user', 'cover_selection_provenance', 'explicit',
                    'cover_revision', %(revision)s::text)
            where id = %(album_id)s
            """,
            {"path": str(source), "selection_id": str(uuid.uuid4()), "revision": revision, "album_id": album["id"]},
        )


@pytest.mark.parametrize("selection", ["local_select", "ordered_save"])
@pytest.mark.parametrize("watcher_event", ["file_moves", "root_catch_up"])
@pytest.mark.parametrize("proven", [True, False])
def test_live_a_moved_albums_cover_follows_its_chosen_file(watcher_repair_inventory, selection, watcher_event, proven):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    config = {**fixture.config, "IMAGE_EXTENSIONS": {".jpg"}}
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    chosen = fixture.entry("Owner/Shared/01.flac", album="Chosen Album")
    other = fixture.entry("Owner/Shared/09.flac", album="Other Album")
    old_cover = Path(chosen["path"]).parent / "cover.jpg"
    chosen_bytes, others_bytes = _jpeg("chosen", 600), _jpeg("different", 600)
    old_cover.write_bytes(chosen_bytes)
    fixture.seed(chosen, other)
    albums = _albums(fixture)
    if selection == "local_select":
        _choose_with_the_local_select_route(fixture, config, albums["Chosen Album"], {chosen["path"]}, old_cover)
    else:
        _choose_as_an_ordered_save_recorded_it(fixture, albums["Chosen Album"], old_cover, _sha(chosen_bytes))
    before = _albums(fixture)["Chosen Album"]
    assert before["cover_path"] == str(old_cover)
    assert before["metadata"]["cover_selection_origin"] == "user"
    assert before["metadata"]["cover_revision"] == _sha(chosen_bytes)

    # Outside the app: the album's track and its chosen file move to its own folder; B gets its own picture.
    own_folder = Path(chosen["path"]).parents[1] / "Own"
    own_folder.mkdir()
    moved_track = own_folder / "01.flac"
    new_cover = own_folder / "cover.jpg"
    shutil.move(chosen["path"], moved_track)
    shutil.move(old_cover, new_cover)
    if not proven:  # the file in the album's own folder is not the one the user chose
        new_cover.write_bytes(_jpeg("newer", 600))
    old_cover.write_bytes(others_bytes)

    root = Path(fixture.roots[0]["path"])
    tags = {key: value for key, value in chosen.items() if key not in {"path", "mtime", "size", "cover_path"}}
    if watcher_event == "file_moves":
        request = SimpleNamespace(
            # B's folder changed too, so its track is read again with B's new picture.
            root_id="repair-main", paths=(old_cover, new_cover, Path(other["path"])), deleted_paths=(), deleted_subtrees=(),
            moves=(SimpleNamespace(source=Path(chosen["path"]), destination=moved_track, is_directory=False),),
        )
    else:
        request = SimpleNamespace(root_id="repair-main", paths=(root,), deleted_paths=(), deleted_subtrees=(root,), moves=())

    def read(path):
        if Path(path) == moved_track:
            return {**tags, "path": str(path), "mtime": moved_track.stat().st_mtime, "size": moved_track.stat().st_size}
        assert str(path) == other["path"], path
        return {key: value for key, value in other.items() if key != "cover_path"}

    TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=read, wait=lambda _seconds: None,
    ).reconcile(request)

    after = _albums(fixture)
    album = after["Chosen Album"]
    assert album["metadata"]["cover_selection_origin"] == "user", "the user's ownership was dropped"
    assert album["metadata"]["cover_revision"] == _sha(chosen_bytes), "another file was recorded as the choice"
    if proven:
        assert album["cover_path"] == str(new_cover), "the album still points at the old location"
        assert Path(album["cover_path"]).read_bytes() == chosen_bytes
        # A recorded source of that choice follows too, or B's own file stays claimed as A's choice.
        assert album["metadata"].get("selected_local_cover_source_path") in (None, str(new_cover))
        if selection == "ordered_save":
            assert [item["path"] for item in album["metadata"]["selected_covers"]] == [str(new_cover)]
    else:
        # No proof, nothing inferred: another file in the folder never becomes the user's choice.
        assert album["cover_path"] != str(new_cover)
        if selection == "ordered_save":
            assert str(new_cover) not in [item["path"] for item in album["metadata"]["selected_covers"]]
    assert after["Other Album"]["cover_path"] == str(old_cover)
    assert after["Other Album"]["metadata"].get("cover_selection_origin") != "user"
