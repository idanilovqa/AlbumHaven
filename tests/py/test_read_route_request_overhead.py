"""Per-request authorization and worker-thread overhead of the gallery and Album Details reads.

Drives the real router behind the real private-route perimeter, actor resolution and policy evaluator. Only
the session store and the Postgres reads are stand-ins. Each request is counted at a small and a
production-calibration cardinality (the registry's `view_data` and `album_details` sizes, as rows in the
response): the counts may not grow with it.

- Each route resolves the session at the perimeter and once more after its own reads, so a grant revoked
  during them is never projected (`/album-details` also denies the response). That re-check and every other
  blocking step of the route share one worker hop.
"""
from __future__ import annotations

import asyncio
import os
from tempfile import TemporaryDirectory
from unittest.mock import patch

import anyio.to_thread
import pytest

from tests.py.test_duplicate_copy_review_api import CookieActorResolver, http_get


_TOKEN = "m" * 43
_LIBRARY_ID = 23
_CARDINALITIES = {"view_data": (20, 160000), "album_details": (20, 14000)}


@pytest.fixture
def read_app(monkeypatch):
    with TemporaryDirectory(prefix="albumhaven-read-overhead-") as data_dir:
        monkeypatch.setitem(os.environ, "MUSIC_APP_DATA_DIR", data_dir)
        import psycopg
        from fastapi import FastAPI
        from music_app.routes import api_read_asgi_routes as routes
        from music_app.services import current_actor as actors
        from music_app.services.private_route_boundary import install_private_route_boundary

        monkeypatch.setattr(psycopg, "connect", lambda *_a, **_k: pytest.fail("the request opened a database"))
        grants = ("library.browse.read", "library.inventory.manage", "library.covers.delete",
                  "library.artwork.read", "library.covers.remote.read")
        member = actors.CurrentActor(
            state=actors.ActorState.ACTIVE, account_id=7, session_id=11, username_display="member",
            current_library_id=_LIBRARY_ID,
            library_relationships=(actors.LibraryRelationship(_LIBRARY_ID, "member", False),),
            capability_grants=tuple(actors.CapabilityGrant(grant, "library", _LIBRARY_ID) for grant in grants),
        )
        resolver = CookieActorResolver({_TOKEN: member}, actors.CurrentActor.anonymous())
        app = FastAPI()
        app.state.current_actor_resolver = resolver
        app.state.config = {
            "ALBUM_HAVEN_DEPLOYMENT_MODE": "self_hosted",
            "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://fixture.invalid/never_connect",
            "PERSISTENCE_BACKENDS": {"library_browse": "postgres"},
        }
        app.state.auth_policy_config = {
            "hmac": {"secret": "test-only-policy-origin-key-32-bytes-minimum", "key_version": 1},
        }
        app.state.library_state = {}
        install_private_route_boundary(app)
        app.include_router(routes.router)
        yield app, routes, resolver


def _measure(app, resolver, url):
    """Session resolutions and worker-thread hops of one request."""
    hops = []
    real_run_sync = anyio.to_thread.run_sync

    async def counted_run_sync(function, *args, **kwargs):
        hops.append(getattr(function, "__name__", type(function).__name__))
        return await real_run_sync(function, *args, **kwargs)

    before = len(resolver.calls)
    with patch.object(anyio.to_thread, "run_sync", counted_run_sync):
        status, body = asyncio.run(http_get(app, url, _TOKEN))
    assert status == 200, body
    return {"resolutions": len(resolver.calls) - before, "hops": len(hops)}, body


def test_view_data_rechecks_once_and_takes_one_worker_hop_at_production_cardinality(read_app, monkeypatch):
    app, routes, resolver = read_app

    def run(album_count):
        page = {"artist_groups": [{"artist": "Artist", "albums": [
            {"key": f"artist::{index}", "album_id": index + 1, "album_artist": "Artist", "name": f"R{index}"}
            for index in range(album_count)
        ]}]}
        monkeypatch.setattr(routes, "_build_view_data_payload", lambda _request: page)
        counts, body = _measure(app, resolver, "/view-data?artist=Artist")
        assert len(body["artist_groups"][0]["albums"]) == album_count
        assert body["artist_groups"][0]["albums"][0]["allowed_actions"]["library.inventory.manage"] is True
        return counts

    small, production = (run(count) for count in _CARDINALITIES["view_data"])
    # Perimeter: one resolution in one hop. Route: the build, the re-check, projection and encoding in one hop.
    assert small == production == {"resolutions": 2, "hops": 2}


def test_album_details_rechecks_once_and_takes_one_worker_hop_at_production_cardinality(read_app, monkeypatch):
    app, routes, resolver = read_app
    from music_app.services import local_cover_provenance

    steps = []
    monkeypatch.setattr(routes, "_repair_album_detail_cover_identity", lambda *_args: steps.append("repair"))
    monkeypatch.setattr(routes, "_attach_additional_artworks", lambda *_args: steps.append("artworks"))

    def local_cover_sources(_config, album, **_kwargs):
        steps.append("local-covers")
        return album

    monkeypatch.setattr(local_cover_provenance, "attach_local_cover_sources", local_cover_sources)

    def run(track_count):
        half = track_count // 2
        album = {
            "key": "artist::release", "album_id": 42, "album_artist": "Artist", "name": "Release",
            "suggested_edits": [], "selected_covers": [{"selection_id": 1, "kind": "local"}],
            "tracks": [{"title": f"T{index}", "track_ref": f"ref-{index}"} for index in range(track_count)],
            "duplicate_sources": [
                {"folder_path": f"/copies/{copy}", "tracks": [
                    {"path": f"/copies/{copy}/{index:05d}.flac", "title": f"T{index}", "track_number": index + 1}
                    for index in range(half)
                ]}
                for copy in ("first", "second")
            ],
        }

        class Repository:
            def __init__(self, _config):
                pass

            def build_album_detail_payload(self, album_key, *, client_surface_class):
                steps.append("read")
                return album

        monkeypatch.setattr(routes, "PostgresLibraryBrowseRepository", Repository)
        steps.clear()
        counts, body = _measure(app, resolver, "/album-details?album_key=artist%3A%3Arelease")
        assert steps == ["read", "repair", "artworks", "local-covers"]
        assert len(body["album"]["tracks"]) == track_count
        assert [copy["copy_number"] for copy in body["album"]["duplicate_copy_review"]] == [1, 2]
        if half <= 1000:  # A reference names at most 1000 paths.
            assert all(copy["copy_ref"].startswith("dcr1.") for copy in body["album"]["duplicate_copy_review"])
        return counts

    small, production = (run(count) for count in _CARDINALITIES["album_details"])
    # Perimeter: one resolution in one hop. Route: the read, cover work, the re-check and the projections
    # in one hop.
    assert small == production == {"resolutions": 2, "hops": 2}
