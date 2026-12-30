"""An album with covers selected in Cover Look Up is renamed outside the app: every other change still arrives.

Both publications, on real isolated PostgreSQL: a full scan, and a watcher pass that read several files. The
covers are saved as Cover Look Up saves them. The album without a selection shows that the changes are sound.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_missing_album_reachability_postgres import _scan
from tests.py.test_moved_album_cover_path_postgres import _reconcile
from tests.py.test_shared_folder_cover_choice_postgres import _jpeg


def _album_of(fixture, path):
    """The album row of the song at ``path``; None when the library does not know the song."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            """select albums.id, albums.title, albums.metadata from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               join library.local_albums albums on albums.id = tracks.album_id
               where files.private_path = %s""", (str(path),)).fetchone()


def _title(fixture, song):
    album = _album_of(fixture, song["path"])
    return album and album["title"]


def _select_covers(fixture, songs, count):
    """The first ``count`` pictures of the album's folder, saved in Cover Look Up."""
    if not count:
        return
    folder = Path(songs[0]["path"]).parent
    pictures = [folder / "front.jpg", folder / "back.jpg"][:count]
    for number, picture in enumerate(pictures):
        picture.write_bytes(_jpeg(picture.stem, 600 + 100 * number))
    adapter = PostgresScanCacheAdapter(
        {**fixture.config, "IMAGE_EXTENSIONS": {".jpg"},
         "_library_root_paths_snapshot": (Path(fixture.roots[0]["path"]),)}, connect=isolatedPostgres._connect)
    album = _album_of(fixture, songs[0]["path"])
    adapter.persist_ordered_cover_selection(
        track_paths={song["path"] for song in songs}, album_root=folder, expected_album_id=album["id"],
        expected_revision=0, mutation_id=str(uuid4()),
        references=[{"kind": "local", "path": str(picture)} for picture in pictures])
    saved = _album_of(fixture, songs[0]["path"])["metadata"]["selected_covers"]
    assert [cover["path"] for cover in saved] == [str(picture) for picture in pictures], "the covers are saved first"


def _retagged(song, **tags):
    """The song as another program leaves it: other tags, and a file of another size."""
    path = Path(song["path"])
    path.write_bytes(path.read_bytes() + b" tagged elsewhere")
    return {**song, **tags, "mtime": path.stat().st_mtime, "size": path.stat().st_size}


def _publish(fixture, publication, changed, everything):
    """One publication of ``changed``; returns what refused it."""
    try:
        if publication == "full_scan":
            _scan(fixture, everything)
        else:
            read = {entry["path"]: entry for entry in changed}
            _reconcile(fixture, SimpleNamespace(
                root_id="repair-main", paths=tuple(Path(path) for path in read), deleted_paths=(),
                deleted_subtrees=(), moves=()), lambda path: dict(read[str(path)]))
    except Exception as error:  # reported beside what did and did not arrive
        return f"{type(error).__name__}: {error}"
    return None


@pytest.mark.parametrize("covers", [0, 1, 2])
@pytest.mark.parametrize("tags", [{"album": "Lantern Fields"},
                                  {"album_artist": "Marrow Coast", "artist": "Marrow Coast"}], ids=["title", "artist"])
@pytest.mark.parametrize("publication", ["full_scan", "watcher"])
def test_live_other_changes_arrive_when_an_album_with_selected_covers_is_renamed(
        watcher_repair_inventory, publication, tags, covers):  # noqa: F811
    fixture = watcher_repair_inventory
    chosen = [{**fixture.entry(f"Owner/Quiet Harbour/0{number}.flac", album="Quiet Harbour"), "track_number": number}
              for number in (1, 2)]
    other = fixture.entry("Owner/Salt Road/01.flac", album="Salt Road")
    fixture.seed(*chosen, other)
    _select_covers(fixture, chosen, covers)

    renamed = [_retagged(song, **tags) for song in chosen]
    other = _retagged(other, album="Salt Road Revisited")
    added = fixture.entry("Owner/Paper Lamps/01.flac", album="Paper Lamps")
    refused = _publish(fixture, publication, [*renamed, other, added], [*renamed, other, added])
    arrived = {"refused": refused, "retitled album": _title(fixture, other), "new album": _title(fixture, added)}

    later = fixture.entry("Owner/Winter Ferry/01.flac", album="Winter Ferry")
    refused = _publish(fixture, publication, [later], [*renamed, other, added, later])
    arrived |= {"refused later": refused, "album added later": _title(fixture, later)}

    assert arrived == {
        "refused": None, "retitled album": "Salt Road Revisited", "new album": "Paper Lamps",
        "refused later": None, "album added later": "Winter Ferry"}
