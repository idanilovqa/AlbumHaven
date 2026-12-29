"""A cover the user chose stays chosen: a disk that does not answer takes nothing away, and a cover that was
really gone returns with its file.

Real publications (a full scan's and the watcher's) into a throwaway database, generated images only. Every album
has a second picture beside its songs, so a scan always has another cover to offer.
"""
import errno
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_moved_album_cover_path_postgres import (
    _albums, _assert_listed_as_missing_cover_art, _choose_as_an_ordered_save_recorded_it, _ready_problematic_files,
    _reconcile,
)
from tests.py.test_shared_folder_cover_choice_postgres import _jpeg, _sha

EDGE = 600
CHOSEN = _jpeg("chosen", EDGE)

selections = pytest.mark.parametrize("selection", ["older_choice", "ordered_save"])
publications = pytest.mark.parametrize("publication", ["full_scan", "watcher"])


def _choose(fixture, selection, cover):
    """The album row a choice of ``cover`` leaves, with the size of its bytes."""
    album = _albums(fixture)["Chosen Album"]
    if selection == "ordered_save":
        _choose_as_an_ordered_save_recorded_it(fixture, album, cover, _sha(CHOSEN))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """
            update library.local_albums
            set cover_path = %(path)s,
                metadata = metadata || jsonb_build_object(
                  'cover_selection_origin', 'user', 'cover_selection_provenance', 'explicit',
                  'cover_revision', %(revision)s::text,
                  'local_cover_width', %(edge)s::int, 'local_cover_height', %(edge)s::int)
            where id = %(album_id)s
            """,
            {"path": str(cover), "revision": _sha(CHOSEN), "edge": EDGE, "album_id": album["id"]},
        )
    return _albums(fixture)["Chosen Album"]


@pytest.fixture
def chosen(watcher_repair_inventory):
    """One album with a second picture beside its song."""
    fixture = watcher_repair_inventory
    fixture.config["IMAGE_EXTENSIONS"] = {".jpg"}
    song = fixture.entry("Owner/Kept/01.flac", album="Chosen Album")
    (Path(song["path"]).parent / "cover.jpg").write_bytes(_jpeg("newer", 1200))
    fixture.seed(song)
    return fixture, song


def _publish(fixture, song, publication, *, folder=None):
    """One publication after a change to the album's song, in ``folder`` when the album's folder was renamed."""
    old_song = Path(song["path"])
    path = (folder or old_song.parent) / old_song.name
    path.write_bytes(path.read_bytes() + b" changed")
    entry = {**song, "path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size}
    if publication == "full_scan":
        other = path.parent / "cover.jpg"
        fixture.seed({**entry, "cover_path": str(other), "cover_revision": _sha(other.read_bytes())})
        return
    root = Path(fixture.roots[0]["path"])
    _reconcile(
        fixture,
        SimpleNamespace(root_id="repair-main", paths=(root,), deleted_paths=(), deleted_subtrees=(root,), moves=()),
        lambda _path: entry,
    )


def _assert_shown(fixture, selection, cover, *, before):
    album = _albums(fixture)["Chosen Album"]
    assert album["cover_path"] == str(cover), "the user's cover is not shown"
    for field in ("cover_selection_origin", "cover_selection_provenance", "cover_revision",
                  "local_cover_width", "local_cover_height"):
        assert album["metadata"].get(field) == before["metadata"][field], f"{field} changed"
    assert "absent_cover" not in album["metadata"]
    if selection == "ordered_save":
        assert [item["path"] for item in album["metadata"]["selected_covers"]] == [str(cover)]


def _assert_absent(fixture):
    album = _albums(fixture)["Chosen Album"]
    assert album["cover_path"] is None, "the album shows a picture that is not the one the user chose"
    assert album["metadata"]["cover_selection_origin"] == "user", "the user's ownership was dropped"
    assert album["metadata"]["cover_revision"] == _sha(CHOSEN), "another file was recorded as the choice"


@selections
@publications
@pytest.mark.parametrize("disk", ["root_away", "root_lists_empty", "folder_cannot_be_listed"])
def test_live_a_disk_that_does_not_answer_leaves_the_users_cover(chosen, monkeypatch, selection, publication, disk):
    fixture, song = chosen
    root = Path(fixture.roots[1]["path"])
    cover = root / "Pictures" / "chosen.jpg"
    cover.parent.mkdir(parents=True)
    cover.write_bytes(CHOSEN)
    before = _choose(fixture, selection, cover)

    with monkeypatch.context() as patch:
        if disk == "folder_cannot_be_listed":
            real_stat, real_scandir = os.stat, os.scandir

            def not_found(path, *args, **kwargs):
                if str(path) == str(cover):
                    raise FileNotFoundError(errno.ENOENT, "no such file", str(path))
                return real_stat(path, *args, **kwargs)

            def refused(path="."):
                if str(path) == str(cover.parent):
                    raise PermissionError(errno.EACCES, "refused", str(path))
                return real_scandir(path)

            patch.setattr(os, "stat", not_found)
            patch.setattr(os, "scandir", refused)
        else:
            root.rename(root.with_name("Away"))
            if disk == "root_lists_empty":
                root.mkdir()
        _publish(fixture, song, publication)

    _assert_shown(fixture, selection, cover, before=before)


@selections
@publications
@pytest.mark.parametrize("same_bytes", [True, False])
def test_live_a_cover_that_comes_back_is_shown_only_with_the_chosen_bytes(chosen, selection, publication, same_bytes):
    fixture, song = chosen
    cover = Path(song["path"]).parent / "chosen.jpg"
    cover.write_bytes(CHOSEN)
    before = _choose(fixture, selection, cover)
    _ready_problematic_files(fixture)

    cover.unlink()  # outside the app
    _publish(fixture, song, publication)
    _assert_absent(fixture)
    _assert_listed_as_missing_cover_art(fixture, "Chosen Album")
    _publish(fixture, song, publication)  # a second pass without the file forgets nothing
    _assert_absent(fixture)

    cover.write_bytes(CHOSEN if same_bytes else _jpeg("different", EDGE))
    _publish(fixture, song, publication)
    if same_bytes:
        _assert_shown(fixture, selection, cover, before=before)
    else:
        _assert_absent(fixture)
        _assert_listed_as_missing_cover_art(fixture, "Chosen Album")


@selections
@publications
def test_live_a_renamed_folder_takes_the_users_cover_along_at_once(chosen, selection, publication):
    fixture, song = chosen
    folder = Path(song["path"]).parent
    cover = folder / "chosen.jpg"
    cover.write_bytes(CHOSEN)
    before = _choose(fixture, selection, cover)

    renamed = folder.with_name("Renamed")
    shutil.move(folder, renamed)
    _publish(fixture, song, publication, folder=renamed)
    _assert_shown(fixture, selection, renamed / cover.name, before=before)
