from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.models.library import Album, Track
from music_app.services.library import (
    _apply_album_display_metadata_if_present,
    _apply_album_note_seams,
    _album_payload_signature_core,
    _apply_gallery_summary_opinion_payloads,
    _build_album_opinion_payloads,
    _normalize_album_preview_payload,
    _album_payload_signature,
    _album_payload_track_signature,
    _album_preview_payload_signature,
    _build_album_base_payload,
    _build_album_preview_gallery_list_block,
    _build_album_detail_gallery_list_block,
    _album_move_availability,
    _build_album_detail_track_payloads,
    _finalize_album_payload_for_viewer,
    album_detail_to_dict,
    album_preview_to_dict,
    album_to_dict,
    build_albums_from_file_cache,
    filter_album_top_items_for_viewer,
    get_album_duplicate_sources,
    strip_private_album_preference_overlays,
)
from music_app.services.relations import build_relation_views
from tests.py.runtime_testing import configure_test_app_paths


@pytest.fixture
def explicit_config(tmp_path, monkeypatch):
    paths = configure_test_app_paths(tmp_path, monkeypatch)
    return {
        "DATA_DIR": paths["data_dir"],
        "MUSIC_DIR": paths["music_dir"],
        "COVER_CACHE_PATH": paths["cover_cache_path"],
        "TESTING": True,
    }


def test_library_tests_do_not_depend_on_flask_runtime_helpers():
    source = Path(__file__).read_text(encoding="utf-8")
    forbidden_terms = [
        "tests.py." "flask_fixtures",
        "from " "flask",
        "import " "flask",
        "app_" "context(",
        "app." "app_" "context(",
        "app." "config",
        "app." "logger",
        "app." "library_state",
        "cli" "ent as ",
    ]

    assert not [term for term in forbidden_terms if term in source]


def test_split_album_artist_members_requires_explicitly_spaced_slash():
    from music_app.services.library import split_album_artist_members

    assert split_album_artist_members("25/17") == []
    assert split_album_artist_members("AC/DC") == []
    assert split_album_artist_members("MONO / A.A. Williams") == [
        "MONO",
        "A.A. Williams",
    ]


def test_unspaced_slash_band_name_never_collapses_into_its_prefix_artist():
    # ID-001: 'To/Die/For' is one band; it must not become the artist 'To'.
    from music_app.services.library import _canonicalize_artist_names, build_albums_from_file_cache

    assert _canonicalize_artist_names(["To/Die/For", "To"])[0] == ["To/Die/For", "To"]
    assert _canonicalize_artist_names(["Owner / Guest", "Owner"])[0] == ["Owner"]
    entries = {}
    for index, artist in enumerate(("To/Die/For", "To/Die/For", "To")):
        path = f"C:/Music/To Die For/1999 - All Eternity/0{index + 1}.mp3"
        entries[path] = _entry(path=path, title=f"Track {index}", artist=artist,
                               album_artist="To/Die/For", album="All Eternity", track_number=index + 1)
    (album,) = build_albums_from_file_cache(entries)
    assert album.album_artist == "To/Die/For"
    assert album.artists == ["To/Die/For"]


def _entry(*, path: str, title: str, artist: str, album_artist: str, album: str, track_number: int) -> dict[str, object]:
    return {
        "path": path,
        "title": title,
        "artist": artist,
        "album_artist": album_artist,
        "album": album,
        "year": 2013,
        "track_number": track_number,
        "disc_number": 1,
        "disc_number_raw": "1",
        "edition": "",
        "album_rating": 0,
        "duration_seconds": 180,
        "cover_path": None,
    }


def test_mixed_random_folder_duplicate_does_not_join_real_album_or_replace_its_cover(tmp_path):
    proper_cover = str(tmp_path / "Artist" / "Real Album" / "cover.jpg")
    random_cover = str(tmp_path / "Random songs" / "cover.jpg")
    entries = {}
    proper_paths = []
    for disc in (1, 2):
        for number in (1, 2):
            track_path = str(tmp_path / "Artist" / "Real Album" / f"CD{disc}" / f"{number}.mp3")
            proper_paths.append(track_path)
            entries[track_path] = {
                **_entry(path=track_path, title=f"Disc {disc} Song {number}", artist="Artist",
                         album_artist="Artist", album="Real Album", track_number=number),
                "disc_number": disc, "disc_number_raw": str(disc),
                "cover_path": proper_cover, "local_cover_width": 1600, "local_cover_height": 1600,
            }
    loose_duplicate = str(tmp_path / "Random songs" / "copied-song.mp3")
    entries[loose_duplicate] = {
        **_entry(path=loose_duplicate, title="Disc 1 Song 1", artist="Artist", album_artist="Artist",
                 album="Real Album", track_number=1),
        "cover_path": random_cover, "local_cover_width": 200, "local_cover_height": 200,
    }
    unrelated = str(tmp_path / "Random songs" / "unrelated.mp3")
    entries[unrelated] = _entry(path=unrelated, title="Other song", artist="Other Artist",
                              album_artist="Other Artist", album="Other Album", track_number=9)
    albums = build_albums_from_file_cache(entries)
    album = next(album for album in albums if album.name == "Real Album")
    assert {str(track.path) for track in album.tracks} == set(proper_paths)
    assert str(album.cover_path) == proper_cover
    assert {track.disc_number for track in album.tracks} == {1, 2}
    unrelated_album = next(album for album in albums if album.name == "Other Album")
    assert [str(track.path) for track in unrelated_album.tracks] == [unrelated]
    assert unrelated_album.cover_path is None


def test_disc_total_and_title_survive_album_projection(tmp_path):
    path = str(tmp_path / "Artist" / "Album" / "CD2" / "01 Bonus.mp3")
    entries = {
        path: {
            **_entry(
                path=path,
                title="Bonus Track",
                artist="Artist",
                album_artist="Artist",
                album="Album",
                track_number=1,
            ),
            "disc_number": 2,
            "disc_number_raw": "2/2",
            "total_discs": 2,
            "disc_subtitle": "Bonus",
        }
    }

    album = build_albums_from_file_cache(entries)[0]
    track = album.tracks[0]
    payload_track = album_to_dict(album)["tracks"][0]

    assert track.total_discs == 2
    assert track.disc_subtitle == "Bonus"
    assert payload_track["total_discs"] == 2
    assert payload_track["disc_subtitle"] == "Bonus"


def test_album_type_survives_album_rebuild_and_serialization(tmp_path):
    track_path = str(tmp_path / "Artist" / "Single" / "01 Song.mp3")
    entry = {
        **_entry(
            path=track_path,
            title="Song",
            artist="Artist",
            album_artist="Artist",
            album="Single",
            track_number=1,
        ),
        "album_type": "Single",
    }

    album = build_albums_from_file_cache({track_path: entry})[0]

    assert album.release_type == "Single"
    assert album.tracks[0].album_type == "Single"
    assert album_to_dict(album)["release_type"] == "Single"


def test_partial_orphan_album_source_is_excluded_but_complete_copies_and_editions_remain(tmp_path):
    entries = {}
    expected_primary = set()
    for folder, edition, numbers in (
        ("Original", "", (1, 2, 3)), ("Complete copy", "", (1, 2, 3)),
        ("Orphan", "", (1,)), ("Deluxe", "Deluxe", (1, 2, 3, 4)),
    ):
        for number in numbers:
            path = str(tmp_path / "Artist" / folder / f"{number}.mp3")
            entries[path] = {**_entry(path=path, title=f"Song {number}", artist="Artist",
                album_artist="Artist", album="Real Album", track_number=number), "edition": edition}
            if folder in {"Original", "Complete copy"}:
                expected_primary.add(path)
    singleton_path = str(tmp_path / "Solo" / "One Song" / "1.mp3")
    entries[singleton_path] = _entry(path=singleton_path, title="Single song", artist="Solo",
        album_artist="Solo", album="One Song", track_number=1)
    albums = build_albums_from_file_cache(entries)
    primary = next(album for album in albums if album.name == "Real Album" and not album.edition)
    assert {str(track.path) for track in primary.tracks} == expected_primary
    assert len(next(album for album in albums if album.edition == "Deluxe").tracks) == 4
    assert len(next(album for album in albums if album.name == "One Song").tracks) == 1


def test_album_payload_cache_changes_when_unchanged_cover_becomes_explicit():
    from music_app.services.library import album_to_dict

    album = Album(key="artist::album", name="Album", album_artist="Artist")
    original = album_to_dict(album)
    assert original["cover_selection_origin"] is None
    album.cover_selection_origin = "user"
    album.cover_selection_provenance = "explicit"
    updated = album_to_dict(album)
    assert updated["cover_selection_origin"] == "user"
    assert updated["cover_selection_provenance"] == "explicit"


def test_build_albums_reclassifies_stale_local_membership_marker(tmp_path):
    entries = {}
    for number in (1, 2):
        path = str(tmp_path / "Artist" / "Correct Album" / f"{number}.mp3")
        entries[path] = {
            **_entry(path=path, title=f"Song {number}", artist="Artist", album_artist="Artist",
                     album="Correct Album", track_number=number),
            "local_album_membership_problem": "Mixed album metadata in one folder",
        }

    albums = build_albums_from_file_cache(entries)

    assert len(albums) == 1
    assert {str(track.path) for track in albums[0].tracks} == set(entries)


def test_track_level_variation_does_not_create_album_or_edition_buckets(tmp_path):
    album_folder = tmp_path / "Artist" / "Album"
    entries = {}
    for index, (track_number, artist, title) in enumerate(
        [
            ("1", "Artist", "1. Opening"),
            ("2/5", "Guest One", "002 Middle"),
            ("03", "Artist feat. Guest Two", "17 - Interlude"),
            ("4/5", "Guest Three", "Track Four"),
            ("5/5", "Artist", "0005 Finale"),
        ],
        start=1,
    ):
        path = str(album_folder / f"{index:02}.mp3")
        entries[path] = {
            **_entry(
                path=path,
                title=title,
                artist=artist,
                album_artist="Artist",
                album="Album",
                track_number=index,
            ),
            "track_number": track_number,
            "cover_path": str(album_folder / f"track-{index}.jpg"),
        }

    albums = build_albums_from_file_cache(entries)

    assert len(albums) == 1
    assert albums[0].edition is None
    assert {str(track.path) for track in albums[0].tracks} == set(entries)


def test_build_albums_from_file_cache_keeps_dominant_artist_for_one_off_guest_album():
    album_artist = "Howard Shore / Billy Boyd"
    album_name = "The Hobbit: The Desolation of Smaug"
    file_cache = {
        "track-1": _entry(
            path="C:/Music/Howard Shore/The Hobbit/01.mp3",
            title="Track 1",
            artist="Howard Shore",
            album_artist=album_artist,
            album=album_name,
            track_number=1,
        ),
        "track-2": _entry(
            path="C:/Music/Howard Shore/The Hobbit/02.mp3",
            title="Track 2",
            artist="Howard Shore",
            album_artist=album_artist,
            album=album_name,
            track_number=2,
        ),
        "track-3": _entry(
            path="C:/Music/Howard Shore/The Hobbit/03.mp3",
            title="Track 3",
            artist="Howard Shore",
            album_artist=album_artist,
            album=album_name,
            track_number=3,
        ),
        "track-4": _entry(
            path="C:/Music/Howard Shore/The Hobbit/04.mp3",
            title="Track 4",
            artist="Billy Boyd",
            album_artist=album_artist,
            album=album_name,
            track_number=4,
        ),
    }

    albums = build_albums_from_file_cache(file_cache)

    assert len(albums) == 1
    album = albums[0]
    assert album.album_artist == "Howard Shore"
    assert album.artists == ["Howard Shore"]
    assert album.is_compilation is False
    assert [track.artist for track in album.tracks] == [
        "Howard Shore",
        "Howard Shore",
        "Howard Shore",
        "Billy Boyd",
    ]


def test_build_albums_from_file_cache_preserves_persisted_non_compilation_family_members():
    album_name = "Non-Compilation Cross-Credits"
    album_artist = "Control Signal Lead"
    member_artists = ("Control Signal Lead", "Control Signal Partner")
    file_cache = {
        f"track-{track_number}": {
            **_entry(
                path=(
                    "C:/Music/Control Family/Non-Compilation Cross-Credits/"
                    f"Disc {track_number}/0{track_number}.mp3"
                ),
                title=f"Control Signal {track_number}",
                artist=member_artist,
                album_artist=album_artist,
                album=album_name,
                track_number=track_number,
            ),
            "is_compilation": False,
        }
        for track_number, member_artist in enumerate(member_artists, start=1)
    }

    albums = build_albums_from_file_cache(file_cache)

    assert len(albums) == 1
    album = albums[0]
    assert album.is_compilation is False
    assert album.album_artist == " / ".join(member_artists)
    assert album.artists == list(member_artists)
    persisted_relation_views = build_relation_views(
        albums,
        {"MUSIC_DIR": Path("C:/Music")},
    )
    assert persisted_relation_views["folder_related"] == {
        "Control Signal Lead": {"Control Signal Partner"},
        "Control Signal Partner": {"Control Signal Lead"},
    }
    assert persisted_relation_views["alias_to_canonical"][
        "Control Signal Lead / Control Signal Partner"
    ] == "Control Signal Lead"

    inferred_albums = build_albums_from_file_cache(
        {
            cache_key: {
                field: value
                for field, value in entry.items()
                if field != "is_compilation"
            }
            for cache_key, entry in file_cache.items()
        }
    )
    assert inferred_albums[0].is_compilation is True
    inferred_relation_views = build_relation_views(
        inferred_albums,
        {"MUSIC_DIR": Path("C:/Music")},
    )
    assert inferred_relation_views["folder_related"] == {}


def test_build_albums_from_file_cache_infers_split_from_two_track_artists():
    album_name = "Watcher Joint Credit Release"
    member_artists = ("Jordsjø", "Breidablik")
    file_cache = {
        f"track-{track_number}": _entry(
            path=f"C:/Music/Shared/{album_name}/{track_number:02}.mp3",
            title=f"Track {track_number}",
            artist=member_artist,
            album_artist="Various Artists",
            album=album_name,
            track_number=track_number,
        )
        for track_number, member_artist in enumerate(member_artists, start=1)
    }

    albums = build_albums_from_file_cache(file_cache)

    assert len(albums) == 1
    assert albums[0].is_compilation is True
    assert albums[0].album_artist == "Jordsjø / Breidablik"
    assert albums[0].artists == list(member_artists)


@pytest.mark.parametrize("album_artist", ["Various Artists", "First Artist / Absent Artist"])
def test_explicit_split_keeps_both_main_artists_with_unequal_track_counts(album_artist):
    file_cache = {
        f"track-{index}": {
            **_entry(
                path=f"C:/Music/Split/{index:02}.mp3", title=f"Track {index}",
                artist=artist, album_artist=album_artist, album="Explicit Split",
                track_number=index,
            ),
            "album_type": "Split",
        }
        for index, artist in enumerate(["First Artist"] * 5 + ["Second Artist"], 1)
    }
    album = build_albums_from_file_cache(file_cache)[0]
    assert album.artists == ["First Artist", "Second Artist"]
    assert album.album_artist == "First Artist / Second Artist"
    assert [track.artist for track in album.tracks] == ["First Artist"] * 5 + ["Second Artist"]


def test_build_albums_from_file_cache_deduplicates_repeated_composite_album_artist_names():
    repeated_album_artist = (
        "Frank Churchill / Leigh Harline / Larry Morey / "
        "Frank Churchill / Larry Morey"
    )
    expected_album_artist = "Frank Churchill / Leigh Harline / Larry Morey"
    file_cache = {
        f"track-{track_number}": _entry(
            path=f"C:/Music/Snow White And The Seven Dwarfs/{track_number:02}.mp3",
            title=f"Track {track_number}",
            artist=repeated_album_artist,
            album_artist=repeated_album_artist,
            album="Snow White And The Seven Dwarfs",
            track_number=track_number,
        )
        for track_number in range(1, 4)
    }

    albums = build_albums_from_file_cache(file_cache)

    assert len(albums) == 1
    album = albums[0]
    assert album.album_artist == expected_album_artist
    assert album.artists == ["Frank Churchill", "Leigh Harline", "Larry Morey"]
    assert album.album_artist.count("Frank Churchill") == 1
    assert album.album_artist.count("Larry Morey") == 1
    assert album.key == (
        "frank churchill / leigh harline / larry morey / "
        "frank churchill / larry morey::snow white and the seven dwarfs"
    )


def test_build_albums_deduplicates_overlapping_clean_track_album_artist_values():
    full_credit = "Frank Churchill / Leigh Harline / Larry Morey"
    shorter_credit = "Frank Churchill / Larry Morey"
    file_cache = {
        f"track-{track_number}": _entry(
            path=f"C:/Music/Snow White And The Seven Dwarfs/{track_number:02}.mp3",
            title=f"Track {track_number}",
            artist=track_artist,
            album_artist=track_artist,
            album="Snow White And The Seven Dwarfs",
            track_number=track_number,
        )
        for track_number, track_artist in enumerate(
            [full_credit, shorter_credit, full_credit, shorter_credit],
            start=1,
        )
    }

    albums = build_albums_from_file_cache(file_cache)

    assert len(albums) == 1
    album = albums[0]
    assert album.album_artist == full_credit
    assert album.artists == [full_credit, shorter_credit]
    assert album.key == (
        "frank churchill / leigh harline / larry morey::"
        "snow white and the seven dwarfs"
    )


@pytest.mark.parametrize(
    "album_artist",
    [
        "Tyler, The Creator",
        "Earth, Wind & Fire",
    ],
)
def test_build_albums_from_file_cache_preserves_punctuation_in_single_artist_names(album_artist):
    file_cache = {
        f"track-{track_number}": _entry(
            path=f"C:/Music/{album_artist}/Album/{track_number:02}.mp3",
            title=f"Track {track_number}",
            artist=album_artist,
            album_artist=album_artist,
            album="Album",
            track_number=track_number,
        )
        for track_number in range(1, 4)
    }

    albums = build_albums_from_file_cache(file_cache)

    assert len(albums) == 1
    album = albums[0]
    assert album.album_artist == album_artist
    assert album.artists == [album_artist]
    assert album.key == f"{album_artist.casefold()}::album"


def test_build_albums_from_file_cache_treats_cyrillic_and_as_collaboration_marker():
    album_name = "Collaboration Album"
    file_cache = {
        "track-1": _entry(
            path="C:/Music/Kipelov/Collaboration Album/01.mp3",
            title="Track 1",
            artist="Кипелов",
            album_artist="Кипелов",
            album=album_name,
            track_number=1,
        ),
        "track-2": _entry(
            path="C:/Music/Kipelov/Collaboration Album/02.mp3",
            title="Track 2",
            artist="Кипелов и Маврин",
            album_artist="Кипелов",
            album=album_name,
            track_number=2,
        ),
    }

    albums = build_albums_from_file_cache(file_cache)

    assert len(albums) == 1
    album = albums[0]
    assert album.album_artist == "Кипелов"
    assert album.artists == ["Кипелов"]
    assert album.is_compilation is False


def test_collaboration_remainder_prefixes_has_single_cyrillic_assignment():
    source = Path("music_app/services/library.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assignments = [
        node
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name)
            and target.id == "_COLLAB_REMAINDER_PREFIXES"
            for target in node.targets
        )
    ]

    assert len(assignments) == 1
    value = ast.literal_eval(assignments[0].value)
    assert "и" in value
    assert "Рё" not in value


def test_album_serializers_expose_album_display_metadata_seam():
    album = SimpleNamespace(
        key="mono-1",
        name="Hymn to the Immortal Wind",
        album_artist="Mono",
        artists=["Mono"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2009,
        edition="",
        album_rating=9,
        total_duration_seconds=305,
        release_date="2009-03-14",
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        tracks=[],
        album_display_metadata={
            "display_country": {
                "name": "Japan",
                "code": "jp",
                "source_kind": "artist",
            },
            "generalized_genre": {
                "name": "Post-Rock",
                "slug": "post-rock",
                "source_kind": "release_group",
            },
            "exact_genres": [
                {
                    "name": "Post-Rock",
                    "slug": "post-rock",
                    "source_kind": "release_group",
                },
                {
                    "name": "Ambient",
                    "slug": "ambient",
                    "source_kind": "artist",
                },
            ],
            "source_provenance": {
                "provider": "musicbrainz",
                "provider_record_kind": "release_group",
                "provider_record_id": "rg-1",
                "generalized_genre_algorithm_version": "v1",
            },
            "freshness_state": "fresh",
        },
        album_note={},
        visible_album_notes=[],
    )

    preview_payload = album_preview_to_dict(album)
    detail_payload = album_to_dict(album)

    expected_metadata = {
        "display_country": {
            "name": "Japan",
            "code": "JP",
            "source_kind": "artist",
        },
        "generalized_genre": {
            "name": "Post-Rock",
            "slug": "post-rock",
            "source_kind": "release_group",
        },
        "exact_genres": [
            {
                "name": "Post-Rock",
                "slug": "post-rock",
                "source_kind": "release_group",
            },
            {
                "name": "Ambient",
                "slug": "ambient",
                "source_kind": "artist",
            },
        ],
        "source_provenance": {
            "provider": "musicbrainz",
            "provider_record_kind": "release_group",
            "provider_record_id": "rg-1",
            "generalized_genre_algorithm_version": "v1",
        },
        "freshness_state": "fresh",
    }

    assert preview_payload["album_display_metadata"] == expected_metadata
    assert detail_payload["album_display_metadata"] == expected_metadata


def test_album_to_dict_routes_album_display_metadata_through_shared_helper(monkeypatch):
    album = SimpleNamespace(
        key="mono-1",
        name="Hymn to the Immortal Wind",
        album_artist="Mono",
        artists=["Mono"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2009,
        edition="",
        album_rating=9,
        total_duration_seconds=305,
        release_date="2009-03-14",
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        tracks=[],
        album_note={},
        visible_album_notes=[],
    )
    seen_albums = []

    def fake_apply_album_display_metadata_if_present(payload, target_album):
        seen_albums.append(target_album)
        payload = dict(payload)
        payload["album_display_metadata"] = {"source": "shared-helper"}
        return payload

    monkeypatch.setattr(
        "music_app.services.library._apply_album_display_metadata_if_present",
        fake_apply_album_display_metadata_if_present,
    )

    payload = album_to_dict(album)

    assert seen_albums == [album]
    assert payload["album_display_metadata"] == {"source": "shared-helper"}


def test_strip_private_album_preference_overlays_removes_track_payload_private_fields():
    payload = {
        "album_ref": "album-1",
        "album_note": {
            "album_ref": "album-1",
            "note_ref": "note-1",
            "is_present": True,
            "visibility": "private",
            "body": "Private listener note",
            "updated_at": "2026-06-01T00:00:00Z",
            "revision_count": 2,
            "reply_summary": {"reply_count": 4, "latest_reply_at": "2026-06-02T00:00:00Z"},
            "allowed_actions": {
                "can_create": True,
                "can_edit": True,
                "can_delete": True,
                "can_share": True,
                "can_view_history": True,
                "can_reply": True,
            },
        },
        "visible_album_notes": [
            {
                "note_ref": "note-2",
                "album_ref": "album-1",
                "body_preview": "Shared preview",
                "reply_summary": {"reply_count": 1},
                "allowed_actions": {"can_reply": True},
            },
        ],
        "tracks": [
            {
                "title": "Private Track",
                "track_preference_overlay": {"rating": 5},
                "playback_state_overlay": {"can_play": True},
                "track_scrobble_count": 12,
            },
        ],
        "track_rows": [],
        "duplicate_sources": [
            {
                "label": "1",
                "tracks": [
                    {
                        "title": "Duplicate Track",
                        "track_preference_overlay": {"love_tier": "obsessed"},
                        "playback_state_overlay": {"queue_index": 1},
                        "track_scrobble_count": 8,
                    },
                ],
            },
        ],
    }

    sanitized = strip_private_album_preference_overlays(payload)

    assert "album_note" not in sanitized
    assert "visible_album_notes" not in sanitized
    assert sanitized["tracks"][0]["track_preference_overlay"] is None
    assert sanitized["tracks"][0]["playback_state_overlay"] is None
    assert sanitized["tracks"][0]["track_scrobble_count"] is None
    duplicate_track = sanitized["duplicate_sources"][0]["tracks"][0]
    assert duplicate_track["track_preference_overlay"] is None
    assert duplicate_track["playback_state_overlay"] is None
    assert duplicate_track["track_scrobble_count"] is None


def test_album_to_dict_cache_signature_tracks_album_note_changes():
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2001,
        release_date="2001-01-01",
        edition="",
        album_rating=8,
        total_duration_seconds=0,
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        tracks=[],
        album_note={
            "note_ref": "note-1",
            "body": "First note",
            "is_present": True,
        },
        visible_album_notes=[],
    )

    first_payload = album_to_dict(album)
    album.album_note = {
        "note_ref": "note-1",
        "body": "Revised note",
        "is_present": True,
    }
    second_payload = album_to_dict(album)

    assert first_payload["album_note"]["body"] == "First note"
    assert second_payload["album_note"]["body"] == "Revised note"


def test_album_serialization_cache_tracks_cover_revision_at_unchanged_path():
    album = Album(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        cover_path=Path("Artist One/Album One/cover.jpg"),
        cover_revision="old-cover-bytes",
    )

    first_preview = album_preview_to_dict(album)
    first_detail = album_to_dict(album)
    album.cover_revision = "new-cover-bytes"
    second_preview = album_preview_to_dict(album)
    second_detail = album_to_dict(album)

    assert first_preview["cover_revision"] == "old-cover-bytes"
    assert first_detail["cover_revision"] == "old-cover-bytes"
    assert second_preview["cover_revision"] == "new-cover-bytes"
    assert second_detail["cover_revision"] == "new-cover-bytes"


def test_album_detail_cache_tracks_nested_track_cover_revision_at_unchanged_path():
    track = Track(
        path=Path("Artist One/Album One/01 - Track One.mp3"),
        title="Track One",
        cover_path=Path("Artist One/Album One/cover.jpg"),
        cover_revision="old-track-cover-bytes",
    )
    album = Album(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        tracks=[track],
        cover_path=Path("Artist One/Album One/cover.jpg"),
        cover_revision="unchanged-album-cover-bytes",
    )

    first_detail = album_to_dict(album)
    track.cover_revision = "new-track-cover-bytes"
    second_detail = album_to_dict(album)

    assert first_detail["cover_revision"] == "unchanged-album-cover-bytes"
    assert first_detail["tracks"][0]["cover_revision"] == "old-track-cover-bytes"
    assert second_detail["cover_revision"] == "unchanged-album-cover-bytes"
    assert second_detail["tracks"][0]["cover_revision"] == "new-track-cover-bytes"


def test_album_detail_cache_tracks_nested_track_genre_changes():
    track = Track(
        path=Path("Artist One/Album One/01 - Track One.mp3"),
        title="Track One",
        genre="Progressive Rock",
    )
    album = Album(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        tracks=[track],
    )

    first_detail = album_to_dict(album)
    track.genre = "Art Rock"
    second_detail = album_to_dict(album)

    assert first_detail["tracks"][0]["genre"] == "Progressive Rock"
    assert second_detail["tracks"][0]["genre"] == "Art Rock"


def test_album_detail_track_payload_preserves_editable_genre():
    track = Track(
        path=Path("Artist One/Album One/01 - Track One.mp3"),
        title="Track One",
        genre="Progressive Rock",
    )
    album = Album(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        tracks=[track],
    )

    detail = album_to_dict(album)

    assert detail["tracks"][0]["genre"] == "Progressive Rock"


def test_cue_track_payload_uses_opaque_segment_reference_without_a_path():
    from music_app.services.library import _track_to_dict

    track = Track(
        path=None, title="Virtual track", duration_seconds=2,
        cue_segment_ref="cue:logical", source_kind="external",
    )

    payload = _track_to_dict(track)
    assert payload["path"] is None
    assert payload["cue_segment_ref"] == "cue:logical"
    assert payload["source_kind"] == "external"


def test_album_preview_to_dict_cache_signature_tracks_visible_album_notes_changes():
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2001,
        release_date="2001-01-01",
        edition="",
        album_rating=8,
        total_duration_seconds=0,
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        tracks=[],
        album_note={
            "note_ref": "note-1",
            "body": "First note",
            "is_present": True,
        },
        visible_album_notes=[
            {
                "note_ref": "note-2",
                "body_preview": "First shared note",
            },
        ],
    )

    first_payload = album_preview_to_dict(album)
    album.visible_album_notes = [
        {
            "note_ref": "note-2",
            "body_preview": "Updated shared note",
        },
    ]
    second_payload = album_preview_to_dict(album)

    assert first_payload["visible_album_notes"][0]["body_preview"] == "First shared note"
    assert second_payload["visible_album_notes"][0]["body_preview"] == "Updated shared note"


def test_album_preview_payload_signature_tracks_visible_album_notes_changes():
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2001,
        release_date="2001-01-01",
        edition="",
        album_rating=8,
        total_duration_seconds=0,
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        crowd_opinion=None,
        friends_opinion=None,
        album_popularity=None,
        tracks=[],
    )

    first_signature = _album_preview_payload_signature(
        album,
        viewer_opinion_preferences={"show_rated": True},
        include_album_note_seams=True,
        album_note_payload={"note_ref": "note-1", "body": "First note"},
        visible_album_notes_payload=[{"note_ref": "note-2", "body_preview": "First shared note"}],
    )
    second_signature = _album_preview_payload_signature(
        album,
        viewer_opinion_preferences={"show_rated": True},
        include_album_note_seams=True,
        album_note_payload={"note_ref": "note-1", "body": "First note"},
        visible_album_notes_payload=[{"note_ref": "note-2", "body_preview": "Updated shared note"}],
    )

    assert first_signature != second_signature


def test_album_payload_signature_core_tracks_shared_album_fields():
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label="Cover Source",
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2001,
        release_date="2001-01-01",
        edition="",
        album_rating=8,
        total_duration_seconds=0,
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        album_display_metadata={"primary_text": "Original"},
        crowd_opinion=None,
        friends_opinion=None,
        album_popularity=None,
    )

    first_signature = _album_payload_signature_core(
        album,
        viewer_opinion_preferences={"show_popularity": False, "show_rated": True},
    )
    second_signature = _album_payload_signature_core(
        album,
        viewer_opinion_preferences={"show_rated": True, "show_popularity": False},
    )

    assert first_signature == second_signature

    album.remote_cover_source_label = "Updated Source"

    third_signature = _album_payload_signature_core(
        album,
        viewer_opinion_preferences={"show_rated": True, "show_popularity": False},
    )

    assert first_signature != third_signature


def test_album_payload_signature_tracks_visible_album_notes_changes():
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2001,
        release_date="2001-01-01",
        edition="",
        album_rating=8,
        total_duration_seconds=0,
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        crowd_opinion=None,
        friends_opinion=None,
        album_popularity=None,
        tracks=[],
    )

    first_signature = _album_payload_signature(
        album,
        client_surface_class="private_web",
        viewer_opinion_preferences={"show_rated": True},
        move_availability=None,
        album_note_payload={"note_ref": "note-1", "body": "First note"},
        visible_album_notes_payload=[{"note_ref": "note-2", "body_preview": "First shared note"}],
    )
    second_signature = _album_payload_signature(
        album,
        client_surface_class="private_web",
        viewer_opinion_preferences={"show_rated": True},
        move_availability=None,
        album_note_payload={"note_ref": "note-1", "body": "First note"},
        visible_album_notes_payload=[{"note_ref": "note-2", "body_preview": "Updated shared note"}],
    )

    assert first_signature != second_signature


def test_album_payload_track_signature_tracks_overlay_changes():
    track = SimpleNamespace(
        path="C:/Music/Artist One/Album One/01.mp3",
        title="Track One",
        track_number=1,
        disc_number=1,
        disc_number_raw="1",
        artist="Artist One",
        album="Album One",
        album_artist="Artist One",
        year=2001,
        release_date="2001-01-01",
        edition="",
        album_rating=8,
        exception_type=None,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        duration_seconds=180,
        track_preference_overlay={"rating": 4},
        playback_state_overlay=None,
        track_scrobble_count=2,
        track_popularity={"score": 5},
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
    )

    first_signature = _album_payload_track_signature(track)
    track.track_preference_overlay = {"rating": 5}
    second_signature = _album_payload_track_signature(track)

    assert first_signature != second_signature


def test_build_album_detail_track_payloads_reuses_track_serializers(monkeypatch):
    album = SimpleNamespace(
        tracks=[
            SimpleNamespace(path="C:/Music/Artist One/Album One/01.mp3"),
            SimpleNamespace(path="C:/Music/Artist One/Album One/02.mp3"),
        ],
    )
    expected_album = album

    seen_tracks = []

    def fake_track_to_dict(track):
        seen_tracks.append(track.path)
        return {"path": track.path}

    def fake_build_track_rows(
        tracks, *, album, client_surface_class, viewer_opinion_preferences
    ):
        assert list(tracks) == expected_album.tracks
        assert album is expected_album
        assert client_surface_class == "private_web"
        assert viewer_opinion_preferences == {"show_rated": True}
        return [{"row": "ok"}]

    monkeypatch.setattr("music_app.services.library._track_to_dict", fake_track_to_dict)
    monkeypatch.setattr("music_app.services.library.build_track_rows", fake_build_track_rows)

    track_payloads, track_rows = _build_album_detail_track_payloads(
        album,
        client_surface_class="private_web",
        viewer_opinion_preferences={"show_rated": True},
    )

    assert seen_tracks == [
        "C:/Music/Artist One/Album One/01.mp3",
        "C:/Music/Artist One/Album One/02.mp3",
    ]
    assert track_payloads == [
        {"path": "C:/Music/Artist One/Album One/01.mp3"},
        {"path": "C:/Music/Artist One/Album One/02.mp3"},
    ]
    assert track_rows == [{"row": "ok"}]


def test_build_album_detail_gallery_list_block_injects_summary_opinion_payloads(monkeypatch):
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        year=2001,
        album_rating=8,
        total_duration_seconds=180,
    )

    def fake_build_album_gallery_list_block(**kwargs):
        assert kwargs["album_key"] == "album-1"
        assert kwargs["track_count"] == 2
        assert kwargs["track_rows_source"] == "inline"
        return {"summary": {"album_preference": kwargs["album_preference"]}, "track_rows": kwargs["track_rows"]}

    monkeypatch.setattr(
        "music_app.services.library.build_album_gallery_list_block",
        fake_build_album_gallery_list_block,
    )

    gallery_list_block = _build_album_detail_gallery_list_block(
        album,
        track_rows=[{"title": "Track One"}, {"title": "Track Two"}],
        album_preference={"rating": None},
        tag_album_rating=8,
        tag_album_rating_source="tag",
        crowd_opinion={"average_rating": 4.2},
        friends_opinion={"friend_count": 2},
        album_popularity={"score": 9},
    )

    assert gallery_list_block["summary"]["crowd_opinion"] == {"average_rating": 4.2}
    assert gallery_list_block["summary"]["friends_opinion"] == {"friend_count": 2}
    assert gallery_list_block["summary"]["album_popularity"] == {"score": 9}


def test_build_album_opinion_payloads_reuses_viewer_preferences(monkeypatch):
    album = SimpleNamespace(key="album-1")
    seen_preferences = []

    def fake_crowd_opinion_payload(target_album, *, viewer_opinion_preferences):
        assert target_album is album
        seen_preferences.append(("crowd", viewer_opinion_preferences))
        return {"average_rating": 4.2}

    def fake_friends_opinion_payload(target_album, *, viewer_opinion_preferences):
        assert target_album is album
        seen_preferences.append(("friends", viewer_opinion_preferences))
        return {"friend_count": 2}

    def fake_album_popularity_payload(target_album, *, viewer_opinion_preferences):
        assert target_album is album
        seen_preferences.append(("popularity", viewer_opinion_preferences))
        return {"score": 9}

    monkeypatch.setattr(
        "music_app.services.library.build_crowd_opinion_payload",
        fake_crowd_opinion_payload,
    )
    monkeypatch.setattr(
        "music_app.services.library.build_friends_opinion_payload",
        fake_friends_opinion_payload,
    )
    monkeypatch.setattr(
        "music_app.services.library.build_album_popularity_payload",
        fake_album_popularity_payload,
    )

    crowd_opinion, friends_opinion, album_popularity = _build_album_opinion_payloads(
        album,
        viewer_opinion_preferences={"show_rated": True},
    )

    assert seen_preferences == [
        ("crowd", {"show_rated": True}),
        ("friends", {"show_rated": True}),
        ("popularity", {"show_rated": True}),
    ]
    assert crowd_opinion == {"average_rating": 4.2}
    assert friends_opinion == {"friend_count": 2}
    assert album_popularity == {"score": 9}


def test_album_preview_to_dict_reuses_shared_opinion_payloads(monkeypatch):
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2001,
        release_date="2001-01-01",
        edition="",
        album_rating=8,
        total_duration_seconds=180,
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        tracks=[],
    )
    seen_preferences = []

    def fake_build_album_opinion_payloads(target_album, *, viewer_opinion_preferences):
        assert target_album is album
        seen_preferences.append(viewer_opinion_preferences)
        return (
            {"average_rating": 4.2},
            {"friend_count": 2},
            {"score": 9},
        )

    def fail_if_called(*args, **kwargs):
        raise AssertionError("preview should use the shared opinion helper")

    monkeypatch.setattr(
        "music_app.services.library._build_album_opinion_payloads",
        fake_build_album_opinion_payloads,
    )
    monkeypatch.setattr(
        "music_app.services.library.build_crowd_opinion_payload",
        fail_if_called,
    )
    monkeypatch.setattr(
        "music_app.services.library.build_friends_opinion_payload",
        fail_if_called,
    )
    monkeypatch.setattr(
        "music_app.services.library.build_album_popularity_payload",
        fail_if_called,
    )

    payload = album_preview_to_dict(album)

    assert len(seen_preferences) == 1
    assert seen_preferences[0]["show_crowd_opinion"] is False
    assert seen_preferences[0]["show_friends_opinions"] is False
    assert payload["gallery_list_block"]["summary"]["crowd_opinion"] == {"average_rating": 4.2}
    assert payload["gallery_list_block"]["summary"]["friends_opinion"] == {"friend_count": 2}
    assert payload["gallery_list_block"]["summary"]["album_popularity"] == {"score": 9}


def test_album_preview_to_dict_accepts_explicit_config_and_viewer_preferences_without_framework_context(
    explicit_config,
    monkeypatch,
):
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2001,
        release_date="2001-01-01",
        edition="",
        album_rating=8,
        total_duration_seconds=180,
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        tracks=[],
    )
    seen_preferences: list[dict[str, object]] = []
    seen_move_configs: list[object] = []

    def fake_build_move_availability_payload(target_album, config):
        assert target_album is album
        seen_move_configs.append(config)
        return {"can_move": True, "reason": "explicit-config"}

    def fake_build_album_opinion_payloads(target_album, *, viewer_opinion_preferences):
        assert target_album is album
        seen_preferences.append(viewer_opinion_preferences)
        return (
            {"average_rating": 4.2},
            {"friend_count": 2},
            {"score": 9},
        )

    monkeypatch.setattr(
        "music_app.services.library.build_move_availability_payload",
        fake_build_move_availability_payload,
    )
    monkeypatch.setattr(
        "music_app.services.library._build_album_opinion_payloads",
        fake_build_album_opinion_payloads,
    )

    payload = album_preview_to_dict(
        album,
        config=explicit_config,
        viewer_opinion_preferences={"show_crowd_opinion": True},
        include_album_note_seams=False,
    )

    assert seen_move_configs == [explicit_config]
    assert len(seen_preferences) == 1
    assert seen_preferences[0]["show_crowd_opinion"] is True
    assert payload["move_availability"] == {"can_move": True, "reason": "explicit-config"}
    assert payload["gallery_list_block"]["summary"]["crowd_opinion"] == {"average_rating": 4.2}


def test_album_preview_to_dict_omitted_config_leaves_move_availability_none_without_explicit_config(monkeypatch):
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        is_compilation=False,
        cover_path=None,
        local_cover_width=None,
        local_cover_height=None,
        remote_cover_url=None,
        remote_cover_thumbnail_url=None,
        remote_cover_source=None,
        remote_cover_source_label=None,
        remote_cover_album_url=None,
        remote_cover_width=None,
        remote_cover_height=None,
        year=2001,
        release_date="2001-01-01",
        edition="",
        album_rating=8,
        total_duration_seconds=180,
        library_root_id=None,
        library_root_category=None,
        root_provenance=None,
        tracks=[],
    )

    def fail_if_called(target_album, config):
        raise AssertionError("move availability should require explicit config")

    monkeypatch.setattr(
        "music_app.services.library.build_move_availability_payload",
        fail_if_called,
    )

    payload = album_preview_to_dict(album, include_album_note_seams=False)

    assert payload["move_availability"] is None
    assert payload["gallery_list_block"]["summary"]["title"] == "Album One"


def test_build_album_preview_gallery_list_block_initializes_default_preview_block(monkeypatch):
    seen_kwargs = {}

    def fake_build_album_gallery_list_block(**kwargs):
        seen_kwargs.update(kwargs)
        return {
            "summary": {
                "title": kwargs["album_name"],
            },
            "track_rows": kwargs["track_rows"],
            "track_rows_source": kwargs["track_rows_source"],
        }

    monkeypatch.setattr(
        "music_app.services.library.build_album_gallery_list_block",
        fake_build_album_gallery_list_block,
    )

    gallery_list_block = _build_album_preview_gallery_list_block(
        album_key="album-1",
        album_name="Album One",
        album_artist="Artist One",
        album_year=2001,
        album_rating=8,
        total_duration_seconds=180,
        track_count=2,
        album_preference={"rating": None, "to_listen": True},
        tag_album_rating=8,
        tag_album_rating_source="tag",
    )

    assert seen_kwargs == {
        "album_key": "album-1",
        "album_name": "Album One",
        "album_artist": "Artist One",
        "album_year": 2001,
        "album_rating": 8,
        "total_duration_seconds": 180,
        "track_count": 2,
        "track_rows": [],
        "track_rows_source": "album_details",
        "album_preference": {"rating": None, "to_listen": True},
        "tag_album_rating": 8,
        "tag_album_rating_source": "tag",
    }
    assert gallery_list_block["summary"]["album_preference"] == {
        "rating": None,
        "to_listen": True,
    }


def test_build_album_preview_gallery_list_block_normalizes_existing_summary_album_preference():
    gallery_list_block = _build_album_preview_gallery_list_block(
        album_key="album-1",
        album_name="Album One",
        album_artist="Artist One",
        album_year=2001,
        album_rating=8,
        total_duration_seconds=180,
        track_count=2,
        album_preference={"rating": None, "to_listen": False},
        tag_album_rating=8,
        tag_album_rating_source="tag",
        gallery_list_block={
            "summary": {
                "album_preference": {
                    "to_listen": 1,
                    "can_toggle_to_listen": 1,
                },
            },
            "track_rows": [],
        },
    )

    assert gallery_list_block["summary"]["album_preference"] == {
        "rating": None,
        "favorite_override": None,
        "is_favorite": False,
        "favorite_source": None,
        "can_edit": False,
        "to_listen": True,
        "is_relisten": False,
        "can_toggle_to_listen": True,
    }


def test_normalize_album_preview_payload_applies_shared_preview_defaults(monkeypatch):
    monkeypatch.setattr(
        "music_app.services.library._build_album_preview_gallery_list_block",
        lambda **kwargs: {"summary": {"title": kwargs["album_name"]}, "track_rows": []},
    )

    payload = _normalize_album_preview_payload(
        {
            "key": "album-1",
            "name": "Album One",
            "album_artist": "Artist One",
            "album_rating": 8,
            "total_duration_seconds": 180,
        },
        track_count=1,
        open_directory_ref=["C:/Music/Artist One/Album One/01.flac::0"],
    )

    assert payload["album_ref"] == "album-1"
    assert payload["artists"] == []
    assert payload["is_compilation"] is False
    assert payload["track_count_preview"] == 1
    assert payload["open_directory_ref"] == ["C:/Music/Artist One/Album One/01.flac::0"]
    assert payload["preview_only"] is True
    assert payload["has_duplicate_files"] is False
    assert payload["duplicate_sources"] == []
    assert payload["tracks"] == []
    assert payload["tag_album_rating"] == 8
    assert payload["tag_album_rating_source"] == "file_tag"
    assert payload["gallery_list_block"] == {
        "summary": {"title": "Album One"},
        "track_rows": [],
    }


def test_normalize_album_preview_payload_deduplicates_card_artist_without_changing_identity():
    raw_artist = (
        "Frank Churchill / Leigh Harline / Larry Morey / "
        "Frank Churchill / Larry Morey"
    )
    payload = _normalize_album_preview_payload(
        {
            "key": f"{raw_artist.casefold()}::snow-white-and-the-seven-dwarfs",
            "name": "Snow White And The Seven Dwarfs",
            "album_artist": raw_artist,
            "artists": [
                "Frank Churchill / Leigh Harline / Larry Morey",
                "Frank Churchill / Larry Morey",
            ],
            "year": 1937,
        },
        track_count=26,
        open_directory_ref=[],
    )

    assert payload["album_artist"] == "Frank Churchill / Leigh Harline / Larry Morey"
    assert payload["artists"] == [
        "Frank Churchill / Leigh Harline / Larry Morey",
        "Frank Churchill / Larry Morey",
    ]
    assert payload["key"] == (
        f"{raw_artist.casefold()}::snow-white-and-the-seven-dwarfs"
    )


def test_album_move_availability_needs_an_explicit_config(explicit_config, monkeypatch):
    album = SimpleNamespace(key="album-1")
    calls = []

    def fake_build_move_availability_payload(target_album, config):
        calls.append((target_album, config))
        return {"can_move": True}

    monkeypatch.setattr("music_app.services.library.build_move_availability_payload", fake_build_move_availability_payload)

    assert _album_move_availability(album, explicit_config) == {"can_move": True}
    assert _album_move_availability(album, None) is None
    assert calls == [(album, explicit_config)]


def test_album_to_dict_never_probes_move_availability_and_the_detail_serializer_adds_it(explicit_config, monkeypatch):
    """The folder probes behind move availability belong to the album details
    and move surfaces (`album_detail_to_dict`); `album_to_dict`, used by the
    rules, problematic-files and edit payloads, never runs them."""
    probed = []

    def fake_build_move_availability_payload(target_album, config):
        probed.append(config)
        return {"can_move": True}

    monkeypatch.setattr("music_app.services.library.build_move_availability_payload", fake_build_move_availability_payload)
    path = "/library/Artist/Album/01.mp3"
    (album,) = build_albums_from_file_cache({path: {"path": path, "title": "One", "album": "Album", "album_artist": "Artist", "artist": "Artist"}})

    plain = album_to_dict(album)
    detail = album_detail_to_dict(album, config=explicit_config)

    assert probed == [explicit_config]
    assert plain.get("move_availability") is None
    assert detail["move_availability"] == {"can_move": True}
    assert {key: value for key, value in detail.items() if key != "move_availability"} == {
        key: value for key, value in plain.items() if key != "move_availability"
    }


def test_get_album_duplicate_sources_emits_sorted_folder_payloads(monkeypatch):
    serialized_titles: list[str] = []

    def fake_track_to_dict(track):
        serialized_titles.append(track.title)
        return {"title": track.title}

    monkeypatch.setattr("music_app.services.library._track_to_dict", fake_track_to_dict)

    first_folder_path = "C:/Music/Artist One/Album One"
    second_folder_path = "C:/Music/Artist One/Album One Copy"
    expected_first_folder_path = str(Path(first_folder_path))
    expected_second_folder_path = str(Path(second_folder_path))
    first_folder_tracks = [
        SimpleNamespace(
            path=f"{first_folder_path}/disc2/02 - Beta.mp3",
            disc_number=2,
            track_number=2,
            title="Beta",
            duration_seconds=200,
            artist="Artist One",
            album_artist="Artist One",
            album="Album One",
            year=2001,
            release_date="2001-01-01",
            edition="",
            cover_path=None,
        ),
        SimpleNamespace(
            path=f"{first_folder_path}/disc1/01 - Alpha.mp3",
            disc_number=1,
            track_number=1,
            title="Alpha",
            duration_seconds=180,
            artist="Artist One",
            album_artist="Artist One",
            album="Album One",
            year=2001,
            release_date="2001-01-01",
            edition="",
            cover_path=None,
        ),
    ]
    second_folder_tracks = [
        SimpleNamespace(
            path=f"{second_folder_path}/01 - Alpha.mp3",
            disc_number=1,
            track_number=1,
            title="Alpha",
            duration_seconds=180,
            artist="Artist One",
            album_artist="Artist One",
            album="Album One",
            year=2001,
            release_date="2001-01-01",
            edition="",
            cover_path=None,
        ),
        SimpleNamespace(
            path=f"{second_folder_path}/02 - Beta.mp3",
            disc_number=2,
            track_number=2,
            title="Beta",
            duration_seconds=200,
            artist="Artist One",
            album_artist="Artist One",
            album="Album One",
            year=2001,
            release_date="2001-01-01",
            edition="",
            cover_path=None,
        ),
    ]

    album = SimpleNamespace(tracks=[*first_folder_tracks, *second_folder_tracks])

    payload = get_album_duplicate_sources(album)

    assert payload == [
        {
            "index": 0,
            "label": "1",
            "folder_path": expected_first_folder_path,
            "folder_name": "Album One",
            "track_count": 2,
            "total_duration_seconds": 380,
            "total_duration_display": "6m 20s",
            "tracks": [{"title": "Alpha"}, {"title": "Beta"}],
        },
        {
            "index": 1,
            "label": "2",
            "folder_path": expected_second_folder_path,
            "folder_name": "Album One Copy",
            "track_count": 2,
            "total_duration_seconds": 380,
            "total_duration_display": "6m 20s",
            "tracks": [{"title": "Alpha"}, {"title": "Beta"}],
        },
    ]
    assert serialized_titles == ["Alpha", "Beta", "Alpha", "Beta"]


@pytest.mark.parametrize("folder", ["Album", "Álbum/CD1", "Album/Disc 02"])
def test_track_album_container_reuses_normalized_path_without_reparsing(folder, tmp_path, monkeypatch):
    from music_app.services import library

    path = tmp_path / folder / "曲.mp3"
    expected = path.parent.parent if folder != "Album" else path.parent
    parsed = []

    class PathProbeMeta(type):
        def __instancecheck__(cls, value):
            return isinstance(value, Path)

    class PathProbe(metaclass=PathProbeMeta):
        def __new__(cls, value):
            parsed.append(value)
            return Path(value)

    monkeypatch.setattr(library, "Path", PathProbe)
    actual = library._track_album_container(path)
    assert actual == str(expected)
    assert parsed == []


@pytest.mark.parametrize("raw", [
    "", "  ", " Album/CD1/曲.mp3 ", "Album/../Other/Disc 02/track.mp3",
    "./Album/track.mp3", "Album/disk-2/track.mp3", "Album/CD123/track.mp3",
    "C:/Music/Álbum/CD1/曲.mp3", "C:\\Music\\Album\\..\\Other\\track.mp3",
    "//server/share/Album/CD1/track.mp3", "/track.mp3",
])
@pytest.mark.parametrize("as_path", [False, True])
def test_track_album_container_preserves_path_normalization_contract(raw, as_path):
    import os
    from music_app.services import library

    value = Path(raw) if as_path else raw
    normalized = str(value or "").strip()
    expected = ""
    if normalized:
        parent = Path(os.path.normpath(normalized)).parent
        if library._DISC_FOLDER_RE.search(parent.name) and parent.parent != parent:
            parent = parent.parent
        expected = str(parent).strip()
    assert library._track_album_container(value) == expected
    assert str(value) == (str(Path(raw)) if as_path else raw)


def test_disjoint_bonus_tracks_are_not_duplicate_album_sources(tmp_path):
    from music_app.services import library

    def track(folder, title):
        return Track(path=tmp_path / folder / f'{title}.mp3', title=title,
                     album_artist='Beardfish', album='+4626-COMFORTZONE', year=2015,
                     track_number=1, duration_seconds=180)

    main = track('Album', 'Hold On')
    bonus = track('Album/The Early Years - Outtakes and Demos', 'Poison Ivy')
    album = Album(key='album', name='+4626-COMFORTZONE', album_artist='Beardfish', tracks=[main, bonus])
    library._link_duplicate_album_sources([album])
    assert get_album_duplicate_sources(album) == []
    contexts = library._link_duplicate_album_sources([album], defer_source_payloads=True)
    assert contexts[0]['has_duplicate_files'] is False

    copy = Album(key='copy', name=album.name, album_artist='Beardfish', tracks=[track('Copy', 'Hold On')])
    bonus_album = Album(key='bonus', name=album.name, album_artist='Beardfish', tracks=[bonus])
    main_album = Album(key='main', name=album.name, album_artist='Beardfish', tracks=[main])
    contexts = library._link_duplicate_album_sources([main_album, copy, bonus_album], defer_source_payloads=True)
    assert [context['has_duplicate_files'] for context in contexts] == [True, True, False]
    assert len(contexts[0]['materialize_sources']()) == 2


def test_link_duplicate_album_sources_resolves_each_sibling_container_once(monkeypatch, tmp_path):
    from music_app.services import library

    tracks = [
        Track(path=tmp_path / folder / filename, title=filename,
              album_artist="Artist", album="Album", year=2001)
        for folder, filename in (("Copy B", "02.mp3"), ("Copy B", "01.mp3"), ("Copy A", "01.mp3"))
    ]
    albums = [
        Album(key="first", name="Album", album_artist="Artist", tracks=tracks[:2]),
        Album(key="second", name="Album", album_artist="Artist", tracks=tracks[2:]),
        Album(key="empty", name="Empty", album_artist="Artist"),
    ]
    resolved = []
    original = library._track_album_container

    def count_container(path):
        resolved.append(path)
        return original(path)

    monkeypatch.setattr(library, "_track_album_container", count_container)
    library._link_duplicate_album_sources(albums)

    assert [source["folder_name"] for source in albums[0]._cached_duplicate_sources] == ["Copy A", "Copy B"]
    assert albums[0]._cached_duplicate_sources == albums[1]._cached_duplicate_sources
    assert albums[2]._cached_duplicate_sources == []
    assert resolved == [tracks[0].path, tracks[2].path]


def test_link_duplicate_album_sources_keeps_separatorless_path_kinds_distinct(monkeypatch):
    from music_app.services import library

    album = Album(
        key="album",
        name="Album",
        album_artist="Artist",
        tracks=[
            Track(path=Path("01.flac"), title="One", album_artist="Artist", album="Album", year=2001),
            Track(path=Path("C:02.flac"), title="One", album_artist="Artist", album="Album", year=2001),
        ],
    )
    resolved = []
    original = library._track_album_container

    def count_container(path):
        resolved.append(path)
        return original(path)

    monkeypatch.setattr(library, "_track_album_container", count_container)

    library._link_duplicate_album_sources([album])

    assert resolved == [track.path for track in album.tracks]


def test_link_duplicate_album_sources_keeps_last_path_record_and_mixed_folder_identity(tmp_path):
    from music_app.services import library

    shared_path = tmp_path / "Copy B" / "CD1" / "01.mp3"
    old = Track(path=shared_path, title="Old", track_number=1, album_artist="Wrong artist", album="Album", year=2001,
                library_root_id="old-root")
    replacement = Track(path=shared_path, title="Replacement", track_number=1, album_artist="Artist", album="Album", year=2001,
                        library_root_id="replacement-root")
    companion = Track(path=tmp_path / "Copy A" / "01.mp3", title="Replacement",
                      album_artist="Artist", album="Album", year=2001, library_root_id="companion-root")
    mixed = [
        Track(path=tmp_path / "Mixed" / f"{index}.mp3", title=str(index),
              album_artist=artist, album="Album", year=2001)
        for index, artist in enumerate(("Artist", "Other artist"))
    ]
    albums = [
        Album(key="multi-folder", name="Album", album_artist="Artist", tracks=[old, companion]),
        Album(key="replacement", name="Album", album_artist="Artist", tracks=[replacement]),
        Album(key="mixed", name="Album", album_artist="Artist", tracks=mixed),
    ]

    library._link_duplicate_album_sources(albums)

    sources = albums[0]._cached_duplicate_sources
    assert [source["folder_name"] for source in sources] == ["Copy A", "Copy B"]
    assert [source["label"] for source in sources] == ["1", "2"]
    assert [[track["title"] for track in source["tracks"]] for source in sources] == [["Replacement"], ["Replacement"]]
    assert albums[1]._cached_duplicate_sources == sources
    assert albums[2]._cached_duplicate_sources == []
    assert albums[0].tracks == [old, companion]
    assert albums[0].root_provenance["root_ids"] == ["old-root", "companion-root", "replacement-root"]
    assert albums[1].root_provenance["root_ids"] == ["replacement-root", "companion-root"]


def test_get_album_duplicate_sources_rejects_disjoint_tracks_for_same_album_identity(monkeypatch):
    serialized_titles: list[str] = []

    def fake_track_to_dict(track):
        serialized_titles.append(track.title)
        return {"title": track.title}

    monkeypatch.setattr("music_app.services.library._track_to_dict", fake_track_to_dict)

    first_folder_path = "C:/Music/Artist One/Album One"
    second_folder_path = "C:/Music/Artist One/Album One Copy"
    album = SimpleNamespace(
        tracks=[
            SimpleNamespace(
                path=f"{first_folder_path}/01 - Alpha.mp3",
                disc_number=1,
                track_number=1,
                title="Alpha",
                duration_seconds=180,
                artist="Artist One",
                album_artist="Artist One",
                album="Album One",
                year=2001,
                release_date="2001-01-01",
                edition="",
                cover_path=None,
            ),
            SimpleNamespace(
                path=f"{second_folder_path}/01 - Gamma.mp3",
                disc_number=1,
                track_number=1,
                title="Gamma",
                duration_seconds=180,
                artist="Artist One",
                album_artist="Artist One",
                album="Album One",
                year=2001,
                release_date="2001-01-01",
                edition="",
                cover_path=None,
            ),
        ]
    )

    payload = get_album_duplicate_sources(album)

    assert payload == []
    assert getattr(album, "_cached_duplicate_sources") == payload
    assert serialized_titles == []


def test_build_album_base_payload_keeps_shared_album_fields():
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One", "Artist Two"],
        is_compilation=True,
        cover_path="C:/Music/Artist One/Album One/cover.jpg",
        local_cover_width=600,
        local_cover_height=600,
        remote_cover_url="https://example.com/cover.jpg",
        remote_cover_thumbnail_url="https://example.com/cover-thumb.jpg",
        remote_cover_source="provider",
        remote_cover_source_label="Provider",
        remote_cover_album_url="https://example.com/album",
        remote_cover_width=1200,
        remote_cover_height=1200,
        year=2001,
        release_date="2001-01-01",
        edition="Deluxe",
        album_rating=8,
        total_duration_seconds=180,
        library_root_id="root-1",
        library_root_category="main_library",
        root_provenance={"root_id": "root-1"},
    )

    payload = _build_album_base_payload(
        album,
        album_ref="album-1",
        album_preference={"rating": None},
        tag_album_rating=8,
        tag_album_rating_source="file_tag",
        move_availability={"can_move": True},
    )

    assert payload["album_ref"] == "album-1"
    assert payload["name"] == "Album One"
    assert payload["artists"] == ["Artist One", "Artist Two"]
    assert payload["is_compilation"] is True
    assert payload["cover_path"] == "C:/Music/Artist One/Album One/cover.jpg"
    assert payload["album_preference"] == {"rating": None}
    assert payload["tag_album_rating"] == 8
    assert payload["tag_album_rating_source"] == "file_tag"
    assert payload["total_duration_display"] == "3m 00s"
    assert payload["library_root_id"] == "root-1"
    assert payload["move_availability"] == {"can_move": True}


@pytest.mark.parametrize(
    ("stored_origin", "expected_origin"),
    [("user", "user"), ("automatic", "automatic"), ("legacy", None), ("", None)],
)
def test_album_payload_normalizes_cover_selection_origin(stored_origin, expected_origin):
    album = SimpleNamespace(
        key="album-1",
        name="Album One",
        album_artist="Artist One",
        artists=["Artist One"],
        is_compilation=False,
        cover_path=None,
        cover_selection_origin=stored_origin,
        year=2001,
        release_date=None,
        edition="",
        album_rating=0,
        total_duration_seconds=0,
        tracks=[],
    )

    payload = _build_album_base_payload(
        album,
        album_ref="album-1",
        album_preference={"rating": None},
        tag_album_rating=None,
        tag_album_rating_source=None,
        move_availability=None,
    )

    assert payload["cover_selection_origin"] == expected_origin


def test_apply_album_display_metadata_if_present_sets_metadata_only_when_present(monkeypatch):
    payload = {"key": "album-1"}

    monkeypatch.setattr(
        "music_app.services.library.build_album_display_metadata_payload",
        lambda album: {"display_country": {"name": "Japan", "code": "JP"}},
    )
    monkeypatch.setattr(
        "music_app.services.library.has_album_display_metadata_values",
        lambda metadata: bool(metadata),
    )

    updated_payload = _apply_album_display_metadata_if_present(payload, {"key": "album-1"})

    assert updated_payload["album_display_metadata"] == {
        "display_country": {"name": "Japan", "code": "JP"},
    }

    monkeypatch.setattr(
        "music_app.services.library.build_album_display_metadata_payload",
        lambda album: {},
    )

    unchanged_payload = _apply_album_display_metadata_if_present({"key": "album-2"}, {"key": "album-2"})

    assert "album_display_metadata" not in unchanged_payload


def test_apply_gallery_summary_opinion_payloads_sets_summary_fields():
    gallery_list_block = {"summary": {"title": "Album One"}}

    updated_block = _apply_gallery_summary_opinion_payloads(
        gallery_list_block,
        crowd_opinion={"average_rating": 4.2},
        friends_opinion={"friend_count": 2},
        album_popularity={"score": 9},
    )

    assert updated_block["summary"]["crowd_opinion"] == {"average_rating": 4.2}
    assert updated_block["summary"]["friends_opinion"] == {"friend_count": 2}
    assert updated_block["summary"]["album_popularity"] == {"score": 9}


def test_apply_album_note_seams_respects_enabled_flag():
    base_payload = {"key": "album-1"}

    disabled_payload = _apply_album_note_seams(
        dict(base_payload),
        album_note_payload={"note_ref": "note-1"},
        visible_album_notes_payload=[{"note_ref": "note-2"}],
        enabled=False,
    )
    enabled_payload = _apply_album_note_seams(
        dict(base_payload),
        album_note_payload={"note_ref": "note-1"},
        visible_album_notes_payload=[{"note_ref": "note-2"}],
        enabled=True,
    )

    assert "album_note" not in disabled_payload
    assert "visible_album_notes" not in disabled_payload
    assert enabled_payload["album_note"] == {"note_ref": "note-1"}
    assert enabled_payload["visible_album_notes"] == [{"note_ref": "note-2"}]


def test_finalize_album_payload_for_viewer_only_strips_private_fields_for_public_safe_payloads():
    payload = {
        "album_note": {"note_ref": "note-1"},
        "visible_album_notes": [{"note_ref": "note-2"}],
        "album_preference": {"rating": 5},
        "top_viewer_overlay": {"item_progress": {"progress_state": "active"}},
        "crowd_opinion": {"average_rating": 4.0},
        "friends_opinion": {"friend_count": 2},
        "album_popularity": {"score": 9},
        "track_rows": [],
    }

    assert _finalize_album_payload_for_viewer(payload, public_safe=False) is payload
    public_payload = _finalize_album_payload_for_viewer(payload, public_safe=True)
    assert "album_note" not in public_payload
    assert "visible_album_notes" not in public_payload


def _top_album(
    key: str,
    *,
    app_rating: int | None = None,
    tag_rating: int | None = None,
    progress_state: str = "not_started",
    follow_up_state: str = "none",
    hide_rated: bool = False,
    hide_listened: bool = False,
    action_needed_focus: bool = False,
) -> dict[str, object]:
    return {
        "key": key,
        "album_rating": tag_rating or 0,
        "album_preference": {
            "rating": app_rating,
            "favorite_override": None,
            "is_favorite": False,
            "favorite_source": None,
            "can_edit": False,
            "to_listen": False,
            "is_relisten": False,
            "can_toggle_to_listen": False,
        },
        "top_viewer_overlay": {
            "item_progress": {
                "effective_baseline_at": "2026-06-09T12:00:00Z",
                "baseline_rating": None,
                "progress_state": progress_state,
                "follow_up_state": follow_up_state,
            },
            "viewer_filters": {
                "hide_rated_albums": hide_rated,
                "hide_listened_albums": hide_listened,
                "action_needed_focus": action_needed_focus,
            },
            "can_edit_viewer_filters": False,
        },
    }


def test_filter_album_top_items_uses_app_owned_rating_for_hide_rated():
    albums = [
        _top_album("tag-only-rated", tag_rating=9, hide_rated=True),
        _top_album("app-rated", app_rating=8, tag_rating=0, hide_rated=True),
        _top_album("unrated", hide_rated=True),
    ]

    visible = filter_album_top_items_for_viewer(albums)

    assert [album["key"] for album in visible] == [
        "tag-only-rated",
        "unrated",
    ]


def test_filter_album_top_items_hides_only_completed_items_for_hide_listened():
    albums = [
        _top_album(
            "completed",
            progress_state="completed",
            follow_up_state="none",
            hide_listened=True,
        ),
        _top_album(
            "needs-rating",
            progress_state="active",
            follow_up_state="needs_rating",
            hide_listened=True,
        ),
        _top_album(
            "needs-relisten-clear",
            progress_state="active",
            follow_up_state="needs_relisten_clear",
            hide_listened=True,
        ),
    ]

    visible = filter_album_top_items_for_viewer(albums)

    assert [album["key"] for album in visible] == [
        "needs-rating",
        "needs-relisten-clear",
    ]


def test_filter_album_top_items_action_needed_focus_keeps_relisten_follow_up_visible():
    albums = [
        _top_album(
            "needs-rating",
            progress_state="active",
            follow_up_state="needs_rating",
            hide_rated=True,
            action_needed_focus=True,
        ),
        _top_album(
            "needs-relisten-clear",
            app_rating=10,
            progress_state="active",
            follow_up_state="needs_relisten_clear",
            hide_rated=True,
            action_needed_focus=True,
        ),
        _top_album(
            "completed",
            app_rating=9,
            progress_state="completed",
            follow_up_state="none",
            hide_rated=True,
            action_needed_focus=True,
        ),
    ]

    visible = filter_album_top_items_for_viewer(albums)

    assert [album["key"] for album in visible] == [
        "needs-rating",
        "needs-relisten-clear",
    ]


def test_album_preview_to_dict_normalizes_viewer_scoped_listen_through_contract():
    payload = album_preview_to_dict(
        {
            "key": "listen-through-1",
            "name": "Listen Through One",
            "album_artist": "Viewer Artist",
            "artists": ["Viewer Artist"],
            "album_rating": 7,
            "tracks": [],
            "album_preference": {
                "to_listen": True,
                "can_toggle_to_listen": True,
            },
            "top_viewer_overlay": {
                "item_progress": {
                    "progress_state": "ACTIVE",
                    "follow_up_state": "needs_rating",
                },
                "viewer_filters": {
                    "hide_rated_albums": 1,
                },
            },
            "gallery_list_block": {
                "block_kind": "album",
                "album_key": "listen-through-1",
                "summary": {
                    "title": "Listen Through One",
                    "album_artist": "Viewer Artist",
                    "year": 2004,
                    "album_rating": 7,
                },
                "track_rows_source": "album_details",
                "track_rows": [],
                "trailing_divider": {
                    "total_duration_seconds": 0,
                    "total_duration_display": "0s",
                },
            },
        }
    )

    assert payload["album_preference"] == {
        "rating": None,
        "favorite_override": None,
        "is_favorite": False,
        "favorite_source": None,
        "can_edit": False,
        "to_listen": True,
        "is_relisten": False,
        "can_toggle_to_listen": True,
    }
    assert payload["top_viewer_overlay"] == {
        "item_progress": {
            "effective_baseline_at": None,
            "baseline_rating": None,
            "progress_state": "active",
            "follow_up_state": "needs_rating",
        },
        "viewer_filters": {
            "hide_rated_albums": True,
            "hide_listened_albums": False,
            "action_needed_focus": False,
        },
        "can_edit_viewer_filters": False,
    }
    assert payload["gallery_list_block"]["summary"]["album_preference"] == payload["album_preference"]


def test_explicit_separate_release_splits_conflicting_file_years():
    entries = {
        "C:/Music/Artist/Album/01.flac": {
            "path": "C:/Music/Artist/Album/01.flac",
            "album": "Album",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": "First",
            "track_number": 1,
            "year": 2004,
        },
        "C:/Music/Artist/Album/02.flac": {
            "path": "C:/Music/Artist/Album/02.flac",
            "album": "Album",
            "album_artist": "Artist",
            "artist": "Artist",
            "title": "Second",
            "track_number": 2,
            "year": 2014,
        },
    }

    albums = build_albums_from_file_cache(entries, {"artist::album"})

    assert [(album.key, [track.title for track in album.tracks]) for album in albums] == [
        ("artist::album::year::2004", ["First"]),
        ("artist::album::year::2014", ["Second"]),
    ]


# Owner, 2026-12-01: a split is two consecutive blocks of one artist each, each block at least 40% of the tracks.
@pytest.mark.parametrize(("track_artists", "expected"), [
    (["IR8"] * 5 + ["Sexoturica"] * 5, ("IR8", "Sexoturica")),  # a clean split
    (["IR8"] * 4 + ["Sexoturica"] * 6, ("IR8", "Sexoturica")),  # a near-half split
    (["Odric Vale", "Senna Hollis"] * 3 + ["Odric Vale"] * 4, None),  # interleaved artists
    (["Odric Vale"] * 7 + ["Senna Hollis"] * 3, None),  # 70/30
    (["Odric Vale", "Senna Hollis"] * 5, None),  # equal but interleaved
    (["IR8"] * 5 + ["Sexoturica"] * 4 + ["Third Act"], None),  # a third artist
    (["IR8"] * 5 + [None] + ["Sexoturica"] * 5, None),  # a track with no single artist
    (["IR8"] * 10, None),  # one artist
    (["Various Artists"] * 5 + ["Sexoturica"] * 5, None),
    (["Jordsjø", "Breidablik"], None),  # one track each: no split release
    (["IR8", "IR8", "Sexoturica", "Sexoturica"], ("IR8", "Sexoturica")),
])
def test_split_release_artists(track_artists, expected):
    from music_app.services.library import split_release_artists

    assert split_release_artists(track_artists) == expected
