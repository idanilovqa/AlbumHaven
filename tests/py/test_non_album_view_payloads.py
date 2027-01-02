from __future__ import annotations

from pathlib import Path

from music_app.services import library_roots
from music_app.services.album_details import build_album_detail_payload
from music_app.services.non_album_view_payloads import (
    build_non_album_album_groups,
    build_non_album_track_list,
    infer_blank_album_membership,
)
from music_app.services.library import build_albums_from_file_cache
from music_app.services.scan_cache_persistence import (
    _file_cache_with_inferred_blank_album_memberships,
    _inventory_rows_from_albums,
)


def test_loose_track_display_paths_and_direct_artist_files_read_each_track_below_its_root_once(monkeypatch):
    """Display paths and the direct-artist-file rule (two folders below the root) come from one root lookup per
    track: case-insensitive Windows roots, nested roots and paths outside every root keep their old values."""
    lookups = []
    original = library_roots.RootRelativeParts.__call__
    monkeypatch.setattr(library_roots.RootRelativeParts, "__call__",
                        lambda self, raw_path: lookups.append(raw_path) or original(self, raw_path))
    roots = (Path("c:/music/hoard"), Path("C:/Music"))
    entries = [
        # With an album name, a file is listed only directly in a genre/artist folder below its root.
        {"path": "C:\\MUSIC\\Genre\\Artist\\Direct.mp3", "album": "Real Album", "artist": "A", "title": "Direct"},
        {"path": "C:/Music/Hoard/Artist/Sub/Deep.mp3", "album": "Unknown Album", "artist": "B", "title": "Deep"},
        # Below the nested Hoard root, which comes first, the file is one folder deep: an album track.
        {"path": "C:/Music/Hoard/Artist/Hoarded.mp3", "album": "Real Album", "artist": "C", "title": "Hoarded"},
        {"path": "E:/Elsewhere/Artist/Outside.mp3", "album": "Unknown Album", "artist": "D", "title": "Outside"},
    ]

    tracks = {track["title"]: track for track in build_non_album_track_list(entries, configured_root_paths=roots)}

    assert len(lookups) == len(entries), "one root lookup per track"
    assert set(tracks) == {"Direct", "Deep", "Outside"}
    assert tracks["Direct"]["display_path"] == str(Path("Genre", "Artist", "Direct.mp3")), "roots match any case"
    assert tracks["Deep"]["display_path"] == str(Path("Artist", "Sub", "Deep.mp3")), "the first holding root wins"
    assert tracks["Outside"]["display_path"] == "E:/Elsewhere/Artist/Outside.mp3"


def test_custom_collection_loose_payload_retains_name_and_library_scope():
    tracks = build_non_album_track_list([{
        "path": "C:/Music/Random/song.mp3", "album": "Unknown Album",
        "artist": "Guest", "title": "Song", "exception_type": "Custom Collection",
        "custom_collection_name": "Road trip", "library_root_category": "hoard",
        "disc_number": 2, "disc_number_raw": "2/2", "total_discs": 2,
        "disc_subtitle": "Bonus",
    }])
    assert len(tracks) == 1
    assert tracks[0]["custom_collection_name"] == "Road trip"
    assert tracks[0]["library_category"] == "hoard"
    assert "is_problematic" not in tracks[0], "only a track Problematic Files lists carries the \"!\""
    assert tracks[0]["total_discs"] == 2
    assert tracks[0]["disc_subtitle"] == "Bonus"


def test_non_album_track_list_preserves_shared_preference_stats_and_popularity_payloads():
    tracks = build_non_album_track_list([{
        "path": "C:/Music/Random/song.mp3",
        "track_ref": "logical-track-key",
        "album": "Unknown Album",
        "artist": "Guest",
        "title": "Song",
        "exception_type": "Custom Collection",
        "custom_collection_name": "Road trip",
        "track_preference_overlay": {"rating": 4, "love_tier": "loved"},
        "track_scrobble_count": 23,
        "track_popularity": {"is_visible": True, "scrobble_count": 4200},
    }])

    assert tracks[0]["track_preference"] == {"rating": 4, "love_tier": "loved"}
    assert tracks[0]["track_stats"] == {"scrobble_count": 23}
    assert tracks[0]["track_popularity"] == {
        "is_visible": True,
        "scrobble_count": 4200,
    }
    assert tracks[0]["track_ref"] == "logical-track-key"


def test_blank_album_membership_requires_numbered_sibling_consensus_adjacent_number_and_folder():
    target_path = r"C:\Music\Mono\Hymn to the Immortal Wind\02 - Burial at Sea.flac"
    entries = {
        target_path: {"path": target_path, "album": "", "artist": "Mono", "track_number": 2},
        r"C:\Music\Mono\Hymn to the Immortal Wind\01 - Ashes in the Snow.flac": {
            "path": r"C:\Music\Mono\Hymn to the Immortal Wind\01 - Ashes in the Snow.flac",
            "album": "Hymn to the Immortal Wind", "artist": "Mono", "track_number": 1,
        },
        r"C:\Music\Mono\Hymn to the Immortal Wind\03 - Silent Flight.flac": {
            "path": r"C:\Music\Mono\Hymn to the Immortal Wind\03 - Silent Flight.flac",
            "album": "Hymn to the Immortal Wind", "artist": "Mono", "track_number": 3,
        },
    }

    assert infer_blank_album_membership(entries[target_path], entries.values()) == "Hymn to the Immortal Wind"
    projected = _file_cache_with_inferred_blank_album_memberships(entries)
    assert entries[target_path]["album"] == ""
    assert projected[target_path]["album"] == "Hymn to the Immortal Wind"

    for path, track_number in ((next(path for path in entries if path.endswith("01 - Ashes in the Snow.flac")), 8), (next(path for path in entries if path.endswith("03 - Silent Flight.flac")), 9)):
        entries[path]["track_number"] = track_number
    assert infer_blank_album_membership(entries[target_path], entries.values()) is None


def test_rescan_publication_keeps_an_inferred_blank_album_track_in_its_album():
    """FTC-NON-ALBUM-013: a rescan republishes the 18-track album with its blank-Album 18th track."""
    folder = r"C:\Music\E2E Rarity Artist\Queued Album Rename Fixture"
    blank_path = folder + r"\02 - Rename Track 2.mp3"
    scanned = {
        path: {
            "path": path, "album": "" if path == blank_path else "Queued Album Rename Fixture",
            "artist": "E2E Rarity Artist", "album_artist": "E2E Rarity Artist",
            "title": f"Rename Track {number}", "track_number": number, "disc_number": 1, "year": 2020,
            "mtime": 1.0, "size": 1, "duration_seconds": 180,
        }
        for number in range(1, 19)
        for path in (folder + rf"\{number:02d} - Rename Track {number}.mp3",)
    }
    unrelated_blank = r"C:\Music\Elsewhere\loose.mp3"
    scanned[unrelated_blank] = {"path": unrelated_blank, "album": "", "artist": "Other", "title": "Loose", "track_number": 2,
                                "mtime": 1.0, "size": 1, "duration_seconds": 180,
                                "album_artist": "", "disc_number": 1}

    albums = build_albums_from_file_cache(_file_cache_with_inferred_blank_album_memberships(scanned), set())
    _, album_rows, _, track_rows, track_file_rows = _inventory_rows_from_albums(scanned, albums)

    album_key = "e2e rarity artist::queued album rename fixture"
    assert [row["album_key"] for row in album_rows] == [album_key]
    album_track_keys = {row["track_key"] for row in track_rows if row["album_key"] == album_key}
    assert len(album_track_keys) == 18
    assert blank_path in album_track_keys

    def file_entry(path):
        metadata = next(row["metadata"] for row in track_file_rows if row["private_path"] == path)
        return getattr(metadata, "obj", metadata)["scan_cache"]["file_entry"]

    assert file_entry(blank_path)["album"] == "", "the raw blank Album tag is kept"
    assert not file_entry(blank_path).get("local_album_membership_problem"), "an inferred member is never Missing album"
    assert file_entry(unrelated_blank).get("local_album_membership_problem") == "Missing album"


def test_blank_album_membership_rejects_one_sibling_conflicting_album_or_missing_folder_signal():
    target = {"path": r"C:\Music\Mono\Unsorted\02 - Burial at Sea.flac", "album": "", "artist": "Mono", "track_number": 2}
    one_sibling = {"path": r"C:\Music\Mono\Unsorted\01 - Ashes.flac", "album": "Hymn to the Immortal Wind", "artist": "Mono", "track_number": 1}
    conflicting_sibling = {"path": r"C:\Music\Mono\Unsorted\03 - Silent.flac", "album": "For My Parents", "artist": "Mono", "track_number": 3}

    assert infer_blank_album_membership(target, [target, one_sibling]) is None
    assert infer_blank_album_membership(target, [target, one_sibling, conflicting_sibling]) is None

def test_build_non_album_album_groups_collects_loose_and_exception_entries():
    entries = [
        {
            "path": r"C:\Music\Mono\Singles\01 - Com(?).mp3",
            "album": "!Non album",
            "artist": "Mono",
            "album_artist": "Mono",
            "title": "Com(?)",
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "total_discs": 2,
            "disc_subtitle": "Main album",
            "year": 2001,
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 125,
            "cover_path": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "exception_type": "Non-album rarity",
        },
        {
            "path": r"C:\Music\Mono\Singles\02 - Halo.mp3",
            "album": "Singles",
            "artist": "Mono",
            "album_artist": "Mono",
            "title": "Halo",
            "track_number": 2,
            "disc_number": 1,
            "disc_number_raw": "1",
            "year": 2001,
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 245,
            "cover_path": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "exception_type": "Single-only track",
        },
        {
            "path": r"C:\Music\Mono\Albums\For My Parents\03 - Legend.mp3",
            "album": "For My Parents",
            "artist": "Mono",
            "album_artist": "Mono",
            "title": "Legend",
            "track_number": 3,
            "disc_number": 1,
            "disc_number_raw": "1",
            "year": 2012,
            "edition": "",
            "album_rating": 0,
            "duration_seconds": 300,
            "cover_path": None,
            "remote_cover_url": None,
            "remote_cover_thumbnail_url": None,
            "remote_cover_source": None,
            "remote_cover_source_label": None,
            "remote_cover_album_url": None,
            "remote_cover_width": None,
            "remote_cover_height": None,
            "exception_type": None,
        },
    ]

    groups = build_non_album_album_groups(entries)

    assert [group["artist"] for group in groups] == ["Mono"]
    assert [album["name"] for album in groups[0]["albums"]] == [
        "Non-album rarity",
        "Singles",
    ]
    assert groups[0]["albums"][0]["tracks"][0]["title"] == "Com(?)"
    assert groups[0]["albums"][0]["tracks"][0]["total_discs"] == 2
    assert groups[0]["albums"][0]["tracks"][0]["disc_subtitle"] == "Main album"
    assert groups[0]["albums"][1]["tracks"][0]["title"] == "Halo"
    assert groups[0]["albums"][1]["total_duration_display"] == "4:05"


def test_build_non_album_track_list_keeps_direct_artist_files_and_sorts_titles():
    entries = [
        {
            "path": r"C:\Music\Mono\A Track.mp3",
            "album": "For My Parents",
            "artist": "Mono",
            "album_artist": "Mono",
            "title": "A Track",
            "duration_seconds": 123,
            "exception_type": None,
        },
        {
            "path": r"C:\Music\Mono\B Track.mp3",
            "album": "!Non album",
            "artist": "Mono",
            "album_artist": "Mono",
            "title": "",
            "duration_seconds": 456,
            "exception_type": None,
        },
        {
            "path": r"C:\Music\Mono\Albums\For My Parents\03 - Legend.mp3",
            "album": "For My Parents",
            "artist": "Mono",
            "album_artist": "Mono",
            "title": "Legend",
            "duration_seconds": 789,
            "exception_type": None,
        },
    ]

    loose_tracks = build_non_album_track_list(entries)

    assert [track["title"] for track in loose_tracks] == ["A Track", "B Track"]
    assert [track["reason_label"] for track in loose_tracks] == ["Unmarked", "Unmarked"]
    assert loose_tracks[1]["display_path"] == r"C:\Music\Mono\B Track.mp3"


def test_build_non_album_track_list_sorts_by_artist_year_and_title():
    entries = [
        {
            "path": r"C:\Music\Stereolab\Loose\Bravo.mp3",
            "album": "!Non album",
            "artist": "Stereolab",
            "album_artist": "Stereolab",
            "title": "Bravo",
            "year": 1999,
            "exception_type": None,
        },
        {
            "path": r"C:\Music\Stereolab\Loose\Alpha.mp3",
            "album": "!Non album",
            "artist": "Stereolab",
            "album_artist": "Stereolab",
            "title": "Alpha",
            "year": 1999,
            "exception_type": "Non-album rarity",
        },
        {
            "path": r"C:\Music\Stereolab\Loose\Gamma.mp3",
            "album": "!Non album",
            "artist": "Stereolab",
            "album_artist": "Stereolab",
            "title": "Gamma",
            "year": None,
            "exception_type": None,
        },
        {
            "path": r"C:\Music\Broadcast\Loose\Come On Let's Go.mp3",
            "album": "!Non album",
            "artist": "Broadcast",
            "album_artist": "Broadcast",
            "title": "Come On Let's Go",
            "year": 2000,
            "exception_type": "Single-only track",
        },
    ]

    tracks = build_non_album_track_list(entries)

    assert [track["artist"] for track in tracks] == [
        "Broadcast",
        "Stereolab",
        "Stereolab",
        "Stereolab",
    ]
    assert [track["title"] for track in tracks] == [
        "Come On Let's Go",
        "Alpha",
        "Bravo",
        "Gamma",
    ]
    assert tracks[0]["year_label"] == "2000"
    assert tracks[1]["reason_label"] == "Non-album rarity"
    assert tracks[3]["year_label"] == "Unknown"
    assert tracks[3]["display_path"] == r"C:\Music\Stereolab\Loose\Gamma.mp3"


def test_build_non_album_track_list_preserves_editable_tag_values():
    tracks = build_non_album_track_list([
        {
            "path": r"C:\Music\Stereolab\Loose\Alpha.mp3",
            "album": "Switched On",
            "artist": "Stereolab",
            "album_artist": "Stereolab Family",
            "title": "Alpha",
            "genre": "Indie",
            "year": 1999,
            "track_number": 3,
            "disc_number": 2,
            "disc_number_raw": None,
            "total_discs": None,
            "disc_subtitle": None,
            "exception_type": "Non-album rarity",
            "edition": "Bonus",
            "album_rating": 8,
        },
    ])

    assert tracks == [{
        "path": r"C:\Music\Stereolab\Loose\Alpha.mp3",
        "artist": "Stereolab Family",
        "tag_artist": "Stereolab",
        "album_artist": "Stereolab Family",
        "album": "Switched On",
        "title": "Alpha",
        "genre": "Indie",
        "year": 1999,
        "year_label": "1999",
        "track_number": 3,
        "disc_number": 2,
        "disc_number_raw": None,
        "total_discs": None,
        "disc_subtitle": None,
        "exception_type": "Non-album rarity",
        "edition": "Bonus",
        "album_rating": 8,
        "reason_label": "Non-album rarity",
        "display_path": r"C:\Music\Stereolab\Loose\Alpha.mp3",
        "duration_seconds": None,
    }]


def test_build_non_album_track_list_uses_one_lexical_root_snapshot_without_filesystem_probes(
    monkeypatch,
):
    from music_app.services import non_album_view_payloads

    snapshot_calls = []

    monkeypatch.setattr(
        non_album_view_payloads,
        "configured_library_root_paths_snapshot",
        lambda config: snapshot_calls.append(config) or (Path(r"X:\SyntheticMusic"),),
    )
    monkeypatch.setattr(
        library_roots,
        "resolve_configured_media_path",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("display-only path shaping must not probe the filesystem")
        ),
    )

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app/library"}
    tracks = build_non_album_track_list(
        [
            {
                "path": r"X:\SyntheticMusic\Mono\Loose Track.flac",
                "album": "!Non album",
                "artist": "Mono",
                "album_artist": "Mono",
                "title": "Loose Track",
                "exception_type": None,
            },
            {
                "path": r"X:\SyntheticMusic\Stereolab\Loose\Rarity.flac",
                "album": "!Non album",
                "artist": "Stereolab",
                "album_artist": "Stereolab",
                "title": "Rarity",
                "exception_type": "Non-album rarity",
            },
        ],
        config=config,
    )

    assert snapshot_calls == [config]
    assert [track["title"] for track in tracks] == ["Loose Track", "Rarity"]
    assert [track["display_path"] for track in tracks] == [
        r"Mono\Loose Track.flac",
        r"Stereolab\Loose\Rarity.flac",
    ]


def test_build_non_album_track_list_accepts_caller_root_snapshot(monkeypatch):
    from music_app.services import non_album_view_payloads

    monkeypatch.setattr(
        non_album_view_payloads,
        "configured_library_root_paths_snapshot",
        lambda _config: (_ for _ in ()).throw(
            AssertionError("caller root snapshot must be reused")
        ),
    )

    tracks = build_non_album_track_list(
        [
            {
                "path": r"X:\SyntheticMusic\Mono\Loose Track.flac",
                "album": "!Non album",
                "artist": "Mono",
                "album_artist": "Mono",
                "title": "Loose Track",
                "exception_type": None,
            },
        ],
        config={"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app/library"},
        configured_root_paths=(Path(r"X:\SyntheticMusic"),),
    )

    assert tracks[0]["display_path"] == r"Mono\Loose Track.flac"


def test_build_album_detail_payload_reads_non_album_album_groups_from_service():
    library_state = {
        "albums": [],
        "file_cache": {
            "mono-rarity": {
                "path": r"C:\Music\Mono\Singles\01 - Com(?).mp3",
                "album": "!Non album",
                "artist": "Mono",
                "album_artist": "Mono",
                "title": "Com(?)",
                "track_number": 1,
                "disc_number": 1,
                "disc_number_raw": "1",
                "year": 2001,
                "edition": "",
                "album_rating": 0,
                "duration_seconds": 125,
                "cover_path": None,
                "remote_cover_url": None,
                "remote_cover_thumbnail_url": None,
                "remote_cover_source": None,
                "remote_cover_source_label": None,
                "remote_cover_album_url": None,
                "remote_cover_width": None,
                "remote_cover_height": None,
                "exception_type": "Non-album rarity",
            },
        },
        "scan_in_progress": False,
    }

    payload = build_album_detail_payload(
        "non-album::mono::type::non-album rarity::",
        library_state=library_state,
    )

    assert payload is not None
    assert payload["name"] == "Non-album rarity"
    assert payload["tracks"][0]["title"] == "Com(?)"


def test_build_album_detail_payload_adds_shared_track_rows_for_non_album_groups():
    track_path = r"C:\Music\Mono\Singles\01 - Com(?).mp3"

    library_state = {
        "albums": [],
        "file_cache": {
            "mono-rarity": {
                "path": track_path,
                "album": "!Non album",
                "artist": "Guest Singer",
                "album_artist": "Mono",
                "title": "Com(?)",
                "track_number": 1,
                "disc_number": 1,
                "disc_number_raw": "1",
                "year": 2001,
                "edition": "",
                "album_rating": 0,
                "duration_seconds": 125,
                "cover_path": None,
                "remote_cover_url": None,
                "remote_cover_thumbnail_url": None,
                "remote_cover_source": None,
                "remote_cover_source_label": None,
                "remote_cover_album_url": None,
                "remote_cover_width": None,
                "remote_cover_height": None,
                "exception_type": "Non-album rarity",
            },
        },
        "scan_in_progress": False,
    }

    payload = build_album_detail_payload(
        "non-album::mono::type::non-album rarity::",
        library_state=library_state,
    )

    assert payload is not None
    assert payload["track_rows"] == [
        {
            "track_ref": track_path,
            "path": track_path,
            "track_number": 1,
            "disc_number": 1,
            "disc_number_raw": "1",
            "total_discs": None,
            "disc_subtitle": None,
            "title": "Com(?)",
            "secondary_artist": "Guest Singer",
            # The same credit as parts, so Album Details can link each credited name to its gallery.
            "secondary_credit": [{"name": "Guest Singer", "join": ""}],
            "title_display": {
                "active_mode": "local_tags",
                "supported_modes": ["local_tags", "provider_title"],
                "provider_title": None,
                "provider_title_state": "unavailable",
                "mismatch_state": "hidden",
                "apply_provider_to_tags_action": {
                    "is_available": False,
                    "action_kind": "apply_provider_title_to_tags",
                    "request_route": None,
                    "request_method": None,
                    "action_state": "noop",
                },
            },
            "duration_seconds": 125,
            "duration_display": "2m 05s",
            "track_preference": {
                "rating": None,
                "love_tier": "off",
                "allowed_actions": {
                    "client_surface_class": "private_web",
                    "can_rate": False,
                    "can_set_love_tier": False,
                },
            },
             "track_stats": {
                 "scrobble_count": 0,
             },
             "track_popularity": {
                 "is_visible": False,
                 "scrobble_count": None,
                 "listener_count": None,
                 "loved_count": None,
                 "match_key": None,
                 "match_coverage_state": "missing",
                 "metric_availability": {
                     "scrobbles": False,
                     "listeners": False,
                     "loved": False,
                },
                "freshness_state": "missing",
                "read_seam": {
                    "source_kind": "lastfm_popularity_snapshot",
                    "visibility_scope": "viewer_scoped_with_crowd_preference",
                    "read_mode": "cache_first",
                    "request_fetch_policy": "never",
                    "background_refresh_policy": "scan_follow_up_or_stale_background",
                },
            },
             "playback_state": {
                 "is_playing_here": False,
                 "is_playing_elsewhere": False,
                "elsewhere_client_kind": None,
                "status_label": "",
                "can_start_here": True,
            },
            "can_edit_preferences": False,
        },
    ]
    assert payload["gallery_list_block"] == {
        "block_kind": "album",
        "album_key": "non-album::mono::type::non-album rarity::",
        "summary": {
            "title": "Non-album rarity",
            "album_artist": "Mono",
            "year": None,
            "album_rating": 0,
            "album_preference": {
                "rating": None,
                "favorite_override": None,
                "is_favorite": False,
                "favorite_source": None,
                "can_edit": False,
                "to_listen": False,
                "is_relisten": False,
                "can_toggle_to_listen": False,
            },
            "tag_album_rating": None,
            "tag_album_rating_source": None,
             "track_count": 1,
             "total_duration_seconds": 125,
             "total_duration_display": "2m 05s",
             "crowd_opinion": {
                 "is_visible": False,
                 "blended_score_10": None,
                 "display_stars": None,
                 "source_count_used": None,
                 "source_count_total": None,
                 "freshness_state": "missing",
             },
             "friends_opinion": {
                 "is_visible": False,
                 "average_rating": None,
                 "rating_count": None,
                 "freshness_state": "missing",
             },
             "album_popularity": {
                 "is_visible": False,
                 "scrobble_count": None,
                 "listener_count": None,
                 "matched_track_count": None,
                 "total_track_count": None,
                 "available_sort_metrics": [],
                 "freshness_state": "missing",
             },
         },
        "track_rows_source": "inline",
        "track_rows": payload["track_rows"],
        "trailing_divider": {
            "total_duration_seconds": 125,
            "total_duration_display": "2m 05s",
        },
    }


_CONTAINER_ALBUM = "Queued Album Rename Fixture"
_CONTAINER_FOLDER = f"C:/Music/E2E Rarity Artist/2026 - {_CONTAINER_ALBUM}"


def _container_library(*, filler_albums: int = 0) -> dict[str, dict[str, object]]:
    file_cache = {
        f"{_CONTAINER_FOLDER}/{number:02d} - Rename Track {number}.mp3": {
            "path": f"{_CONTAINER_FOLDER}/{number:02d} - Rename Track {number}.mp3",
            "album": _CONTAINER_ALBUM,
            "album_artist": "E2E Rarity Artist",
            "track_number": number,
        }
        for number in range(1, 19)
    }
    for album in range(filler_albums):
        for number in range(1, 11):
            path = f"C:/Music/Filler/Album {album:05d}/{number:02d}.mp3"
            file_cache[path] = {"path": path, "album": f"Album {album:05d}", "track_number": number}
    return file_cache


def _blank_album_evidence(library_state: dict[str, object], target_path: str) -> tuple[dict, list]:
    from music_app.services.non_album_view_payloads import album_container_sibling_entries

    cleared = {**library_state["file_cache"][target_path], "album": ""}
    evidence = {**album_container_sibling_entries(library_state, {target_path}), target_path: cleared}
    return cleared, list(evidence.values())


def test_blank_album_edit_evidence_keeps_a_strongly_inferred_track_like_main():
    library_state = {"file_cache": _container_library(filler_albums=3)}
    target_path = f"{_CONTAINER_FOLDER}/02 - Rename Track 2.mp3"

    cleared, evidence = _blank_album_evidence(library_state, target_path)

    assert len(evidence) == 18, "the edited track plus its 17 container siblings, no other album's tracks"
    assert infer_blank_album_membership(cleared, evidence) == _CONTAINER_ALBUM
    full_cache = [*library_state["file_cache"].values(), cleared]
    assert infer_blank_album_membership(cleared, full_cache) == _CONTAINER_ALBUM


def test_blank_album_edit_evidence_includes_a_second_album_sharing_the_folder_like_main():
    file_cache = _container_library()
    intruder_path = f"{_CONTAINER_FOLDER}/99 - Bonus From Elsewhere.mp3"
    # An exception track belongs to no published album, yet main weighed it.
    file_cache[intruder_path] = {
        "path": intruder_path, "album": "A Different Album", "track_number": 3,
        "exception_type": "Single",
    }
    library_state = {"file_cache": file_cache}
    target_path = f"{_CONTAINER_FOLDER}/02 - Rename Track 2.mp3"

    cleared, evidence = _blank_album_evidence(library_state, target_path)

    assert intruder_path in {entry["path"] for entry in evidence}
    assert infer_blank_album_membership(cleared, evidence) is None
    assert infer_blank_album_membership(cleared, [*file_cache.values(), cleared]) is None


def test_album_container_lookup_work_does_not_grow_with_library_size(monkeypatch):
    from music_app.services import non_album_view_payloads

    real_container = non_album_view_payloads._album_container
    calls = {"count": 0}

    def counted_container(path):
        calls["count"] += 1
        return real_container(path)

    monkeypatch.setattr(non_album_view_payloads, "_album_container", counted_container)
    target_path = f"{_CONTAINER_FOLDER}/02 - Rename Track 2.mp3"
    lookup_calls = {}
    for filler_albums in (10, 10_000):
        library_state = {"file_cache": _container_library(filler_albums=filler_albums)}
        non_album_view_payloads.album_container_track_paths(library_state, {target_path})
        calls["count"] = 0
        for _ in range(10):
            paths = non_album_view_payloads.album_container_track_paths(library_state, {target_path})
        lookup_calls[filler_albums] = calls["count"]
        assert len(paths) == 18

        # Publishing a new cache object rebuilds the index once for it.
        library_state["file_cache"] = {**library_state["file_cache"]}
        calls["count"] = 0
        non_album_view_payloads.album_container_track_paths(library_state, {target_path})
        assert calls["count"] == len(library_state["file_cache"]) + 1

    assert lookup_calls == {10: 10, 10_000: 10}, "one container per edited path per lookup, at any library size"


def test_an_albumless_file_whose_only_label_is_the_stale_mixed_one_stays_a_loose_track_without_that_reason():
    """A file never vanishes (6, 2026-11-25): the payloads get only files without an album, and one whose only stored
    label is the obsolete mixed-folder one stays listed, as "Unmarked", never with that reason."""
    from music_app.services.non_album_view_payloads import build_non_album_album_groups, build_non_album_track_list

    entry = {"path": "/library/Artist/Album/01.mp3", "album": "Album", "album_artist": "Artist", "artist": "Artist",
             "title": "Song", "track_number": 1,
             "local_album_membership_problem": "Mixed album metadata in one folder"}

    tracks = build_non_album_track_list([entry], configured_root_paths=())
    assert [track["path"] for track in tracks] == [entry["path"]]
    assert tracks[0]["reason_label"] == "Unmarked"
    assert "Mixed album metadata in one folder" not in repr(tracks)
    groups = build_non_album_album_groups([entry])
    assert len(groups) == 1 and "Mixed album metadata in one folder" not in repr(groups)
