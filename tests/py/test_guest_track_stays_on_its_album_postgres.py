"""A track by a guest artist inside an album's folder stays a track of that album (real Postgres).

A score album's second disc folder holds one song credited to a guest singer, whose album artist tag is the singer.
Its album title, edition, year, disc and track numbers are the album's, and its track number fills the disc's gap.
The full build already keeps it on the album: an album is the folder's files of one album title and edition, and
the album artist of files that disagree is the album's classified owner. A watcher pass that reads that file alone
must reach the same album, not make a one-track album under the singer.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

FOLDER = "Composer One/2013 - Plain Score (Special Edition)"


def _score(fixture):
    entries = []

    def add(disc, number, title, album_artist):
        entry = fixture.entry(f"{FOLDER}/disc {disc}/{number:02d}. {title}.flac")
        entry.update(album="Plain Score", album_artist=album_artist, artist=album_artist, title=title,
                     track_number=number, disc_number=disc, edition="Special Edition", year=2013)
        entries.append(entry)
        return entry

    for number in (1, 2, 3):
        add(1, number, f"Opening Cue {number}", "Composer One")
    for number in (1, 2, 4):
        add(2, number, f"Closing Cue {number}", "Composer One")
    guest = add(2, 3, "Guest Song (Guest Singer)", "Guest Singer")
    return entries, guest


def _albums(fixture):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            "select albums.album_key, count(tracks.id) as tracks from library.local_albums albums"
            " join library.local_tracks tracks on tracks.library_id = albums.library_id and tracks.album_id = albums.id"
            " group by albums.album_key order by albums.album_key").fetchall()
    return {row["album_key"]: row["tracks"] for row in rows}


def test_live_a_full_scan_keeps_the_guest_track_on_its_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries, _guest = _score(fixture)
    fixture.seed(*entries)
    assert _albums(fixture) == {"composer one::plain score::special edition": 7}


def test_live_a_watcher_pass_over_the_guest_track_alone_keeps_it_on_its_album(watcher_repair_inventory):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    entries, guest = _score(fixture)
    fixture.seed(*entries)

    tags = {entry["path"]: entry for entry in entries}
    Path(guest["path"]).write_bytes(b"media fixture, saved again")
    TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {**tags[str(path)], "mtime": Path(path).stat().st_mtime,
                                      "size": Path(path).stat().st_size},
        wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(root_id="repair-main", paths=(Path(guest["path"]),), deleted_paths=(),
                                deleted_subtrees=(), moves=()))

    assert _albums(fixture) == {"composer one::plain score::special edition": 7}, (
        "the guest's song is no album of its own")


def _score_with_collection_copy(fixture):
    """The score plus a track tagged "VA" on disc 1, and the guest's song again, same tags, in a Custom
    Collection folder: two files now share the guest's album identity, one of them outside the album folder."""
    entries, guest = _score(fixture)
    entries[1].update(album_artist="VA")
    copy = fixture.entry("Loose/Road Mix/03. Guest Song (Guest Singer).flac")
    copy.update({key: guest[key] for key in ("album", "album_artist", "artist", "title", "track_number",
                                             "disc_number", "edition", "year")},
                exception_type="Custom Collection")
    return [*entries, copy], copy


def _album_of(fixture, path):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return connection.execute(
            "select tracks.album_id from library.local_track_files files"
            " join library.local_tracks tracks on tracks.id = files.track_id where files.private_path = %s",
            (path,)).fetchone()["album_id"]


def test_live_a_same_tag_copy_in_a_custom_collection_leaves_the_guest_track_on_its_album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entries, copy = _score_with_collection_copy(fixture)
    fixture.seed(*entries)

    assert _albums(fixture) == {"composer one::plain score::special edition": 7}, (
        "the guest's song and the VA-tagged song both stay on the album; the copy makes no album")
    assert _album_of(fixture, copy["path"]) is None, "the collection copy stays a loose collection track"


def test_live_a_same_tag_copy_added_to_a_custom_collection_later_leaves_the_guest_track_on_its_album(
        watcher_repair_inventory):
    """The copy arrives after the album was built: the watcher pass reads it alone, and its album identity
    reaches the guest's song in the album folder."""
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    entries, copy = _score_with_collection_copy(fixture)
    fixture.seed(*entries[:-1])
    assert _albums(fixture) == {"composer one::plain score::special edition": 7}

    TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {**copy, "mtime": Path(path).stat().st_mtime, "size": Path(path).stat().st_size},
        wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(root_id="repair-main", paths=(Path(copy["path"]),), deleted_paths=(),
                                deleted_subtrees=(), moves=()))

    assert _albums(fixture) == {"composer one::plain score::special edition": 7}, (
        "the copy's watcher pass leaves the guest's song on the album")
    assert _album_of(fixture, copy["path"]) is None, "the collection copy stays a loose collection track"
