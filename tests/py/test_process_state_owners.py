"""Each owner of process-wide state that mirrors the database or a provider registers a reset that
leaves its state exactly as a freshly started process has it (P9-CI-031)."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

import pytest

from music_app.services import process_state_registry

ROOT = Path(__file__).resolve().parents[2]

# Registered name -> (module, the state attributes its reset owns). A new owner adds itself here
# and registers beside its state. A dotted attribute is an attribute of a module-level object.
OWNERS = {
    "api_wave_b_asgi_routes.lastfm_totals": ("music_app.routes.api_wave_b_asgi_routes", ("_LASTFM_TOTAL_CACHE",)),
    "cover_lookup_runtime.remote_images": ("music_app.services.cover_lookup_runtime", (
        "_REMOTE_IMAGE_CACHE", "_REMOTE_IMAGE_CACHE_BYTES")),
    "cover_lookup_tasks": ("music_app.services.cover_lookup_tasks", (
        "_COVER_LOOKUP_TASKS", "_COVER_LOOKUP_TASK_REVISIONS", "_COVER_LOOKUP_PERSISTENCE_LOCKS",
        "_COVER_LOOKUP_CANCEL_EVENTS", "_COVER_LOOKUP_FUTURES", "_NEXT_STALE_COVER_LOOKUP_RECONCILIATION")),
    "cover_provider_cache.process_caches": ("music_app.services.cover_provider_cache", ("_PROCESS_CACHES",)),
    "cover_provider_http.pacing": ("music_app.services.cover_provider_http", ("_SERVICE_NEXT_ALLOWED_AT",)),
    "cover_provider_musicbrainz_caa.contexts": ("music_app.services.cover_provider_musicbrainz_caa", (
        "_BANDCAMP_CONTEXT_CACHE",)),
    "cover_provider_musicbrainz_caa.releases": ("music_app.services.cover_provider_musicbrainz_caa", (
        "_MUSICBRAINZ_RELEASE_CACHE",)),
    "cover_provider_youtube_music.client": ("music_app.services.cover_provider_youtube_music", ("_YTMUSIC_CLIENT",)),
    "gallery_membership_catch_up": ("music_app.services.gallery_membership_catch_up", (
        "_RUNNING", "_FUTURES", "_PROGRESS", "_LAST_STATUS_CHECK", "_PACING_LOGGED")),
    "gallery_projection_postgres": ("music_app.services.gallery_projection_postgres", ("_PENDING", "_PREPARATIONS")),
    "ignored_repair_intents.queued": ("music_app.services.ignored_repair_intents", ("_QUEUED",)),
    "ignored_versions": ("music_app.services.ignored_versions", ("_IGNORED_VERSION_KEYS_CACHE",)),
    "lastfm_retry.requests": ("music_app.services.lastfm_retry", (
        "_REQUESTS", "_RUNNING", "_SUBMISSIONS", "_CHECK_REQUESTED")),
    "library_browse_postgres": ("music_app.services.library_browse_postgres", (
        "_UTILITY_PROJECTION_CACHE", "_UTILITY_PROJECTION_PREWARM_INFLIGHT", "_UTILITY_PROJECTION_SINGLEFLIGHT",
        "_UTILITY_PROJECTION_GENERATIONS", "_UTILITY_COVER_CHANGES", "_UTILITY_PROJECTION_REWARM",
        "_UTILITY_PROJECTION_REWARM_PENDING", "_PROBLEMATIC_PATH_COLUMN_FALLBACK_DATABASES",
        "_SEARCH_UTF8_FALLBACK_DATABASES", "_DUPLICATE_IDENTITY_HELPERS_READY")),
    "manual_versions": ("music_app.services.manual_versions", ("_MANUAL_VERSION_LINKS_CACHE",)),
    "musicbrainz_http": ("music_app.services.musicbrainz_http", (
        "_URL_CACHE", "_NEXT_ALLOWED_AT_MONOTONIC", "_BLOCKED_UNTIL", "_BLOCK_REASON", "_MIRROR_DOWN_UNTIL")),
    "problematic_albums.prewarm_signatures": ("music_app.services.problematic_albums", (
        "_PROBLEMATIC_ALBUMS_PREWARM_SIGNATURES",)),
    "problematic_index": ("music_app.services.problematic_index", (
        "_QUEUED", "_RETRY_NOT_BEFORE", "_PARKED_BACKFILLS", "_WARMED", "_READY", "_RUNNING",
        "_UNAVAILABLE_DATABASES", "_PROGRESS", "_DUPLICATES_READY", "_SCANNING")),
    "relation_projection_postgres.repairs": ("music_app.services.relation_projection_postgres", ("_RELATION_REPAIRS",)),
    "save_tasks": ("music_app.services.save_tasks", ("_SAVE_TASKS",)),
    "search_alias_maps.answers": ("music_app.services.search_alias_maps", (
        "ANSWER_CACHE._publication", "ANSWER_CACHE._names", "ANSWER_CACHE._queries")),
    "tag_edit_catch_up": ("music_app.services.tag_edit_catch_up", ("_RUNNING", "_WAITING")),
    "utility_rules.prewarm_signatures": ("music_app.services.utility_rules", ("_UTILITY_RULES_PREWARM_SIGNATURES",)),
    "worker_status.health": ("music_app.worker.status", ("_health_cache",)),
}

_SNAPSHOT = """
import importlib, json, sys
owners = json.loads(sys.argv[1])
from tests.py.test_process_state_owners import snapshot
print(json.dumps({name: snapshot(module, attributes) for name, (module, attributes) in owners.items()}))
"""


def _owner_and_attribute(module, dotted: str):
    owner = module
    *path, attribute = dotted.split(".")
    for part in path:
        owner = getattr(owner, part)
    return owner, attribute


def snapshot(module_name: str, attributes) -> dict[str, str]:
    module = importlib.import_module(module_name)
    values = {}
    for dotted in attributes:
        owner, attribute = _owner_and_attribute(module, dotted)
        value = getattr(owner, attribute)
        values[dotted] = f"{type(value).__name__}:{len(value)}" if hasattr(value, "__len__") and not isinstance(value, str) else repr(value)
    return values


@lru_cache(maxsize=1)
def _fresh_process_snapshots() -> dict[str, dict[str, str]]:
    result = subprocess.run(
        [sys.executable, "-c", _SNAPSHOT, json.dumps(OWNERS)],
        cwd=ROOT, capture_output=True, text=True, timeout=300, check=True,
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def _dirty(owner, attribute: str) -> None:
    value = getattr(owner, attribute)
    if isinstance(value, (dict, OrderedDict)):
        value["dirty"] = ("dirty",)
    elif isinstance(value, set):
        value.add("dirty")
    elif isinstance(value, bool):
        setattr(owner, attribute, not value)
    elif isinstance(value, (int, float)):
        setattr(owner, attribute, value + 7)
    else:
        setattr(owner, attribute, "dirty")


def test_every_owner_registers_when_loaded():
    for module, _attributes in OWNERS.values():
        importlib.import_module(module)

    assert set(OWNERS) <= set(process_state_registry.registered_process_state())


@pytest.mark.parametrize("name", sorted(OWNERS))
def test_an_owners_reset_leaves_the_state_a_fresh_process_has(name):
    module_name, attributes = OWNERS[name]
    module = importlib.import_module(module_name)
    reset = process_state_registry._RESETS[name]
    for dotted in attributes:
        _dirty(*_owner_and_attribute(module, dotted))
    assert snapshot(module_name, attributes) != _fresh_process_snapshots()[name]

    reset()

    assert snapshot(module_name, attributes) == _fresh_process_snapshots()[name]
