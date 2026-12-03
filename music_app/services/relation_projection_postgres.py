from __future__ import annotations

from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from threading import Lock

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from threading import Event, Thread
from time import perf_counter, sleep
from typing import Any

from music_app.services.artist_family_postgres import (
    replace_artist_family_projection_in_transaction,
)
from music_app.services.cache import serialize_relation_views
from music_app.services.library_inventory_postgres import local_inventory_identity_key
from music_app.services.relation_projection_builder import (
    album_credited_artists,
    build_postgres_relation_views,
    relation_album_facts,
)

try:  # pragma: no cover - exercised when psycopg is installed locally.
    import psycopg
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
except ImportError:  # pragma: no cover - keeps the module importable without psycopg.
    psycopg = None
    dict_row = None
    Jsonb = None


RELATION_PROJECTION_BUILDER_VERSION = "local-relation-builder-v11"
RELATION_PROJECTION_METADATA_KEY = "relation_projection"
_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_PROJECTION_READY_MAX_ATTEMPTS = 3
_ARTIST_SEARCH_PROJECTION_ROWS_KEY = "_artist_search_projection_rows"
_COOPERATIVE_YIELD_INTERVAL = 256
_BACKGROUND_COOPERATIVE_SLEEP_SECONDS = 0.002


def _raise_if_projection_cancelled(cancel_requested: object | None) -> None:
    if cancel_requested is not None and cancel_requested.is_set():
        raise InterruptedError("Relation projection readiness was cancelled.")


def _cooperate_with_foreground(cancel_requested: object) -> None:
    _raise_if_projection_cancelled(cancel_requested)
    sleep(_BACKGROUND_COOPERATIVE_SLEEP_SECONDS)


@contextmanager
def _cancel_active_connection_on_request(
    connection: Any,
    cancel_requested: object | None,
):
    if cancel_requested is None:
        yield connection
        return
    _raise_if_projection_cancelled(cancel_requested)
    finished = Event()

    def cancel_active_connection() -> None:
        while not finished.wait(0.05):
            if not cancel_requested.is_set():
                continue
            cancel = getattr(connection, "cancel", None)
            if callable(cancel):
                cancel()
            return

    watcher = Thread(
        target=cancel_active_connection,
        name="albumhaven-relation-projection-cancel",
        daemon=True,
    )
    watcher.start()
    try:
        yield connection
    except Exception as exc:
        if cancel_requested.is_set():
            raise InterruptedError(
                "Relation projection readiness was cancelled."
            ) from exc
        raise
    finally:
        finished.set()
        watcher.join(timeout=0.2)
    _raise_if_projection_cancelled(cancel_requested)


def relation_projection_structure_complete(relation_views: object) -> bool:
    if not isinstance(relation_views, Mapping):
        return False
    required_mappings = (
        "alias_to_canonical",
        "canonical_to_aliases",
        "family_to_artists",
        "folder_related",
    )
    required_lists = (
        "artists",
        "artists_sidebar",
        "sidebar_families",
    )
    return all(isinstance(relation_views.get(key), Mapping) for key in required_mappings) and all(
        isinstance(relation_views.get(key), list) for key in required_lists
    )


class TargetedRelationPatchUnsupported(RuntimeError):
    pass


def _relation_value_contains_artist(value: object, artist_keys: set[str]) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in artist_keys
    if isinstance(value, Mapping):
        return any(
            _relation_value_contains_artist(item, artist_keys)
            for pair in value.items()
            for item in pair
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(
            _relation_value_contains_artist(item, artist_keys) for item in value
        )
    return False


def _affected_alias_groups_are_trivial(
    alias_to_canonical: object,
    canonical_to_aliases: object,
    artist_keys: set[str],
) -> bool:
    if not isinstance(alias_to_canonical, Mapping) or not isinstance(
        canonical_to_aliases,
        Mapping,
    ):
        return False
    for alias, canonical in alias_to_canonical.items():
        alias_key = str(alias or "").strip().casefold()
        canonical_key = str(canonical or "").strip().casefold()
        if (alias_key in artist_keys or canonical_key in artist_keys) and (
            alias_key != canonical_key
        ):
            return False
    for canonical, aliases in canonical_to_aliases.items():
        canonical_key = str(canonical or "").strip().casefold()
        alias_keys = {
            str(alias or "").strip().casefold()
            for alias in (aliases if isinstance(aliases, (list, tuple, set)) else [])
            if str(alias or "").strip()
        }
        if canonical_key in artist_keys or alias_keys & artist_keys:
            if canonical_key not in artist_keys or any(
                alias_key != canonical_key for alias_key in alias_keys
            ):
                return False
    return True


def _mapping_values_contain_artist(value: object, artist_keys: set[str]) -> bool:
    return isinstance(value, Mapping) and any(
        _relation_value_contains_artist(item, artist_keys) for item in value.values()
    )


def _affected_folder_relations_are_empty(
    folder_related: object,
    artist_keys: set[str],
) -> bool:
    if not isinstance(folder_related, Mapping):
        return False
    for artist, related in folder_related.items():
        artist_key = str(artist or "").strip().casefold()
        related_values = related if isinstance(related, (list, tuple, set, frozenset)) else []
        if artist_key in artist_keys and any(related_values):
            return False
        if artist_key not in artist_keys and _relation_value_contains_artist(
            related_values,
            artist_keys,
        ):
            return False
    return True


def _renamed_family_views(
    relation_views: Mapping[str, object],
    family_rename: Mapping[str, str],
) -> dict[str, object]:
    """Families, sidebar families and related artists after each renamed source artist became its
    destination at the same folders. The caller guarantees no file moved and no other credit of a
    source remains, so a family held a source only through the renamed albums."""
    renames = {str(source).strip().casefold(): str(target).strip() for source, target in family_rename.items()}
    family_to_artists = {
        str(family): {str(member).strip() for member in members if str(member or "").strip()}
        for family, members in (relation_views.get("family_to_artists") or {}).items()
    }
    affected_artists: set[str] = set()
    for family, members in list(family_to_artists.items()):
        if not {member.casefold() for member in members} & set(renames):
            continue
        renamed = {renames.get(member.casefold(), member) for member in members}
        affected_artists |= members | renamed
        if len(renamed) >= 2:
            family_to_artists[family] = renamed
        else:
            del family_to_artists[family]
    sidebar_families = []
    for entry in relation_views.get("sidebar_families") or []:
        family = str(entry.get("family") or "") if isinstance(entry, Mapping) else ""
        if not family:
            raise TargetedRelationPatchUnsupported("Sidebar family entries are incomplete.")
        if family not in family_to_artists:
            continue
        members = sorted(family_to_artists[family], key=str.casefold)
        sidebar_families.append({**entry, "artists": members, "count": len(members)})
    folder_related = {
        str(artist): set(related)
        for artist, related in (relation_views.get("folder_related") or {}).items()
        if str(artist) not in affected_artists
    }
    for artist in affected_artists:
        related = {
            other
            for members in family_to_artists.values()
            if artist in members
            for other in members
            if other != artist
        }
        if related:
            folder_related[artist] = related
    return {
        "family_to_artists": family_to_artists,
        "sidebar_families": sidebar_families,
        "folder_related": folder_related,
    }


def relation_families_involve(relation_views: Mapping[str, object], artist_names: set[str]) -> bool:
    """Whether any of [artist_names] is a family member, has related artists or heads a sidebar family."""
    keys = {str(name or "").strip().casefold() for name in artist_names if str(name or "").strip()}
    return (
        _mapping_values_contain_artist(relation_views.get("family_to_artists"), keys)
        or not _affected_folder_relations_are_empty(relation_views.get("folder_related"), keys)
        or _relation_value_contains_artist(relation_views.get("sidebar_families"), keys)
    )


def folder_related_changed_artists(
    before: Mapping[str, object],
    after: Mapping[str, object],
) -> set[str]:
    """Artists whose related artists differ between two projections (their family links change)."""
    old = {str(artist): set(related) for artist, related in (before.get("folder_related") or {}).items()}
    new = {str(artist): set(related) for artist, related in (after.get("folder_related") or {}).items()}
    return {artist for artist in old.keys() | new.keys() if old.get(artist, set()) != new.get(artist, set())}


def patch_structural_relation_views(
    relation_views: Mapping[str, object],
    *,
    affected_rows: list[object],
    source_artist_names: set[str],
    destination_artist_names: set[str],
    source_album_vacated: bool = False,
    family_rename: Mapping[str, str] | None = None,
    artist_album_counts: Mapping[str, int] | None = None,
) -> dict[str, object]:
    """[family_rename] maps each unused source artist to its destination when no file moved; it
    lets the patch carry families and related artists over instead of refusing them.
    [artist_album_counts], when given, are the affected names' exact album counts."""
    if not relation_projection_structure_complete(relation_views):
        raise TargetedRelationPatchUnsupported("Relation projection is incomplete.")

    affected_names = {
        str(name or "").strip().casefold()
        for name in source_artist_names | destination_artist_names
        if str(name or "").strip()
    }
    if not _affected_alias_groups_are_trivial(
        relation_views.get("alias_to_canonical"),
        relation_views.get("canonical_to_aliases"),
        affected_names,
    ):
        raise TargetedRelationPatchUnsupported(
            "Affected artist participates in a nontrivial alias group."
        )
    if family_rename is None and _mapping_values_contain_artist(
        relation_views.get("family_to_artists"),
        affected_names,
    ):
        raise TargetedRelationPatchUnsupported(
            "Affected artist participates in family_to_artists."
        )
    if family_rename is None and not _affected_folder_relations_are_empty(
        relation_views.get("folder_related"),
        affected_names,
    ):
        raise TargetedRelationPatchUnsupported(
            "Affected artist participates in folder_related."
        )
    if family_rename is None and _relation_value_contains_artist(
        relation_views.get("sidebar_families"),
        affected_names,
    ):
        raise TargetedRelationPatchUnsupported(
            "Affected artist participates in sidebar_families."
        )

    referenced_names = {
        str(row.get(field) or "").strip()
        for row in affected_rows
        if isinstance(row, Mapping)
        for field in (
            "owner_artist_name",
            "album_artist",
            "member_artist_name",
            "artist_name",
        )
        if str(row.get(field) or "").strip()
    }
    referenced_keys = {name.casefold() for name in referenced_names}
    source_names_by_key = {
        str(name or "").strip().casefold(): str(name or "").strip()
        for name in source_artist_names
        if str(name or "").strip()
    }
    destination_names_by_key = {
        str(name or "").strip().casefold(): str(name or "").strip()
        for name in destination_artist_names
        if str(name or "").strip()
    }
    if not set(destination_names_by_key).issubset(referenced_keys):
        raise TargetedRelationPatchUnsupported(
            "Destination artist facts are incomplete."
        )

    sidebar_entries = relation_views.get("artists_sidebar", [])
    if any(not isinstance(entry, Mapping) for entry in sidebar_entries):
        raise TargetedRelationPatchUnsupported("Artist sidebar entries are incomplete.")
    current_counts = {
        str(entry.get("artist") or "").strip().casefold(): int(
            entry.get("count") or 0
        )
        for entry in sidebar_entries
        if str(entry.get("artist") or "").strip()
    }
    if artist_album_counts is not None:
        exact_counts = {
            str(name).strip().casefold(): int(count) for name, count in artist_album_counts.items()
        }
        updated_counts = {key: exact_counts.get(key, 0) for key in affected_names}
    else:
        updated_counts = {
            key: current_counts.get(key, 0)
            - int(
                source_album_vacated
                and key in source_names_by_key
                and key not in destination_names_by_key
            )
            + int(key in destination_names_by_key and key not in source_names_by_key)
            for key in affected_names
        }
    patched = dict(relation_views)
    artists = {
        str(name or "").strip()
        for name in relation_views.get("artists", [])
        if str(name or "").strip()
        and str(name or "").strip().casefold() not in affected_names
    }
    artists.update(
        destination_names_by_key.get(
            normalized_name,
            source_names_by_key.get(normalized_name, normalized_name),
        )
        for normalized_name, count in updated_counts.items()
        if count > 0
    )
    patched["artists"] = sorted(artists, key=str.casefold)

    patched_sidebar = [
        {"artist": str(entry.get("artist") or "").strip(), "count": int(entry.get("count") or 0)}
        for entry in sidebar_entries
        if str(entry.get("artist") or "").strip()
        and str(entry.get("artist") or "").strip().casefold() not in affected_names
    ]
    patched_sidebar.extend(
        {
            "artist": destination_names_by_key.get(
                normalized_name,
                source_names_by_key.get(normalized_name, normalized_name),
            ),
            "count": count,
        }
        for normalized_name, count in updated_counts.items()
        if count > 0
    )
    patched["artists_sidebar"] = sorted(
        patched_sidebar,
        key=lambda entry: str(entry["artist"]).casefold(),
    )
    patched_folder_related = {
        str(artist): set(related)
        for artist, related in relation_views.get("folder_related", {}).items()
        if str(artist or "").strip().casefold() not in affected_names
    }
    patched_alias_to_canonical = {
        str(alias): str(canonical)
        for alias, canonical in relation_views.get("alias_to_canonical", {}).items()
        if str(alias or "").strip().casefold() not in affected_names
        and str(canonical or "").strip().casefold() not in affected_names
    }
    patched_canonical_to_aliases = {
        str(canonical): list(aliases)
        for canonical, aliases in relation_views.get(
            "canonical_to_aliases", {}
        ).items()
        if str(canonical or "").strip().casefold() not in affected_names
        and not {
            str(alias or "").strip().casefold()
            for alias in aliases
            if str(alias or "").strip()
        } & affected_names
    }
    for normalized_name, count in updated_counts.items():
        if count <= 0:
            continue
        display_name = destination_names_by_key.get(
            normalized_name,
            source_names_by_key.get(normalized_name, normalized_name),
        )
        patched_alias_to_canonical[display_name] = display_name
        patched_canonical_to_aliases[display_name] = [display_name]
        patched_folder_related[display_name] = set()
    patched["alias_to_canonical"] = patched_alias_to_canonical
    patched["canonical_to_aliases"] = patched_canonical_to_aliases
    patched["folder_related"] = patched_folder_related
    if family_rename is not None:
        patched.update(_renamed_family_views(relation_views, family_rename))
    return patched


def _names_by_key(names: set[str]) -> dict[str, str]:
    return {
        str(name or "").strip().casefold(): str(name or "").strip()
        for name in names
        if str(name or "").strip()
    }


def structural_alias_folds(
    relation_views: Mapping[str, object],
    *,
    source_artist_names: set[str],
    destination_artist_names: set[str],
) -> dict[str, str] | None:
    """The typo aliases an edit renames to their own canonical artist, or None for any other edit.

    A fold leaves the album in the same alias group: families, related artists and sidebar
    families are kept under canonical names, so only the group's aliases and count can change.
    """
    alias_to_canonical = relation_views.get("alias_to_canonical")
    canonical_to_aliases = relation_views.get("canonical_to_aliases")
    if not isinstance(alias_to_canonical, Mapping) or not isinstance(canonical_to_aliases, Mapping):
        return None
    sources = _names_by_key(source_artist_names)
    destinations = _names_by_key(destination_artist_names)
    canonical_by_alias = {str(alias).strip(): str(canonical).strip() for alias, canonical in alias_to_canonical.items()}
    folds: dict[str, str] = {}
    for key, source in sources.items():
        if key in destinations:
            continue
        canonical = canonical_by_alias.get(source, "")
        if (
            not canonical
            or canonical.casefold() == key
            or destinations.get(canonical.casefold()) != canonical
            or source not in {str(alias).strip() for alias in canonical_to_aliases.get(canonical) or []}
        ):
            return None
        folds[source] = canonical
    if not folds or not set(destinations) <= set(sources) | {canonical.casefold() for canonical in folds.values()}:
        return None
    # A typo is never a family member under its own name; if it is, the projection says otherwise.
    typo_keys = {source.casefold() for source in folds}
    if (
        _mapping_values_contain_artist(relation_views.get("family_to_artists"), typo_keys)
        or not _affected_folder_relations_are_empty(relation_views.get("folder_related"), typo_keys)
        or _relation_value_contains_artist(relation_views.get("sidebar_families"), typo_keys)
    ):
        return None
    return folds


def fold_structural_alias_relation_views(
    relation_views: Mapping[str, object],
    *,
    folds: Mapping[str, str],
    artist_album_counts: Mapping[str, int],
    orphaned_source_names: set[str],
) -> dict[str, object]:
    """The views after [folds], with each affected group recounted from [artist_album_counts].

    A typo no album, track or featured credit uses any more leaves its group, but only from a
    group of just it and its canonical artist: in a larger group it may be what joined the others.
    """
    patched = dict(relation_views)
    alias_to_canonical = dict(relation_views.get("alias_to_canonical") or {})
    canonical_to_aliases = {
        str(canonical): list(aliases)
        for canonical, aliases in (relation_views.get("canonical_to_aliases") or {}).items()
    }
    orphaned_keys = {str(name).strip().casefold() for name in orphaned_source_names}
    counts: dict[str, int] = {}
    for canonical in sorted(set(folds.values())):
        group = [str(alias).strip() for alias in canonical_to_aliases.get(canonical) or []]
        leaving = {source for source, target in folds.items() if target == canonical and source.casefold() in orphaned_keys}
        if leaving and set(group) - leaving - {canonical}:
            raise TargetedRelationPatchUnsupported("A typo leaving its group may join other aliases.")
        remaining = [alias for alias in group if alias not in leaving]
        count = sum(int(artist_album_counts.get(alias, 0)) for alias in remaining)
        if count <= 0 or canonical not in remaining:
            raise TargetedRelationPatchUnsupported("The folded group has no albums left.")
        for alias in leaving:
            alias_to_canonical.pop(alias, None)
        canonical_to_aliases[canonical] = sorted(remaining, key=str.casefold)
        counts[canonical] = count
    sidebar = []
    for entry in relation_views.get("artists_sidebar") or []:
        if not isinstance(entry, Mapping):
            raise TargetedRelationPatchUnsupported("Artist sidebar entries are incomplete.")
        artist = str(entry.get("artist") or "").strip()
        sidebar.append({"artist": artist, "count": counts.pop(artist, int(entry.get("count") or 0))})
    if counts:
        raise TargetedRelationPatchUnsupported("A folded canonical artist has no sidebar entry.")
    patched["artists_sidebar"] = sidebar
    patched["alias_to_canonical"] = alias_to_canonical
    patched["canonical_to_aliases"] = canonical_to_aliases
    return patched


def relation_artist_album_counts(rows: list[object], artist_names: set[str]) -> dict[str, int]:
    """Albums crediting each named artist, counted as the full build counts them."""
    # lower(), not casefold(): the keys are matched by Postgres lower() too.
    keys = {str(name or "").strip().lower() for name in artist_names if str(name or "").strip()}
    counts: dict[str, int] = {}
    for album in relation_album_facts(rows):
        for artist in album_credited_artists(album):
            if artist.lower() in keys:
                counts[artist] = counts.get(artist, 0) + 1
    return counts


def load_relation_artist_album_counts(connection: Any, artist_names: set[str]) -> dict[str, int]:
    """Reads only the albums that credit [artist_names] (by owner, album artist or featured)."""
    keys = sorted({str(name or "").strip().lower() for name in artist_names if str(name or "").strip()})
    if not keys:
        return {}
    rows = connection.execute(
        load_relation_source_rows_for_artists_sql(),
        {"artist_keys": keys},
    ).fetchall()
    return relation_artist_album_counts(list(rows), set(keys))


def relation_projection_stale_reason(scan_cache: object) -> str:
    if not isinstance(scan_cache, Mapping):
        return "missing_projection"
    relation_views = scan_cache.get("relation_views")
    if not relation_projection_structure_complete(relation_views):
        return "missing_projection" if not relation_views else "incomplete_projection"
    return relation_projection_metadata_stale_reason(scan_cache.get(RELATION_PROJECTION_METADATA_KEY))


def relation_projection_metadata_stale_reason(metadata: object) -> str:
    """Why a structurally complete projection is stale, from its metadata alone."""
    if not isinstance(metadata, Mapping):
        return "missing_readiness_metadata"
    if str(metadata.get("status") or "") != "ready":
        return "projection_not_ready"
    if str(metadata.get("builder_version") or "") != RELATION_PROJECTION_BUILDER_VERSION:
        return "builder_version_changed"
    source_fingerprint = str(metadata.get("source_fingerprint") or "")
    built_from_fingerprint = str(metadata.get("built_from_fingerprint") or "")
    if not source_fingerprint or source_fingerprint != built_from_fingerprint:
        return "source_fingerprint_changed"
    return ""


def artist_search_projection_stale_reason(scan_cache: object) -> str:
    if not isinstance(scan_cache, Mapping):
        return "missing_artist_search_projection"
    relation_views = scan_cache.get("relation_views")
    metadata = scan_cache.get(RELATION_PROJECTION_METADATA_KEY)
    stored_rows = scan_cache.get(_ARTIST_SEARCH_PROJECTION_ROWS_KEY)
    if not isinstance(relation_views, Mapping) or not isinstance(metadata, Mapping):
        return "missing_artist_search_projection"
    if not isinstance(stored_rows, list):
        return "missing_artist_search_projection"

    expected_rows = _artist_search_projection_rows(relation_views)
    actual_rows = sorted(
        (
            {
                "normalized_artist_key": _text_value(row, "normalized_artist_key"),
                "canonical_artist_name": _text_value(row, "canonical_artist_name"),
            }
            for row in stored_rows
        ),
        key=lambda row: row["normalized_artist_key"],
    )
    if actual_rows != expected_rows:
        return (
            "missing_artist_search_projection"
            if expected_rows and not actual_rows
            else "artist_search_projection_changed"
        )

    expected_builder_version = str(metadata.get("builder_version") or "")
    expected_source_fingerprint = str(metadata.get("source_fingerprint") or "")
    expected_relations_last_built = scan_cache.get("relations_last_built")
    if any(
        _text_value(row, "builder_version") != expected_builder_version
        or _text_value(row, "source_fingerprint") != expected_source_fingerprint
        or _row_mapping(row).get("relations_last_built") != expected_relations_last_built
        for row in stored_rows
    ):
        return "artist_search_projection_changed"
    return ""


def relation_projection_readiness_stale_reason(scan_cache: object) -> str:
    return relation_projection_stale_reason(scan_cache) or artist_search_projection_stale_reason(
        scan_cache
    )


def relation_source_fingerprint(
    rows: list[object],
    *,
    cooperate: Callable[[], None] | None = None,
) -> str:
    facts = set()
    for row_index, row in enumerate(rows):
        if cooperate is not None and row_index % _COOPERATIVE_YIELD_INTERVAL == 0:
            cooperate()
        facts.add(
            (
                _int_value(row, "album_id"),
                _int_value(row, "owner_artist_id"),
                _text_value(row, "owner_artist_name"),
                _text_value(row, "album_artist"),
                _bool_value(row, "album_is_compilation"),
                _int_value(row, "member_artist_id"),
                _text_value(row, "member_artist_name"),
                _text_value(row, "featured_kind"),
                _bool_value(row, "member_artist_is_album_wide_track_artist"),
                _text_value(row, "relation_evidence_kind"),
                _int_value(row, "track_file_id"),
                _text_value(row, "library_root_id"),
                _text_value(row, "root_kind"),
                _text_value(row, "root_path"),
                _text_value(row, "relative_path"),
                _text_value(row, "private_path"),
            )
        )
    # The digest of the compact JSON array of the sorted facts, fed one fact at a time: one dumps of
    # the whole array held the interpreter lock for its whole length (about a second on a CI runner
    # for 53k rows), so every request in that time waited. The bytes, and so the digest, are unchanged.
    digest = sha256(b"[")
    for fact_index, fact in enumerate(sorted(facts)):
        if cooperate is not None and fact_index % _COOPERATIVE_YIELD_INTERVAL == 0:
            cooperate()
        if fact_index:
            digest.update(b",")
        digest.update(json.dumps(fact, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    digest.update(b"]")
    return digest.hexdigest()


def build_relation_views_from_postgres_rows(
    config: Mapping[str, object],
    rows: list[object],
    *,
    cooperate: Callable[[], None] | None = None,
) -> dict[str, object]:
    del config
    if cooperate is None:
        return build_postgres_relation_views(rows)
    return build_postgres_relation_views(rows, cooperate=cooperate)


def build_ready_relation_projection_metadata(
    source_fingerprint: str,
    *,
    reason: str,
    duration_ms: float,
    built_at: str | None = None,
    source_row_count: int | None = None,
    phase_timings_ms: Mapping[str, object] | None = None,
) -> dict[str, object]:
    metadata = {
        "status": "ready",
        "builder_version": RELATION_PROJECTION_BUILDER_VERSION,
        "source_fingerprint": str(source_fingerprint),
        "built_from_fingerprint": str(source_fingerprint),
        "build_timestamp": built_at or datetime.now(timezone.utc).isoformat(),
        "duration_ms": round(max(float(duration_ms), 0.0), 2),
        "rebuild_reason": str(reason or "scan_publication"),
    }
    if source_row_count is not None:
        metadata["source_row_count"] = max(int(source_row_count), 0)
    if phase_timings_ms is not None:
        metadata["phase_timings_ms"] = {
            str(name): round(max(float(value or 0.0), 0.0), 2)
            for name, value in phase_timings_ms.items()
        }
    return metadata


_RELATION_REPAIRS_LOCK = Lock()
_RELATION_REPAIRS: dict[str, Future] = {}


def ensure_relation_projection_ready(
    config: Mapping[str, object],
    *,
    logger: object | None = None,
    connect: Callable[[str], Any] | None = None,
    cancel_requested: object | None = None,
) -> dict[str, object]:
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
    if not database_url:
        raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required for relation projection readiness.")
    _raise_if_projection_cancelled(cancel_requested)
    with _RELATION_REPAIRS_LOCK:
        future = _RELATION_REPAIRS.get(database_url)
        owns_repair = future is None
        if owns_repair:
            future = Future()
            _RELATION_REPAIRS[database_url] = future
    if not owns_repair:
        while True:
            _raise_if_projection_cancelled(cancel_requested)
            try:
                return future.result(timeout=0.1)
            except FutureTimeoutError:
                if future.done():
                    raise
    try:
        result = _ensure_relation_projection_ready(
            config, logger=logger, connect=connect, cancel_requested=cancel_requested,
        )
        future.set_result(result)
        return result
    except BaseException as error:
        future.set_exception(error)
        raise
    finally:
        with _RELATION_REPAIRS_LOCK:
            _RELATION_REPAIRS.pop(database_url, None)


def _ensure_relation_projection_ready(
    config: Mapping[str, object],
    *,
    logger: object | None = None,
    connect: Callable[[str], Any] | None = None,
    cancel_requested: object | None = None,
) -> dict[str, object]:
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
    if not database_url:
        raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required for relation projection readiness.")
    connector = connect or _connect
    started_at = perf_counter()
    phase_timings_ms: dict[str, float] = {}
    source_row_count = 0
    with connector(database_url) as connection:
        with _cancel_active_connection_on_request(connection, cancel_requested):
            snapshot_row = _first_row(connection.execute(_load_relation_projection_sql()))
    scan_cache = _relation_projection_scan_cache_from_row(snapshot_row)
    reason = relation_projection_readiness_stale_reason(scan_cache)
    if not reason:
        metadata = dict(scan_cache.get(RELATION_PROJECTION_METADATA_KEY) or {})
        return _projection_result(
            scan_cache.get("relation_views"),
            metadata,
            startup_rebuilt=False,
            reason="healthy",
            duration_ms=(perf_counter() - started_at) * 1000,
        )

    if config.get("SHARED_LIBRARY_BROWSE_ONLY") is True:
        raise RuntimeError("Shared browsing cannot rebuild a stale relation projection: " + reason)

    try:
        for attempt in range(_PROJECTION_READY_MAX_ATTEMPTS):
            _raise_if_projection_cancelled(cancel_requested)
            phase_timings_ms = {
                "source_load": 0.0,
                "fingerprint": 0.0,
                "pure_build": 0.0,
                "family_link_replacement": 0.0,
                "search_projection_replacement": 0.0,
                "snapshot_publication": 0.0,
            }
            source_connection = connector(database_url)
            try:
                with _cancel_active_connection_on_request(
                    source_connection,
                    cancel_requested,
                ):
                    baseline_snapshot_row = _first_row(
                        source_connection.execute(_load_scan_cache_sql())
                    )
                    baseline_scan_cache = _scan_cache_from_row(baseline_snapshot_row)
                    baseline_metadata = dict(
                        baseline_scan_cache.get(RELATION_PROJECTION_METADATA_KEY) or {}
                    )
                    phase_started_at = perf_counter()
                    rows = list(
                        source_connection.execute(load_relation_source_rows_sql()).fetchall()
                    )
                phase_timings_ms["source_load"] = (
                    perf_counter() - phase_started_at
                ) * 1000
                source_row_count = len(rows)
                _raise_if_projection_cancelled(cancel_requested)
                phase_started_at = perf_counter()
                if cancel_requested is None:
                    source_fingerprint = relation_source_fingerprint(rows)
                else:
                    source_fingerprint = relation_source_fingerprint(
                        rows,
                        cooperate=lambda: _cooperate_with_foreground(cancel_requested),
                    )
                phase_timings_ms["fingerprint"] = (
                    perf_counter() - phase_started_at
                ) * 1000
                # An inventory publication marks the projection stale without
                # checking its relation inputs; unchanged inputs need no rebuild.
                source_unchanged = _restorable_ready_metadata(baseline_scan_cache, source_fingerprint) is not None
                if not source_unchanged:
                    phase_started_at = perf_counter()
                    if cancel_requested is None:
                        relation_views = build_relation_views_from_postgres_rows(config, rows)
                    else:
                        relation_views = build_relation_views_from_postgres_rows(
                            config,
                            rows,
                            cooperate=lambda: _cooperate_with_foreground(cancel_requested),
                        )
                    phase_timings_ms["pure_build"] = (
                        perf_counter() - phase_started_at
                    ) * 1000
                    if not relation_projection_structure_complete(relation_views):
                        raise RuntimeError("Relation projection builder returned an incomplete projection.")
                _raise_if_projection_cancelled(cancel_requested)
            finally:
                close_source_connection = getattr(source_connection, "close", None)
                if callable(close_source_connection):
                    close_source_connection()

            retry_with_current_sources = False
            with connector(database_url) as connection:
                with _cancel_active_connection_on_request(connection, cancel_requested):
                    # Inventory writers lock library metadata before replacing family
                    # rows. Join that publication order only after source building.
                    connection.execute(inventory_publication_advisory_lock_sql())
                    connection.execute(relation_projection_advisory_lock_sql())
                    locked_snapshot_row = _first_row(connection.execute(_load_scan_cache_sql()))
                    locked_scan_cache = _scan_cache_from_row(locked_snapshot_row)
                    locked_metadata = dict(
                        locked_scan_cache.get(RELATION_PROJECTION_METADATA_KEY) or {}
                    )
                    # An inventory publication only flips the status to stale,
                    # which leaves an already-stale identity unchanged; its
                    # revision tells a projection built before it apart.
                    baseline_publication_identity = (
                        _int_value(baseline_snapshot_row, "inventory_mutation_revision"),
                        str(baseline_metadata.get("status") or ""),
                        str(baseline_metadata.get("builder_version") or ""),
                        str(baseline_metadata.get("source_fingerprint") or ""),
                        str(baseline_metadata.get("built_from_fingerprint") or ""),
                    )
                    locked_publication_identity = (
                        _int_value(locked_snapshot_row, "inventory_mutation_revision"),
                        str(locked_metadata.get("status") or ""),
                        str(locked_metadata.get("builder_version") or ""),
                        str(locked_metadata.get("source_fingerprint") or ""),
                        str(locked_metadata.get("built_from_fingerprint") or ""),
                    )
                    if (
                        str(locked_metadata.get("status") or "") == "stale"
                        and locked_publication_identity != baseline_publication_identity
                    ):
                        retry_with_current_sources = True
                    else:
                        locked_reason = relation_projection_readiness_stale_reason(
                            locked_scan_cache
                        )
                        if not locked_reason:
                            return _projection_result(
                                locked_scan_cache.get("relation_views"),
                                locked_metadata,
                                startup_rebuilt=False,
                                reason="healthy",
                                duration_ms=(perf_counter() - started_at) * 1000,
                            )
                        if source_unchanged:
                            restored_metadata = _restorable_ready_metadata(locked_scan_cache, source_fingerprint)
                            if restored_metadata is not None:
                                return _restore_unchanged_projection(
                                    connection,
                                    locked_scan_cache,
                                    restored_metadata,
                                    duration_ms=(perf_counter() - started_at) * 1000,
                                )
                            # The projection changed after its sources were read.
                            retry_with_current_sources = True
                        else:
                            reason = locked_reason
                            scan_cache = locked_scan_cache
                            duration_ms = (perf_counter() - started_at) * 1000
                            metadata = build_ready_relation_projection_metadata(
                                source_fingerprint,
                                reason=reason,
                                duration_ms=duration_ms,
                                source_row_count=source_row_count,
                                phase_timings_ms=phase_timings_ms,
                            )
                            relations_last_built = datetime.now(timezone.utc).timestamp()
                            next_scan_cache = {
                                key: value
                                for key, value in scan_cache.items()
                                if key != _ARTIST_SEARCH_PROJECTION_ROWS_KEY
                            }
                            next_scan_cache["relation_views"] = serialize_relation_views(relation_views)
                            next_scan_cache["relations_last_built"] = relations_last_built
                            next_scan_cache[RELATION_PROJECTION_METADATA_KEY] = metadata
                            phase_started_at = perf_counter()
                            replace_artist_family_projection_in_transaction(
                                connection,
                                relation_views,
                                relations_last_built=relations_last_built,
                            )
                            phase_timings_ms["family_link_replacement"] = (
                                perf_counter() - phase_started_at
                            ) * 1000
                            phase_started_at = perf_counter()
                            replace_artist_search_projection_in_transaction(
                                connection,
                                relation_views,
                                metadata=metadata,
                                relations_last_built=relations_last_built,
                            )
                            phase_timings_ms["search_projection_replacement"] = (
                                perf_counter() - phase_started_at
                            ) * 1000
                            phase_started_at = perf_counter()
                            connection.execute(
                                _save_scan_cache_sql(),
                                {"scan_cache": _jsonb(next_scan_cache)},
                            )
                            phase_timings_ms["snapshot_publication"] = (
                                perf_counter() - phase_started_at
                            ) * 1000
                            duration_ms = (perf_counter() - started_at) * 1000
            if not retry_with_current_sources:
                break
            reason = "source_fingerprint_changed"
            if attempt == _PROJECTION_READY_MAX_ATTEMPTS - 1:
                raise RuntimeError(
                    "Relation projection sources changed during all bounded publication attempts."
                )
    except InterruptedError:
        raise
    except Exception as exc:
        _persist_failed_projection_status(
            database_url,
            reason=reason,
            duration_ms=(perf_counter() - started_at) * 1000,
            error=exc,
            connect=connector,
        )
        if logger is not None:
            logger.error(
                "Relation projection startup rebuild failed reason=%s duration_ms=%.2f error=%s",
                reason,
                (perf_counter() - started_at) * 1000,
                exc,
            )
        raise RuntimeError(f"Relation projection startup rebuild failed ({reason}): {exc}") from exc

    if logger is not None:
        logger.info(
            "Relation projection startup readiness ready=true rebuilt=true "
            "reason=%s builder_version=%s source_row_count=%d duration_ms=%.2f "
            "source_load=%.2f fingerprint=%.2f pure_build=%.2f "
            "family_link_replacement=%.2f search_projection_replacement=%.2f "
            "snapshot_publication=%.2f",
            reason,
            RELATION_PROJECTION_BUILDER_VERSION,
            source_row_count,
            duration_ms,
            phase_timings_ms["source_load"],
            phase_timings_ms["fingerprint"],
            phase_timings_ms["pure_build"],
            phase_timings_ms["family_link_replacement"],
            phase_timings_ms["search_projection_replacement"],
            phase_timings_ms["snapshot_publication"],
        )
    return _projection_result(
        relation_views,
        metadata,
        startup_rebuilt=True,
        reason=reason,
        duration_ms=duration_ms,
        source_row_count=source_row_count,
        phase_timings_ms=phase_timings_ms,
    )


def replace_artist_search_projection_in_transaction(
    connection: Any,
    relation_views: Mapping[str, object],
    *,
    metadata: Mapping[str, object],
    relations_last_built: float,
) -> int:
    rows = _artist_search_projection_rows(relation_views)
    builder_version = str(metadata.get("builder_version") or "").strip()
    source_fingerprint = str(metadata.get("source_fingerprint") or "").strip()
    if not builder_version or not source_fingerprint:
        raise RuntimeError("Ready projection metadata is required for search publication.")
    result = _first_row(
        connection.execute(
            _replace_artist_search_projection_sql(),
            {
                "rows": _jsonb(rows),
                "builder_version": builder_version,
                "source_fingerprint": source_fingerprint,
                "relations_last_built": relations_last_built,
            },
        )
    )
    replacement_count = int(_row_mapping(result).get("replacement_row_count") or 0)
    if replacement_count != len(rows):
        raise RuntimeError(
            "Artist-search projection replacement count did not match input "
            f"({replacement_count}/{len(rows)})."
        )
    return replacement_count


def patch_artist_search_projection_in_transaction(
    connection: Any,
    relation_views: Mapping[str, object],
    *,
    affected_artist_names: set[str],
    metadata: Mapping[str, object],
    relations_last_built: float,
) -> int:
    affected_normalized_keys = sorted({
        normalized_key
        for artist_name in affected_artist_names
        if (normalized_key := local_inventory_identity_key(artist_name))
    })
    if not affected_normalized_keys:
        raise ValueError("Artist-search projection patch requires at least one affected identity.")
    if len(affected_normalized_keys) > 256:
        raise ValueError("Artist-search projection patch accepts at most 256 affected identities.")
    affected_key_set = set(affected_normalized_keys)
    rows = [
        row
        for row in _artist_search_projection_rows(relation_views)
        if row["normalized_artist_key"] in affected_key_set
    ]
    builder_version = str(metadata.get("builder_version") or "").strip()
    source_fingerprint = str(metadata.get("source_fingerprint") or "").strip()
    if not builder_version or not source_fingerprint:
        raise RuntimeError("Ready projection metadata is required for search publication.")
    result = _first_row(
        connection.execute(
            _patch_artist_search_projection_sql(),
            {
                "affected_normalized_keys": affected_normalized_keys,
                "rows": _jsonb(rows),
                "builder_version": builder_version,
                "source_fingerprint": source_fingerprint,
                "relations_last_built": relations_last_built,
            },
        )
    )
    return int(_row_mapping(result).get("patch_row_count") or 0)


def _artist_search_projection_rows(
    relation_views: Mapping[str, object],
) -> list[dict[str, str]]:
    identity_to_canonical: dict[str, str] = {}
    alias_to_canonical = relation_views.get("alias_to_canonical")
    if isinstance(alias_to_canonical, Mapping):
        for alias, canonical in alias_to_canonical.items():
            normalized_key = local_inventory_identity_key(alias)
            canonical_name = str(canonical or "").strip()
            if normalized_key and canonical_name:
                identity_to_canonical.setdefault(normalized_key, canonical_name)
    canonical_to_aliases = relation_views.get("canonical_to_aliases")
    if isinstance(canonical_to_aliases, Mapping):
        for canonical, aliases in canonical_to_aliases.items():
            canonical_name = str(canonical or "").strip()
            if not canonical_name:
                continue
            canonical_key = local_inventory_identity_key(canonical_name)
            if canonical_key:
                identity_to_canonical.setdefault(canonical_key, canonical_name)
            if not isinstance(aliases, (list, tuple, set)):
                continue
            for alias in aliases:
                normalized_key = local_inventory_identity_key(alias)
                if normalized_key:
                    identity_to_canonical.setdefault(normalized_key, canonical_name)
    return [
        {
            "normalized_artist_key": normalized_key,
            "canonical_artist_name": identity_to_canonical[normalized_key],
        }
        for normalized_key in sorted(identity_to_canonical)
    ]


def _restorable_ready_metadata(
    scan_cache: Mapping[str, object],
    source_fingerprint: str,
) -> dict[str, object] | None:
    """Ready metadata for a projection marked stale whose sources did not change."""
    metadata = scan_cache.get(RELATION_PROJECTION_METADATA_KEY)
    if not isinstance(metadata, Mapping) or metadata.get("status") != "stale":
        return None
    ready = {**metadata, "status": "ready"}
    if (
        ready.get("built_from_fingerprint") != source_fingerprint
        or relation_projection_stale_reason({**scan_cache, RELATION_PROJECTION_METADATA_KEY: ready})
    ):
        return None
    return ready


def _restore_unchanged_projection(
    connection: Any,
    scan_cache: Mapping[str, object],
    metadata: Mapping[str, object],
    *,
    duration_ms: float,
) -> dict[str, object]:
    """Republish the existing views as ready; the locked snapshot was checked
    against the baseline, so it still matches the loaded sources."""
    next_scan_cache = {
        key: value
        for key, value in scan_cache.items()
        if key != _ARTIST_SEARCH_PROJECTION_ROWS_KEY
    }
    next_scan_cache[RELATION_PROJECTION_METADATA_KEY] = dict(metadata)
    connection.execute(_save_scan_cache_sql(), {"scan_cache": _jsonb(next_scan_cache)})
    if artist_search_projection_stale_reason({**scan_cache, RELATION_PROJECTION_METADATA_KEY: metadata}):
        replace_artist_search_projection_in_transaction(
            connection,
            next_scan_cache["relation_views"],
            metadata=metadata,
            relations_last_built=float(scan_cache.get("relations_last_built") or 0.0),
        )
    return _projection_result(
        scan_cache.get("relation_views"),
        metadata,
        startup_rebuilt=False,
        reason="source_unchanged",
        duration_ms=duration_ms,
    )


def _projection_result(
    relation_views: object,
    metadata: Mapping[str, object],
    *,
    startup_rebuilt: bool,
    reason: str,
    duration_ms: float,
    source_row_count: int | None = None,
    phase_timings_ms: Mapping[str, object] | None = None,
) -> dict[str, object]:
    stored_timings = metadata.get("phase_timings_ms")
    timings = phase_timings_ms if phase_timings_ms is not None else stored_timings
    if not isinstance(timings, Mapping):
        timings = {}
    result = {
        "ready": True,
        "builder_version": str(metadata.get("builder_version") or RELATION_PROJECTION_BUILDER_VERSION),
        "startup_rebuilt": bool(startup_rebuilt),
        "rebuild_reason": str(reason),
        "last_rebuild_reason": str(metadata.get("rebuild_reason") or ""),
        "last_rebuild_timestamp": str(metadata.get("build_timestamp") or ""),
        "duration_ms": round(max(float(duration_ms), 0.0), 2),
        "relation_views": dict(relation_views or {}),
    }
    if source_row_count is not None or "source_row_count" in metadata:
        result["source_row_count"] = max(
            int(source_row_count if source_row_count is not None else metadata.get("source_row_count") or 0),
            0,
        )
    if timings:
        result["phase_timings_ms"] = {
            str(name): round(max(float(value or 0.0), 0.0), 2)
            for name, value in timings.items()
        }
    return result


def _persist_failed_projection_status(
    database_url: str,
    *,
    reason: str,
    duration_ms: float,
    error: Exception,
    connect: Callable[[str], Any],
) -> None:
    failure_metadata = {
        "status": "failed",
        "builder_version": RELATION_PROJECTION_BUILDER_VERSION,
        "duration_ms": round(max(float(duration_ms), 0.0), 2),
        "rebuild_reason": str(reason),
        "failed_at": datetime.now(timezone.utc).isoformat(),
        "error_type": type(error).__name__,
    }
    try:
        with connect(database_url) as connection:
            connection.execute(relation_projection_advisory_lock_sql())
            locked_snapshot_row = _first_row(connection.execute(_load_scan_cache_sql()))
            locked_scan_cache = _scan_cache_from_row(locked_snapshot_row)
            if not relation_projection_readiness_stale_reason(locked_scan_cache):
                return
            connection.execute(
                _merge_failed_projection_status_sql(),
                {"relation_projection": _jsonb(failure_metadata)},
            )
    except Exception:
        pass


def _connect(database_url: str) -> Any:
    if psycopg is None:
        raise RuntimeError("psycopg is required for Postgres relation projection readiness.")
    return psycopg.connect(database_url, row_factory=dict_row)


def _jsonb(value: object) -> object:
    return Jsonb(value) if Jsonb is not None else value


def _row_mapping(row: object) -> dict[str, object]:
    if isinstance(row, dict):
        return row
    if hasattr(row, "keys"):
        return {str(key): row[key] for key in row.keys()}
    return {}


def _first_row(cursor: object) -> object | None:
    fetchone = getattr(cursor, "fetchone", None)
    return fetchone() if callable(fetchone) else None


def _scan_cache_from_row(row: object | None) -> dict[str, object]:
    row_mapping = _row_mapping(row) if row is not None else {}
    payload = row_mapping.get("scan_cache")
    scan_cache = dict(payload) if isinstance(payload, Mapping) else {}
    scan_cache[_ARTIST_SEARCH_PROJECTION_ROWS_KEY] = row_mapping.get(
        "artist_search_projection"
    )
    return scan_cache


def _relation_projection_scan_cache_from_row(row: object | None) -> dict[str, object]:
    row_mapping = _row_mapping(row) if row is not None else {}
    return {
        "relation_views": row_mapping.get("relation_views"),
        RELATION_PROJECTION_METADATA_KEY: row_mapping.get(RELATION_PROJECTION_METADATA_KEY),
        "relations_last_built": row_mapping.get("relations_last_built"),
        _ARTIST_SEARCH_PROJECTION_ROWS_KEY: row_mapping.get(
            "artist_search_projection"
        ),
    }


def _text_value(row: object, key: str) -> str:
    return str(_row_mapping(row).get(key) or "").strip()


def _int_value(row: object, key: str) -> int:
    try:
        return int(_row_mapping(row).get(key) or 0)
    except (TypeError, ValueError):
        return 0


def _bool_value(row: object, key: str) -> bool:
    value = _row_mapping(row).get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value or "").strip().casefold() in {
        "1",
        "t",
        "true",
        "y",
        "yes",
        "on",
    }


def _load_scan_cache_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select
          library.libraries.metadata -> 'scan_cache' as scan_cache,
          library.libraries.metadata -> 'inventory_mutation_revision' as inventory_mutation_revision,
          coalesce(
            (
              select jsonb_agg(
                jsonb_build_object(
                  'normalized_artist_key', search_projection.normalized_artist_key,
                  'canonical_artist_name', search_projection.canonical_artist_name,
                  'builder_version', search_projection.builder_version,
                  'source_fingerprint', search_projection.source_fingerprint,
                  'relations_last_built', search_projection.relations_last_built
                )
                order by search_projection.normalized_artist_key
              )
              from library.local_artist_search_projection as search_projection
              where search_projection.library_id = library.libraries.id
            ),
            '[]'::jsonb
          ) as artist_search_projection
        from library.libraries
        join bootstrap_context on bootstrap_context.library_id = library.libraries.id
        limit 1;
    """


def _load_relation_projection_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select
          library.libraries.metadata #> '{scan_cache,relation_views}' as relation_views,
          library.libraries.metadata #> '{scan_cache,relation_projection}' as relation_projection,
          library.libraries.metadata #> '{scan_cache,relations_last_built}' as relations_last_built,
          coalesce(
            (
              select jsonb_agg(
                jsonb_build_object(
                  'normalized_artist_key', search_projection.normalized_artist_key,
                  'canonical_artist_name', search_projection.canonical_artist_name,
                  'builder_version', search_projection.builder_version,
                  'source_fingerprint', search_projection.source_fingerprint,
                  'relations_last_built', search_projection.relations_last_built
                )
                order by search_projection.normalized_artist_key
              )
              from library.local_artist_search_projection as search_projection
              where search_projection.library_id = library.libraries.id
            ),
            '[]'::jsonb
          ) as artist_search_projection
        from library.libraries
        join bootstrap_context on bootstrap_context.library_id = library.libraries.id
        limit 1;
    """


def _save_scan_cache_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        update library.libraries
           set metadata = library.libraries.metadata || jsonb_build_object('scan_cache', %(scan_cache)s::jsonb),
               updated_at = now()
        from bootstrap_context
        where library.libraries.id = bootstrap_context.library_id;
    """


def _replace_artist_search_projection_sql() -> str:
    return """
        select library.replace_local_artist_search_projection(
          %(rows)s::jsonb,
          %(builder_version)s::text,
          %(source_fingerprint)s::text,
          %(relations_last_built)s::double precision
        ) as replacement_row_count;
    """


def _patch_artist_search_projection_sql() -> str:
    return """
        select library.patch_local_artist_search_projection(
          %(affected_normalized_keys)s::text[],
          %(rows)s::jsonb,
          %(builder_version)s::text,
          %(source_fingerprint)s::text,
          %(relations_last_built)s::double precision
        ) as patch_row_count;
    """


def _merge_failed_projection_status_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        update library.libraries
           set metadata = library.libraries.metadata || jsonb_build_object(
                 'scan_cache',
                 coalesce(library.libraries.metadata -> 'scan_cache', '{}'::jsonb)
                   || jsonb_build_object(
                        'relation_projection',
                        %(relation_projection)s::jsonb
                      )
               ),
               updated_at = now()
        from bootstrap_context
        where library.libraries.id = bootstrap_context.library_id;
    """


def load_relation_alias_source_rows_sql() -> str:
    """Keep album membership and locations separate instead of multiplying them."""
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ), live_files as materialized (
          select tracks.album_id, files.library_root_id::text as library_root_id,
                 roots.root_kind::text as root_kind, roots.root_path,
                 min(files.relative_path) as relative_path,
                 min(files.private_path) as private_path
          from bootstrap_context
          join library.local_tracks as tracks
            on tracks.library_id = bootstrap_context.library_id
          join library.local_track_files as files
            on files.track_id = tracks.id
           and files.scan_cache_stale is false
          join library.library_roots as roots
            on roots.id = files.library_root_id
           and roots.library_id = bootstrap_context.library_id
          where tracks.album_id is not null
          group by
            tracks.album_id,
            files.library_root_id,
            roots.root_kind,
            roots.root_path,
            regexp_replace(
              replace(btrim(coalesce(files.relative_path, '')), chr(92), '/'),
              '(^|/)[^/]*$',
              ''
            ),
            regexp_replace(
              replace(btrim(coalesce(files.private_path, '')), chr(92), '/'),
              '(^|/)[^/]*$',
              ''
            )
        ), album_facts as materialized (
          select albums.id as album_id, albums.library_id,
                 owner.name as owner_artist_name,
                 coalesce(nullif(albums.metadata ->> 'album_artist', ''), owner.name) as album_artist
          from bootstrap_context
          join library.local_albums as albums
            on albums.library_id = bootstrap_context.library_id
          join (select distinct album_id from live_files) as live_albums
            on live_albums.album_id = albums.id
          left join library.local_artists as owner on owner.id = albums.artist_id
        )
        select album_facts.album_id, album_facts.owner_artist_name, album_facts.album_artist,
               member.name as member_artist_name,
               null::text as library_root_id, null::text as root_kind,
               null::text as root_path, null::text as relative_path, null::text as private_path
        from album_facts
        left join library.local_album_featured_artists as membership
          on membership.library_id = album_facts.library_id
         and membership.album_id = album_facts.album_id
        left join library.local_artists as member on member.id = membership.artist_id
        union all
        select album_facts.album_id, album_facts.owner_artist_name, album_facts.album_artist,
               null::text as member_artist_name,
               live_files.library_root_id, live_files.root_kind, live_files.root_path,
               live_files.relative_path, live_files.private_path
        from album_facts
        join live_files on live_files.album_id = album_facts.album_id;
    """


_RELATION_SOURCE_TARGET_CTES = """
        target_artist_ids as (
          select library.local_artists.id
          from bootstrap_context
          cross join unnest(%(artist_keys)s::text[]) as target(artist_key)
          join library.local_artists
            on library.local_artists.library_id = bootstrap_context.library_id
           and lower(btrim(coalesce(library.local_artists.name, ''))) = target.artist_key
        ),
        target_albums as (
          select library.local_albums.id as album_id
          from library.local_albums
          where library.local_albums.artist_id in (select id from target_artist_ids)
          union
          select library.local_albums.id
          from bootstrap_context
          cross join unnest(%(artist_keys)s::text[]) as target(artist_key)
          join library.local_albums
            on library.local_albums.library_id = bootstrap_context.library_id
           and lower(btrim(coalesce(library.local_albums.metadata ->> 'album_artist', ''))) = target.artist_key
          union
          select library.local_album_featured_artists.album_id
          from library.local_album_featured_artists
          where library.local_album_featured_artists.artist_id in (select id from target_artist_ids)
        ),"""
_RELATION_SOURCE_LIVE_FILES_FILTER = "          where library.local_tracks.album_id is not null\n"


def load_relation_source_rows_for_artists_sql() -> str:
    """The full build's source rows, for only the albums crediting %(artist_keys)s (lower-cased)."""
    sql = load_relation_source_rows_sql()
    head, tail = sql.split("        live_files as not materialized (", 1)
    tail = tail.replace(
        _RELATION_SOURCE_LIVE_FILES_FILTER,
        _RELATION_SOURCE_LIVE_FILES_FILTER
        + "            and library.local_tracks.album_id in (select album_id from target_albums)\n",
        1,
    )
    return head + _RELATION_SOURCE_TARGET_CTES.lstrip("\n") + "\n        live_files as not materialized (" + tail


def load_relation_source_rows_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        live_files as not materialized (
          select
            library.local_tracks.library_id,
            library.local_tracks.album_id,
            library.local_tracks.artist_id as track_artist_id,
            library.local_track_files.id as track_file_id,
            library.local_track_files.library_root_id,
            library.library_roots.root_kind,
            library.library_roots.root_path,
            library.local_track_files.relative_path,
            library.local_track_files.private_path
          from bootstrap_context
          join library.local_tracks
            on library.local_tracks.library_id = bootstrap_context.library_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
           and library.local_track_files.scan_cache_stale is false
          join library.library_roots
            on library.library_roots.id = library.local_track_files.library_root_id
           and library.library_roots.library_id = bootstrap_context.library_id
          where library.local_tracks.album_id is not null
        ),
        relation_locations as materialized (
          select
            live_files.library_id,
            live_files.album_id,
            min(live_files.track_file_id) as track_file_id,
            live_files.library_root_id,
            live_files.root_kind,
            live_files.root_path,
            min(live_files.relative_path) as relative_path,
            min(live_files.private_path) as private_path
          from live_files
          group by
            live_files.library_id,
            live_files.album_id,
            live_files.library_root_id,
            live_files.root_kind,
            live_files.root_path,
            regexp_replace(
              replace(btrim(coalesce(live_files.relative_path, '')), chr(92), '/'),
              '(^|/)[^/]*$',
              ''
            ),
            regexp_replace(
              replace(btrim(coalesce(live_files.private_path, '')), chr(92), '/'),
              '(^|/)[^/]*$',
              ''
            )
        ),
        album_track_artist_summary as (
          select
            live_files.library_id,
            live_files.album_id,
            case
              when count(*) = count(live_files.track_artist_id)
               and count(distinct live_files.track_artist_id) = 1
              then min(live_files.track_artist_id)
            end as sole_track_artist_id
          from live_files
          group by live_files.library_id, live_files.album_id
        ),
        album_facts as materialized (
          select
            library.local_albums.id as album_id,
            library.local_albums.library_id,
            owner_artist.id as owner_artist_id,
            owner_artist.name as owner_artist_name,
            coalesce(
              nullif(library.local_albums.metadata ->> 'album_artist', ''),
              owner_artist.name
            ) as album_artist,
            lower(btrim(coalesce(
              library.local_albums.metadata ->> 'is_compilation',
              'false'
            ))) in ('true', 't', 'yes', 'y', 'on', '1') as album_is_compilation,
            library.local_albums.metadata,
            album_track_artist_summary.sole_track_artist_id
          from album_track_artist_summary
          join library.local_albums
            on library.local_albums.library_id = album_track_artist_summary.library_id
           and library.local_albums.id = album_track_artist_summary.album_id
          left join library.local_artists as owner_artist
            on owner_artist.id = library.local_albums.artist_id
        )
        select
          album_facts.album_id,
          album_facts.owner_artist_id,
          album_facts.owner_artist_name,
          album_facts.album_artist,
          album_facts.album_is_compilation,
          null as member_artist_id,
          null as member_artist_name,
          null as featured_kind,
          false as member_artist_is_album_wide_track_artist,
          coalesce(
            case
              when regexp_replace(
                replace(lower(btrim(coalesce(relation_locations.root_path, ''))), chr(92), '/'),
                     '/+$',
                     ''
                   ) ~ '(^|/)(soundtracks?|ost)$'
                or regexp_replace(
                replace(lower(btrim(coalesce(relation_locations.relative_path, ''))), chr(92), '/'),
                     '^/+',
                     ''
                   ) ~ '^(soundtracks?|ost)(/|$)'
                or (
                nullif(btrim(coalesce(relation_locations.relative_path, '')), '') is null
                 and regexp_replace(
                    replace(lower(btrim(coalesce(relation_locations.root_path, ''))), chr(92), '/'),
                       '/+$',
                       ''
                     ) <> ''
                 and left(
                       replace(
                    lower(btrim(coalesce(relation_locations.private_path, ''))),
                         chr(92),
                         '/'
                       ),
                       char_length(
                         regexp_replace(
                    replace(lower(btrim(coalesce(relation_locations.root_path, ''))), chr(92), '/'),
                           '/+$',
                           ''
                         )
                       ) + 1
                     ) = regexp_replace(
                    replace(lower(btrim(coalesce(relation_locations.root_path, ''))), chr(92), '/'),
                           '/+$',
                           ''
                         ) || '/'
                 and substring(
                       replace(
                    lower(btrim(coalesce(relation_locations.private_path, ''))),
                         chr(92),
                         '/'
                       )
                       from char_length(
                         regexp_replace(
                    replace(lower(btrim(coalesce(relation_locations.root_path, ''))), chr(92), '/'),
                           '/+$',
                           ''
                         )
                       ) + 2
                     ) ~ '^(soundtracks?|ost)(/|$)'
                   )
              then 'soundtrack_root'
            end,
            nullif(album_facts.metadata ->> 'relation_evidence_kind', ''),
            ''
          ) as relation_evidence_kind,
          relation_locations.track_file_id,
          relation_locations.library_root_id,
          relation_locations.root_kind,
          relation_locations.root_path,
          relation_locations.relative_path,
          relation_locations.private_path
        from album_facts
        join relation_locations
          on relation_locations.library_id = album_facts.library_id
         and relation_locations.album_id = album_facts.album_id
        union all
        select
          album_facts.album_id,
          album_facts.owner_artist_id,
          album_facts.owner_artist_name,
          album_facts.album_artist,
          album_facts.album_is_compilation,
          member_artist.id as member_artist_id,
          member_artist.name as member_artist_name,
          library.local_album_featured_artists.featured_kind,
          coalesce(
            album_facts.sole_track_artist_id = member_artist.id,
            false
          ) as member_artist_is_album_wide_track_artist,
          coalesce(
            nullif(
              library.local_album_featured_artists.metadata ->> 'relation_evidence_kind',
              ''
            ),
            nullif(album_facts.metadata ->> 'relation_evidence_kind', ''),
            ''
          ) as relation_evidence_kind,
          relation_locations.track_file_id,
          relation_locations.library_root_id,
          relation_locations.root_kind,
          relation_locations.root_path,
          relation_locations.relative_path,
          relation_locations.private_path
        from album_facts
        join library.local_album_featured_artists
          on library.local_album_featured_artists.library_id = album_facts.library_id
         and library.local_album_featured_artists.album_id = album_facts.album_id
        left join library.local_artists as member_artist
          on member_artist.id = library.local_album_featured_artists.artist_id
        join relation_locations
          on relation_locations.library_id = album_facts.library_id
         and relation_locations.album_id = album_facts.album_id;
    """


def inventory_publication_advisory_lock_sql() -> str:
    return "select pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'));"


def relation_projection_advisory_lock_sql() -> str:
    return """
        select pg_advisory_xact_lock(
          hashtextextended('album-haven:local-relation-projection', 0)
        );
    """
