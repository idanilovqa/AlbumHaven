"""A chosen picture is followed to a new folder only when the picture there is proven to be the same one.

The songs move into a folder; a picture of the same name is there. Is it the one the user chose, or the folder's own?
Only its content can tell: it must equal what was recorded with the choice. Otherwise the choice stays recorded as it
was, the album shows no picture, and the other picture is never taken for the user's. Real files, a throwaway
database.
"""
import json
import shutil
import uuid
from pathlib import Path

import pytest

from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_missing_album_reachability_postgres import _scan
from tests.py.test_moved_song_keeps_its_users_data_postgres import (  # noqa: F401 (live fixture)
    SONG, _choose_cover, _connect, _entries, _reconcile, _seed, _song_row, library,
)
from tests.py.test_shared_folder_cover_choice_postgres import _jpeg, _sha

CHOSEN, OTHER = _jpeg("chosen", 600), _jpeg("different", 600)
SECOND = "back.jpg"


def _request(library, **changes):  # noqa: F811
    from music_app.services.library_event_coordinator import TargetedReconciliationRequest

    return TargetedReconciliationRequest(root_id=library.roots[0]["id"], **changes)


def _catch_up(library, _old, _new):  # noqa: F811
    root = frozenset({Path(library.roots[0]["path"])})
    _reconcile(library, _request(library, paths=root, deleted_subtrees=root))


def _full_rescan(library, _old, new):  # noqa: F811
    _scan(library, [{**entry, "cover_path": None} for entry in _entries(library.roots[0], new)])


def _new_place_seen_before_the_old_one_is_missed(library, old, new):  # noqa: F811
    """The songs get records of their own first, because the old files still seem to be there."""
    with pytest.MonkeyPatch.context() as patch:
        from music_app.services import scan_cache_persistence
        from music_app.services.moved_track_files import AdoptedMoves

        patch.setattr(scan_cache_persistence, "adopt_moved_files", lambda *_args, **_kwargs: AdoptedMoves())
        _reconcile(library, _request(library, paths=frozenset({new})))
    _reconcile(library, _request(library, deleted_subtrees=frozenset({old})))


WAYS = {"catch_up": _catch_up, "full_rescan": _full_rescan, "seen_late": _new_place_seen_before_the_old_one_is_missed}


def _album(library, folder):  # noqa: F811
    return _song_row(library, str(folder / SONG))


def _change_metadata(library, path, expression, **values):  # noqa: F811
    with _connect(library) as connection:
        connection.execute(
            f"""update library.local_albums a set metadata = {expression}
                from library.local_tracks t join library.local_track_files f on f.track_id = t.id
                where a.id = t.album_id and f.private_path = %(song)s""", {"song": str(path), **values})


def _choose_two(library, folder):  # noqa: F811
    """The user's cover, and a second picture beside it, as an ordered Save records them."""
    (folder / SECOND).write_bytes(OTHER)
    covers = [{"selection_id": str(uuid.uuid4()), "kind": "local", "path": str(folder / name)}
              for name in ("chosen.jpg", SECOND)]
    _change_metadata(library, folder / SONG, "a.metadata || %(chosen)s::jsonb", chosen=json.dumps(
        {"selected_covers": covers, "selected_covers_revision": 1}))


def _list_pictures(library, folder):  # noqa: F811
    """What Cover Look Up stored when it listed the folder: each picture with its content's hash."""
    from music_app.services.local_cover_inventory import root_key

    with _connect(library) as connection:
        connection.execute(
            """insert into library.local_cover_inventories (library_id, root_path, candidates, indexed_revision)
               values (%s, %s, %s::jsonb, 1)
               on conflict (library_id, root_path) do update set candidates = excluded.candidates""",
            (library.library_id, root_key(folder), json.dumps(
                [{"path": str(path), "sha256": _sha(path.read_bytes())} for path in sorted(folder.glob("*.jpg"))])))


def _move_songs(folder):
    """The songs alone go into a folder that is there already."""
    new = folder.with_name("New Folder")
    new.mkdir()
    for song in folder.glob("*.flac"):
        shutil.move(song, new / song.name)
    return new


def _chosen(library, folder):  # noqa: F811
    _choose_cover(library, str(folder / SONG))
    before = _album(library, folder)
    assert (before["cover_path"], before["metadata"]["cover_revision"]) == (str(folder / "chosen.jpg"), _sha(CHOSEN))
    return before


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("picture", ["another", "moved", "copied"])
def test_live_only_the_same_picture_is_followed_to_the_new_folder(library, way, picture):  # noqa: F811
    old = _seed(library, library.roots[0], "Owner/Old Folder")
    before = _chosen(library, old)
    new = _move_songs(old)
    if picture == "another":
        (new / "chosen.jpg").write_bytes(OTHER)
    else:
        {"moved": shutil.move, "copied": shutil.copyfile}[picture](old / "chosen.jpg", new / "chosen.jpg")
    shutil.rmtree(old)

    WAYS[way](library, old, new)

    after = _album(library, new)
    assert after["track_id"] == before["track_id"]
    assert after["metadata"]["cover_selection_origin"] == "user"
    assert after["metadata"]["cover_revision"] == _sha(CHOSEN)
    follows = picture != "another"
    assert after["cover_path"] == (str(new / "chosen.jpg") if follows else None)
    source = after["metadata"].get("selected_local_cover_source_path")
    assert source in (None, str((new if follows else old) / "chosen.jpg"))


@pytest.mark.parametrize("way", WAYS)
def test_live_a_choice_without_a_recorded_content_stays_as_it_is(library, way):  # noqa: F811
    """Nothing can prove the picture, so nothing is guessed: the album shows none until the user chooses again."""
    old = _seed(library, library.roots[0], "Owner/Old Folder")
    _chosen(library, old)
    _change_metadata(library, old / SONG, "a.metadata - 'cover_revision'")
    new = _move_songs(old)
    shutil.move(old / "chosen.jpg", new / "chosen.jpg")
    shutil.rmtree(old)

    WAYS[way](library, old, new)

    after = _album(library, new)
    assert after["metadata"]["cover_selection_origin"] == "user"
    assert after["cover_path"] is None
    assert after["metadata"].get("selected_local_cover_source_path") in (None, str(old / "chosen.jpg"))


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("second", ["moved", "another", "never listed"])
def test_live_a_second_picture_needs_a_proof_of_its_own(library, way, second):  # noqa: F811
    old = _seed(library, library.roots[0], "Owner/Old Folder")
    _chosen(library, old)
    _choose_two(library, old)
    if second != "never listed":
        _list_pictures(library, old)
    new = _move_songs(old)
    for name in ("chosen.jpg", SECOND):
        shutil.move(old / name, new / name)
    if second == "another":
        (new / SECOND).write_bytes(_jpeg("newer", 600))
    shutil.rmtree(old)

    WAYS[way](library, old, new)

    after = _album(library, new)
    assert after["cover_path"] == str(new / "chosen.jpg")
    assert [cover["path"] for cover in after["metadata"]["selected_covers"]] == [
        str(new / "chosen.jpg"), str((new if second == "moved" else old) / SECOND)]
