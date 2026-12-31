"""A cover the user chose stays chosen: a disk that does not answer takes nothing away, and a cover that was
really gone returns with its file.

Real publications (a full scan's and the watcher's) into a throwaway database, generated images only. Every album
has a second picture beside its songs, so a scan always has another cover to offer.
"""
from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
import shutil
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401
from tests.py.test_moved_album_cover_path_postgres import (
    _albums, _assert_listed_as_missing_cover_art, _choose_as_an_ordered_save_recorded_it, _ready_problematic_files,
    _reconcile,
)
from tests.py.test_cover_delete_selection_postgres import _delete, _Logger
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


def _publish(fixture, song, publication, *, folder=None, others=()):
    """One publication after a change to the album's song, in ``folder`` when the album's folder was renamed.
    ``others`` are the root's other files, each read with its own tags."""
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
        lambda read: next((other for other in others if other["path"] == str(read)), entry),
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


def _choose_something_else(fixture, song, choice, cover, other, monkeypatch):
    """The user's next decision on an album whose chosen cover is absent, as the app stores each."""
    from music_app.routes.api_cover_helpers import persist_cover_selection_for_tracks

    album = _albums(fixture)["Chosen Album"]
    if choice == "delete":
        cover.write_bytes(CHOSEN)  # the file is back, but no publication has shown it yet
        case = SimpleNamespace(config=fixture.config, album=album, track=song)
        status, body = _delete(case, monkeypatch, cover, {"file_cache": {}, "albums": []})
        assert status == 200, body
        assert not cover.exists()
        return
    arguments = {
        "local": {"cover_path": other, "cover_revision": _sha(other.read_bytes()), "explicit_selection": True},
        "remote": {"cover_path": None, "remote_cover_url": "https://images.example/cover.jpg", "explicit_selection": True},
        "none": {"cover_path": None, "cover_selection_origin": None, "clear_selection": True},
    }[choice]
    persist_cover_selection_for_tracks({song["path"]}, config=fixture.config, logger=_Logger(), **arguments)


@publications
@pytest.mark.parametrize("choice", ["delete", "local", "remote", "none"])
def test_live_an_absent_cover_the_user_gave_up_never_comes_back(chosen, monkeypatch, publication, choice):
    fixture, song = chosen
    cover, other = Path(song["path"]).parent / "chosen.jpg", Path(song["path"]).parent / "cover.jpg"
    cover.write_bytes(CHOSEN)
    _choose(fixture, "older_choice", cover)
    cover.unlink()
    _publish(fixture, song, publication)
    _assert_absent(fixture)

    _choose_something_else(fixture, song, choice, cover, other, monkeypatch)
    assert "absent_cover" not in _albums(fixture)["Chosen Album"]["metadata"], "the old cover's place was kept"

    cover.write_bytes(CHOSEN)
    for _pass in range(2):
        _publish(fixture, song, publication)
        album = _albums(fixture)["Chosen Album"]
        assert album["cover_path"] == (None if choice == "remote" else str(other)), "the cover given up came back"
    if choice == "remote":
        assert album["metadata"]["remote_cover_url"] == "https://images.example/cover.jpg"


@publications
@pytest.mark.parametrize("primary", ["local", "remote", "none"])
def test_live_an_absent_ordered_cover_replaced_by_the_user_never_comes_back(chosen, publication, primary):
    from music_app.services.ordered_cover_selection import primary_projection
    from music_app.services.scan_cache_persistence import _jsonb, _persist_ordered_cover_selection_sql

    fixture, song = chosen
    cover, other = Path(song["path"]).parent / "chosen.jpg", Path(song["path"]).parent / "cover.jpg"
    cover.write_bytes(CHOSEN)
    _choose(fixture, "ordered_save", cover)
    cover.unlink()
    _publish(fixture, song, publication)
    _assert_absent(fixture)

    selection = {
        "local": [{"selection_id": str(uuid.uuid4()), "kind": "local", "path": str(other)}],
        "remote": [{"selection_id": str(uuid.uuid4()), "kind": "remote", "url": "https://images.example/cover.jpg"}],
        "none": [],
    }[primary]
    path, projection = primary_projection(
        selection, cover_revision=_sha(other.read_bytes()) if primary == "local" else None)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        saved = connection.execute(_persist_ordered_cover_selection_sql(), {
            "album_id": _albums(fixture)["Chosen Album"]["id"], "expected_revision": 1, "cover_path": path,
            "metadata": _jsonb({**projection, "selected_covers": selection, "selected_covers_revision": 2}),
        }).fetchone()
    assert saved is not None

    cover.write_bytes(CHOSEN)
    for _pass in range(2):
        _publish(fixture, song, publication)
        album = _albums(fixture)["Chosen Album"]
        assert album["cover_path"] == path, "the cover given up came back"
        assert album["metadata"]["selected_covers"] == selection


@selections
@publications
def test_live_an_absent_cover_that_turns_up_in_the_moved_albums_folder_is_shown(chosen, selection, publication):
    fixture, song = chosen
    folder = Path(song["path"]).parent
    cover = folder / "chosen.jpg"
    cover.write_bytes(CHOSEN)
    before = _choose(fixture, selection, cover)
    cover.unlink()
    _publish(fixture, song, publication)
    _assert_absent(fixture)

    moved = folder.with_name("Moved")
    shutil.move(folder, moved)
    (moved / cover.name).write_bytes(CHOSEN)
    _publish(fixture, song, publication, folder=moved)
    _assert_shown(fixture, selection, moved / cover.name, before=before)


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


@publications
def test_live_a_save_passes_while_the_disk_holds_a_picture(chosen, monkeypatch, publication):
    """The publication reads the moved cover on a drive that does not answer; the user saves another album's cover."""
    from music_app.routes.api_cover_helpers import persist_cover_selection_for_tracks

    fixture, song = chosen
    other = fixture.entry("Owner/Second/01.flac", album="Other Album")
    fixture.seed(song, other)
    folder = Path(song["path"]).parent
    cover, picked = folder / "chosen.jpg", Path(other["path"]).parent / "picked.jpg"
    cover.write_bytes(CHOSEN)
    picked.write_bytes(_jpeg("picked", EDGE))
    before = _choose(fixture, "older_choice", cover)
    renamed = folder.with_name("Renamed")
    shutil.move(folder, renamed)

    reading, answered, real_open, held = threading.Event(), threading.Event(), Path.open, renamed / cover.name

    def slow_open(path, *args, **options):
        if path == held and not answered.is_set():
            reading.set()
            assert answered.wait(60)
        return real_open(path, *args, **options)

    monkeypatch.setattr(Path, "open", slow_open)
    with ThreadPoolExecutor(2) as threads:
        try:
            published = threads.submit(_publish, fixture, song, publication, folder=renamed, others=[other])
            assert reading.wait(60), "the moved picture was never read"
            saved = threads.submit(
                persist_cover_selection_for_tracks, {other["path"]}, cover_path=picked,
                cover_revision=_sha(picked.read_bytes()), explicit_selection=True, config=fixture.config, logger=_Logger())
            saved.result(timeout=15)
            assert not published.done()
            assert _albums(fixture)["Other Album"]["cover_path"] == str(picked)
        finally:
            answered.set()
        published.result(timeout=60)
    _assert_shown(fixture, "older_choice", held, before=before)
    assert _albums(fixture)["Other Album"]["cover_path"] == str(picked), "the publication undid the save"


@selections
@publications
@pytest.mark.parametrize("replaced", ["before the last check", "after the last check"])
def test_live_a_file_changed_after_it_was_read_does_not_stay_the_cover(chosen, monkeypatch, selection, publication, replaced):
    """The moved picture is replaced by another between its proof and the publication's lock. Before the last check of
    its date and size it is not taken. After it, the next scan finds that it is not the file the choice followed."""
    from music_app.services import scan_cache_persistence
    from music_app.services.chosen_cover_files import ChosenCoverDisk

    fixture, song = chosen
    folder = Path(song["path"]).parent
    cover = folder / "chosen.jpg"
    cover.write_bytes(CHOSEN)
    before = _choose(fixture, selection, cover)
    renamed = folder.with_name("Renamed")
    shutil.move(folder, renamed)
    moved, song, done = renamed / cover.name, {**song, "path": str(renamed / "01.flac")}, []
    owner, name = ((ChosenCoverDisk, "ask_again") if replaced == "before the last check"
                   else (scan_cache_persistence, "_inventory_publication_advisory_lock_sql"))
    step = getattr(owner, name)

    def replace_first(*args, **options):
        if not done:
            moved.write_bytes(_jpeg("different", EDGE))
            done.append(True)
        return step(*args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(owner, name, replace_first)
        _publish(fixture, song, publication)
    assert done
    if replaced == "before the last check":
        _assert_shown(fixture, selection, cover, before=before)  # left as it was: not the other picture
    else:
        _assert_shown(fixture, selection, moved, before=before)
        _publish(fixture, song, publication)
        _assert_absent(fixture)
        assert "followed_cover" not in _albums(fixture)["Chosen Album"]["metadata"]

    moved.write_bytes(CHOSEN)
    _publish(fixture, song, publication)
    _assert_shown(fixture, selection, moved, before=before)
    assert _albums(fixture)["Chosen Album"]["metadata"]["followed_cover"]["path"] == str(moved)
    _publish(fixture, song, publication)
    _assert_shown(fixture, selection, moved, before=before)
    assert "followed_cover" not in _albums(fixture)["Chosen Album"]["metadata"], "the found file is compared for ever"

def _pass_over_a_root(fixture, song, read=None, *, folder=None, gone=True, catch_up=False):
    """A pass that reuses stored entries, over the first root or ``folder``; ``catch_up``: it publishes only what
    changed. Returns how often it asked for the chosen covers before its publication's lock."""
    asked, adapter = [], fixture.adapter
    folder = folder or Path(fixture.roots[0]["path"])
    prove = adapter._prove_covers_of_changed_files
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adapter, "_prove_covers_of_changed_files", lambda *args: asked.append(1) or prove(*args))
        _reconcile(
            fixture, SimpleNamespace(root_id="repair-main", paths=(folder,), deleted_paths=(),
                                     deleted_subtrees=(folder,) if gone else (), moves=()),
            read or (lambda path: _entry_of(song, path)), reuse_unchanged_entries=True,
            publish_only_changes=catch_up)
    return len(asked)


def _entry_of(song, path):
    path = Path(path)
    return {**song, "path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size}


def test_live_a_pass_over_albums_without_a_chosen_cover_asks_for_none(chosen):
    fixture, song = chosen
    assert _pass_over_a_root(fixture, song) == 0

    cover = Path(song["path"]).parent / "chosen.jpg"
    cover.write_bytes(CHOSEN)
    _choose(fixture, "older_choice", cover)
    assert _pass_over_a_root(fixture, song) == 1


passes = pytest.mark.parametrize("catch_up", [False, True], ids=["whole_folder", "catch_up"])


@selections
@passes
def test_live_a_pass_that_finds_only_the_old_folders_songs_stored_takes_the_cover_along(chosen, selection, catch_up):
    """None of the files on the disk is stored yet: the choice is known through the folder that is gone."""
    fixture, song = chosen
    folder = Path(song["path"]).parent
    cover = folder / "chosen.jpg"
    cover.write_bytes(CHOSEN)
    before = _choose(fixture, selection, cover)

    renamed = folder.with_name("Renamed")
    shutil.move(folder, renamed)
    assert _pass_over_a_root(fixture, song, catch_up=catch_up) == 1
    _assert_shown(fixture, selection, renamed / cover.name, before=before)


@selections
@passes
def test_live_a_song_that_comes_back_asks_for_the_chosen_cover_of_its_missing_file(
    chosen, tmp_path, selection, catch_up,
):
    fixture, song = chosen
    path = Path(song["path"])
    cover = path.parent / "chosen.jpg"
    cover.write_bytes(CHOSEN)
    before = _choose(fixture, selection, cover)

    elsewhere = tmp_path / "elsewhere.flac"
    shutil.move(path, elsewhere)
    assert _pass_over_a_root(fixture, song, catch_up=catch_up) == 1
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(
            "select scan_cache_stale from library.local_track_files where private_path = %s", (str(path),),
        ).fetchone()["scan_cache_stale"]

    shutil.move(elsewhere, path)
    assert _pass_over_a_root(fixture, song, catch_up=catch_up, gone=False) == 1
    _assert_shown(fixture, selection, cover, before=before)


@selections
def test_live_a_cover_chosen_after_a_catch_up_looked_for_covers_stays(chosen, monkeypatch, selection):
    """The choice falls between the look at the changed files' covers, which found none, and the publication's locks."""
    fixture, song = chosen
    folder, adapter = Path(song["path"]).parent, fixture.adapter
    renamed = folder.with_name("Renamed")
    shutil.move(folder, renamed)
    cover, look, found, chosen_in_between = renamed / "chosen.jpg", adapter._prove_covers_of_changed_files, [], []
    cover.write_bytes(CHOSEN)

    def then_choose(*args):
        found.append(look(*args))
        chosen_in_between.append(_choose(fixture, selection, cover))
        return found[0]

    monkeypatch.setattr(adapter, "_prove_covers_of_changed_files", then_choose)
    assert _pass_over_a_root(fixture, song, catch_up=True) == 1
    assert found == [{}]
    _assert_shown(fixture, selection, cover, before=chosen_in_between[0])


@selections
@pytest.mark.parametrize("still_there", [True, False])
def test_live_a_cover_chosen_after_the_passs_read_stays_and_the_next_pass_proves_it(chosen, selection, still_there):
    fixture, song = chosen
    path = Path(song["path"])
    path.write_bytes(path.read_bytes() + b" changed")
    cover, chosen_during_the_pass = path.parent / "chosen.jpg", []

    def read(read_path):
        cover.write_bytes(CHOSEN)
        chosen_during_the_pass.append(_choose(fixture, selection, cover))
        if not still_there:
            cover.unlink()
        return _entry_of(song, read_path)

    assert _pass_over_a_root(fixture, song, read) == 0
    [before] = chosen_during_the_pass
    _assert_shown(fixture, selection, cover, before=before)

    assert _pass_over_a_root(fixture, song) == 1
    if still_there:
        _assert_shown(fixture, selection, cover, before=before)
    else:
        _assert_absent(fixture)


@selections
def test_live_songs_that_arrive_in_an_album_leave_its_chosen_cover(chosen, selection):
    """The pass sees only the new folder: no stored file of it names the album, so its choice is not looked at."""
    fixture, song = chosen
    cover = Path(song["path"]).parent / "chosen.jpg"
    cover.write_bytes(CHOSEN)
    before = _choose(fixture, selection, cover)

    arriving = Path(song["path"]).parent.with_name("Arriving") / "02.flac"
    arriving.parent.mkdir()
    arriving.write_bytes(b"media fixture 2")
    second = {**song, "title": "02", "track_number": 2}
    assert _pass_over_a_root(fixture, second, folder=arriving.parent, gone=False) == 0
    _assert_shown(fixture, selection, cover, before=before)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute(
            "select count(*) as songs from library.local_tracks where album_id = %s", (before["id"],),
        ).fetchone()["songs"] == 2


def test_live_songs_changed_where_they_are_are_not_sorted_into_albums_to_prove_the_cover(chosen, monkeypatch):
    """A save of the album waits for this pass, so its proof builds albums only for a song from another folder."""
    fixture, song = chosen
    folder = Path(song["path"]).parent
    (folder / "chosen.jpg").write_bytes(CHOSEN)
    album = _choose(fixture, "older_choice", folder / "chosen.jpg")
    built, build = [], fixture.adapter._build_albums
    monkeypatch.setattr(fixture.adapter, "_build_albums", lambda *args: built.append(1) or build(*args))

    def prove(*songs):
        built.clear()
        proofs = fixture.adapter._prove_covers_of_changed_files({str(entry["path"]): entry for entry in songs}, {})
        assert [(key, proof.change) for key, proof in proofs.items()] == [(album["id"], None)]
        return len(built)

    beside = {**song, "path": str(folder / "02.flac"), "title": "02", "track_number": 2}
    assert prove({**song, "title": "Changed"}, beside) == 0
    elsewhere = {**beside, "path": str(folder.with_name("Arriving") / "02.flac")}
    assert prove(song, elsewhere) == 1


def test_live_a_song_retagged_into_the_album_where_it_lies_brings_its_folder(chosen):
    """Its folder is not new to the album it leaves, but it is to the one whose chosen cover is looked for there."""
    fixture, song = chosen
    other = {**fixture.entry("Owner/Other/02.flac", album="Other Album"), "track_number": 2}
    fixture.seed(song, other)
    cover = Path(song["path"]).parent / "chosen.jpg"
    cover.write_bytes(CHOSEN)
    album = _choose(fixture, "older_choice", cover)
    moved = shutil.move(cover, Path(other["path"]).with_name(cover.name))

    retagged = {**other, "album": song["album"]}
    proofs = fixture.adapter._prove_covers_of_changed_files({entry["path"]: entry for entry in (song, retagged)}, {})
    assert proofs[album["id"]].change["cover_path"] == str(moved)


_ORDERED = {"selected_covers_revision": 1,
            "selected_covers": [{"selection_id": "a", "kind": "local", "path": "N:/Generated/cover.jpg"}]}
_REMOTE = {"selection_id": "b", "kind": "remote", "url": "https://example.test/cover.jpg"}


@pytest.mark.parametrize(("metadata", "keeps"), [
    ({}, False),
    ({"cover_selection_origin": "automatic"}, False),
    ({"cover_selection_origin": "user"}, True),
    ({"cover_selection_origin": "user", "absent_cover": {"path": "N:/Generated/cover.jpg"}}, True),
    ({"cover_selection_origin": "user", "remote_cover_url": "https://example.test/cover.jpg"}, False),
    (_ORDERED, True),
    ({**_ORDERED, "selected_covers": []}, False),
    # Only the main cover counts: a chosen second artbox is not what a pass proves.
    ({**_ORDERED, "selected_covers": [_REMOTE, *_ORDERED["selected_covers"]]}, False),
], ids=["no_choice", "automatic", "chosen", "absent", "remote", "ordered", "ordered_none", "second_artbox_only"])
def test_live_the_read_of_a_passs_entries_finds_the_choices_the_proof_would_ask_for(
    watcher_repair_inventory, metadata, keeps,  # noqa: F811
):
    from music_app.services.scan_cache_persistence import _folder_ranges, _user_cover_batch

    fixture = watcher_repair_inventory
    album, other, missing = (
        fixture.entry(f"Owner/{name}/01.flac", album=name)["path"] for name in ("Chosen", "Other", "Missing"))
    fixture.seed(*(fixture.entry(f"Owner/{name}/01.flac", album=name) for name in ("Chosen", "Other", "Missing")))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """update library.local_albums set cover_path = %s, metadata = metadata || %s::jsonb
               where title in ('Chosen', 'Missing')""",
            (None if "absent_cover" in metadata else "N:/Generated/cover.jpg", json.dumps(metadata)))
        connection.execute(
            """update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true')
               where private_path = %s""", (missing,))
    unknown, root = str(Path(other).with_name("02.flac")), fixture.roots[0]["path"]

    def folder(path):
        return str(Path(path).parent)

    for paths, gone_paths, gone_folders, expected in (
        ((), (), (), False),
        ((unknown,), (), (), False),
        ((other,), (), (), False),
        ((album,), (), (), keeps),
        ((missing,), (), (), keeps),  # its file is back, its stored row still says missing
        ((unknown,), (album,), (), keeps),  # moved out of the album
        ((unknown,), (other,), (), False),
        ((unknown,), (), (folder(album),), keeps),
        ((other,), (), (folder(missing),), keeps),
        ((unknown,), (), (folder(other),), False),
        ((album, other, missing), (), (root,), keeps),
        ((other,), (), (root,), keeps),
    ):
        entries, found = fixture.adapter.load_folder_entries(
            set(paths), gone_paths=gone_paths, gone_folders=gone_folders)
        ranges = _folder_ranges(("", gone) for gone in gone_folders)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            asked = _user_cover_batch(connection, 0, by_files=True, params={
                "touched_paths": [*paths, *gone_paths],
                "lower_bounds": ranges["lower_bounds"], "upper_bounds": ranges["upper_bounds"]})
        assert (found, bool(asked)) == (expected, expected), (paths, gone_paths, gone_folders)
        assert entries == fixture.adapter.load_file_entries(set(paths))
