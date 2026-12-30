from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
import json
from pathlib import PurePosixPath, PureWindowsPath
import re

from music_app.services import foreground_requests


_COOPERATIVE_YIELD_INTERVAL = 256


def _yield_periodically(
    cooperate: Callable[[], None] | None,
    index: int,
) -> None:
    foreground_requests.give_way()
    if cooperate is not None and index % _COOPERATIVE_YIELD_INTERVAL == 0:
        cooperate()


_VA_NAMES = {"va", "v.a.", "various artists", "various artist", "various"}
_ARTIST_PUNCT_TRANSLATION = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201b": "'",
        "\u2032": "'",
        "\u02bc": "'",
        "\u00b4": "'",
        "`": "'",
    }
)
CURRENT_ALIAS_POLICY = 'current-v11-explicit-collaboration'
LEGACY_ALIAS_POLICY = 'legacy-v11-broad-aliases'
# The compatibility state proven for these two policies (migration 0111's check constraints), as SQL over a
# `library.local_relation_compatibility_state compatibility` row.
COMPATIBILITY_SEMANTICS_SQL = (f"compatibility.current_semantics='{CURRENT_ALIAS_POLICY}' "
                               f"and compatibility.legacy_semantics='{LEGACY_ALIAS_POLICY}'")


_EXPLICIT_COLLABORATION_RE = re.compile(
    r"\s+(?:feat\.?|featuring|with|vs|x)\s+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PostgresTrackLocationFact:
    """The artist/album container of an album's files: where aliases are joined."""

    library_root_id: str
    relative_parts: tuple[str, ...]


@dataclass(frozen=True)
class PostgresRelationAlbumFact:
    album_id: int
    album_artist: str
    artists: tuple[str, ...]
    locations: tuple[PostgresTrackLocationFact, ...]


def _row_mapping(row: object) -> Mapping[str, object]:
    if isinstance(row, Mapping):
        return row
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _text(row: Mapping[str, object], key: str) -> str:
    return str(row.get(key) or "").strip()


@lru_cache(maxsize=128)
def _path_flavor(root_path: str):
    if root_path.startswith("/"):
        root = PurePosixPath(root_path)
        return (PurePosixPath, root) if root.is_absolute() else None
    root = PureWindowsPath(root_path)
    return (PureWindowsPath, root) if root.is_absolute() else None


def _contains_dot_segments(value: str, *, windows: bool) -> bool:
    pieces = re.split(r"[\\/]" if windows else r"/", value)
    return any(piece in {".", ".."} for piece in pieces)


def root_relative_parts(
    row: Mapping[str, object],
) -> tuple[str, tuple[str, ...]] | None:
    root_id = _text(row, "library_root_id")
    root_text = _text(row, "root_path")
    if not root_id or not root_text:
        return None
    flavor = _path_flavor(root_text)
    if flavor is None:
        return None
    path_type, root = flavor
    windows = path_type is PureWindowsPath

    relative_text = _text(row, "relative_path")
    if relative_text and not _contains_dot_segments(relative_text, windows=windows):
        relative = path_type(relative_text)
        matches_flavor = windows or "\\" not in relative_text
        if (
            matches_flavor
            and not relative.is_absolute()
            and not relative.drive
            and not relative.root
            and relative.parts
        ):
            parts = tuple(part for part in relative.parts if part not in {"", "."})
            if parts:
                return root_id, parts

    private_text = _text(row, "private_path")
    if not private_text or _contains_dot_segments(private_text, windows=windows):
        return None
    private = path_type(private_text)
    if not private.is_absolute():
        return None
    root_parts = root.parts
    private_parts = private.parts
    if len(private_parts) <= len(root_parts):
        return None
    if windows:
        contained = tuple(part.casefold() for part in private_parts[: len(root_parts)]) == tuple(
            part.casefold() for part in root_parts
        )
    else:
        contained = private_parts[: len(root_parts)] == root_parts
    if not contained:
        return None
    parts = tuple(private_parts[len(root_parts) :])
    return (root_id, parts) if parts else None


def serialized_container_key(
    root_id: str,
    relative_parts: tuple[str, ...],
) -> str:
    return json.dumps(
        [str(root_id), *[part.casefold() for part in relative_parts]],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _normalize_spaces(text: str) -> str:
    return " ".join((text or "").strip().split())


@lru_cache(maxsize=32768)
def _normalize_key(text: str) -> str:
    return _normalize_spaces(text).translate(_ARTIST_PUNCT_TRANSLATION).casefold()


def _is_va_name(name: str) -> bool:
    return _normalize_key(name) in _VA_NAMES


@lru_cache(maxsize=32768)
def _looks_like_collaboration(name: str) -> bool:
    normalized = _normalize_key(name)
    if _is_va_name(normalized):
        return False
    if re.search(r"(?:'s|s')\s+\S", normalized):
        return True
    return any(
        marker in normalized
        for marker in ("&", "feat.", "feat", "featuring", "with", "vs", " x ", " и ", "/", ";", ",")
    )


def _display_choice(names: list[str], counts: Counter[str]) -> str:
    unique = sorted(
        set(names),
        key=lambda value: (_normalize_key(value), len(value), value.casefold()),
    )
    normalized_keys = {_normalize_key(value) for value in unique if value}
    case_only_variants = len(normalized_keys) == 1 and len(unique) > 1
    return max(
        unique,
        key=lambda value: (
            counts.get(value, 0),
            -len(value),
            -(
                sum(1 for char in value if char.isupper())
                if case_only_variants
                else -sum(1 for char in value if char.isupper())
            ),
            value.casefold(),
        ),
    )


def _prefix_match(alias_key: str, solo_key: str) -> bool:
    if not alias_key or not solo_key or alias_key == solo_key:
        return False
    if not alias_key.startswith(solo_key):
        return False
    remainder = alias_key[len(solo_key) :]
    return remainder.startswith(
        (",", " &", " feat", " featuring", " with", " vs", " x", " и", " /", ";")
    )


def _possessive_project_match(alias_key: str, solo_key: str) -> bool:
    if not alias_key or not solo_key or alias_key == solo_key:
        return False
    suffix = f" {solo_key}"
    if not alias_key.endswith(suffix):
        return False
    owner = alias_key[: -len(suffix)].rstrip()
    return bool(owner) and (owner.endswith("'s") or owner.endswith("s'"))


def could_be_alias_of(alias: str, solo: str) -> bool:
    """Whether a folder neighbour named ``solo`` has a say in what ``alias`` is an alias of, by either policy."""
    alias_key, solo_key = _normalize_key(alias), _normalize_key(solo)
    return _prefix_match(alias_key, solo_key) or _possessive_project_match(alias_key, solo_key)


def _contains_single_base(
    alias_key: str, solo_keys: set[str], *, legacy_possessive: bool = False,
) -> str | None:
    matches = [
        solo
        for solo in solo_keys
        if solo and (
            alias_key == solo or _prefix_match(alias_key, solo)
            or (legacy_possessive and _possessive_project_match(alias_key, solo))
        )
    ]
    return matches[0] if len(matches) == 1 else None


def _compact_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _normalize_key(text))


@lru_cache(maxsize=32768)
def _low_value_artist_key(text: str) -> str:
    normalized = _normalize_key(text)
    if not normalized:
        return ""
    if any(character.isalnum() and not character.isascii() for character in normalized):
        return ""
    normalized = re.sub(r"\band\b", " ", normalized)
    normalized = normalized.replace("&", " ")
    normalized = re.sub(r"[^a-z0-9]+", " ", normalized)
    return " ".join(normalized.split())


@lru_cache(maxsize=32768)
def _are_probable_artist_typos(left: str, right: str) -> bool:
    if not left or not right or left == right:
        return False
    left_compact = _compact_key(left)
    right_compact = _compact_key(right)
    if not left_compact or not right_compact:
        return False
    if left_compact[0] != right_compact[0]:
        return False
    if abs(len(left_compact) - len(right_compact)) > 2:
        return False
    # Shared album locations do not make different numbered artists aliases.
    if re.findall(r"\d+", left_compact) != re.findall(r"\d+", right_compact):
        return False
    matcher = SequenceMatcher(None, left_compact, right_compact)
    # quick_ratio is an upper bound: rejected pairs cannot meet the threshold.
    return matcher.quick_ratio() >= 0.9 and matcher.ratio() >= 0.9


def _merge_artist_alias(
    canonical: str,
    alternate: str,
    alias_to_canonical: dict[str, str],
    canonical_to_aliases: dict[str, set[str]],
) -> None:
    canonical = str(canonical or "").strip()
    alternate = str(alternate or "").strip()
    if not canonical or not alternate or canonical == alternate:
        return
    alternate_canonical = str(alias_to_canonical.get(alternate, alternate) or "").strip()
    if not alternate_canonical or alternate_canonical == canonical:
        return
    canonical_aliases = canonical_to_aliases.setdefault(canonical, set())
    alternate_aliases = canonical_to_aliases.pop(alternate_canonical, set())
    canonical_aliases.update({canonical, alternate_canonical})
    for alias in alternate_aliases | {alternate}:
        if alias:
            alias_to_canonical[alias] = canonical
            canonical_aliases.add(alias)


def _album_facts(
    rows: list[object],
    *,
    cooperate: Callable[[], None] | None = None,
) -> tuple[PostgresRelationAlbumFact, ...]:
    buckets: dict[int, dict[str, object]] = {}
    for row_index, raw_row in enumerate(rows):
        _yield_periodically(cooperate, row_index)
        row = _row_mapping(raw_row)
        try:
            album_id = int(row.get("album_id") or 0)
        except (TypeError, ValueError):
            continue
        if album_id <= 0:
            continue
        owner_artist = _text(row, "owner_artist_name")
        album_artist = _text(row, "album_artist") or owner_artist
        if album_id not in buckets:
            buckets[album_id] = {
                "album_artist": album_artist,
                "artists": set(),
                "locations": set(),
                "location_sources": set(),
            }
        bucket = buckets[album_id]
        member_artist = _text(row, "member_artist_name")
        for artist in (owner_artist, member_artist):
            if artist:
                bucket["artists"].add(artist)
        # Intake folder neighbors are not evidence that two names are one artist.
        # Keep their artists above, but exclude their locations from
        # folder-assisted aliases.
        location_parts = None
        if _text(row, "root_kind") == "main_library":
            # Album-member joins repeat each file. Validate each distinct source
            # once, retaining every input used by relative/fallback containment.
            source = tuple(_text(row, key) for key in (
                "library_root_id", "root_path", "relative_path", "private_path",
            ))
            if source not in bucket["location_sources"]:
                bucket["location_sources"].add(source)
                location_parts = root_relative_parts(row)
        if location_parts is not None:
            root_id, relative_parts = location_parts
            # Aliases use only the validated artist/album container.
            bucket["locations"].add(
                PostgresTrackLocationFact(library_root_id=root_id, relative_parts=relative_parts[:2])
            )

    facts = []
    for album_id, bucket in sorted(buckets.items()):
        album_artist = str(bucket["album_artist"] or "").strip()
        artists = tuple(sorted(bucket["artists"], key=str.casefold))
        if not artists and album_artist:
            artists = (album_artist,)
        facts.append(
            PostgresRelationAlbumFact(
                album_id=album_id,
                album_artist=album_artist,
                artists=artists,
                locations=tuple(
                    sorted(
                        bucket["locations"],
                        key=lambda value: (
                            value.library_root_id,
                            tuple(part.casefold() for part in value.relative_parts),
                            value.relative_parts,
                        ),
                    )
                ),
            )
        )
    return tuple(facts)


def _is_shared_display_credit(album: PostgresRelationAlbumFact) -> bool:
    """ID-009 (owner): an album credited "A / B" to its own artists A and B is shown under A and B.
    Its display credit is never an artist of its own: no tree row and no alias."""
    return (not _is_va_name(album.album_artist) and album.album_artist not in album.artists
            and len(set(album.artists)) >= 2)


def _build_alias_views(
    albums: tuple[PostgresRelationAlbumFact, ...],
    *,
    alias_policy: str = CURRENT_ALIAS_POLICY,
    cooperate: Callable[[], None] | None = None,
) -> dict[str, object]:
    if alias_policy not in {CURRENT_ALIAS_POLICY, LEGACY_ALIAS_POLICY}:
        raise ValueError(f'Unknown relation alias policy: {alias_policy}')
    artist_counts: Counter[str] = Counter()
    normalized_buckets: dict[str, list[str]] = defaultdict(list)
    container_to_artists: dict[tuple[str, tuple[str, ...]], set[str]] = defaultdict(set)
    structured_collaboration_names = {
        album.album_artist
        for album in albums
        if len(set(album.artists) - {album.album_artist}) >= 2
    }
    for album_index, album in enumerate(albums):
        _yield_periodically(cooperate, album_index)
        candidates = list(dict.fromkeys((
            *(() if _is_shared_display_credit(album) else (album.album_artist,)),
            *album.artists,
        )))
        containers = {
            (location.library_root_id, location.relative_parts[:2])
            for location in album.locations
            if location.relative_parts
        }
        for artist in candidates:
            artist = str(artist or "").strip()
            if not artist:
                continue
            artist_counts[artist] += 1
            normalized = _normalize_key(artist)
            if normalized:
                normalized_buckets[normalized].append(artist)
            for container in containers:
                container_to_artists[container].add(artist)

    normalized_display = {
        normalized: _display_choice(names, artist_counts)
        for normalized, names in normalized_buckets.items()
    }
    alias_to_canonical: dict[str, str] = {}
    canonical_to_aliases: dict[str, set[str]] = defaultdict(set)
    for normalized, names in normalized_buckets.items():
        canonical = normalized_display[normalized]
        for name in names:
            alias_to_canonical[name] = canonical
            canonical_to_aliases[canonical].add(name)

    signature_groups: dict[str, list[str]] = defaultdict(list)
    for canonical in list(canonical_to_aliases):
        foreground_requests.give_way()
        if canonical and not _is_va_name(canonical):
            signature = _low_value_artist_key(canonical)
            if signature:
                signature_groups[signature].append(canonical)
    for names in signature_groups.values():
        foreground_requests.give_way()
        unique = sorted(set(names), key=str.casefold)
        if len(unique) >= 2:
            canonical = _display_choice(unique, artist_counts)
            for alternate in unique:
                _merge_artist_alias(canonical, alternate, alias_to_canonical, canonical_to_aliases)

    for artists in container_to_artists.values():
        foreground_requests.give_way()
        if len(artists) < 2:
            continue
        local_signatures: dict[str, list[str]] = defaultdict(list)
        for artist in artists:
            if artist and not _is_va_name(artist) and _looks_like_collaboration(artist):
                signature = _low_value_artist_key(alias_to_canonical.get(artist, artist))
                if signature:
                    local_signatures[signature].append(artist)
        for names in local_signatures.values():
            canonical_names = sorted(
                {
                    alias_to_canonical.get(name, name)
                    for name in names
                    if alias_to_canonical.get(name, name)
                },
                key=str.casefold,
            )
            if len(canonical_names) >= 2:
                canonical = _display_choice(canonical_names, artist_counts)
                for alternate in canonical_names:
                    _merge_artist_alias(
                        canonical,
                        alternate,
                        alias_to_canonical,
                        canonical_to_aliases,
                    )

        solo_candidates = {}
        for artist in artists:
            if artist and not _is_va_name(artist) and not _looks_like_collaboration(artist):
                canonical_artist = alias_to_canonical.get(artist, artist)
                normalized = _normalize_key(canonical_artist)
                if normalized:
                    solo_candidates[normalized] = canonical_artist
        solo_keys = set(solo_candidates)
        for artist in artists:
            collaboration_candidate = (
                _looks_like_collaboration(artist) if alias_policy == LEGACY_ALIAS_POLICY
                else artist in structured_collaboration_names or bool(_EXPLICIT_COLLABORATION_RE.search(artist))
            )
            if not artist or _is_va_name(artist) or not collaboration_candidate:
                continue
            matched = _contains_single_base(
                _normalize_key(artist), solo_keys,
                legacy_possessive=alias_policy == LEGACY_ALIAS_POLICY,
            )
            if matched:
                _merge_artist_alias(
                    solo_candidates[matched],
                    artist,
                    alias_to_canonical,
                    canonical_to_aliases,
                )
        solo_artists = sorted(
            {
                alias_to_canonical.get(artist, artist)
                for artist in artists
                if artist and not _is_va_name(artist) and not _looks_like_collaboration(artist)
            },
            key=str.casefold,
        )
        for index, left in enumerate(solo_artists):
            foreground_requests.give_way()
            for right in solo_artists[index + 1 :]:
                if _are_probable_artist_typos(left, right):
                    canonical = _display_choice([left, right], artist_counts)
                    _merge_artist_alias(
                        canonical,
                        right if canonical == left else left,
                        alias_to_canonical,
                        canonical_to_aliases,
                    )

    artists_sidebar = []
    for canonical in sorted(canonical_to_aliases, key=str.casefold):
        foreground_requests.give_way()
        count = sum(artist_counts.get(alias, 0) for alias in canonical_to_aliases[canonical])
        artists_sidebar.append({"artist": canonical, "count": int(count)})
    return {
        "alias_to_canonical": alias_to_canonical,
        "canonical_to_aliases": {
            canonical: sorted(aliases, key=lambda alias: (alias.casefold(), alias))
            for canonical, aliases in canonical_to_aliases.items()
        },
        "artists_sidebar": artists_sidebar,
    }


def build_postgres_relation_alias_views(
    rows: list[object], *, alias_policy: str = CURRENT_ALIAS_POLICY,
) -> dict[str, object]:
    """The aliases, for a read that has no published projection yet."""
    return _build_alias_views(_album_facts(rows), alias_policy=alias_policy)


def build_postgres_relation_views(
    rows: list[object],
    *,
    alias_policy: str = CURRENT_ALIAS_POLICY,
    cooperate: Callable[[], None] | None = None,
) -> dict[str, object]:
    """Relation views from every live source row of the library (library-scale: registered)."""
    return _relation_views_from_rows(rows, alias_policy=alias_policy, cooperate=cooperate)


def build_component_relation_views(
    component_rows: list[object],
    *,
    alias_policy: str = CURRENT_ALIAS_POLICY,
    cooperate: Callable[[], None] | None = None,
) -> dict[str, object]:
    """Relation views of one affected component: the source rows of the albums a write changed and the
    albums related to them (affected-set, 6.5 11-23). It takes only those rows and never reads anything; an
    empty component (a library-wide marker alone) has empty views."""
    return _relation_views_from_rows(list(component_rows), alias_policy=alias_policy, cooperate=cooperate)


def _relation_views_from_rows(
    rows: list[object],
    *,
    alias_policy: str,
    cooperate: Callable[[], None] | None,
) -> dict[str, object]:
    alias_views = _build_alias_views(_album_facts(rows, cooperate=cooperate), alias_policy=alias_policy, cooperate=cooperate)
    artists_sidebar = alias_views["artists_sidebar"]
    return {
        "artists": [entry["artist"] for entry in artists_sidebar],
        "artists_sidebar": artists_sidebar,
        "alias_to_canonical": alias_views["alias_to_canonical"],
        "canonical_to_aliases": alias_views["canonical_to_aliases"],
    }
