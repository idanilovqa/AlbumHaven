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
    SONG, _choose_cover, _connect, _entries, _read_preference, _reconcile, _save_preference, _seed, _song_row, library,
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


def _when_a_picture_is_read(monkeypatch, instead):
    """Before a publication's lock, by the proof of where a choice is now or for a move: one reader for both."""
    from music_app.services import chosen_cover_files, moved_track_files

    read = chosen_cover_files.read_picture
    for module in (chosen_cover_files, moved_track_files):
        monkeypatch.setattr(module, "read_picture", lambda path, found: instead(str(path), lambda: read(path, found)))


def _album(library, folder):  # noqa: F811
    return _song_row(library, str(folder / SONG))


def _change_metadata(library, path, expression, **values):  # noqa: F811
    with _connect(library) as connection:
        connection.execute(
            f"""update library.local_albums a set metadata = {expression}
                from library.local_tracks t join library.local_track_files f on f.track_id = t.id
                where a.id = t.album_id and f.private_path = %(song)s""", {"song": str(path), **values})


def _choose_two(library, folder, names=("chosen.jpg", SECOND)):  # noqa: F811
    """The user's cover, and a second picture beside it, as an ordered Save records them."""
    (folder / SECOND).write_bytes(OTHER)
    covers = [{"selection_id": str(uuid.uuid4()), "kind": "local", "path": str(folder / name)}
              for name in names]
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


@pytest.mark.parametrize(("way", "swapped"), [
    # A catch-up offers the folder's picture itself, with the content it read before: a swap then follows that rule
    # (_user_cover_follows_its_file_sql). Songs seen in the new place first were followed by it already, unread.
    ("catch_up", False), ("full_rescan", False), ("full_rescan", True),
], ids=["catch_up", "full_rescan", "full_rescan, swapped after the read"])
def test_live_the_picture_is_read_once_without_the_lock_and_confirmed_under_it(
        library, monkeypatch, way, swapped):  # noqa: F811
    from music_app.services import gallery_projection_postgres, scan_cache_persistence
    from music_app.services.scan_cache_persistence import _try_inventory_publication_advisory_lock_sql

    # The background replay of the choice below takes the same lock: only this publication's lock is asked about.
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda *_args, **_kwargs: None)
    old = _seed(library, library.roots[0], "Owner/Old Folder")
    _chosen(library, old)
    new = _move_songs(old)
    shutil.move(old / "chosen.jpg", new / "chosen.jpg")
    shutil.rmtree(old)
    reads, runs, adopt = [], [], scan_cache_persistence.adopt_moved_files

    def read_and_look(path, read):
        with _connect(library) as connection:
            free = all(connection.execute(_try_inventory_publication_advisory_lock_sql()).fetchone().values())
        found = read()
        reads.append((path, free))
        if swapped:
            Path(path).write_bytes(OTHER)
        return found

    _when_a_picture_is_read(monkeypatch, read_and_look)
    monkeypatch.setattr(scan_cache_persistence, "adopt_moved_files",
                        lambda *args, **kwargs: runs.append(1) or adopt(*args, **kwargs))
    WAYS[way](library, old, new)

    assert reads == [(str(new / "chosen.jpg"), True)]
    assert len(runs) == 1, "what the proof of the choice read serves the move too: nothing is published twice"
    _assert_followed(library, old, new, swapped)


def _assert_followed(library, old, new, swapped):  # noqa: F811
    """A picture swapped after its read is not taken: the choice stays as it was, or its cover is shown as absent."""
    shown = _album(library, new)["cover_path"]
    assert shown in (None, str(old / "chosen.jpg")) if swapped else shown == str(new / "chosen.jpg")


@pytest.mark.parametrize("ordered", [False, True], ids=["one cover", "a selection"])
@pytest.mark.parametrize("place", ["Art/front.jpg", "chosen.jpg"])
def test_live_a_cover_shown_as_absent_returns_with_its_folder_and_its_size(library, place, ordered):  # noqa: F811
    """Its songs were missed first. It is shown again by the pass that finds the songs in their new folder, not by a
    later one. Only the move knows where a folder of pictures went that is not the songs' own."""
    old = _seed(library, library.roots[0], "Owner/Old Folder")
    _chosen(library, old)
    art = old / place
    art.parent.mkdir(exist_ok=True)
    shutil.move(old / "chosen.jpg", art)
    if ordered:
        _choose_two(library, old, (place, SECOND))
    size = {"local_cover_width": 600, "local_cover_height": 600}
    _change_metadata(library, old / SONG, """(a.metadata || %(absent)s::jsonb)
        - array['selected_local_cover_source_path', 'local_cover_width', 'local_cover_height']::text[]""",
        absent=json.dumps({"absent_cover": {"path": str(art), "cover_revision": _sha(CHOSEN), **size}}))
    with _connect(library) as connection:
        connection.execute("update library.local_albums set cover_path = null where metadata ? 'absent_cover'")
    new = old.with_name("New Folder")
    shutil.move(old, new)

    _catch_up(library, old, new)

    after = _album(library, new)
    assert after["cover_path"] == str(new / place)
    if ordered:
        assert after["metadata"]["selected_covers"][0]["path"] == str(new / place)
    assert "absent_cover" not in after["metadata"]
    assert {key: after["metadata"].get(key) for key in size} == size


def test_live_songs_without_a_chosen_picture_are_published_in_one_run(library, monkeypatch):  # noqa: F811
    from music_app.services import scan_cache_persistence

    runs, adopt = [], scan_cache_persistence.adopt_moved_files
    _when_a_picture_is_read(monkeypatch, lambda _path, _read: pytest.fail("no picture decides here"))
    monkeypatch.setattr(scan_cache_persistence, "adopt_moved_files",
                        lambda *args, **kwargs: runs.append(1) or adopt(*args, **kwargs))
    old = _seed(library, library.roots[0], "Owner/Old Folder")
    track = _album(library, old)["track_id"]
    runs.clear()
    new = _move_songs(old)
    shutil.rmtree(old)

    _catch_up(library, old, new)

    assert _album(library, new)["track_id"] == track and len(runs) == 1


@pytest.mark.parametrize("known", ["before the lock", "under the lock"])
@pytest.mark.parametrize("swapped", [False, True], ids=["unchanged", "swapped after the read"])
def test_live_a_full_scan_publishes_once_and_reads_one_picture_of_the_moved_album(
        library, monkeypatch, known, swapped):  # noqa: F811
    from music_app.services import gallery_projection_postgres, scan_cache_persistence

    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda *_args, **_kwargs: None)
    old = _seed(library, library.roots[0], "Owner/Old Folder")
    _chosen(library, old)
    new = _move_songs(old)
    shutil.move(old / "chosen.jpg", new / "chosen.jpg")
    shutil.rmtree(old)
    publications, reads = [], []
    lock_sql = scan_cache_persistence._inventory_publication_advisory_lock_sql

    def read_picture(path, read):
        reads.append(path)
        found = read()
        if swapped:
            Path(path).write_bytes(OTHER)
        return found

    def count_locks(**options):
        publications.append(options.get("caller"))
        return lock_sql(**options)

    _when_a_picture_is_read(monkeypatch, read_picture)
    monkeypatch.setattr(scan_cache_persistence, "_inventory_publication_advisory_lock_sql", count_locks)
    if known == "under the lock":
        for before_the_lock in ("_prove_covers_of_snapshot", "pictures_of_moves"):
            monkeypatch.setattr(scan_cache_persistence, before_the_lock, lambda *_args: {})

    _full_rescan(library, old, new)

    assert publications.count("snapshot_save") == 1
    assert publications.count("moved_covers") == (1 if known == "under the lock" else 0)
    assert reads == [str(new / "chosen.jpg")]
    _assert_followed(library, old, new, swapped)
    assert _album(library, new)["metadata"]["cover_selection_origin"] == "user"


def _save_the_title(library, path):  # noqa: F811
    before = library.adapter.load_file_entries({path})
    library.adapter.persist_structural_tag_edit(
        changed_paths={path}, previous_file_entries=before,
        updated_file_entries={path: {**before[path], "title": "Saved"}}, changed_field_names={"title"})


def _publish_what_the_watcher_read(library, path):  # noqa: F811
    entry = library.adapter.load_file_entries({path})[path]
    library.adapter.persist_targeted_inventory_mutation(
        root_id=library.roots[0]["id"], active_file_entries={path: {**entry, "title": "Saved"}}, caller="reconciliation")


@pytest.mark.parametrize("change", [_save_the_title, _publish_what_the_watcher_read])
def test_live_a_save_between_a_scans_comparison_and_its_lock_is_not_overwritten(library, monkeypatch, change):  # noqa: F811
    """The scan compares its rows before the lock. Under it, the inventory's revision proves that nobody wrote since;
    otherwise the scan writes nothing, and its owner repeats it with what is stored now."""
    from music_app.services import scan_cache_persistence

    folder = _seed(library, library.roots[0], "Owner/Old Folder")
    path = str(folder / SONG)
    scanned = [{**entry, "title": "Scanned"} for entry in _entries(library.roots[0], folder)]
    look = scan_cache_persistence.pictures_of_moves

    def save_after_the_comparison(connection, rows, *known):
        assert path in {row["private_path"] for row in rows}, "the scan means to write this song"
        change(library, path)
        _save_preference(library, path, rating=4)
        return look(connection, rows, *known)

    monkeypatch.setattr(scan_cache_persistence, "pictures_of_moves", save_after_the_comparison)
    with pytest.raises(scan_cache_persistence.ScanCacheInventorySuperseded):
        _scan(library, scanned)

    with _connect(library) as connection:
        titles = [row["title"] for row in connection.execute(
            "select title from library.local_tracks where track_key = %s", (path,)).fetchall()]
    assert titles == ["Saved"] and library.adapter.load_file_entries({path})[path]["title"] == "Saved"
    assert _read_preference("rating")(library, path) == 4


@pytest.mark.parametrize("way", ["catch_up", "full_rescan"])
@pytest.mark.parametrize("old_place", ["another album", "the same pictures"])
def test_live_the_choice_follows_whatever_lies_at_its_old_place(library, way, old_place):  # noqa: F811
    """The new place decides: the songs and their pictures are there, and the old path may be another album's by now."""
    from mutagen.flac import FLAC

    old = _seed(library, library.roots[0], "Owner/Old Folder")
    before = _chosen(library, old)
    _choose_two(library, old)
    _list_pictures(library, old)
    new = _move_songs(old)
    for name in ("chosen.jpg", SECOND):
        shutil.copyfile(old / name, new / name)
    if old_place == "another album":
        shutil.copyfile(new / SONG, old / "07 Other.flac")
        other = FLAC(old / "07 Other.flac")
        other.update({"album": ["Other Album"], "title": ["Other"], "tracknumber": ["7"]})
        other.save()
        for name in ("chosen.jpg", SECOND):
            (old / name).write_bytes(_jpeg("newer", 600))

    if way == "full_rescan":
        _scan(library, [{**entry, "cover_path": None}
                        for folder in (new, old) for entry in _entries(library.roots[0], folder)])
    else:
        _catch_up(library, old, new)

    after = _album(library, new)
    assert after["track_id"] == before["track_id"]
    assert after["cover_path"] == str(new / "chosen.jpg")
    assert [cover["path"] for cover in after["metadata"]["selected_covers"]] == [
        str(new / "chosen.jpg"), str(new / SECOND)]
    if old_place == "another album":
        others = _song_row(library, str(old / "07 Other.flac"))
        assert others["album_key"] != after["album_key"]
        assert others["metadata"].get("cover_selection_origin") != "user"
