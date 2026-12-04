from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image


def test_integrity_repair_never_selects_managed_preview(tmp_path):
    from music_app.services.album_local_cover_integrity import apply_scoped_local_cover

    album_root = tmp_path / "Artist" / "Real Album"
    random_root = tmp_path / "Random songs"
    track_path = album_root / "CD1" / "1.mp3"
    unrelated = random_root / "cover.png"
    managed_preview = (
        track_path.parent
        / ".album-haven"
        / "cover_variants"
        / "aa"
        / "aabb.png"
    )
    track_path.parent.mkdir(parents=True)
    random_root.mkdir()
    managed_preview.parent.mkdir(parents=True)
    Image.new("RGB", (200, 200), "blue").save(unrelated)
    Image.new("RGB", (1600, 1600), "red").save(managed_preview)
    rejected = str(random_root / "copied-song.mp3")
    track = SimpleNamespace(
        path=track_path,
        cover_path=unrelated,
        local_cover_width=200,
        local_cover_height=200,
    )
    album = SimpleNamespace(
        tracks=[track],
        cover_path=unrelated,
        local_cover_width=200,
        local_cover_height=200,
        cover_selection_origin="automatic",
        cover_selection_provenance=None,
        remote_cover_url=None,
        cover_revision="old-revision",
    )
    cache = {
        str(track_path): {"cover_path": str(unrelated)},
        rejected: {"cover_path": str(unrelated)},
    }

    apply_scoped_local_cover(album, cache, {rejected})

    assert album.cover_path is None
    assert track.cover_path is None


def test_the_inherited_cover_check_reads_rejected_files_by_key_never_the_whole_cache(tmp_path):
    # Measured 2026-12-02: walking the whole file cache for each album was albums x files, four minutes of every
    # 160k-file album build when covers sit outside their album folders.
    from music_app.services.album_local_cover_integrity import apply_scoped_local_cover

    class KeyedOnly(dict):
        def __iter__(self):
            raise AssertionError("walked the whole file cache")

        items = keys = values = __iter__

    shared = tmp_path / "covers" / "shared.png"
    shared.parent.mkdir()
    Image.new("RGB", (200, 200), "blue").save(shared)
    track = SimpleNamespace(path=tmp_path / "Artist" / "Album" / "01.mp3", cover_path=shared,
                            local_cover_width=200, local_cover_height=200)
    track.path.parent.mkdir(parents=True)
    album = SimpleNamespace(tracks=[track], cover_path=shared, local_cover_width=200, local_cover_height=200,
                            cover_selection_origin="automatic", cover_selection_provenance=None,
                            remote_cover_url=None, cover_revision="kept")
    unrelated = str(tmp_path / "Other" / "02.mp3")
    cache = KeyedOnly({str(track.path): {"cover_path": str(shared)}, unrelated: {"cover_path": str(shared)}})

    apply_scoped_local_cover(album, cache, {unrelated, str(tmp_path / "gone.mp3")})

    assert album.cover_path == shared and album.cover_revision == "kept", "not inherited: the cover stays"


@pytest.mark.parametrize("explicit", [False, True])
def test_contaminated_inherited_cover_is_repaired_but_explicit_user_choice_is_preserved(tmp_path, explicit):
    from music_app.services.album_local_cover_integrity import apply_scoped_local_cover

    album_root = tmp_path / "Artist" / "Real Album"
    random_root = tmp_path / "Random songs"
    (album_root / "CD1").mkdir(parents=True)
    random_root.mkdir()
    good = album_root / "cover.png"
    unrelated = random_root / "cover.png"
    Image.new("RGB", (1600, 1600), "red").save(good)
    Image.new("RGB", (200, 200), "blue").save(unrelated)
    legitimate = str(album_root / "CD1" / "1.mp3")
    rejected = str(random_root / "copied-song.mp3")
    tracks = [SimpleNamespace(path=Path(legitimate), cover_path=unrelated,
        local_cover_width=200, local_cover_height=200)]
    album = SimpleNamespace(tracks=tracks, cover_path=unrelated, local_cover_width=200,
        local_cover_height=200, cover_selection_origin="user", cover_revision="old-revision",
        cover_selection_provenance="explicit" if explicit else None, remote_cover_url=None)
    cache = {legitimate: {"album": "Real Album", "album_artist": "Artist", "cover_path": str(unrelated)},
        rejected: {"album": "Real Album", "album_artist": "Artist", "cover_path": str(unrelated)}}
    apply_scoped_local_cover(album, cache, {rejected})
    if explicit:
        assert Path(album.cover_path) == unrelated
        assert not hasattr(album, "cover_selection_repair_previous")
    else:
        assert Path(album.cover_path) == good
        assert album.local_cover_width == 1600
        assert album.local_cover_height == 1600
        assert all(Path(track.cover_path) == good for track in album.tracks)
        assert album.cover_selection_repair_previous["cover_path"] == str(unrelated)


@pytest.mark.parametrize("unreadable", ["album_root", "disc_folder"])
def test_contaminated_cover_is_left_unchanged_when_an_album_folder_cannot_be_listed(tmp_path, monkeypatch, unreadable):
    """A dropped drive or share proves nothing about an album's cover: when
    any folder the repair must list cannot be read, the album and its
    tracks keep their cover exactly as it is."""
    from music_app.services.album_local_cover_integrity import apply_scoped_local_cover

    album_root = tmp_path / "Artist" / "Real Album"
    random_root = tmp_path / "Random songs"
    (album_root / "CD1").mkdir(parents=True)
    random_root.mkdir()
    Image.new("RGB", (1600, 1600), "red").save(album_root / "cover.png")
    unrelated = random_root / "cover.png"
    Image.new("RGB", (200, 200), "blue").save(unrelated)
    unreadable_folder = album_root if unreadable == "album_root" else album_root / "CD1"
    real_iterdir = Path.iterdir

    def iterdir(self):
        if self == unreadable_folder:
            raise OSError("The network path was not found")
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    legitimate = str(album_root / "CD1" / "1.mp3")
    rejected = str(random_root / "copied-song.mp3")
    track = SimpleNamespace(path=Path(legitimate), cover_path=unrelated, cover_revision="old-revision",
        local_cover_width=200, local_cover_height=200)
    album = SimpleNamespace(tracks=[track], cover_path=unrelated, local_cover_width=200,
        local_cover_height=200, cover_selection_origin="automatic", cover_revision="old-revision",
        cover_selection_provenance=None, remote_cover_url=None)
    cache = {legitimate: {"album": "Real Album", "album_artist": "Artist", "cover_path": str(unrelated)},
        rejected: {"album": "Real Album", "album_artist": "Artist", "cover_path": str(unrelated)}}

    apply_scoped_local_cover(album, cache, {rejected})

    assert (album.cover_path, album.cover_revision, album.cover_selection_origin) == (unrelated, "old-revision", "automatic")
    assert (album.local_cover_width, album.local_cover_height) == (200, 200)
    assert not hasattr(album, "cover_selection_repair_previous")
    assert (track.cover_path, track.cover_revision, track.local_cover_width) == (unrelated, "old-revision", 200)


@pytest.mark.parametrize("origin", ["automatic", "user"])
@pytest.mark.parametrize("selected", ["local", "unknown", "missing"])
def test_uncontaminated_album_rebuild_does_not_inspect_cover_files(tmp_path, monkeypatch, origin, selected):
    from music_app.services import album_local_cover_integrity as integrity

    root = tmp_path / "Artist" / "Album"
    track_path = root / "track.flac"
    cover = {"local": root / "cover.jpg", "unknown": tmp_path / "legacy.jpg", "missing": None}[selected]
    album = SimpleNamespace(tracks=[SimpleNamespace(path=track_path)], cover_path=cover,
        cover_selection_origin=origin, cover_selection_provenance=None, remote_cover_url=None)
    unrelated = str(tmp_path / "Rejected" / "track.flac")
    cache = {str(track_path): {"cover_path": str(cover or "")},
        unrelated: {"cover_path": str(tmp_path / "Rejected" / "cover.jpg")}}

    def unexpected_io(*args, **kwargs):
        pytest.fail("Uncontaminated inventory rebuild must not inspect cover files")

    monkeypatch.setattr(Path, "iterdir", unexpected_io)
    monkeypatch.setattr(integrity, "image_dimensions", unexpected_io)
    integrity.apply_scoped_local_cover(album, cache, {unrelated})
    assert album.cover_path == cover
    assert not hasattr(album, "cover_selection_repair_previous")


@pytest.mark.parametrize("origin", [None, "automatic"])
def test_ambiguous_loose_folder_drops_non_user_local_cover(tmp_path, origin):
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    folder = tmp_path / "Loose tracks"
    cover = folder / "AlbumArt_{GUID}_Large.jpg"
    first = folder / "first.mp3"
    second = folder / "second.mp3"
    cache = {
        str(first): {
            "path": str(first), "album": "First Album", "album_artist": "First Artist",
            "cover_path": str(cover), "cover_revision": "wrong", "cover_selection_origin": origin,
            "local_cover_width": 200, "local_cover_height": 200,
        },
        str(second): {
            "path": str(second), "album": "Second Album", "album_artist": "Second Artist",
            "cover_path": str(cover), "cover_revision": "wrong", "cover_selection_origin": origin,
            "local_cover_width": 200, "local_cover_height": 200,
        },
    }

    changed = clear_ambiguous_folder_covers(cache)

    assert set(changed) == set(cache)
    assert all(entry["cover_path"] is None for entry in cache.values())
    assert all(entry["cover_selection_origin"] is None for entry in cache.values())


@pytest.mark.parametrize("authority", [("user", None), (None, "explicit")])
def test_ambiguous_loose_folder_preserves_user_local_cover(tmp_path, authority):
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    folder = tmp_path / "Loose tracks"
    cover = folder / "cover.jpg"
    first = folder / "first.mp3"
    second = folder / "second.mp3"
    origin, provenance = authority
    cache = {
        str(first): {
            "path": str(first), "album": "First Album", "album_artist": "First Artist",
            "cover_path": str(cover), "cover_selection_origin": origin,
            "cover_selection_provenance": provenance,
        },
        str(second): {
            "path": str(second), "album": "Second Album", "album_artist": "Second Artist",
            "cover_path": str(cover), "cover_selection_origin": origin,
            "cover_selection_provenance": provenance,
        },
    }

    assert clear_ambiguous_folder_covers(cache) == {}
    assert all(entry["cover_path"] == str(cover) for entry in cache.values())


def test_ambiguous_loose_folder_preserves_structurally_inherited_cover(tmp_path):
    from music_app.services.album_local_cover_integrity import (
        clear_ambiguous_folder_covers,
    )

    folder = tmp_path / "Split album"
    cover = folder / "cover.jpg"
    first = folder / "first.mp3"
    second = folder / "second.mp3"
    cache = {
        str(first): {
            "path": str(first),
            "album": "Original Album",
            "cover_path": str(cover),
            "cover_inherited_from_structural_edit": True,
        },
        str(second): {
            "path": str(second),
            "album": "Split Album",
            "cover_path": str(cover),
            "cover_inherited_from_structural_edit": True,
        },
    }

    assert clear_ambiguous_folder_covers(cache) == {}
    assert all(entry["cover_path"] == str(cover) for entry in cache.values())


def test_in_folder_split_keeps_the_folder_cover_on_the_album_left_behind(tmp_path):
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    folder = tmp_path / "Split album"
    cover = folder / "cover.jpg"
    left_behind, moved, stray = folder / "03.mp3", folder / "01.mp3", folder / "04.mp3"
    cache = {
        str(left_behind): {"path": str(left_behind), "album": "Original Album", "cover_path": str(cover)},
        str(moved): {
            "path": str(moved), "album": "Split Album", "cover_path": str(cover),
            "cover_inherited_from_structural_edit": True,
        },
        str(stray): {"path": str(stray), "album": "Third Album", "cover_path": str(folder / "other.jpg")},
    }

    changed = clear_ambiguous_folder_covers(cache)

    assert set(changed) == {str(stray)}
    assert cache[str(left_behind)]["cover_path"] == str(cover)
    assert cache[str(moved)]["cover_path"] == str(cover)


def test_same_album_folder_keeps_art_across_track_artist_and_year_variation(tmp_path):
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    folder = tmp_path / "Compilation"
    cover = folder / "front.jpg"
    cache = {
        str(folder / "first.mp3"): {
            "album": "Shared Album", "album_artist": "Various Artists", "year": 2000,
            "cover_path": str(cover),
        },
        str(folder / "second.mp3"): {
            "album": "Shared Album", "album_artist": "Guest Artist", "year": None,
            "cover_path": str(cover),
        },
    }

    assert clear_ambiguous_folder_covers(cache) == {}


def test_shared_inferred_cover_is_cleared_only_from_foreign_release(tmp_path):
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    owner_track = tmp_path / "Owner" / "Album" / "song.mp3"
    foreign_track = tmp_path / "Other" / "Album" / "song.mp3"
    shared_cover = owner_track.parent / "cover.jpg"
    cache = {
        str(owner_track): {
            "path": str(owner_track),
            "album": "Album",
            "cover_path": str(shared_cover),
            "cover_revision": "shared",
        },
        str(foreign_track): {
            "path": str(foreign_track),
            "album": "Other Album",
            "cover_path": str(shared_cover),
            "cover_revision": "shared",
            "cover_selection_origin": "automatic",
            "local_cover_width": 800,
            "local_cover_height": 800,
        }
    }

    changed = clear_ambiguous_folder_covers(cache)

    assert str(owner_track) not in changed
    assert changed[str(foreign_track)]["cover_path"] is None
    assert cache[str(owner_track)]["cover_path"] == str(shared_cover)


def test_shared_legacy_cover_without_provenance_is_not_inferred_as_automatic(tmp_path):
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    owner_track = tmp_path / "Owner" / "Album" / "song.mp3"
    foreign_track = tmp_path / "Other" / "Album" / "song.mp3"
    shared_cover = owner_track.parent / "cover.jpg"
    cache = {
        str(owner_track): {
            "path": str(owner_track),
            "album": "Album",
            "cover_path": str(shared_cover),
        },
        str(foreign_track): {
            "path": str(foreign_track),
            "album": "Other Album",
            "cover_path": str(shared_cover),
        },
    }

    assert clear_ambiguous_folder_covers(cache) == {}
    assert cache[str(foreign_track)]["cover_path"] == str(shared_cover)


def test_single_legacy_foreign_cover_without_provenance_is_preserved(tmp_path):
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    track = tmp_path / "Artist" / "Album" / "song.mp3"
    legacy_cover = tmp_path / "Legacy choices" / "cover.jpg"
    cache = {str(track): {"path": str(track), "album": "Album", "cover_path": str(legacy_cover)}}

    assert clear_ambiguous_folder_covers(cache) == {}
    assert cache[str(track)]["cover_path"] == str(legacy_cover)


def test_album_build_contract_repairs_only_contaminated_albums_at_production_track_count(tmp_path, monkeypatch):
    from music_app.services import covers
    from music_app.services.library import build_albums_from_file_cache
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    tracks_per_album = 160
    album_root = tmp_path / "Artist" / "Real Album"
    random_root = tmp_path / "Random songs"
    (album_root / "CD1").mkdir(parents=True)
    random_root.mkdir()
    good = album_root / "cover.png"
    unrelated = random_root / "cover.png"
    Image.new("RGB", (1600, 1600), "red").save(good)
    Image.new("RGB", (200, 200), "blue").save(unrelated)
    # The stray copy duplicates one of the real album's two tracks.
    contaminated = {
        str(path): {
            "path": str(path), "title": title, "album": "Real Album", "album_artist": "Artist",
            "cover_path": str(unrelated), "cover_selection_origin": "automatic",
        }
        for path, title in (
            (album_root / "CD1" / "1.mp3", "One"),
            (album_root / "CD1" / "2.mp3", "Two"),
            (random_root / "copied-song.mp3", "One"),
        )
    }

    def run(album_count: int) -> OperationCounts:
        file_cache = dict(contaminated)
        for album_index in range(album_count):
            folder = tmp_path / "library" / f"Artist {album_index:04d}" / "Album"
            for track_index in range(tracks_per_album):
                track_path = str(folder / f"{track_index:03d}.mp3")
                file_cache[track_path] = {
                    "path": track_path,
                    "album": f"Album {album_index}",
                    "album_artist": f"Artist {album_index}",
                    "title": f"Track {track_index}",
                    "track_number": track_index + 1,
                    "cover_path": str(folder / "cover.jpg"),
                }
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(covers,)):
            albums = build_albums_from_file_cache(file_cache)
        (repaired,) = [album for album in albums if album.name == "Real Album" and Path(album.cover_path or "").is_relative_to(album_root)]
        assert Path(repaired.cover_path) == good
        assert len(albums) >= album_count + 1
        return counts

    # A helper check, not a registry contract: the workers that build albums
    # are proved by their own contracts.
    small, production = run(20), run(1_000)
    for counts in (small, production):
        assert counts.filesystem_enumerations <= 2 and counts.open_calls == 0
        assert counts.stat_calls <= 8 and counts.media_parses <= 1
    assert small.stat_calls == production.stat_calls
    assert small.filesystem_enumerations == production.filesystem_enumerations


def _strict_folder(folder, first_cover, second_cover, *, first=None, second=None):
    """Two complete albums alone in one folder: a multi-album folder by the strict rule."""
    cache = {}
    for album, cover, extra in (("First Album", first_cover, first), ("Second Album", second_cover, second)):
        for number in (1, 2):
            track = folder / f"{album[:5]}-{number:02d}.mp3"
            cache[str(track)] = {
                "path": str(track), "album": album, "album_artist": "Artist", "artist": "Artist",
                "track_number": number, "disc_number": 1, "cover_path": str(cover), "cover_revision": "rev",
                "cover_selection_origin": "automatic", **(extra or {}),
            }
    return cache


def test_a_multi_album_folder_keeps_its_one_image_on_every_album(tmp_path):
    """Owner (11-22, strict rule 11-24): both albums of a real multi-album folder show the folder's one image
    until a different cover is picked for one."""
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    cover = tmp_path / "Shared" / "cover.jpg"
    cache = _strict_folder(cover.parent, cover, cover)

    assert clear_ambiguous_folder_covers(cache) == {}
    assert {entry["cover_path"] for entry in cache.values()} == {str(cover)}


def test_a_multi_album_folder_with_different_images_still_loses_them(tmp_path):
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    folder = tmp_path / "Shared"
    cache = _strict_folder(folder, folder / "cover.jpg", folder / "other.jpg")

    assert set(clear_ambiguous_folder_covers(cache)) == set(cache)


def test_a_user_pick_on_one_album_keeps_the_other_on_the_folder_image(tmp_path):
    from music_app.services.album_local_cover_integrity import clear_ambiguous_folder_covers

    folder = tmp_path / "Shared"
    cache = _strict_folder(folder, folder / "picked.jpg", folder / "cover.jpg", first={"cover_selection_origin": "user"})

    assert clear_ambiguous_folder_covers(cache) == {}
    assert {entry["cover_path"] for entry in cache.values()} == {str(folder / "picked.jpg"), str(folder / "cover.jpg")}
