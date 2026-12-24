"""An artist edit stores the track artist and album credits a complete build of the same library stores.

A joint credit ("Owner feat. Guest") is split into the track's artist and the album's guest credit by one rule,
whichever path wrote the rows: the blank-Album edit whose siblings keep the inferred album, the restore of a loose
track to a named album, and the artist edit of a track on a named album. A later edit that replaces or drops the
guest leaves no credit behind that the complete build would not write.
"""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_album_owner_publication_postgres import ready, republish_loaded_snapshot
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

_OWNER = "Lamp Owner"
_GUESTS = {"added": (f"{_OWNER} feat. Wick Guest",),
           "replaced": (f"{_OWNER} feat. Wick Guest", f"{_OWNER} feat. Ember Guest"),
           "removed": (f"{_OWNER} feat. Wick Guest", _OWNER)}


def _stored(fixture, path):
    """The edited track's album, its owner and the track's artist, and that album's credits."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        track = connection.execute("""
            select tracks.album_id, albums.title, owner.name as owner, artist.name as artist
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library.local_artists artist on artist.id = tracks.artist_id
            left join library.local_albums albums on albums.id = tracks.album_id
            left join library.local_artists owner on owner.id = albums.artist_id
            where files.private_path = %s
        """, (path,)).fetchone()
        assert track is not None and track["album_id"] is not None, track
        credits = connection.execute("""
            select artist.name, credit.featured_kind
            from library.local_album_featured_artists credit
            join library.local_artists artist on artist.id = credit.artist_id
            where credit.album_id = %s
        """, (track["album_id"],)).fetchall()
    return (track["title"], track["owner"], track["artist"],
            {(row["name"], row["featured_kind"]) for row in credits})


def _entries(fixture, folder, album, count):
    entries = []
    for number in range(1, count + 1):
        entry = fixture.entry(f"{_OWNER}/{folder}/{number:02d}.flac", artist=_OWNER, album=album)
        entry.update(album_artist=_OWNER, track_number=number, title=f"Light {number}")
        entries.append(entry)
    return entries


def _edit(fixture, previous, updated):
    changed = {field for field in ("album", "artist", "album_artist") if previous.get(field) != updated.get(field)}
    return fixture.adapter.persist_structural_tag_edit(
        changed_paths={previous["path"]}, previous_file_entries={previous["path"]: previous},
        updated_file_entries={previous["path"]: updated}, changed_field_names=changed,
        rebuild_relation_projection=True)


def _seeded(fixture, edit):
    if edit == "blank_album_kept":
        # Its siblings keep the blank track in "Shared Light".
        entries = _entries(fixture, "Shared Light", "Shared Light", 3)
        return entries, entries[-1], ""
    if edit == "loose_track_restored":
        entries = _entries(fixture, "Loose", "", 1)
        return entries, entries[0], "Restored Light"
    entries = _entries(fixture, "Named Light", "Named Light", 3)
    return entries, entries[-1], "Named Light"


@pytest.mark.parametrize("guest", sorted(_GUESTS))
@pytest.mark.parametrize("edit", ["blank_album_kept", "loose_track_restored", "named_album"])
def test_live_joint_artist_edit_stores_the_complete_builds_credits(watcher_repair_inventory, edit, guest):
    fixture = watcher_repair_inventory
    entries, selected, album = _seeded(fixture, edit)
    fixture.seed(*entries)
    ready(fixture)

    previous = selected
    for artist in _GUESTS[guest]:
        updated = {**previous, "album": album, "artist": artist}
        result = _edit(fixture, previous, updated)
        if edit == "blank_album_kept" and previous is selected:
            # The edit that blanks the Album: its siblings keep the track.
            assert result["retained_album_membership"] is True, result
        previous = updated
    ready(fixture)
    edited = _stored(fixture, selected["path"])

    republish_loaded_snapshot(fixture)
    complete = _stored(fixture, selected["path"])
    # The complete build does split the joint credit: the comparison is about the split, not two empty sets.
    expected_guest = {"added": "Wick Guest", "replaced": "Ember Guest", "removed": None}[guest]
    guests = {name for name, kind in complete[3] if kind == "featured_track_artist"}
    assert guests == ({expected_guest} if expected_guest else set()), complete
    assert edited == complete


@pytest.mark.xfail(strict=True, raises=AssertionError, reason=(
    "main's own fault: an edit stores the split artists list a scan never stores, so the next complete build "
    "sees a shared album without an owner (cure: an edit stores the same file entry as a scan)"))
def test_live_blank_album_edit_that_also_changes_the_album_artist_saves_and_credits_both_artists(
        watcher_repair_inventory):
    """Membership inference ignores the album artist, so the track stays in "Shared Light" while the build sees
    its tracks as two albums. The save succeeds (the file is already written): the track is credited to its
    split artist and the album gains both guests, and no credit of the stored album is removed."""
    fixture = watcher_repair_inventory
    entries, selected, _album = _seeded(fixture, "blank_album_kept")
    fixture.seed(*entries)
    ready(fixture)
    *_kept, credits_before = _stored(fixture, selected["path"])
    updated = {**selected, "album": "", "artist": "Ember Guest feat. Wick Guest", "album_artist": "Ember Guest"}
    result = _edit(fixture, selected, updated)
    assert result["retained_album_membership"] is True, result
    ready(fixture)
    title, _owner, artist, credits = _stored(fixture, selected["path"])
    assert (title, artist) == ("Shared Light", "Ember Guest")
    assert credits_before <= credits, (credits_before, credits)
    assert {("Wick Guest", "featured_track_artist")} <= credits, credits

    # The next complete build of that folder stores what it stores without any edit (the case below): this is
    # what a complete build stores today, not a judgement of it.
    republish_loaded_snapshot(fixture)
    title, owner, artist, credits = _stored(fixture, selected["path"])
    assert (owner, artist) == (_OWNER, "Ember Guest feat. Wick Guest"), (title, owner, artist)
    assert ("Ember Guest feat. Wick Guest", "featured_track_artist") in credits, credits
    shared = _stored(fixture, entries[0]["path"])
    assert shared[0] == "Shared Light" and not any(name == "Wick Guest" for name, _kind in shared[3]), shared


def test_live_named_album_track_moved_by_a_joint_artist_edit_stores_both_albums_as_a_complete_build(
        watcher_repair_inventory):
    """Album and artist changed together: the track leaves "Named Light" for "Moved Light" under a joint credit.
    Both albums' owner, the track's artist and both albums' credits are what a complete build stores."""
    fixture = watcher_repair_inventory
    entries, selected, _album = _seeded(fixture, "named_album")
    fixture.seed(*entries)
    ready(fixture)
    _edit(fixture, selected, {**selected, "album": "Moved Light", "artist": f"{_OWNER} feat. Wick Guest"})
    ready(fixture)
    edited = (_stored(fixture, selected["path"]), _stored(fixture, entries[0]["path"]))

    republish_loaded_snapshot(fixture)
    complete = (_stored(fixture, selected["path"]), _stored(fixture, entries[0]["path"]))
    assert complete[0][:3] == ("Moved Light", _OWNER, _OWNER), complete
    assert edited == complete


def test_live_joint_artist_edit_of_several_tracks_in_one_save_stores_the_complete_builds_credits(
        watcher_repair_inventory):
    """Two tracks of "Named Light" given different guests in one save: each track's artist and the album's
    credits are what a complete build stores."""
    fixture = watcher_repair_inventory
    entries, _selected, _album = _seeded(fixture, "named_album")
    fixture.seed(*entries)
    ready(fixture)
    previous = {entry["path"]: entry for entry in entries[1:]}
    updated = {entries[1]["path"]: {**entries[1], "artist": f"{_OWNER} feat. Wick Guest"},
               entries[2]["path"]: {**entries[2], "artist": f"{_OWNER} feat. Ember Guest"}}
    fixture.adapter.persist_structural_tag_edit(
        changed_paths=set(previous), previous_file_entries=previous, updated_file_entries=updated,
        changed_field_names={"artist"}, rebuild_relation_projection=True)
    ready(fixture)
    edited = [_stored(fixture, path) for path in sorted(updated)]

    republish_loaded_snapshot(fixture)
    complete = [_stored(fixture, path) for path in sorted(updated)]
    assert [stored[2] for stored in complete] == [_OWNER, _OWNER], complete
    assert {("Wick Guest", "featured_track_artist"), ("Ember Guest", "featured_track_artist")} <= complete[0][3]
    assert edited == complete


def test_live_complete_build_of_a_folder_with_two_album_artists_without_an_edit(watcher_repair_inventory):
    """The two-album case's library as a scan finds it, no edit: "Shared Light"'s folder holds the blanked track
    under its own album artist. What a complete build stores for it is the reference the edited case meets: today
    the folder's album keeps its owner and the joint credit stays whole, since its first part is not that owner."""
    fixture = watcher_repair_inventory
    entries, selected, _album = _seeded(fixture, "blank_album_kept")
    updated = {**selected, "album": "", "artist": "Ember Guest feat. Wick Guest", "album_artist": "Ember Guest"}
    fixture.seed(*(updated if entry is selected else entry for entry in entries))
    ready(fixture)
    republish_loaded_snapshot(fixture)
    built = _stored(fixture, selected["path"])
    shared = _stored(fixture, entries[0]["path"])
    assert built[:3] == ("Shared Light", _OWNER, "Ember Guest feat. Wick Guest"), ("blanked track", built, shared)
    assert built[3] == shared[3] == {("Ember Guest feat. Wick Guest", "featured_track_artist"), (_OWNER, "owner")}


def test_live_restore_that_changes_artist_and_album_artist_stores_the_complete_builds_owner_and_credits(
        watcher_repair_inventory):
    """A loose track restored to a named album under a new album artist: one built album, so its owner row and
    the album's synchronized credits are written under the stored key, and they agree with a complete build."""
    fixture = watcher_repair_inventory
    entries, selected, album = _seeded(fixture, "loose_track_restored")
    fixture.seed(*entries)
    ready(fixture)
    updated = {**selected, "album": album, "artist": "Ember Guest feat. Wick Guest", "album_artist": "Ember Guest"}
    _edit(fixture, selected, updated)
    ready(fixture)
    edited = _stored(fixture, selected["path"])

    republish_loaded_snapshot(fixture)
    complete = _stored(fixture, selected["path"])
    assert complete[1:3] == ("Ember Guest", "Ember Guest"), complete
    assert ("Wick Guest", "featured_track_artist") in complete[3], complete
    assert edited == complete
