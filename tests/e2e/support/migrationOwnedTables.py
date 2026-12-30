"""The application tables whose rows a migration seeds and owns.

Emptying the database between tests (isolatedPostgres) and loading a fixture profile
(scripts/ci/load-fixture-profile.py) both leave these tables alone: their rows are what a full migration replay
leaves, and only a replay restores them.
"""
from __future__ import annotations

MIGRATION_OWNED_TABLES = frozenset(
    {
        ("app", "client_surface_classes"),
        ("app", "deployment_mode_rules"),
        ("app", "e2e_problematic_file_fixture_seeds"),
        ("app", "generated_preview_storage"),
        # 0412 seeds the genre catalog's singleton, its reviewed word map and its reviewed tag classes.
        # 0510 seeds the page lists the app knows, one row a site; a test that changes one puts it back.
        ("integration", "album_page_lists"),
        ("integration", "musicbrainz_genre_catalog_state"),
        ("integration", "musicbrainz_tag_classes"),
        ("integration", "musicbrainz_tag_words"),
        # 0189 seeds its singleton; the change-event readers need it.
        ("library", "change_event_watermark"),
        ("ops", "schema_migration_attestation_retirements"),
        ("ops", "schema_migration_attestations"),
        ("ops", "schema_migrations"),
    }
)
