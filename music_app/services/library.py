from __future__ import annotations
from collections import Counter
from collections.abc import Collection, Iterable
from copy import deepcopy
from difflib import SequenceMatcher
from pathlib import Path
import re
import os
import unicodedata
from music_app.models.library import Album, Track
from music_app.services import foreground_requests
from music_app.services.move_planner import build_move_availability_payload
from music_app.services.library_roots import (
    build_root_provenance_payload,
    open_directory_ref,
    summarize_root_provenance_payloads,
)
from music_app.services.client_surfaces import resolve_client_surface_class
from music_app.services.album_note_read_seams import (
    build_album_note_payload,
    build_visible_album_notes_payload,
)
from music_app.services.album_box_folders import join_box_discs
from music_app.services.album_disc_titles import join_disc_marked_titles
from music_app.services.album_title_typos import join_title_typos
from music_app.services.album_display_metadata import (
    album_display_title,
    album_display_year,
    build_album_display_metadata_payload,
    has_album_display_metadata_values,
)
from music_app.services.artist_credits import deduplicate_repeated_album_artist_members, track_artist_credit_members
from music_app.services.listen_through import (
    album_top_item_visible_for_viewer,
    default_album_preference_overlay,
    default_top_viewer_overlay,
    filter_album_top_items_for_viewer,
    normalize_album_preference_overlay,
    normalize_top_viewer_overlay,
)
from music_app.services.opinion_read_seams import (
    build_album_popularity_payload,
    build_crowd_opinion_payload,
    build_friends_opinion_payload,
    build_track_popularity_payload,
    resolve_viewer_opinion_preferences,
)
from music_app.services.page_resource_seams import build_album_page_seam
from music_app.services.track_rows import (
    build_album_gallery_list_block,
    build_track_rows,
)
from music_app.services.track_preferences import default_track_preference_overlay, strip_private_track_rows
from music_app.services.shared_songs import duplicate_card_text as _normalized_duplicate_card_text, share_a_song
from music_app.services.utils import DISC_PART_FOLDER_WORDS, safe_int, format_duration, repair_display_text
from music_app.services.metadata import normalize_exception_value

_NON_ALBUM_ALBUM_VALUE_RE = re.compile(r"^[!\-\s\[\(]*non[\s\-_]*album(?:\b.*)?$", re.IGNORECASE)
_DISC_FOLDER_RE = re.compile(r"(?<![A-Za-z0-9])(?:cd|disc|disk)\s*[-_.]?\s*(\d{1,2})(?![A-Za-z0-9])", re.IGNORECASE)
# A folder named only by a disc ordinal ("2", "Part 2", "Часть 2", "Teil 2").
# Such siblings form one album only when every track's disc tag matches.
_DISC_ORDINAL_FOLDER_RE = re.compile(
    rf"(?:(?:{DISC_PART_FOLDER_WORDS})\.?\s*[-_.]?\s*)?(\d{{1,2}})",
    re.IGNORECASE,
)
_VARIOUS_ARTIST_KEYS = {"va", "v.a.", "various artists", "various artist", "various"}
_FEATURE_ARTIST_SPLIT_RE = re.compile(r"\s+(?:feat\.?|featuring|with|vs|x)\s+", re.IGNORECASE)
_SPLIT_ARTIST_SPLIT_RE = re.compile(
    r"\s+(?:and|\u0438)\s+|(?:\s*&\s*)|\s+/\s+|;|,",
    re.IGNORECASE,
)
_ARTIST_PUNCT_TRANSLATION = str.maketrans({
    "\u2018": "'",
    "\u2019": "'",
    "\u201b": "'",
    "\u2032": "'",
    "\u02bc": "'",
    "\u00b4": "'",
    "`": "'",
})
_COLLAB_REMAINDER_PREFIXES = (",", "&", "feat", "featuring", "with", "vs", "x", "/", ";", "\u0438")

def _is_loose_track_album_value(value: object) -> bool:
    text = " ".join(str(value or "").strip().split())
    if not text:
        return False
    return bool(_NON_ALBUM_ALBUM_VALUE_RE.match(text))


def _normalize_artist_key(value: object) -> str:
    text = " ".join(str(value or "").strip().split())
    return text.translate(_ARTIST_PUNCT_TRANSLATION).casefold()


def _is_various_artist(value: object) -> bool:
    return _normalize_artist_key(value) in _VARIOUS_ARTIST_KEYS


def _compact_artist_key(value: object) -> str:
    return re.sub(r"[\W_]+", "", _normalize_artist_key(value), flags=re.UNICODE)


def _are_probable_artist_typos(left: object, right: object) -> bool:
    left_text = str(left or "").strip()
    right_text = str(right or "").strip()
    if not left_text or not right_text or _normalize_artist_key(left_text) == _normalize_artist_key(right_text):
        return False
    left_compact = _compact_artist_key(left_text)
    right_compact = _compact_artist_key(right_text)
    if not left_compact or not right_compact:
        return False
    if left_compact[0] != right_compact[0]:
        return False
    if abs(len(left_compact) - len(right_compact)) > 2:
        return False
    return SequenceMatcher(None, left_compact, right_compact).ratio() >= 0.9


def _is_collaboration_variant(value: object, base: object) -> bool:
    value_key = _normalize_artist_key(value)
    base_key = _normalize_artist_key(base)
    if not value_key or not base_key or value_key == base_key:
        return False
    if not value_key.startswith(base_key):
        return False
    raw_remainder = value_key[len(base_key):]
    remainder = raw_remainder.strip()
    if remainder.startswith("/") and not raw_remainder[:1].isspace():
        # 'To/Die/For' and 'AC/DC' are one name; only 'Owner / Guest' credits two.
        return False
    return any(remainder.startswith(prefix) for prefix in _COLLAB_REMAINDER_PREFIXES)


def _normalize_display_artist_name(value: object) -> str:
    return repair_display_text(str(value or "")) or str(value or "")


# Owner, 2026-12-01: an album is a split when its tracks, in disc and track order, form two consecutive
# blocks of one artist each, and each block holds at least this share of the album's tracks ("half or so")
# and at least two tracks (a two-track single by two artists is no split release).
SPLIT_RELEASE_MIN_BLOCK_SHARE = 0.4
SPLIT_RELEASE_MIN_BLOCK_TRACKS = 2


def split_release_artists(ordered_track_artists: Iterable[object]) -> tuple[str, str] | None:
    """The two artists of a split release, in track order, or None.

    ``ordered_track_artists`` is the album's track artists in disc and track order (one artist per track;
    a track with no single artist, a third artist, interleaved blocks or a block under
    ``SPLIT_RELEASE_MIN_BLOCK_SHARE`` of the tracks makes the album no split)."""
    keys: list[str] = []
    names: dict[str, str] = {}
    for value in ordered_track_artists:
        name = _normalize_display_artist_name(value).strip()
        key = _normalize_artist_key(name)
        if not key or _is_various_artist(name):
            return None
        names.setdefault(key, name)
        keys.append(key)
    if len(names) != 2:
        return None
    boundary = next(index for index, key in enumerate(keys) if key != keys[0])
    if any(key == keys[0] for key in keys[boundary:]):
        return None  # the artists interleave
    smaller_block = min(boundary, len(keys) - boundary)
    if smaller_block < max(SPLIT_RELEASE_MIN_BLOCK_TRACKS, SPLIT_RELEASE_MIN_BLOCK_SHARE * len(keys)):
        return None
    return names[keys[0]], names[keys[boundary]]


def split_album_artist_members(value: object) -> list[str]:
    text = _normalize_display_artist_name(value).strip()
    if not text or _is_various_artist(text):
        return []
    if _FEATURE_ARTIST_SPLIT_RE.search(text):
        return []
    parts = [part.strip() for part in _SPLIT_ARTIST_SPLIT_RE.split(text) if part and part.strip()]
    unique_parts = []
    seen = set()
    for part in parts:
        normalized = _normalize_artist_key(part)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        unique_parts.append(part)
    return unique_parts if len(unique_parts) >= 2 else []


def _canonicalize_artist_names(names: list[str]) -> tuple[list[str], Counter[str]]:
    canonical_names: list[str] = []
    counts: Counter[str] = Counter()
    for raw_name in names:
        name = _normalize_display_artist_name(raw_name).strip()
        if not name or _is_various_artist(name):
            continue
        collaboration_match = next((
            existing for existing in canonical_names
            if _is_collaboration_variant(name, existing)
        ), None)
        if collaboration_match:
            counts[collaboration_match] += 1
            continue
        simpler_match = next((
            existing for existing in canonical_names
            if _is_collaboration_variant(existing, name)
        ), None)
        if simpler_match:
            counts[name] += counts.pop(simpler_match, 0) + 1
            canonical_names = [name if existing == simpler_match else existing for existing in canonical_names]
            continue
        match = next((
            existing for existing in canonical_names
            if _normalize_artist_key(existing) == _normalize_artist_key(name) or _are_probable_artist_typos(existing, name)
        ), None)
        canonical = match or name
        if not match:
            canonical_names.append(name)
        counts[canonical] += 1
    return canonical_names, counts


def _format_shared_album_artist(member_artists: list[str]) -> str:
    if len(member_artists) > 3:
        return "Various Artists"
    if member_artists:
        combined_artist = " / ".join(member_artists)
        deduplicated_members = deduplicate_repeated_album_artist_members(
            combined_artist
        )
        return (
            " / ".join(deduplicated_members)
            if deduplicated_members
            else combined_artist
        )
    return "Various Artists"


def _main_disc_entries(entries: list[dict[str, object]]) -> list[dict[str, object]]:
    if not entries:
        return []
    disc_numbers = [
        safe_int(entry.get("disc_number"))
        for entry in entries
        if safe_int(entry.get("disc_number")) is not None
    ]
    if not disc_numbers:
        return list(entries)
    main_disc = min(disc_numbers)
    return [
        entry for entry in entries
        if safe_int(entry.get("disc_number")) == main_disc
    ] or list(entries)


def _feature_style_album_override(
    entries: list[dict[str, object]],
    primary_artist: str,
    distinct_track_artists: list[str],
) -> bool:
    primary_artist = _normalize_display_artist_name(primary_artist).strip()
    if not primary_artist or not distinct_track_artists:
        return False
    main_disc_track_artists = [
        _normalize_display_artist_name(entry.get("artist")).strip()
        for entry in _main_disc_entries(entries)
        if str(entry.get("artist") or "").strip()
    ]
    canonical_main_disc_artists, _main_disc_counts = _canonicalize_artist_names(main_disc_track_artists)
    differing_artists = [
        artist for artist in canonical_main_disc_artists
        if artist and _normalize_artist_key(artist) != _normalize_artist_key(primary_artist)
    ]
    if not (1 <= len(differing_artists) <= 4):
        return False
    return all(_is_collaboration_variant(artist, primary_artist) for artist in differing_artists)


def _one_off_guest_album_override(
    dominant_track_artist: str,
    track_artist_counts: Counter[str],
) -> bool:
    dominant_track_artist = _normalize_display_artist_name(dominant_track_artist).strip()
    if not dominant_track_artist or not track_artist_counts:
        return False
    dominant_key = _normalize_artist_key(dominant_track_artist)
    dominant_count = next(
        (
            int(count or 0)
            for artist, count in track_artist_counts.items()
            if _normalize_artist_key(artist) == dominant_key
        ),
        0,
    )
    if dominant_count < 2:
        return False
    guest_counts = [
        int(count or 0)
        for artist, count in track_artist_counts.items()
        if _normalize_artist_key(artist) != dominant_key
    ]
    if not guest_counts:
        return False
    if any(count != 1 for count in guest_counts):
        return False
    return dominant_count > sum(guest_counts)


def _dominant_track_artist(track_artist_counts: Counter[str]) -> str:
    if not track_artist_counts:
        return ""
    return max(
        track_artist_counts,
        key=lambda artist: (
            int(track_artist_counts.get(artist, 0)),
            -len(str(artist or "")),
            str(artist or "").casefold(),
        ),
    )


def _classify_album_artists(entries: list[dict[str, object]]) -> tuple[bool, str, list[str]]:
    physical_compilation_states = {
        entry["compilation_tag"]
        for entry in entries
        if type(entry.get("compilation_tag")) is bool
    }
    persisted_compilation_states = {
        entry.get("is_compilation")
        for entry in entries
        if type(entry.get("is_compilation")) is bool
    }
    persisted_compilation_state = (
        next(iter(persisted_compilation_states))
        if len(persisted_compilation_states) == 1
        else None
    )
    if physical_compilation_states:
        # A positive track-level compilation flag must not become an inferred split.
        persisted_compilation_state = True in physical_compilation_states

    def compilation_state(inferred_state: bool) -> bool:
        if persisted_compilation_state is None:
            return inferred_state
        return inferred_state and persisted_compilation_state

    album_artist_values = [
        _normalize_display_artist_name(entry.get("album_artist")).strip()
        for entry in entries
        if str(entry.get("album_artist") or "").strip()
    ]
    disc_numbers = {
        disc_number
        for entry in entries
        if (disc_number := safe_int(entry.get("disc_number"))) is not None
    }
    main_disc_album_artist_values = [
        _normalize_display_artist_name(entry.get("album_artist")).strip()
        for entry in _main_disc_entries(entries)
        if str(entry.get("album_artist") or "").strip()
    ]
    main_disc_album_artist_keys = {
        _normalize_artist_key(value)
        for value in main_disc_album_artist_values
        if value
    }
    main_disc_album_artist = (
        main_disc_album_artist_values[0]
        if (
            len(disc_numbers) > 1
            and len(main_disc_album_artist_keys) == 1
            and main_disc_album_artist_values
            and not _is_various_artist(main_disc_album_artist_values[0])
        )
        else ""
    )
    track_artist_values = []
    for entry in entries:
        structured_artists = entry.get("artists")
        if isinstance(structured_artists, (list, tuple)) and any(str(artist or "").strip() for artist in structured_artists):
            track_artist_values.extend(
                _normalize_display_artist_name(artist).strip()
                for artist in structured_artists
                if str(artist or "").strip()
            )
        elif str(entry.get("artist") or "").strip():
            track_artist_values.append(
                _normalize_display_artist_name(entry.get("artist")).strip()
            )
    canonical_track_artists, track_artist_counts = _canonicalize_artist_names(track_artist_values)
    distinct_track_artists = [artist for artist in canonical_track_artists if artist]
    total_tracks = sum(track_artist_counts.values())
    top_artist_count = max(track_artist_counts.values()) if track_artist_counts else 0
    top_artist_share = (top_artist_count / total_tracks) if total_tracks else 1
    significant_artist_count = sum(1 for count in track_artist_counts.values() if count >= 2)
    normalized_album_artist_keys = {
        _normalize_artist_key(value)
        for value in album_artist_values
        if value
    }
    unanimous_album_artist = (
        main_disc_album_artist
        if main_disc_album_artist
        else (
            album_artist_values[0]
            if len(normalized_album_artist_keys) == 1 and album_artist_values
            else ""
        )
    )
    explicit_various = (
        not main_disc_album_artist
        and any(_is_various_artist(value) for value in album_artist_values)
    )
    album_artist_members = (
        split_album_artist_members(unanimous_album_artist)
        if unanimous_album_artist
        else []
    )
    matched_album_artist_members = [
        member for member in album_artist_members
        if any(_normalize_artist_key(member) == _normalize_artist_key(track_artist) or _are_probable_artist_typos(member, track_artist) for track_artist in distinct_track_artists)
    ]
    # A single-performer subset keeps its physical VA credit, but its logical
    # owner must agree between Edit Tags and the next scan. A known absent tag
    # is stronger evidence than an older derived compilation classification.
    known_compilation_tags = all("compilation_tag" in entry for entry in entries)
    positive_compilation = True in physical_compilation_states or (
        not known_compilation_tags and persisted_compilation_state is True
    )
    if explicit_various and not positive_compilation and len(distinct_track_artists) == 1:
        solo_artist = distinct_track_artists[0]
        if (not _is_various_artist(solo_artist) and solo_artist.casefold() != "unknown artist"
                and len(track_artist_credit_members(solo_artist, solo_artist)) == 1):
            return False, solo_artist, [solo_artist]

    dominant_track_artist = _dominant_track_artist(track_artist_counts)
    if explicit_various and not positive_compilation and len(distinct_track_artists) == 2 and all(
        not _is_various_artist(artist) and artist.casefold() != "unknown artist"
        for artist in distinct_track_artists
    ) and not _one_off_guest_album_override(dominant_track_artist, track_artist_counts):
        return compilation_state(True), _format_shared_album_artist(distinct_track_artists), distinct_track_artists
    if len(distinct_track_artists) >= 2 and any(
        str(entry.get("album_type") or "").strip().casefold() == "split"
        for entry in entries
    ):
        members = matched_album_artist_members if len(matched_album_artist_members) >= 2 else distinct_track_artists
        return compilation_state(True), _format_shared_album_artist(members), members
    primary_artist = main_disc_album_artist or next(
        (value for value in album_artist_values if value.strip()),
        "",
    )
    if not primary_artist and distinct_track_artists:
        primary_artist = distinct_track_artists[0]
    override_primary_artist = primary_artist
    if not override_primary_artist or _is_various_artist(override_primary_artist):
        override_primary_artist = dominant_track_artist

    allow_dominant_artist_override = (
        not unanimous_album_artist
        or len(matched_album_artist_members) >= 2
        or (
            not explicit_various
            and _normalize_artist_key(unanimous_album_artist)
            == _normalize_artist_key(dominant_track_artist)
        )
    )
    if (
        allow_dominant_artist_override
        and dominant_track_artist
        and _one_off_guest_album_override(dominant_track_artist, track_artist_counts)
    ):
        return compilation_state(False), dominant_track_artist, [dominant_track_artist]

    if (
        not explicit_various
        and override_primary_artist
        and (
            not unanimous_album_artist
            or _normalize_artist_key(override_primary_artist)
            == _normalize_artist_key(unanimous_album_artist)
        )
        and _feature_style_album_override(entries, override_primary_artist, distinct_track_artists)
    ):
        return compilation_state(False), override_primary_artist, [override_primary_artist]

    is_shared_album = explicit_various
    if not is_shared_album and len(distinct_track_artists) >= 2:
        is_shared_album = bool(
            len(matched_album_artist_members) >= 2
            or significant_artist_count >= 2
            or top_artist_share <= 0.7
        )

    if not is_shared_album:
        repeated_album_artist_members = deduplicate_repeated_album_artist_members(primary_artist)
        if repeated_album_artist_members:
            return (
                compilation_state(False),
                " / ".join(repeated_album_artist_members),
                repeated_album_artist_members,
            )
        return (
            compilation_state(False),
            primary_artist or "Unknown Artist",
            [primary_artist or "Unknown Artist"],
        )

    album_artist_matches_track = any(
        _normalize_artist_key(unanimous_album_artist) == _normalize_artist_key(track_artist)
        for track_artist in distinct_track_artists
    )
    honor_unanimous_album_artist = bool(unanimous_album_artist) and (
        persisted_compilation_state is not False
        or explicit_various
        or (len(album_artist_members) < 2 and not album_artist_matches_track)
    )
    display_member_artists = matched_album_artist_members or distinct_track_artists
    member_artists = display_member_artists
    if honor_unanimous_album_artist:
        if len(album_artist_members) >= 2:
            member_artists = album_artist_members
        elif explicit_various:
            member_artists = []
        else:
            member_artists = [unanimous_album_artist]
    display_album_artist = (
        unanimous_album_artist
        if (
            honor_unanimous_album_artist
            and not explicit_various
        )
        else "Various Artists"
        if explicit_various
        else _format_shared_album_artist(display_member_artists)
    )
    if (
        display_album_artist == "Various Artists"
        and not explicit_various
        and persisted_compilation_state is not True
        and len(display_member_artists) <= 3
        and display_member_artists
    ):
        display_album_artist = _format_shared_album_artist(display_member_artists)
        member_artists = display_member_artists
    return (
        compilation_state(True),
        display_album_artist or "Various Artists",
        member_artists,
    )


def _album_key(album_artist: str, album_name: str, edition: str | None = None, year: object | None = None) -> str:
    parts = [album_artist.strip().lower(), album_name.strip().lower()]
    edition_text = (edition or '').strip()
    if edition_text:
        parts.append(edition_text.lower())
    if year is not None and str(year).strip():
        parts.extend(["year", str(year).strip().lower()])
    return '::'.join(parts)


def album_separate_release_key(album_artist: str, album_name: str, edition: str | None = None) -> str:
    return _album_key(album_artist, album_name, edition)


def disc_folder_number(path_value: object) -> int | None:
    """The disc number the file's own folder names ("CD1", "Disc 2", "CD3 - Instrumental Tracks"), or None for a
    file in any other folder. Read from the path alone."""
    raw_path = str(path_value or "").strip()
    # A save asks this of every song several times: the path stays text, as a Path object costs many times the search.
    folder = os.path.basename(os.path.dirname(os.path.normpath(raw_path))) if raw_path else ""
    match = _DISC_FOLDER_RE.search(folder)
    return int(match.group(1)) if match else None


def _track_album_container(path_value: object) -> str:
    raw_path = str(path_value or "").strip()
    if not raw_path:
        return ""
    normalized_path = os.path.normpath(raw_path)
    path = path_value if isinstance(path_value, Path) and str(path_value) == normalized_path else Path(normalized_path)
    parent = path.parent
    if _DISC_FOLDER_RE.search(parent.name) and parent.parent != parent:
        parent = parent.parent
    return str(parent).strip()


def _album_bucket_metadata(album_name: object, edition: object) -> tuple[str, str]:
    raw_album_name = str(album_name or "")
    display_album_name = repair_display_text(raw_album_name) or raw_album_name
    raw_edition = str(edition or "").strip()
    display_edition = (repair_display_text(raw_edition) or raw_edition) if raw_edition else ""
    return display_album_name.strip().casefold(), display_edition.strip().casefold()


def _contextual_album_containers(
    rows: list[tuple[object, object, object, object]],
    *,
    cooperative: bool = False,
) -> list[str]:
    containers: list[str] = []
    containers_by_literal_parent: dict[tuple[bool, str], str] = {}
    for count, (path, _disc, _album, _edition) in enumerate(rows, start=1):
        _cooperative_album_build_yield(count, enabled=cooperative)
        raw_path = str(path)
        separator_index = max(raw_path.rfind("/"), raw_path.rfind("\\"))
        literal_parent = (
            separator_index >= 0,
            raw_path[:separator_index] if separator_index >= 0 else raw_path,
        )
        if literal_parent not in containers_by_literal_parent:
            containers_by_literal_parent[literal_parent] = _track_album_container(path)
        containers.append(containers_by_literal_parent[literal_parent])
    numeric_groups: dict[
        tuple[str, str, str],
        dict[str, list[tuple[int, int, bool]]],
    ] = {}
    parent_paths: dict[tuple[str, str, str], str] = {}

    for index, (path_value, disc_number, album_name, edition) in enumerate(rows):
        _cooperative_album_build_yield(index + 1, enabled=cooperative)
        raw_path = str(path_value or "").strip()
        if not raw_path:
            continue
        normalized_path = os.path.normpath(raw_path)
        path = path_value if isinstance(path_value, Path) and str(path_value) == normalized_path else Path(normalized_path)
        folder = path.parent
        ordinal_match = _DISC_ORDINAL_FOLDER_RE.fullmatch(folder.name.strip())
        if ordinal_match is None or folder.parent == folder:
            continue

        ordinal = int(ordinal_match.group(1))
        parent_path = str(folder.parent).strip()
        album_key, edition_key = _album_bucket_metadata(album_name, edition)
        group_key = (os.path.normcase(parent_path), album_key, edition_key)
        folder_key = os.path.normcase(str(folder))
        numeric_groups.setdefault(group_key, {}).setdefault(folder_key, []).append(
            (index, ordinal, safe_int(disc_number) == ordinal)
        )
        parent_paths.setdefault(group_key, parent_path)

    for group_key, folders in numeric_groups.items():
        ordinals = {
            ordinal
            for folder_rows in folders.values()
            for _index, ordinal, _matches in folder_rows
        }
        if len(folders) < 2 or len(ordinals) < 2:
            continue
        if not all(
            matches
            for folder_rows in folders.values()
            for _index, _ordinal, matches in folder_rows
        ):
            continue
        for folder_rows in folders.values():
            for index, _ordinal, _matches in folder_rows:
                containers[index] = parent_paths[group_key]

    return containers




def _track_to_dict(track: Track) -> dict[str, object]:
    return {
        "path": str(track.path) if track.path is not None else None,
        "title": track.title,
        "track_number": track.track_number,
        "disc_number": track.disc_number,
        "disc_number_raw": track.disc_number_raw,
        "total_discs": getattr(track, "total_discs", None),
        "disc_subtitle": getattr(track, "disc_subtitle", None),
        "artist": track.artist,
        "album": track.album,
        "album_artist": track.album_artist,
        "genre": getattr(track, "genre", None),
        "year": track.year,
        "release_date": getattr(track, "release_date", None),
        "edition": track.edition,
        "album_type": getattr(track, "album_type", None),
        "album_rating": int(track.album_rating or 0),
        "exception_type": track.exception_type,
        "custom_collection_name": getattr(track, "custom_collection_name", ""),
        "cover_path": str(track.cover_path) if track.cover_path else None,
        "cover_revision": getattr(track, "cover_revision", None),
        "local_cover_width": getattr(track, "local_cover_width", None),
        "local_cover_height": getattr(track, "local_cover_height", None),
        "remote_cover_url": getattr(track, "remote_cover_url", None),
        "remote_cover_thumbnail_url": getattr(track, "remote_cover_thumbnail_url", None),
        "remote_cover_source": getattr(track, "remote_cover_source", None),
        "remote_cover_source_label": getattr(track, "remote_cover_source_label", None),
        "remote_cover_album_url": getattr(track, "remote_cover_album_url", None),
        "remote_cover_width": getattr(track, "remote_cover_width", None),
        "remote_cover_height": getattr(track, "remote_cover_height", None),
        "duration_seconds": track.duration_seconds,
        "cue_segment_ref": getattr(track, "cue_segment_ref", None),
        "source_kind": getattr(track, "source_kind", None),
        "track_preference_overlay": getattr(track, "track_preference_overlay", None),
        "playback_state_overlay": getattr(track, "playback_state_overlay", None),
        "track_scrobble_count": getattr(track, "track_scrobble_count", None),
        "track_popularity": getattr(track, "track_popularity", None),
        "library_root_id": getattr(track, "library_root_id", None),
        "library_root_category": getattr(track, "library_root_category", None),
        "root_provenance": getattr(track, "root_provenance", None),
    }


def _build_album_detail_track_payloads(
    album: Album,
    *,
    client_surface_class: object,
    viewer_opinion_preferences: dict[str, object],
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    tracks = album.tracks
    sources = get_album_duplicate_sources(album)
    if sources:
        # The first copy holding this album's tracks; copies of one folder differ by file, not folder.
        own_paths = {os.path.normcase(str(track.path)) for track in tracks}
        source_paths = next(
            paths for source in sources
            if (paths := {os.path.normcase(str(track["path"])) for track in source["tracks"]}) & own_paths
        )
        tracks = [track for track in tracks if os.path.normcase(str(track.path)) in source_paths]
    track_payloads = [_track_to_dict(track) for track in tracks]
    track_rows = build_track_rows(
        tracks,
        album=album,
        client_surface_class=client_surface_class,
        viewer_opinion_preferences=viewer_opinion_preferences,
    )
    return track_payloads, track_rows


def _strip_private_track_payloads(track_payloads: object) -> list[dict[str, object]]:
    if not isinstance(track_payloads, list):
        return []

    sanitized_tracks: list[dict[str, object]] = []
    for track_payload in track_payloads:
        if not isinstance(track_payload, dict):
            continue
        sanitized_track = dict(track_payload)
        sanitized_track["track_preference_overlay"] = None
        sanitized_track["track_preference"] = default_track_preference_overlay()
        sanitized_track["can_edit_preferences"] = False
        sanitized_track["playback_state_overlay"] = None
        sanitized_track["track_scrobble_count"] = None
        sanitized_track["track_popularity"] = _hidden_track_popularity_payload()
        sanitized_tracks.append(sanitized_track)
    return sanitized_tracks


def _album_tag_rating(value: object) -> int | None:
    # 0 is how taggers (and this app) store "not rated": it is no rating at all.
    return safe_int(value) or None


def _album_preference_to_dict() -> dict[str, object]:
    return default_album_preference_overlay()


def _top_viewer_overlay_to_dict() -> dict[str, object]:
    return default_top_viewer_overlay()


def _hidden_crowd_opinion_payload() -> dict[str, object]:
    return build_crowd_opinion_payload({})


def _hidden_friends_opinion_payload() -> dict[str, object]:
    return build_friends_opinion_payload({})


def _hidden_album_popularity_payload() -> dict[str, object]:
    return build_album_popularity_payload({})


def _hidden_track_popularity_payload() -> dict[str, object]:
    return build_track_popularity_payload({})


def _strip_public_track_rows(track_rows: object) -> list[dict[str, object]]:
    sanitized_rows = strip_private_track_rows(track_rows)
    for sanitized_row in sanitized_rows:
        sanitized_row["track_popularity"] = _hidden_track_popularity_payload()
    return sanitized_rows


def _freeze_payload_signature(value: object) -> object:
    if isinstance(value, dict):
        return tuple(
            (str(key), _freeze_payload_signature(item_value))
            for key, item_value in sorted(value.items(), key=lambda item: str(item[0]))
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_payload_signature(item) for item in value)
    if isinstance(value, set):
        return tuple(sorted(_freeze_payload_signature(item) for item in value))
    return value


def strip_private_album_preference_overlays(album_payload: dict[str, object]) -> dict[str, object]:
    if not isinstance(album_payload, dict):
        return {}

    sanitized_payload = dict(album_payload)
    sanitized_payload.pop("album_note", None)
    sanitized_payload.pop("visible_album_notes", None)
    sanitized_payload["album_preference"] = _album_preference_to_dict()
    sanitized_payload["top_viewer_overlay"] = _top_viewer_overlay_to_dict()
    sanitized_payload["crowd_opinion"] = _hidden_crowd_opinion_payload()
    sanitized_payload["friends_opinion"] = _hidden_friends_opinion_payload()
    sanitized_payload["album_popularity"] = _hidden_album_popularity_payload()
    if "tracks" in sanitized_payload:
        sanitized_payload["tracks"] = _strip_private_track_payloads(sanitized_payload.get("tracks"))
    sanitized_payload["track_rows"] = _strip_public_track_rows(sanitized_payload.get("track_rows"))

    gallery_list_block = sanitized_payload.get("gallery_list_block")
    if isinstance(gallery_list_block, dict):
        sanitized_gallery_list_block = dict(gallery_list_block)
        summary = sanitized_gallery_list_block.get("summary")
        if isinstance(summary, dict):
            sanitized_summary = dict(summary)
            sanitized_summary["album_preference"] = _album_preference_to_dict()
            sanitized_summary["crowd_opinion"] = _hidden_crowd_opinion_payload()
            sanitized_summary["friends_opinion"] = _hidden_friends_opinion_payload()
            sanitized_summary["album_popularity"] = _hidden_album_popularity_payload()
            sanitized_gallery_list_block["summary"] = sanitized_summary
        sanitized_gallery_list_block["track_rows"] = _strip_public_track_rows(
            sanitized_gallery_list_block.get("track_rows")
        )
        sanitized_payload["gallery_list_block"] = sanitized_gallery_list_block

    duplicate_sources = sanitized_payload.get("duplicate_sources")
    if isinstance(duplicate_sources, list):
        sanitized_sources: list[dict[str, object]] = []
        for duplicate_source in duplicate_sources:
            if not isinstance(duplicate_source, dict):
                continue
            sanitized_source = dict(duplicate_source)
            sanitized_source["tracks"] = _strip_private_track_payloads(sanitized_source.get("tracks"))
            sanitized_sources.append(sanitized_source)
        sanitized_payload["duplicate_sources"] = sanitized_sources

    return sanitized_payload


def _finalize_album_payload_for_viewer(
    payload: dict[str, object],
    *,
    public_safe: bool,
) -> dict[str, object]:
    return strip_private_album_preference_overlays(payload) if public_safe else payload


def _album_tag_rating_source(tag_album_rating: object) -> str | None:
    return "file_tag" if _album_tag_rating(tag_album_rating) is not None else None


def _preview_open_directory_refs(album: Album) -> list[str]:
    """The album's folders as `open_directory_ref` values (a track in each, and how far up)."""
    cached_refs = getattr(album, "_cached_preview_open_directory_refs", None)
    if isinstance(cached_refs, list):
        return list(cached_refs)

    refs: list[str] = []
    seen: set[str] = set()
    tracks = list(getattr(album, "tracks", []) or [])
    directories = _contextual_album_containers([
        (
            getattr(track, "path", None),
            getattr(track, "disc_number", None),
            getattr(track, "album", None),
            getattr(track, "edition", None),
        )
        for track in tracks
    ])
    for track, directory in zip(tracks, directories):
        directory_key = directory.casefold()
        if not directory or directory_key in seen:
            continue
        reference = open_directory_ref(getattr(track, "path", None), directory)
        if reference:
            seen.add(directory_key)
            refs.append(reference)

    setattr(album, "_cached_preview_open_directory_refs", list(refs))
    return refs


def _album_payload_signature_core(
    album: Album,
    *,
    viewer_opinion_preferences: dict[str, object],
) -> tuple[object, ...]:
    return (
        getattr(album, "key", None),
        getattr(album, "name", None),
        getattr(album, "album_artist", None),
        tuple(getattr(album, "artists", []) or []),
        bool(getattr(album, "is_compilation", False)),
        str(getattr(album, "cover_path", "") or ""),
        str(getattr(album, "cover_revision", "") or "").strip() or None,
        getattr(album, "cover_selection_origin", None),
        getattr(album, "cover_selection_provenance", None),
        getattr(album, "local_cover_width", None),
        getattr(album, "local_cover_height", None),
        getattr(album, "remote_cover_url", None),
        getattr(album, "remote_cover_thumbnail_url", None),
        getattr(album, "remote_cover_source", None),
        getattr(album, "remote_cover_source_label", None),
        getattr(album, "remote_cover_album_url", None),
        getattr(album, "remote_cover_width", None),
        getattr(album, "remote_cover_height", None),
        getattr(album, "year", None),
        getattr(album, "release_date", None),
        getattr(album, "edition", None),
        int(getattr(album, "album_rating", 0) or 0),
        getattr(album, "total_duration_seconds", None),
        getattr(album, "library_root_id", None),
        getattr(album, "library_root_category", None),
        repr(getattr(album, "root_provenance", None)),
        repr(getattr(album, "album_display_metadata", None)),
        repr(getattr(album, "crowd_opinion", None)),
        repr(getattr(album, "friends_opinion", None)),
        repr(getattr(album, "album_popularity", None)),
        tuple(sorted(viewer_opinion_preferences.items())),
    )


def _album_preview_payload_signature(
    album: Album,
    *,
    viewer_opinion_preferences: dict[str, object],
    include_album_note_seams: bool,
    album_note_payload: object,
    visible_album_notes_payload: object,
    move_availability: object = None,
) -> tuple[object, ...]:
    return (
        *_album_payload_signature_core(
            album,
            viewer_opinion_preferences=viewer_opinion_preferences,
        ),
        len(getattr(album, "tracks", []) or []),
        tuple(_preview_open_directory_refs(album)),
        include_album_note_seams,
        _freeze_payload_signature(album_note_payload),
        _freeze_payload_signature(visible_album_notes_payload),
        _freeze_payload_signature(move_availability),
    )


def _album_payload_signature(
    album: Album,
    *,
    client_surface_class: object,
    viewer_opinion_preferences: dict[str, object],
    move_availability: object,
    album_note_payload: object,
    visible_album_notes_payload: object,
) -> tuple[object, ...]:
    return (
        client_surface_class,
        *_album_payload_signature_core(
            album,
            viewer_opinion_preferences=viewer_opinion_preferences,
        ),
        tuple(
            _album_payload_track_signature(track)
            for track in getattr(album, "tracks", []) or []
        ),
        _freeze_payload_signature(move_availability),
        _freeze_payload_signature(album_note_payload),
        _freeze_payload_signature(visible_album_notes_payload),
    )


def _album_payload_track_signature(track: Track) -> tuple[object, ...]:
    return (
        str(getattr(track, "path", "") or ""),
        getattr(track, "title", None),
        getattr(track, "track_number", None),
        getattr(track, "disc_number", None),
        getattr(track, "disc_number_raw", None),
        getattr(track, "total_discs", None),
        getattr(track, "disc_subtitle", None),
        getattr(track, "artist", None),
        getattr(track, "album", None),
        getattr(track, "album_artist", None),
        getattr(track, "genre", None),
        getattr(track, "year", None),
        getattr(track, "release_date", None),
        getattr(track, "edition", None),
        int(getattr(track, "album_rating", 0) or 0),
        getattr(track, "exception_type", None),
        str(getattr(track, "cover_path", "") or ""),
        str(getattr(track, "cover_revision", "") or "").strip() or None,
        getattr(track, "local_cover_width", None),
        getattr(track, "local_cover_height", None),
        getattr(track, "remote_cover_url", None),
        getattr(track, "remote_cover_thumbnail_url", None),
        getattr(track, "remote_cover_source", None),
        getattr(track, "remote_cover_source_label", None),
        getattr(track, "remote_cover_album_url", None),
        getattr(track, "remote_cover_width", None),
        getattr(track, "remote_cover_height", None),
        getattr(track, "duration_seconds", None),
        repr(getattr(track, "track_preference_overlay", None)),
        repr(getattr(track, "playback_state_overlay", None)),
        getattr(track, "track_scrobble_count", None),
        repr(getattr(track, "track_popularity", None)),
        getattr(track, "library_root_id", None),
        getattr(track, "library_root_category", None),
        repr(getattr(track, "root_provenance", None)),
    )


def _apply_gallery_summary_opinion_payloads(
    gallery_list_block: dict[str, object],
    *,
    crowd_opinion: dict[str, object],
    friends_opinion: dict[str, object],
    album_popularity: dict[str, object],
) -> dict[str, object]:
    gallery_summary = gallery_list_block.setdefault("summary", {})
    if isinstance(gallery_summary, dict):
        gallery_summary["crowd_opinion"] = crowd_opinion
        gallery_summary["friends_opinion"] = friends_opinion
        gallery_summary["album_popularity"] = album_popularity
    return gallery_list_block


def _build_album_detail_gallery_list_block(
    album: Album,
    *,
    track_rows: list[dict[str, object]],
    album_preference: dict[str, object],
    tag_album_rating: int | None,
    tag_album_rating_source: str | None,
    crowd_opinion: dict[str, object],
    friends_opinion: dict[str, object],
    album_popularity: dict[str, object],
) -> dict[str, object]:
    gallery_list_block = build_album_gallery_list_block(
        album_key=album.key,
        album_name=album.name,
        album_artist=album.album_artist,
        album_year=album.year,
        album_rating=album.album_rating,
        total_duration_seconds=album.total_duration_seconds,
        track_count=len(track_rows),
        track_rows=track_rows,
        track_rows_source="inline",
        album_preference=album_preference,
        tag_album_rating=tag_album_rating,
        tag_album_rating_source=tag_album_rating_source,
    )
    return _apply_gallery_summary_opinion_payloads(
        gallery_list_block,
        crowd_opinion=crowd_opinion,
        friends_opinion=friends_opinion,
        album_popularity=album_popularity,
    )


def _build_album_opinion_payloads(
    album: Album,
    *,
    viewer_opinion_preferences: dict[str, object],
) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    crowd_opinion = build_crowd_opinion_payload(album, viewer_opinion_preferences=viewer_opinion_preferences)
    friends_opinion = build_friends_opinion_payload(album, viewer_opinion_preferences=viewer_opinion_preferences)
    album_popularity = build_album_popularity_payload(album, viewer_opinion_preferences=viewer_opinion_preferences)
    return crowd_opinion, friends_opinion, album_popularity


def _build_album_preview_gallery_list_block(
    *,
    album_key: object,
    album_name: object,
    album_artist: object,
    album_year: object,
    album_rating: object,
    total_duration_seconds: object,
    track_count: int,
    album_preference: dict[str, object],
    tag_album_rating: int | None,
    tag_album_rating_source: str | None,
    gallery_list_block: dict[str, object] | None = None,
) -> dict[str, object]:
    preview_gallery_list_block = (
        dict(gallery_list_block)
        if isinstance(gallery_list_block, dict)
        else build_album_gallery_list_block(
            album_key=album_key,
            album_name=album_name,
            album_artist=album_artist,
            album_year=album_year,
            album_rating=album_rating,
            total_duration_seconds=total_duration_seconds,
            track_count=track_count,
            track_rows=[],
            track_rows_source="album_details",
            album_preference=album_preference,
            tag_album_rating=tag_album_rating,
            tag_album_rating_source=tag_album_rating_source,
        )
    )
    gallery_summary = preview_gallery_list_block.get("summary")
    if isinstance(gallery_summary, dict):
        normalized_summary = dict(gallery_summary)
        summary_album_preference = normalized_summary.get("album_preference")
        if summary_album_preference is None:
            normalized_summary["album_preference"] = dict(album_preference)
        else:
            normalized_summary["album_preference"] = normalize_album_preference_overlay(summary_album_preference)
        preview_gallery_list_block["summary"] = normalized_summary
    return preview_gallery_list_block

def _album_move_availability(album: Album, config: object) -> dict[str, object] | None:
    """Where the album could move; this probes the library folders, so only
    `album_detail_to_dict` asks for it, and only with a config."""
    return build_move_availability_payload(album, config) if config is not None else None


def _build_album_base_payload(
    album: Album,
    *,
    album_ref: str,
    album_preference: dict[str, object],
    tag_album_rating: int | None,
    tag_album_rating_source: str | None,
    move_availability: dict[str, object] | None,
) -> dict[str, object]:
    stored_cover_selection_origin = str(
        getattr(album, "cover_selection_origin", None) or ""
    ).strip().casefold()
    cover_selection_origin = (
        stored_cover_selection_origin
        if stored_cover_selection_origin in {"user", "automatic"}
        else None
    )
    return {
        "key": album.key,
        "album_ref": album_ref,
        "name": album.name,
        "display_name": album_display_title(album.name),
        "album_artist": _album_artist_display_value(album.album_artist),
        "artists": list(getattr(album, "artists", []) or []),
        "is_compilation": bool(getattr(album, "is_compilation", False)),
        "cover_path": str(album.cover_path) if album.cover_path else None,
        "cover_revision": getattr(album, "cover_revision", None),
        "cover_selection_origin": cover_selection_origin,
        "cover_selection_provenance": getattr(album, "cover_selection_provenance", None),
        "local_cover_width": getattr(album, "local_cover_width", None),
        "local_cover_height": getattr(album, "local_cover_height", None),
        "remote_cover_url": getattr(album, "remote_cover_url", None),
        "remote_cover_thumbnail_url": getattr(album, "remote_cover_thumbnail_url", None),
        "remote_cover_source": getattr(album, "remote_cover_source", None),
        "remote_cover_source_label": getattr(album, "remote_cover_source_label", None),
        "remote_cover_album_url": getattr(album, "remote_cover_album_url", None),
        "remote_cover_width": getattr(album, "remote_cover_width", None),
        "remote_cover_height": getattr(album, "remote_cover_height", None),
        "year": album.year,
        "release_date": getattr(album, "release_date", None),
        "display_year": album_display_year(album),
        "edition": album.edition,
        "release_type": getattr(album, "release_type", None) or "ALBUM",
        "album_rating": int(album.album_rating or 0),
        "album_preference": album_preference,
        "top_viewer_overlay": _top_viewer_overlay_to_dict(),
        "tag_album_rating": tag_album_rating,
        "tag_album_rating_source": tag_album_rating_source,
        "total_duration_seconds": album.total_duration_seconds,
        "total_duration_display": format_duration(album.total_duration_seconds),
        "library_root_id": getattr(album, "library_root_id", None),
        "library_root_category": getattr(album, "library_root_category", None),
        "root_provenance": getattr(album, "root_provenance", None),
        "move_availability": move_availability,
    }


def _album_artist_display_value(value: object) -> str:
    raw_value = str(value or "").strip()
    deduplicated_members = deduplicate_repeated_album_artist_members(raw_value)
    return " / ".join(deduplicated_members) if deduplicated_members else raw_value


def _normalize_album_preview_payload(
    payload: dict[str, object],
    *,
    track_count: int,
    open_directory_ref: list[str],
) -> dict[str, object]:
    album_key = str(payload.get("key") or "").strip()
    payload["album_artist"] = _album_artist_display_value(payload.get("album_artist"))
    payload["display_name"] = payload.get("display_name") or album_display_title(payload.get("name"))
    payload["display_year"] = payload.get("display_year") or album_display_year(payload)
    payload.setdefault("album_ref", album_key)
    payload.setdefault("artists", list(payload.get("artists") or []))
    payload.setdefault("is_compilation", bool(payload.get("is_compilation", False)))
    payload.setdefault("track_count_preview", track_count)
    payload.setdefault("preview_only", True)
    payload.setdefault("has_duplicate_files", False)
    payload.setdefault("duplicate_sources", [])
    payload.setdefault("tracks", [])
    payload.setdefault("open_directory_ref", list(open_directory_ref))
    payload["album_preference"] = normalize_album_preference_overlay(payload.get("album_preference"))
    payload["top_viewer_overlay"] = normalize_top_viewer_overlay(payload.get("top_viewer_overlay"))
    payload.setdefault("tag_album_rating", _album_tag_rating(payload.get("album_rating")))
    payload.setdefault("tag_album_rating_source", _album_tag_rating_source(payload.get("album_rating")))
    payload["gallery_list_block"] = _build_album_preview_gallery_list_block(
        album_key=payload.get("key"),
        album_name=payload.get("name"),
        album_artist=payload.get("album_artist"),
        album_year=payload.get("year"),
        album_rating=payload.get("album_rating", 0),
        total_duration_seconds=payload.get("total_duration_seconds"),
        track_count=track_count,
        album_preference=payload["album_preference"],
        tag_album_rating=payload.get("tag_album_rating"),
        tag_album_rating_source=payload.get("tag_album_rating_source"),
        gallery_list_block=payload.get("gallery_list_block"),
    )
    return payload


def _apply_album_display_metadata_if_present(
    payload: dict[str, object],
    album: Album | dict[str, object],
) -> dict[str, object]:
    album_display_metadata = build_album_display_metadata_payload(album)
    if has_album_display_metadata_values(album_display_metadata):
        payload["album_display_metadata"] = album_display_metadata
    return payload


def _apply_album_note_seams(
    payload: dict[str, object],
    *,
    album_note_payload: object,
    visible_album_notes_payload: object,
    enabled: bool = True,
) -> dict[str, object]:
    if not enabled:
        return payload
    payload["album_note"] = album_note_payload
    payload["visible_album_notes"] = visible_album_notes_payload
    return payload


def album_preview_to_dict(
    album: Album,
    *,
    public_safe: bool = False,
    include_album_note_seams: bool = True,
    config: object = None,
    viewer_opinion_preferences: object = None,
) -> dict[str, object]:
    if isinstance(album, dict):
        payload = deepcopy(album)
        payload = _normalize_album_preview_payload(
            payload,
            track_count=len(payload.get("tracks") or []),
            open_directory_ref=list(payload.get("open_directory_ref") or []),
        )
        payload = _apply_album_display_metadata_if_present(payload, payload)
        if public_safe:
            return strip_private_album_preference_overlays(payload)
        return payload

    viewer_opinion_preferences = resolve_viewer_opinion_preferences(viewer_opinion_preferences)
    cached_signature = getattr(album, "_cached_album_preview_payload_signature", None)
    cached_payload = getattr(album, "_cached_album_preview_payload", None)
    album_note_payload = None
    visible_album_notes_payload = None
    if include_album_note_seams:
        album_note_payload = build_album_note_payload(album, album_ref=getattr(album, "key", None))
        visible_album_notes_payload = build_visible_album_notes_payload(album, album_ref=getattr(album, "key", None))
    move_availability = _album_move_availability(album, config)
    payload_signature = _album_preview_payload_signature(
        album,
        viewer_opinion_preferences=viewer_opinion_preferences,
        include_album_note_seams=include_album_note_seams,
        album_note_payload=album_note_payload,
        visible_album_notes_payload=visible_album_notes_payload,
        move_availability=move_availability,
    )
    if cached_signature == payload_signature and isinstance(cached_payload, dict):
        return _finalize_album_payload_for_viewer(cached_payload, public_safe=public_safe)

    album_ref = str(getattr(album, "key", "") or "").strip()
    album_preference = _album_preference_to_dict()
    tag_album_rating = _album_tag_rating(getattr(album, "album_rating", None))
    tag_album_rating_source = _album_tag_rating_source(getattr(album, "album_rating", None))
    payload = {
        **_build_album_base_payload(
            album,
            album_ref=album_ref,
            album_preference=album_preference,
            tag_album_rating=tag_album_rating,
            tag_album_rating_source=tag_album_rating_source,
            move_availability=move_availability,
        ),
    }
    payload["has_duplicate_files"] = bool(get_album_duplicate_sources(album))
    payload = _normalize_album_preview_payload(
        payload,
        track_count=len(getattr(album, "tracks", []) or []),
        open_directory_ref=_preview_open_directory_refs(album),
    )
    payload = _apply_album_display_metadata_if_present(payload, album)
    payload = _apply_album_note_seams(
        payload,
        album_note_payload=album_note_payload,
        visible_album_notes_payload=visible_album_notes_payload,
        enabled=include_album_note_seams,
    )
    crowd_opinion, friends_opinion, album_popularity = _build_album_opinion_payloads(
        album,
        viewer_opinion_preferences=viewer_opinion_preferences,
    )
    _apply_gallery_summary_opinion_payloads(
        payload["gallery_list_block"],
        crowd_opinion=crowd_opinion,
        friends_opinion=friends_opinion,
        album_popularity=album_popularity,
    )
    setattr(album, "_cached_album_preview_payload_signature", payload_signature)
    setattr(album, "_cached_album_preview_payload", payload)
    return _finalize_album_payload_for_viewer(payload, public_safe=public_safe)


def get_album_duplicate_sources(album: Album) -> list[dict[str, object]]:
    cached_sources = getattr(album, "_cached_duplicate_sources", None)
    if isinstance(cached_sources, list):
        return cached_sources

    duplicate_sources = _build_duplicate_source_payloads(
        _ordered_album_duplicate_track_groups(getattr(album, "tracks", []) or [])
    )
    setattr(album, "_cached_duplicate_sources", duplicate_sources)
    return duplicate_sources


# Owner, 2026-12-01 (FEAT-DUP-004 option A, widened the same day): in one album folder, two or more files
# at the same disc, track number and title whose durations agree within this tolerance are copies of one
# track, in any format and in any number. Each format is one copy (one Album Details "Copy N · FORMAT" tab);
# several files of one format at one position belong to that format's copies in file-name order.
COPY_DURATION_TOLERANCE_SECONDS = 2
# An unnumbered file (or one titled as its album) whose duration equals a copy's total, within one tolerance
# per track, is that copy's whole-disc image (CUE virtual tracks are a follow-on feature: it stays one row).
CUE_IMAGE_COPY_LABEL = "CUE image"


def _copy_seconds(track: Track) -> int:
    return safe_int(getattr(track, "duration_seconds", None)) or 0


def _copy_position(track: Track, discs: dict[str, int | None]) -> tuple[int, int, str] | None:
    """Where the track is in its album. ``discs`` keeps the disc each folder names: its songs share one answer."""
    track_number = safe_int(getattr(track, "track_number", None))
    title = _normalized_duplicate_card_text(getattr(track, "title", None))
    if track_number is None or not title:
        return None
    # Sibling disc folders are discs of one album, whatever their files' tags say: a file in one is at its
    # folder's disc, so only another file of that disc can be its copy. The tag counts outside a disc folder.
    path = str(getattr(track, "path", None) or "")
    folder = os.path.dirname(path)
    if folder not in discs:
        discs[folder] = disc_folder_number(path)
    disc_number = discs[folder]
    if disc_number is None:
        disc_number = safe_int(getattr(track, "disc_number", None)) or 1
    return (disc_number, track_number, title)


def _copy_format(track: Track) -> str:
    return os.path.splitext(str(track.path))[1].lstrip(".").upper()


def _copy_file_name_order(track: Track) -> tuple[str, str]:
    name = os.path.basename(str(track.path))
    return (name.casefold(), name)


def _same_folder_copy_groups(folder: str, tracks: list[Track]) -> list[tuple[str, list[Track], str]]:
    """The copies one album folder holds (folder, tracks, copy label), or [] when it holds none.

    Copies are ordered by format name, then by copy order within a format; whole-disc images come last.
    Reads only the album's own tracks."""
    album_title = _normalized_duplicate_card_text(getattr(tracks[0], "album", None))
    by_position: dict[tuple[int, int, str], list[Track]] = {}
    unplaced: list[Track] = []
    image_candidates: list[Track] = []
    discs: dict[str, int | None] = {}
    for track in tracks:
        position = _copy_position(track, discs)
        (by_position.setdefault(position, []) if position else unplaced).append(track)
        if _copy_seconds(track) and (position is None or position[2] == album_title):
            image_candidates.append(track)
    has_copies = any(
        abs(_copy_seconds(left) - _copy_seconds(right)) <= COPY_DURATION_TOLERANCE_SECONDS
        for copies in by_position.values()
        for index, left in enumerate(copies)
        for right in copies[index + 1:]
    )
    if not has_copies and not image_candidates:
        return []
    # Copy (format, n): the n-th file of that format at each position, in file-name order.
    slots: dict[tuple[str, int], list[Track]] = {}
    for position_tracks in [*by_position.values(), *([track] for track in unplaced)]:
        ranks: Counter[str] = Counter()
        for track in sorted(position_tracks, key=_copy_file_name_order):
            copy_format = _copy_format(track)
            slots.setdefault((copy_format, ranks[copy_format]), []).append(track)
            ranks[copy_format] += 1
    images = sorted((
        track for track in image_candidates
        if any(
            len(rest := [other for other in copy if other is not track]) >= 2
            and abs(_copy_seconds(track) - sum(map(_copy_seconds, rest))) <= COPY_DURATION_TOLERANCE_SECONDS * len(rest)
            for copy in slots.values()
        )
    ), key=_copy_file_name_order)
    if not has_copies and not images:
        return []
    groups = [
        (folder, copy_tracks, copy_format)
        for (copy_format, _rank), slot_tracks in sorted(slots.items())
        if (copy_tracks := [track for track in slot_tracks if not any(track is image for image in images)])
    ]
    groups.extend((folder, [image], CUE_IMAGE_COPY_LABEL) for image in images)
    return groups if len(groups) > 1 else []


def _ordered_album_duplicate_track_groups(
    tracks: list[Track],
) -> list[tuple[str, list[Track], str | None]]:
    ordered_groups = _ordered_album_track_groups(tracks)
    if len(ordered_groups) <= 1:
        return _same_folder_copy_groups(*ordered_groups[0]) if ordered_groups else []
    identities = [_duplicate_album_identity(group) for _, group in ordered_groups]
    qualifying_indexes = {
        index
        for index, identity in enumerate(identities)
        if identity is not None and any(
            other_index != index and identity == other_identity
            and _duplicate_track_groups_overlap(ordered_groups[index][1], ordered_groups[other_index][1])
            for other_index, other_identity in enumerate(identities)
        )
    }
    for index, (_, tracks) in enumerate(ordered_groups):
        if index in qualifying_indexes:
            continue
        if any(
            _equivalent_duplicate_track_groups(tracks, other_tracks)
            for other_index, (_, other_tracks) in enumerate(ordered_groups)
            if other_index != index
        ):
            qualifying_indexes.add(index)
    return [(*group, None) for index, group in enumerate(ordered_groups) if index in qualifying_indexes]


def _ordered_album_track_groups(tracks: list[Track]) -> list[tuple[str, list[Track]]]:
    grouped_tracks: dict[str, list[Track]] = {}
    folder_paths: dict[str, str] = {}
    containers = _contextual_album_containers([
        (
            getattr(track, "path", None),
            getattr(track, "disc_number", None),
            getattr(track, "album", None),
            getattr(track, "edition", None),
        )
        for track in tracks
    ])
    for track, container in zip(tracks, containers):
        if not container:
            return []
        key = os.path.normcase(container)
        folder_paths.setdefault(key, container)
        grouped_tracks.setdefault(key, []).append(track)

    return sorted(
        ((folder_paths[key], group) for key, group in grouped_tracks.items()),
        key=lambda item: (Path(item[0]).name.casefold(), item[0].casefold()),
    )


def _duplicate_identity_text(value: object) -> str:
    from music_app.services.view_search import fold_search_accents

    # Matches library.duplicate_identity_text: case and Latin accents fold.
    return " ".join(fold_search_accents(unicodedata.normalize("NFC", str(value or ""))).split())


def _duplicate_album_identity_values(
    album_artist: object,
    album: object,
    year: object,
) -> tuple[str, str, int] | None:
    artist = _duplicate_identity_text(album_artist)
    title = _duplicate_identity_text(album)
    normalized_year = safe_int(year)
    if (
        not artist
        or not title
        or normalized_year is None
        or not 1000 <= normalized_year <= 9999
    ):
        return None
    return (artist, title, normalized_year)


def _duplicate_album_identity(tracks: list[Track]) -> tuple[str, str, int] | None:
    """Require complete, consistent album tags; never infer identity from encodes."""
    identities = set()
    for track in tracks:
        identity = _duplicate_album_identity_values(
            track.album_artist,
            track.album,
            track.year,
        )
        if identity is None:
            return None
        identities.add(identity)
    return next(iter(identities)) if len(identities) == 1 else None


def _duplicate_track_groups_overlap(left: list[Track], right: list[Track]) -> bool:
    """Containers are copies only when they share a titled track on the same disc (shared_songs)."""
    return share_a_song(*([(safe_int(track.disc_number), track.title) for track in tracks] for tracks in (left, right)))


def _duplicate_track_artist_identity(tracks: list[Track]) -> str | None:
    """The one track artist every track of a container names, folded as the album identity is."""
    artists = {_duplicate_identity_text(track.artist) for track in tracks}
    return next(iter(artists)) if len(artists) == 1 and "" not in artists else None


def _cross_artist_copies(
    left_artist: str, left: list[Track], right_artist: str, right: list[Track],
    related_artists: Collection[frozenset[str]] = frozenset(),
) -> bool:
    """Owner, 2026-12-06: two containers of one title and year under different album artists are copies
    when one's album artist is the other's track artist (ДДТ's album credited to Юрий Шевчук on every
    track, and Юрий Шевчук's own copy) and their track lists match: the same edition, the same disc and
    track positions, every duration within the copy tolerance, and all but one title in ten alike.
    Owner, 2026-12-07: or when the two album artists are related, a pair in ``related_artists`` (the
    stored Artist Family: a band and its side project, a band and a member's solo name)."""
    if not (_duplicate_track_artist_identity(left) == right_artist
            or _duplicate_track_artist_identity(right) == left_artist
            or frozenset((left_artist, right_artist)) in related_artists):
        return False
    if len(left) != len(right) or len(left) < 2:
        return False
    if ({_normalized_duplicate_card_text(track.edition) for track in left}
            != {_normalized_duplicate_card_text(track.edition) for track in right}):
        return False

    def ordered(tracks: list[Track]) -> list[tuple[tuple[int, int], int, str]] | None:
        rows = []
        for track in tracks:
            track_number, seconds = safe_int(track.track_number), _copy_seconds(track)
            if track_number is None or seconds <= 0:
                return None
            rows.append(((safe_int(track.disc_number) or 1, track_number), seconds,
                         _normalized_duplicate_card_text(track.title)))
        return sorted(rows)

    left_rows, right_rows = ordered(left), ordered(right)
    if left_rows is None or right_rows is None:
        return False
    different_titles = 0
    for (left_position, left_seconds, left_title), (right_position, right_seconds, right_title) in zip(
        left_rows, right_rows,
    ):
        if left_position != right_position or abs(left_seconds - right_seconds) > COPY_DURATION_TOLERANCE_SECONDS:
            return False
        different_titles += left_title != right_title or not left_title
    return different_titles * 10 <= len(left_rows)


def _cross_artist_duplicate_aliases(
    identities: dict[tuple[str, str, int], list[tuple[str, list[Track]]]],
    related_artists: Collection[frozenset[str]] = frozenset(),
) -> dict[tuple[str, str, int], tuple[str, str, int]]:
    """Identity -> the identity it joins, for identities of one title and year whose containers are
    cross-artist copies (``_cross_artist_copies``). Joined identities share the smallest one."""
    by_release: dict[tuple[str, int], list[tuple[str, str, int]]] = {}
    for identity in identities:
        by_release.setdefault(identity[1:], []).append(identity)
    joined: dict[tuple[str, str, int], tuple[str, str, int]] = {}

    def root(identity: tuple[str, str, int]) -> tuple[str, str, int]:
        while identity in joined:
            identity = joined[identity]
        return identity

    for release in map(sorted, by_release.values()):
        for index, left in enumerate(release):
            for right in release[index + 1:]:
                if root(left) != root(right) and any(
                    _cross_artist_copies(left[0], left_tracks, right[0], right_tracks, related_artists)
                    for _, left_tracks in identities[left] for _, right_tracks in identities[right]
                ):
                    first, second = sorted((root(left), root(right)))
                    joined[second] = first
    return {identity: root(identity) for identity in joined}


def _duplicate_track_coverage_identity(track: Track) -> tuple[object, ...]:
    disc_number = safe_int(track.disc_number) or 1
    track_number = safe_int(track.track_number)
    if track_number is not None:
        return ("position", disc_number, track_number)
    title = " ".join(unicodedata.normalize("NFC", str(track.title or "")).casefold().split())
    return ("title", title)


_RELEASE_TYPE_EDITIONS = {"ep", "single", "maxi single"}


def _duplicate_card_track_signature(tracks: list[Track]) -> tuple[tuple[object, ...], ...] | None:
    signatures = set()
    for _, group in _ordered_album_track_groups(tracks):
        signature = []
        for track in group:
            track_number = safe_int(track.track_number)
            duration = safe_int(track.duration_seconds)
            title = _normalized_duplicate_card_text(track.title)
            if track_number is None or duration is None or duration <= 0 or not title:
                return None
            signature.append((safe_int(track.disc_number) or 1, track_number, title, duration))
        if len(signature) < 2:
            return None
        signatures.add(tuple(sorted(signature)))
    return next(iter(signatures)) if len(signatures) == 1 else None


def _duplicate_card_album_identity(album: Album) -> tuple[str, str, int, str, str] | None:
    artist = _normalized_duplicate_card_text(album.album_artist)
    title = _normalized_duplicate_card_text(album.name)
    year = safe_int(album.year)
    if not artist or not title or year is None or not 1000 <= year <= 9999:
        return None
    edition = _normalized_duplicate_card_text(album.edition)
    release_date = str(album.release_date or "").strip()
    return artist, title, year, edition, release_date


def _duplicate_card_editions_are_compatible(left: str, right: str) -> bool:
    if left == right:
        return True
    editions = {left, right}
    return "" in editions and bool((editions - {""}) & _RELEASE_TYPE_EDITIONS)


def _one_track_incomplete_duplicate(
    left: tuple[tuple[object, ...], ...],
    right: tuple[tuple[object, ...], ...],
) -> bool:
    shorter, longer = sorted((left, right), key=len)
    # shortcut: recognize one missing track only, broaden after stronger source evidence exists.
    return (
        len(longer) == len(shorter) + 1
        and len(shorter) >= 2
        and len(set(longer)) == len(longer)
        and set(shorter).issubset(longer)
    )


def _duplicate_track_group_card_identity(tracks: list[Track]) -> tuple[str, str, int, str, str] | None:
    album_identity = _duplicate_album_identity(tracks)
    if album_identity is None:
        return None
    editions = {
        _normalized_duplicate_card_text(track.edition)
        for track in tracks
    }
    release_dates = {str(track.release_date or "").strip() for track in tracks}
    if len(editions) != 1 or len(release_dates) != 1:
        return None
    artist, title, year = album_identity
    return (
        _normalized_duplicate_card_text(artist),
        _normalized_duplicate_card_text(title),
        year,
        next(iter(editions)),
        next(iter(release_dates)),
    )


def _equivalent_duplicate_track_groups(left: list[Track], right: list[Track]) -> bool:
    left_identity = _duplicate_track_group_card_identity(left)
    right_identity = _duplicate_track_group_card_identity(right)
    if left_identity is None or right_identity is None:
        return False
    left_artist, left_title, left_year, left_edition, left_release_date = left_identity
    right_artist, right_title, right_year, right_edition, right_release_date = right_identity
    if left_artist != right_artist or left_year != right_year:
        return False
    if left_title.removeprefix("the ") != right_title.removeprefix("the "):
        return False
    if not _duplicate_card_editions_are_compatible(left_edition, right_edition):
        return False
    if left_release_date and right_release_date and left_release_date != right_release_date:
        return False
    return _duplicate_card_track_signature(left) == _duplicate_card_track_signature(right) is not None


def _collapse_equivalent_duplicate_album_cards(albums: list[Album], *, cooperative: bool = False) -> list[Album]:
    collapsed: list[Album] = []
    candidates: dict[
        tuple[object, ...],
        list[
            tuple[
                int,
                Album,
                str,
                str,
                tuple[tuple[object, ...], ...],
                list[Track],
            ]
        ],
    ] = {}
    for count, album in enumerate(albums, start=1):
        _cooperative_album_build_yield(count, enabled=cooperative, step=_COOPERATIVE_ALBUMS)
        identity = _duplicate_card_album_identity(album)
        signature = _duplicate_card_track_signature(album.tracks)
        if identity is None or signature is None:
            collapsed.append(album)
            continue
        artist, title, year, edition, release_date = identity
        key = (artist, title.removeprefix("the "), year)
        bucket = candidates.setdefault(key, [])
        match_index = next(
            (
                index
                for index, (
                    _,
                    _,
                    candidate_edition,
                    candidate_release_date,
                    candidate_signature,
                    _,
                ) in enumerate(bucket)
                if _duplicate_card_editions_are_compatible(candidate_edition, edition)
                and (
                    not candidate_release_date
                    or not release_date
                    or candidate_release_date == release_date
                )
                and (
                    candidate_signature == signature
                    or _one_track_incomplete_duplicate(candidate_signature, signature)
                )
            ),
            None,
        )
        if match_index is None:
            collapsed.append(album)
            bucket.append((
                len(collapsed) - 1,
                album,
                edition,
                release_date,
                signature,
                list(album.tracks),
            ))
            continue
        (
            collapsed_index,
            match,
            _,
            candidate_release_date,
            candidate_signature,
            candidate_source_tracks,
        ) = bucket[match_index]
        incoming_tracks = list(album.tracks)
        is_incomplete_copy = candidate_signature != signature
        if is_incomplete_copy:
            canonical, duplicate = (
                (match, album)
                if len(candidate_signature) > len(signature)
                else (album, match)
            )
        else:
            canonical, duplicate = sorted(
                (match, album),
                key=lambda candidate: (
                    not bool(str(candidate.edition or "").strip()),
                    str(candidate.name or "").casefold().startswith("the "),
                    not bool(re.search(r"[-–—:]\s*$", str(candidate.name or ""))),
                    len(str(candidate.name or "")),
                ),
                reverse=True,
            )
            canonical.tracks.extend(duplicate.tracks)
            canonical.total_duration_seconds += duplicate.total_duration_seconds
        source_tracks = [*candidate_source_tracks, *incoming_tracks]
        canonical.artists = list(dict.fromkeys([*canonical.artists, *duplicate.artists]))
        canonical.is_compilation = canonical.is_compilation or duplicate.is_compilation
        canonical.release_date = canonical.release_date or duplicate.release_date
        canonical.tracks.sort(key=lambda track: (
            safe_int(track.disc_number) or 999,
            safe_int(track.track_number) or 999,
            str(track.title or "").casefold(),
            str(track.path).casefold(),
        ))
        source_groups = _ordered_album_track_groups(source_tracks)
        canonical._cached_duplicate_sources = (
            _build_duplicate_source_payloads([(*group, None) for group in source_groups])
            if len(source_groups) > 1
            else []
        )
        canonical.root_provenance = summarize_root_provenance_payloads([
            track.root_provenance or build_root_provenance_payload(
                track.library_root_id,
                track.library_root_category,
            )
            for track in source_tracks
        ])
        collapsed[collapsed_index] = canonical
        canonical_identity = _duplicate_card_album_identity(canonical)
        bucket[match_index] = (
            collapsed_index,
            canonical,
            canonical_identity[3],
            candidate_release_date or release_date,
            max((candidate_signature, signature), key=len),
            source_tracks,
        )
    return collapsed


def _summarize_duplicate_album_provenance(
    own_tracks: list[Track],
    linked_tracks: list[Track],
) -> dict[str, object]:
    own_identities = {_duplicate_track_coverage_identity(track) for track in own_tracks}
    category_identities: dict[str, set[tuple[object, ...]]] = {}
    track_payloads: list[tuple[dict[str, object], Track]] = []
    for track in [*own_tracks, *linked_tracks]:
        payload = track.root_provenance or build_root_provenance_payload(
            track.library_root_id,
            track.library_root_category,
        )
        track_payloads.append((payload, track))
        category_identities.setdefault(str(payload.get("category") or ""), set()).add(
            _duplicate_track_coverage_identity(track)
        )
    qualifying_categories = {
        category
        for category, identities in category_identities.items()
        if own_identities and len(identities & own_identities) * 2 > len(own_identities)
    }
    return summarize_root_provenance_payloads([
        payload
        for payload, _track in track_payloads
        if str(payload.get("category") or "") in qualifying_categories
    ])


def _link_duplicate_album_sources(
    albums: list[Album],
    *,
    defer_source_payloads: bool = False,
    cooperative: bool = False,
    related_artists: Collection[frozenset[str]] = frozenset(),
    separate_copy_keys: Collection[str] = frozenset(),
) -> list[dict[str, object]]:
    """Link physical copies across edition records without changing their queues. ``related_artists``:
    the pairs of folded album artists the stored Artist Family links (``_cross_artist_copies``).
    ``separate_copy_keys``: albums linked as stray or incomplete copies of another album (copy_folder_links);
    each one's files are a container of their own within their folder, so the unrelated files beside them never
    hide it."""
    containers: dict[str, dict[str, Track]] = {}
    folder_paths: dict[str, str] = {}
    album_folder_keys: list[list[str]] = []
    for count, album in enumerate(albums, start=1):
        _cooperative_album_build_yield(count, enabled=cooperative, step=_COOPERATIVE_ALBUMS)
        folder_keys: list[str] = []
        album_containers = _contextual_album_containers([
            (track.path, track.disc_number, track.album, track.edition)
            for track in album.tracks
        ])
        separate = album.key in separate_copy_keys
        for track, folder in zip(album.tracks, album_containers):
            key = os.path.normcase(folder) + (f"\0{album.key}" if separate else "")
            folder_keys.append(key)
            folder_paths.setdefault(key, folder)
            containers.setdefault(key, {})[os.path.normcase(str(track.path))] = track
        album_folder_keys.append(folder_keys)
    identities: dict[tuple[str, str, int], list[tuple[str, list[Track]]]] = {}
    folder_identities = {}
    # A group's container key: a separate copy's container is its folder and its album, so its key is not its path.
    container_key_of_group: dict[int, str] = {}
    for count, (folder, tracks_by_path) in enumerate(containers.items(), start=1):
        _cooperative_album_build_yield(count, enabled=cooperative, step=_COOPERATIVE_ALBUMS)
        tracks = list(tracks_by_path.values())
        identity = _duplicate_album_identity(tracks)
        folder_identities[folder] = identity
        if identity is not None:
            identities.setdefault(identity, []).append((folder_paths[folder], tracks))
            container_key_of_group[id(tracks)] = folder
    if aliases := _cross_artist_duplicate_aliases(identities, related_artists):
        joined_identities: dict[tuple[str, str, int], list[tuple[str, list[Track]]]] = {}
        for identity, groups in identities.items():
            joined_identities.setdefault(aliases.get(identity, identity), []).extend(groups)
        identities = joined_identities
        folder_identities = {folder: aliases.get(identity, identity) for folder, identity in folder_identities.items()}
    duplicate_groups_by_identity = {
        identity: sorted(
            [group for index, group in enumerate(groups) if any(
                other_index != index and _duplicate_track_groups_overlap(group[1], other[1])
                for other_index, other in enumerate(groups)
            )],
            key=lambda item: (Path(item[0]).name.casefold(), item[0].casefold()),
        )
        for identity, groups in identities.items()
        if len(groups) > 1
    }
    duplicate_groups_by_identity = {identity: groups for identity, groups in duplicate_groups_by_identity.items() if len(groups) > 1}
    duplicate_folders = {
        container_key_of_group[id(tracks)] for groups in duplicate_groups_by_identity.values() for _, tracks in groups}
    sources_by_identity: dict[tuple[str, str, int], list[dict[str, object]]] = {}

    def materialize_identity_sources(identity: tuple[str, str, int]) -> list[dict[str, object]]:
        sources = sources_by_identity.get(identity)
        if sources is None:
            sources = [
                _build_album_duplicate_source_payload(
                    index=index,
                    folder_path=folder,
                    tracks=tracks,
                )
                for index, (folder, tracks) in enumerate(duplicate_groups_by_identity[identity])
            ]
            sources_by_identity[identity] = sources
        return sources

    def materialize_sources(
        duplicate_identities: tuple[tuple[str, str, int], ...],
    ) -> list[dict[str, object]]:
        sources = [
            source
            for identity in duplicate_identities
            for source in materialize_identity_sources(identity)
        ]
        return [
            {**source, "index": index, "label": str(index + 1)}
            for index, source in enumerate(sources)
        ]

    contexts: list[dict[str, object]] = []
    for count, (album, folder_keys) in enumerate(zip(albums, album_folder_keys), start=1):
        _cooperative_album_build_yield(count, enabled=cooperative, step=_COOPERATIVE_ALBUMS)
        own_identities = {folder_identities[key] for key in folder_keys if key in duplicate_folders}
        duplicate_identities = tuple(sorted(own_identities.intersection(duplicate_groups_by_identity)))
        source_track_groups = [
            tracks
            for identity in duplicate_identities
            for _, tracks in duplicate_groups_by_identity[identity]
        ]
        linked_tracks: list[Track] = []
        if duplicate_identities:
            linked_tracks = [track for tracks in source_track_groups for track in tracks]
            album.root_provenance = _summarize_duplicate_album_provenance(album.tracks, linked_tracks)
        fallback_groups = [] if duplicate_identities else _ordered_album_duplicate_track_groups(album.tracks)

        if defer_source_payloads:
            album._cached_duplicate_sources = []

            def deferred_materializer(
                duplicate_identities=duplicate_identities,
                fallback_groups=fallback_groups,
            ) -> list[dict[str, object]]:
                if fallback_groups:
                    return _build_duplicate_source_payloads(fallback_groups)
                return materialize_sources(duplicate_identities)

            contexts.append({
                "has_duplicate_files": bool(duplicate_identities or fallback_groups),
                "linked_tracks": linked_tracks or [track for _, tracks, _ in fallback_groups for track in tracks],
                "materialize_sources": deferred_materializer,
                "source_track_groups": source_track_groups or [tracks for _, tracks, _ in fallback_groups],
            })
        else:
            album._cached_duplicate_sources = (
                _build_duplicate_source_payloads(fallback_groups)
                if fallback_groups
                else materialize_sources(duplicate_identities)
            )
    return contexts


def _build_duplicate_source_payloads(
    groups: list[tuple[str, list[Track], str | None]],
) -> list[dict[str, object]]:
    return [
        _build_album_duplicate_source_payload(
            index=index,
            folder_path=folder,
            tracks=tracks,
            copy_format=copy_format,
        )
        for index, (folder, tracks, copy_format) in enumerate(groups)
    ]


def _build_album_duplicate_source_payload(
    *,
    index: int,
    folder_path: str,
    tracks: list[Track],
    copy_format: str | None = None,
) -> dict[str, object]:
    sorted_tracks = sorted(tracks, key=lambda track: (
        safe_int(getattr(track, "disc_number", None)) or 999,
        safe_int(getattr(track, "track_number", None)) or 999,
        str(getattr(track, "title", "") or "").casefold(),
    ))
    total_duration_seconds = sum(safe_int(getattr(track, "duration_seconds", None)) or 0 for track in sorted_tracks)
    folder_name = Path(folder_path).name or folder_path
    return {
        "index": index,
        "label": str(index + 1),
        "folder_path": folder_path,
        "folder_name": folder_name,
        "track_count": len(sorted_tracks),
        "total_duration_seconds": total_duration_seconds,
        "total_duration_display": format_duration(total_duration_seconds),
        "tracks": [_track_to_dict(track) for track in sorted_tracks],
        # One of the copies a single folder holds (FLAC, MP3, CUE image): its Album Details tab names it.
        **({"copy_format": copy_format} if copy_format else {}),
    }


def _shared_album_bucket_key(
    entry: dict[str, object],
    album_container: str,
) -> tuple[str, str, str]:
    album_name, edition = _album_bucket_metadata(entry.get("album"), entry.get("edition"))
    return (album_container.strip().lower(), album_name, edition)


def _normalized_release_date(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.match(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$", text)
    if not match:
        return ""
    year = match.group(1)
    month = match.group(2) or "99"
    day = match.group(3) or "99"
    return f"{year}-{month}-{day}"


def album_sort_key(album: Album) -> tuple[str, int, str, str]:
    release_date = _normalized_release_date(getattr(album, "release_date", None))
    year = safe_int(getattr(album, "year", None)) or 9999
    name = str(getattr(album, "name", "") or "").casefold()
    return (
        str(getattr(album, "album_artist", "") or "").casefold(),
        year,
        release_date or "9999-99-99",
        name,
    )


_COOPERATIVE_ALBUM_BUILD_MIN_ENTRIES = 1000
# A step of a whole-library build is a few ms of work: this many files, or albums where a loop goes over whole
# albums. 250 albums were a quarter of a second in one piece. The steps are many, so each waits for requests
# only briefly.
_COOPERATIVE_FILES = 100
_COOPERATIVE_ALBUMS = 10
_COOPERATIVE_WAIT_SECONDS = 0.05


def _cooperative_album_build_yield(processed: int, *, enabled: bool, step: int = _COOPERATIVE_FILES) -> None:
    if enabled:
        foreground_requests.pause_every(processed, step, _COOPERATIVE_WAIT_SECONDS)


def _joined_songs_last(buckets):
    """The buckets with the songs of a bonus-only join (album_join_main_key) split off and placed after all
    others, so every main album is made from its own songs, its title and fields from them, whichever file is
    read first."""
    joined = []
    for bucket in buckets:
        if not any(entry.get("album_join_main_key") for entry in bucket[0]):
            yield bucket
            continue
        yield ([entry for entry in bucket[0] if not entry.get("album_join_main_key")], *bucket[1:])
        joined.append(([entry for entry in bucket[0] if entry.get("album_join_main_key")], *bucket[1:]))
    yield from joined


def build_albums_from_file_cache(file_cache: dict[str, dict[str, object]], separate_release_keys: set[str] | None = None) -> list[Album]:
    from music_app.services.album_local_membership import rejected_local_album_paths

    cooperative_yields_enabled = len(file_cache) >= _COOPERATIVE_ALBUM_BUILD_MIN_ENTRIES
    rejected_paths = rejected_local_album_paths(file_cache.values(), cooperative=cooperative_yields_enabled)
    separate_release_keys = separate_release_keys or set()
    albums: dict[str, Album] = {}
    grouped_entries: dict[tuple[str, str, str], list[dict[str, object]]] = {}
    display_text_cache: dict[str, str] = {}
    path_cache: dict[str, Path] = {}
    root_provenance_cache: dict[tuple[str | None, str | None], dict[str, object]] = {}

    def cached_display_text(value: object) -> str:
        raw_value = str(value or "")
        cached = display_text_cache.get(raw_value)
        if cached is not None:
            return cached
        repaired = repair_display_text(raw_value) or raw_value
        display_text_cache[raw_value] = repaired
        return repaired

    def cached_path(value: object) -> Path:
        raw_value = str(value or "")
        cached = path_cache.get(raw_value)
        if cached is None:
            cached = Path(raw_value)
            path_cache[raw_value] = cached
        return cached

    def cached_root_provenance(root_id: object, category: object) -> dict[str, object]:
        normalized_root_id = str(root_id or "").strip() or None
        normalized_category = str(category or "").strip() or None
        cache_key = (normalized_root_id, normalized_category)
        cached = root_provenance_cache.get(cache_key)
        if cached is None:
            cached = build_root_provenance_payload(normalized_root_id, normalized_category)
            root_provenance_cache[cache_key] = cached
        return cached

    groupable_entries: list[dict[str, object]] = []
    container_rows: list[tuple[object, object, object, object]] = []
    for grouping_count, entry in enumerate(file_cache.values(), start=1):
        _cooperative_album_build_yield(grouping_count, enabled=cooperative_yields_enabled)
        if str(entry.get("path") or "") in rejected_paths:
            continue
        if normalize_exception_value(entry.get("exception_type")):
            continue
        album_name = cached_display_text(entry["album"])
        if _is_loose_track_album_value(album_name):
            continue
        groupable_entries.append(entry)
        container_rows.append((entry.get("path"), entry.get("disc_number"), entry.get("album"), entry.get("edition")))

    album_containers = _contextual_album_containers(container_rows, cooperative=cooperative_yields_enabled)
    for count, (entry, album_container) in enumerate(zip(groupable_entries, album_containers), start=1):
        _cooperative_album_build_yield(count, enabled=cooperative_yields_enabled)
        grouped_entries.setdefault(
            _shared_album_bucket_key(entry, album_container),
            [],
        ).append(entry)

    join_disc_marked_titles(grouped_entries)
    join_box_discs(grouped_entries)
    join_title_typos(grouped_entries, artist_key=_normalize_artist_key, number=safe_int)

    classified_buckets: list[
        tuple[
            list[dict[str, object]],
            bool,
            str,
            list[str],
            str,
            str,
            str | None,
            str,
            int | None,
            bool,
        ]
    ] = []
    release_years_by_base_key: dict[str, set[int]] = {}
    conflicting_year_release_keys: set[str] = set()
    files_since_pause = 0
    for bucket_entries in grouped_entries.values():
        files_since_pause += len(bucket_entries)
        if cooperative_yields_enabled and files_since_pause >= _COOPERATIVE_FILES:
            foreground_requests.pause(_COOPERATIVE_WAIT_SECONDS)
            files_since_pause = 0
        is_compilation, display_album_artist, member_artists = _classify_album_artists(bucket_entries)
        identity_album_artist = display_album_artist
        raw_album_artist_values = [
            _normalize_display_artist_name(entry.get("album_artist")).strip()
            for entry in bucket_entries
            if str(entry.get("album_artist") or "").strip()
        ]
        unique_raw_album_artists = {
            _normalize_artist_key(value)
            for value in raw_album_artist_values
            if value
        }
        if not is_compilation and len(unique_raw_album_artists) == 1:
            raw_album_artist = raw_album_artist_values[0]
            raw_album_artist_members = deduplicate_repeated_album_artist_members(raw_album_artist)
            if (
                raw_album_artist_members == member_artists
                and " / ".join(raw_album_artist_members) == display_album_artist
            ):
                identity_album_artist = raw_album_artist

        first_entry = bucket_entries[0]
        album_name = cached_display_text(first_entry["album"])
        raw_edition = str(first_entry.get("edition") or "").strip()
        edition = cached_display_text(raw_edition) if raw_edition else None
        base_key = album_separate_release_key(identity_album_artist, album_name, edition)
        bucket_years = {
            year
            for entry in bucket_entries
            if (year := safe_int(entry.get("year"))) is not None and 1000 <= year <= 9999
        }
        bucket_release_year = next(iter(bucket_years)) if len(bucket_years) == 1 else None
        bucket_has_conflicting_years = len(bucket_years) > 1
        if bucket_release_year is not None:
            release_years_by_base_key.setdefault(base_key, set()).add(bucket_release_year)
        elif bucket_has_conflicting_years:
            conflicting_year_release_keys.add(base_key)
        classified_buckets.append(
            (
                bucket_entries,
                is_compilation,
                display_album_artist,
                member_artists,
                identity_album_artist,
                album_name,
                edition,
                base_key,
                bucket_release_year,
                bucket_has_conflicting_years,
            )
        )

    year_distinct_release_keys = {
        base_key
        for base_key, release_years in release_years_by_base_key.items()
        if len(release_years) > 1
    } | conflicting_year_release_keys
    construction_count = 0
    for (
        bucket_entries,
        is_compilation,
        display_album_artist,
        member_artists,
        identity_album_artist,
        album_name,
        edition,
        base_key,
        bucket_release_year,
        bucket_has_conflicting_years,
    ) in _joined_songs_last(classified_buckets):
        for entry in bucket_entries:
            construction_count += 1
            if base_key in separate_release_keys:
                key = _album_key(identity_album_artist, album_name, edition, entry.get("year"))
            elif bucket_has_conflicting_years:
                key = f"{base_key}::year::unresolved"
            elif base_key in year_distinct_release_keys and bucket_release_year is not None:
                key = _album_key(identity_album_artist, album_name, edition, bucket_release_year)
            else:
                key = base_key
            # A track the separation pass put on its part's album (0429) stays on that album.
            part_key = str(entry.get("album_part_key") or "")
            if part_key.startswith(f"{key}::part::"):
                key = part_key
            # A song a bonus-only join put on its main album (album_bonus_joins) stays there while its tags give the
            # bonus album and the main album was made from its own songs (placed first: _joined_songs_last).
            join_main_key = str(entry.get("album_join_main_key") or "")
            if join_main_key and key == entry.get("album_join_bonus_key") and join_main_key in albums:
                key = join_main_key
            track_root_provenance = cached_root_provenance(
                entry.get("library_root_id"),
                entry.get("library_root_category"),
            )
            if key not in albums:
                cover_value = entry.get("cover_path")
                albums[key] = Album(
                    key=key,
                    name=album_name,
                    album_artist=display_album_artist,
                    artists=list(member_artists),
                    is_compilation=is_compilation,
                    cover_path=Path(cover_value) if cover_value else None,
                    cover_revision=str(entry.get("cover_revision") or "").strip() or None,
                    cover_selection_provenance=str(entry.get("cover_selection_provenance") or "").strip() or None,
                    cover_selection_origin=(
                        str(entry.get("cover_selection_origin") or "").strip().casefold()
                        if str(entry.get("cover_selection_origin") or "").strip().casefold()
                        in {"user", "automatic"}
                        else None
                    ),
                    local_cover_width=safe_int(entry.get("local_cover_width")),
                    local_cover_height=safe_int(entry.get("local_cover_height")),
                    remote_cover_url=str(entry.get("remote_cover_url") or "").strip() or None,
                    remote_cover_thumbnail_url=str(entry.get("remote_cover_thumbnail_url") or "").strip() or None,
                    remote_cover_source=str(entry.get("remote_cover_source") or "").strip() or None,
                    remote_cover_source_label=str(entry.get("remote_cover_source_label") or "").strip() or None,
                    remote_cover_album_url=str(entry.get("remote_cover_album_url") or "").strip() or None,
                    remote_cover_width=safe_int(entry.get("remote_cover_width")),
                    remote_cover_height=safe_int(entry.get("remote_cover_height")),
                    year=(
                        None
                        if bucket_has_conflicting_years and base_key not in separate_release_keys
                        else safe_int(entry.get("year"))
                    ),
                    release_date=(
                        None
                        if bucket_has_conflicting_years and base_key not in separate_release_keys
                        else str(entry.get("release_date") or "").strip() or None
                    ),
                    edition=edition,
                    release_type=str(entry.get("album_type") or "").strip() or None,
                    album_rating=safe_int(entry.get("album_rating")),
                    library_root_id=str(entry.get("library_root_id") or "").strip() or None,
                    library_root_category=str(entry.get("library_root_category") or "").strip() or None,
                    root_provenance=track_root_provenance,
                )
                setattr(albums[key], "_root_provenance_keys", {
                    (
                        track_root_provenance.get("root_id"),
                        track_root_provenance.get("category"),
                    )
                })
                setattr(albums[key], "_root_provenance_payloads", [track_root_provenance])
            duration = safe_int(entry.get("duration_seconds")) or 0
            album = albums[key]
            album.total_duration_seconds += duration
            if album.year is None and not bucket_has_conflicting_years:
                album.year = safe_int(entry.get("year"))
            if (
                not bucket_has_conflicting_years
                and not getattr(album, "release_date", None)
                and entry.get("release_date")
            ):
                album.release_date = str(entry.get("release_date")).strip() or None
            if album.edition is None and entry.get('edition'):
                album.edition = str(entry.get('edition')).strip() or None
            if album.release_type is None and entry.get("album_type"):
                album.release_type = str(entry.get("album_type")).strip() or None
            # The album's rating is the first rating read, a Main Music Library copy's first;
            # an unrated file (0) never holds the place of a later rated one.
            rating = safe_int(entry.get("album_rating"))
            from_main = entry.get("library_root_category") == "main_library"
            if album.album_rating is None or (rating and 1 <= rating <= 10 and (
                    not album.album_rating or (from_main and not getattr(album, "_album_rating_from_main", False)))):
                album.album_rating = rating
                setattr(album, "_album_rating_from_main", bool(rating) and from_main)
            if album.cover_path is None and entry.get("cover_path"):
                album.cover_path = Path(str(entry["cover_path"]))
            if not getattr(album, "cover_revision", None) and entry.get("cover_revision"):
                album.cover_revision = str(entry.get("cover_revision") or "").strip() or None
            if not getattr(album, "cover_selection_origin", None):
                candidate_origin = str(
                    entry.get("cover_selection_origin") or ""
                ).strip().casefold()
                if candidate_origin in {"user", "automatic"}:
                    album.cover_selection_origin = candidate_origin
            if getattr(album, "local_cover_width", None) is None:
                album.local_cover_width = safe_int(entry.get("local_cover_width"))
            if getattr(album, "local_cover_height", None) is None:
                album.local_cover_height = safe_int(entry.get("local_cover_height"))
            if not getattr(album, "remote_cover_url", None) and entry.get("remote_cover_url"):
                album.remote_cover_url = str(entry.get("remote_cover_url") or "").strip() or None
                album.remote_cover_thumbnail_url = str(entry.get("remote_cover_thumbnail_url") or "").strip() or None
                album.remote_cover_source = str(entry.get("remote_cover_source") or "").strip() or None
                album.remote_cover_source_label = str(entry.get("remote_cover_source_label") or "").strip() or None
                album.remote_cover_album_url = str(entry.get("remote_cover_album_url") or "").strip() or None
                album.remote_cover_width = safe_int(entry.get("remote_cover_width"))
                album.remote_cover_height = safe_int(entry.get("remote_cover_height"))
            root_provenance_keys = getattr(album, "_root_provenance_keys", set())
            root_provenance_payloads = getattr(album, "_root_provenance_payloads", [])
            track_root_key = (
                track_root_provenance.get("root_id"),
                track_root_provenance.get("category"),
            )
            if track_root_key not in root_provenance_keys:
                root_provenance_keys.add(track_root_key)
                root_provenance_payloads.append(track_root_provenance)
                setattr(album, "_root_provenance_keys", root_provenance_keys)
                setattr(album, "_root_provenance_payloads", root_provenance_payloads)
            if not getattr(album, "library_root_id", None):
                album.library_root_id = str(entry.get("library_root_id") or "").strip() or None
            if not getattr(album, "library_root_category", None):
                album.library_root_category = str(entry.get("library_root_category") or "").strip() or None
            album.tracks.append(Track(
                path=cached_path(entry["path"]), title=cached_display_text(entry["title"]),
                track_number=safe_int(entry.get("track_number")), disc_number=safe_int(entry.get("disc_number")),
                disc_number_raw=str(entry.get("disc_number_raw")) if entry.get("disc_number_raw") else None,
                total_discs=safe_int(entry.get("total_discs")),
                disc_subtitle=str(entry.get("disc_subtitle") or "").strip() or None,
                artist=cached_display_text(entry["artist"]) if entry.get("artist") else None,
                album=album_name,
                album_artist=cached_display_text(entry["album_artist"]),
                genre=str(entry.get("genre") or "").strip() or None,
                year=safe_int(entry.get("year")),
                release_date=str(entry.get("release_date") or "").strip() or None,
                edition=str(entry.get("edition")).strip() if entry.get("edition") else None,
                album_type=str(entry.get("album_type")).strip() if entry.get("album_type") else None,
                album_rating=safe_int(entry.get("album_rating")),
                exception_type=normalize_exception_value(entry.get("exception_type")) or None,
                custom_collection_name=str(entry.get("custom_collection_name") or "").strip() or None,
                cover_path=cached_path(entry["cover_path"]) if entry.get("cover_path") else None,
                cover_revision=str(entry.get("cover_revision") or "").strip() or None,
                local_cover_width=safe_int(entry.get("local_cover_width")),
                local_cover_height=safe_int(entry.get("local_cover_height")),
                remote_cover_url=str(entry.get("remote_cover_url") or "").strip() or None,
                remote_cover_thumbnail_url=str(entry.get("remote_cover_thumbnail_url") or "").strip() or None,
                remote_cover_source=str(entry.get("remote_cover_source") or "").strip() or None,
                remote_cover_source_label=str(entry.get("remote_cover_source_label") or "").strip() or None,
                remote_cover_album_url=str(entry.get("remote_cover_album_url") or "").strip() or None,
                remote_cover_width=safe_int(entry.get("remote_cover_width")),
                remote_cover_height=safe_int(entry.get("remote_cover_height")),
                duration_seconds=safe_int(entry.get("duration_seconds")),
                library_root_id=str(entry.get("library_root_id") or "").strip() or None,
                library_root_category=str(entry.get("library_root_category") or "").strip() or None,
                root_provenance=track_root_provenance,
            ))
            _cooperative_album_build_yield(construction_count, enabled=cooperative_yields_enabled)

    album_list = list(albums.values())
    for finalization_count, album in enumerate(album_list, start=1):
        root_provenance_payloads = getattr(album, "_root_provenance_payloads", None)
        if isinstance(root_provenance_payloads, list):
            album.root_provenance = summarize_root_provenance_payloads(root_provenance_payloads)
        from music_app.services.album_local_cover_integrity import apply_scoped_local_cover

        apply_scoped_local_cover(album, file_cache, rejected_paths)
        album.tracks.sort(key=lambda t: (
            t.disc_number if t.disc_number is not None else 999,
            t.track_number if t.track_number is not None else 999,
            t.title.lower(),
        ))
        _cooperative_album_build_yield(finalization_count, enabled=cooperative_yields_enabled, step=_COOPERATIVE_ALBUMS)
    _link_duplicate_album_sources(album_list, cooperative=cooperative_yields_enabled)
    album_list = _collapse_equivalent_duplicate_album_cards(album_list, cooperative=cooperative_yields_enabled)
    album_list.sort(key=album_sort_key)
    return album_list


def album_detail_to_dict(album: Album, *, config: object, **options) -> dict[str, object]:
    """`album_to_dict` with the album's move availability, for the album
    details and move surfaces. It probes the library folders; every other
    serializer uses `album_to_dict`, which never does."""
    return album_to_dict(album, move_availability=_album_move_availability(album, config), **options)


def album_to_dict(
    album: Album,
    *,
    public_safe: bool = False,
    client_surface_class: object = None,
    viewer_opinion_preferences: object = None,
    move_availability: dict[str, object] | None = None,
) -> dict[str, object]:
    client_surface_class = resolve_client_surface_class(client_surface_class)
    viewer_opinion_preferences = resolve_viewer_opinion_preferences(viewer_opinion_preferences)
    duplicate_sources = get_album_duplicate_sources(album)
    cached_signature = getattr(album, "_cached_album_payload_signature", None)
    cached_payload = getattr(album, "_cached_album_payload", None)
    album_note_payload = build_album_note_payload(album, album_ref=getattr(album, "key", None))
    visible_album_notes_payload = build_visible_album_notes_payload(album, album_ref=getattr(album, "key", None))
    payload_signature = _album_payload_signature(
        album,
        client_surface_class=client_surface_class,
        viewer_opinion_preferences=viewer_opinion_preferences,
        move_availability=move_availability,
        album_note_payload=album_note_payload,
        visible_album_notes_payload=visible_album_notes_payload,
    )
    if cached_signature == payload_signature and isinstance(cached_payload, dict):
        return _finalize_album_payload_for_viewer(cached_payload, public_safe=public_safe)

    tracks_payload, track_rows = _build_album_detail_track_payloads(
        album,
        client_surface_class=client_surface_class,
        viewer_opinion_preferences=viewer_opinion_preferences,
    )
    album_ref = str(getattr(album, "key", "") or "").strip()
    album_preference = _album_preference_to_dict()
    tag_album_rating = _album_tag_rating(getattr(album, "album_rating", None))
    tag_album_rating_source = _album_tag_rating_source(getattr(album, "album_rating", None))
    payload = {
        **_build_album_base_payload(
            album,
            album_ref=album_ref,
            album_preference=album_preference,
            tag_album_rating=tag_album_rating,
            tag_album_rating_source=tag_album_rating_source,
            move_availability=move_availability,
        ),
        **build_album_page_seam(getattr(album, "key", None)),
        "has_duplicate_files": bool(duplicate_sources),
        "duplicate_sources": duplicate_sources,
        "tracks": tracks_payload,
        "track_rows": track_rows,
    }
    payload = _apply_album_display_metadata_if_present(payload, album)
    (
        payload["crowd_opinion"],
        payload["friends_opinion"],
        payload["album_popularity"],
    ) = _build_album_opinion_payloads(
        album,
        viewer_opinion_preferences=viewer_opinion_preferences,
    )
    payload["gallery_list_block"] = _build_album_detail_gallery_list_block(
        album,
        track_rows=track_rows,
        album_preference=album_preference,
        tag_album_rating=tag_album_rating,
        tag_album_rating_source=tag_album_rating_source,
        crowd_opinion=payload["crowd_opinion"],
        friends_opinion=payload["friends_opinion"],
        album_popularity=payload["album_popularity"],
    )
    payload = _apply_album_note_seams(
        payload,
        album_note_payload=album_note_payload,
        visible_album_notes_payload=visible_album_notes_payload,
    )
    setattr(album, "_cached_album_payload_signature", payload_signature)
    setattr(album, "_cached_album_payload", payload)
    return _finalize_album_payload_for_viewer(payload, public_safe=public_safe)


def shared_album_display_artist(
    album: Album | dict[str, object],
    alias_to_canonical: dict[str, str] | None = None,
) -> str:
    alias_to_canonical = alias_to_canonical or {}
    if isinstance(album, dict):
        combined_artist = str(album.get("album_artist") or "").strip()
        is_compilation = bool(album.get("is_compilation", False))
        members = list(album.get("artists") or [])
    else:
        combined_artist = str(getattr(album, "album_artist", "") or "").strip()
        is_compilation = bool(getattr(album, "is_compilation", False))
        members = list(getattr(album, "artists", []) or [])
    if not is_compilation or _is_various_artist(combined_artist):
        return combined_artist

    canonical_members: list[str] = []
    seen = set()
    for member in members:
        artist = str(member or "").strip()
        if not artist:
            continue
        canonical = str(alias_to_canonical.get(artist, artist) or "").strip()
        canonical_key = _normalize_artist_key(canonical)
        if not canonical or canonical_key in seen:
            continue
        seen.add(canonical_key)
        canonical_members.append(canonical)
    if len(canonical_members) >= 2:
        return _format_shared_album_artist(canonical_members)
    return str(alias_to_canonical.get(combined_artist, combined_artist) or combined_artist).strip()


def build_artist_groups(
    albums: list[Album],
    alias_to_canonical: dict[str, str] | None = None,
    canonical_to_aliases: dict[str, list[str]] | None = None,
    *,
    album_serializer=None,
) -> list[dict[str, object]]:
    alias_to_canonical = alias_to_canonical or {}
    canonical_to_aliases = canonical_to_aliases or {}
    serializer = album_serializer or album_to_dict
    groups: dict[str, list[Album]] = {}
    for album in albums:
        album_artist = (
            str(album.get("album_artist") or "").strip()
            if isinstance(album, dict)
            else str(getattr(album, "album_artist", "") or "").strip()
        )
        is_compilation = (
            bool(album.get("is_compilation", False))
            if isinstance(album, dict)
            else bool(getattr(album, "is_compilation", False))
        )
        if is_compilation and not _is_various_artist(album_artist):
            artist = shared_album_display_artist(album, alias_to_canonical)
        else:
            artist = alias_to_canonical.get(album_artist, album_artist)
        groups.setdefault(artist, []).append(album)
    artist_groups = []
    for artist in sorted(groups, key=lambda value: value.lower()):
        aliases = canonical_to_aliases.get(artist, [artist]) or [artist]
        display_names = []
        seen = set()
        ordered_aliases = []
        if artist:
            ordered_aliases.append(artist)
        ordered_aliases.extend(name for name in aliases if name != artist)
        for name in ordered_aliases:
            text = str(name or "").strip()
            if not text:
                continue
            if text != artist and _is_collaboration_variant(text, artist):
                continue
            key = _normalize_artist_key(text)
            if key in seen:
                continue
            seen.add(key)
            display_names.append(text)
        artist_groups.append({
            "artist": artist,
            "artist_display": " / ".join(display_names) if display_names else artist,
            "albums": [serializer(album) for album in groups[artist]],
        })
    return artist_groups
