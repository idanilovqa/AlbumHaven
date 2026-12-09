"""POST /versions/mark reads its two albums by key from Postgres (audit 2026-12-09, H7).

Before, its first call after each start hydrated the whole in-memory library, then looked the albums up there.
"""
from __future__ import annotations

from tests.py.bounded_interactions import OperationCounts, counting_live_sql, measure_scale_pair
from tests.py.live_library_contracts import live_app, populate_memory_mirror, print_scan_breakdown, seed_scaled_library
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_library_route_bounded_contracts import _registered


def test_live_mark_version_route_reads_two_albums_by_key_at_production_album_count(
    watcher_repair_inventory, tmp_path, monkeypatch,
):
    from music_app.routes import api_read_asgi_routes
    from music_app.services import manual_versions
    from music_app.services.rule_state_postgres import RuleStatePostgresAdapter
    from tests.py.asgi_testing import decode_json, run_asgi_request

    fixture = watcher_repair_inventory
    hydrations: list[object] = []
    monkeypatch.setattr(api_read_asgi_routes, "request_library_hydration_for_state",
                        lambda *args, **_kwargs: hydrations.append(args) or False)
    owner = [
        {**fixture.entry(f"Broadcast/{album}/01.flac", artist="Broadcast", album=album), "album_artist": "Broadcast"}
        for album in ("Tender Buttons", "Tender Buttons (Demos)")
    ]
    stranger = {**fixture.entry("Stranger/Other/01.flac", artist="Stranger", album="Other"), "album_artist": "Stranger"}

    def run(album_count: int) -> OperationCounts:
        seed_scaled_library(fixture, album_count, [*owner, stranger])
        app = live_app(fixture, tmp_path / f"app-{album_count}", monkeypatch)
        counts = OperationCounts()
        populate_memory_mirror(app, album_count, counts)
        manual_versions._MANUAL_VERSION_LINKS_CACHE.clear()

        def mark(album_key, parent_album_key):
            status, _headers, body = run_asgi_request(
                app, "POST", "/versions/mark", json_body={"album_key": album_key, "parent_album_key": parent_album_key},
            )
            return status, decode_json(body)

        with counting_live_sql(counts):
            status, body = mark("broadcast::tender buttons (demos)", "broadcast::tender buttons")
        assert status == 200, body
        assert body["manual_version_links"] == {"broadcast::tender buttons (demos)": "broadcast::tender buttons"}
        assert RuleStatePostgresAdapter(fixture.config).load_manual_version_links() == body["manual_version_links"]
        # The same refusals as before: an album that does not exist, and one by another artist.
        assert mark("broadcast::nothing", "broadcast::tender buttons") == (
            404, {"ok": False, "error": "Album could not be found"})
        assert mark("stranger::other", "broadcast::tender buttons") == (
            400, {"ok": False, "error": "Versions must share at least one artist"})
        assert hydrations == [], "the route never hydrates the in-memory library"
        print_scan_breakdown("mark", album_count, counts)
        return counts

    measure_scale_pair(run=run, **_registered("py:routes/api_wave_a_asgi_routes.py#mark_album_version"))
