"""KNOWN-STALE-COVER-PATH: an album whose tracks and chosen cover move to another folder shows its own cover.

Album A shared a folder with album B, and the user chose A's cover there. Outside the app, A's track and its
chosen file then move to A's own folder, and B gets its own picture at the old path. The watcher's pass must not
leave A's cover pointing at the old location, where it would show B's picture.

The relink needs proof: the file the pass finds in A's new folder holds exactly the bytes A recorded as its
choice (cover_revision). Without that proof nothing is inferred: the album shows no picture, stays the user's,
and Problematic Files lists it as Missing cover art (owner, 2026-12-07). An automatic cover is simply chosen
again from the album's folder. Generated images and a throwaway database only.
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


def _ready_problematic_files(fixture):
    from tests.py.test_problematic_albums import _ready_problematic_index

    _ready_problematic_index(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"])


def _assert_listed_as_missing_cover_art(fixture, title):
    """The persisted Problematic Files index, kept current by the pass's journal marks, lists the album."""
    from tests.py.test_problematic_albums import _indexed_problematic_items

    items = _indexed_problematic_items(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"], limit=50)
    reasons = [item["problem_reasons"] for item in items if item.get("name") == title]
    assert reasons and "Missing cover art" in reasons[0], f"{title} is not listed as Missing cover art: {reasons}"


def _reconcile(fixture, request, read, **options):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=read, wait=lambda _seconds: None,
    ).reconcile(request, **options)


def _catch_up(fixture):
    root = Path(fixture.roots[0]["path"])
    return SimpleNamespace(root_id="repair-main", paths=(root,), deleted_paths=(), deleted_subtrees=(root,), moves=())


@pytest.mark.parametrize("selection", ["local_select", "ordered_save"])
def test_live_a_chosen_cover_deleted_in_place_shows_no_picture_and_stays_the_users(watcher_repair_inventory, selection):
    """Owner (2026-12-07): the file the user chose is deleted outside the app. At the watcher's next pass over the
    folder (here its root catch-up; an image event alone starts no pass) another picture in the folder never
    becomes the choice; the album shows no picture, keeps the user's ownership and is listed in Problematic Files."""
    fixture = watcher_repair_inventory
    config = {**fixture.config, "IMAGE_EXTENSIONS": {".jpg"}}
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    chosen = fixture.entry("Owner/Kept/01.flac", album="Chosen Album")
    folder = Path(chosen["path"]).parent
    chosen_cover, other_picture = folder / "chosen.jpg", folder / "cover.jpg"
    chosen_bytes = _jpeg("chosen", 600)
    chosen_cover.write_bytes(chosen_bytes)
    other_picture.write_bytes(_jpeg("newer", 1200))
    fixture.seed(chosen)
    album = _albums(fixture)["Chosen Album"]
    if selection == "local_select":
        _choose_with_the_local_select_route(fixture, config, album, {chosen["path"]}, chosen_cover)
    else:
        _choose_as_an_ordered_save_recorded_it(fixture, album, chosen_cover, _sha(chosen_bytes))
    assert _albums(fixture)["Chosen Album"]["cover_path"] == str(chosen_cover)
    _ready_problematic_files(fixture)

    chosen_cover.unlink()  # outside the app
    tags = {key: value for key, value in chosen.items() if key != "cover_path"}
    _reconcile(fixture, _catch_up(fixture), lambda path: {**tags, "path": str(path)})

    after = _albums(fixture)["Chosen Album"]
    assert after["cover_path"] is None, "the album shows a picture the user did not choose"
    assert after["metadata"]["cover_selection_origin"] == "user", "the user's ownership was dropped"
    assert after["metadata"]["cover_revision"] == _sha(chosen_bytes), "another file was recorded as the choice"
    if selection == "ordered_save":
        assert [item["path"] for item in after["metadata"]["selected_covers"]] == [str(chosen_cover)]
    _assert_listed_as_missing_cover_art(fixture, "Chosen Album")


@pytest.mark.parametrize("watcher_event", ["file_moves", "root_catch_up"])
def test_live_a_moved_albums_automatic_cover_is_chosen_again_from_its_folder(watcher_repair_inventory, watcher_event):
    """Owner (2026-12-07): a picture that was just there (automatic) is replaced by the best one in the album's
    new folder through the normal automatic selection."""
    fixture = watcher_repair_inventory
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    album = fixture.entry("Owner/Shared/01.flac", album="Chosen Album")
    other = fixture.entry("Owner/Shared/09.flac", album="Other Album")
    old_cover = Path(album["path"]).parent / "cover.jpg"
    old_cover.write_bytes(_jpeg("different", 600))
    fixture.seed(album, other)
    assert _albums(fixture)["Chosen Album"]["metadata"].get("cover_selection_origin") != "user"

    own_folder = Path(album["path"]).parents[1] / "Own"
    own_folder.mkdir()
    moved_track, new_cover = own_folder / "01.flac", own_folder / "folder.jpg"
    shutil.move(album["path"], moved_track)
    new_cover.write_bytes(_jpeg("newer", 600))
    request = (
        SimpleNamespace(root_id="repair-main", paths=(new_cover,), deleted_paths=(), deleted_subtrees=(),
                        moves=(SimpleNamespace(source=Path(album["path"]), destination=moved_track, is_directory=False),))
        if watcher_event == "file_moves" else _catch_up(fixture)
    )
    tags = {key: value for key, value in album.items() if key not in {"path", "mtime", "size", "cover_path"}}

    def read(path):
        if Path(path) == moved_track:
            return {**tags, "path": str(path), "mtime": moved_track.stat().st_mtime, "size": moved_track.stat().st_size}
        return {key: value for key, value in other.items() if key != "cover_path"}

    _reconcile(fixture, request, read)
    assert _albums(fixture)["Chosen Album"]["cover_path"] == str(new_cover)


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
    _ready_problematic_files(fixture)
    before =_albums(fixture)["Chosen Album"]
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
        # No proof, nothing inferred: another file in the folder never becomes the user's choice, and B's picture
        # at the old path is not shown either (owner, 2026-12-07): the album shows that its picture is absent.
        assert album["cover_path"] is None, "the album still shows a picture that is not the one the user chose"
        if selection == "ordered_save":
            assert str(new_cover) not in [item["path"] for item in album["metadata"]["selected_covers"]]
        _assert_listed_as_missing_cover_art(fixture, "Chosen Album")
    assert after["Other Album"]["cover_path"] == str(old_cover)
    assert after["Other Album"]["metadata"].get("cover_selection_origin") != "user"
