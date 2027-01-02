from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = REPO_ROOT / "migrations" / "postgres"
AGGREGATE_APPEARANCE_MIGRATION = (
    MIGRATIONS_DIR / "0057_aggregate_appearance_workspace.sql"
)
ALBUM_DETAILS_APPEARANCE_MIGRATION = (
    MIGRATIONS_DIR / "0058_album_details_appearance.sql"
)
ALERT_APPEARANCE_MIGRATION = (
    MIGRATIONS_DIR / "0059_alert_appearance_family.sql"
)
PLAYER_AWARE_OUTLINE_MIGRATION = (
    MIGRATIONS_DIR / "0060_player_aware_interaction_outline.sql"
)
MISSING_ALBUM_REMOVAL_FUNCTION_MIGRATION = (
    MIGRATIONS_DIR / "0061_create_missing_album_removal_function.sql"
)
MISSING_ALBUM_REMOVAL_SNAPSHOT_MIGRATION = (
    MIGRATIONS_DIR / "0063_replace_missing_album_removal_lock_snapshot.sql"
)
MISSING_ALBUM_RELATION_PRESERVATION_MIGRATION = (
    MIGRATIONS_DIR / "0082_preserve_relations_for_missing_album_removal.sql"
)
ARTIST_SEARCH_PROJECTION_MIGRATION = (
    MIGRATIONS_DIR / "0084_create_local_artist_search_projection.sql"
)
TARGETED_ARTIST_SEARCH_PATCH_MIGRATION = (
    MIGRATIONS_DIR / "0090_patch_local_artist_search_projection.sql"
)
GALLERY_PROJECTION_FEATURED_ROLE_MIGRATION = (
    MIGRATIONS_DIR / "0089_allow_gallery_projection_featured_kind.sql"
)
GALLERY_PROJECTION_ARTIST_LOOKUP_MIGRATION = (
    MIGRATIONS_DIR / "0091_add_gallery_projection_artist_lookup_indexes.sql"
)
LOCALE_INDEPENDENT_SEARCH_PREFILTER_MIGRATION = (
    MIGRATIONS_DIR / "0092_add_locale_independent_search_prefilter.sql"
)
DUPLICATE_IDENTITY_LOOKUP_MIGRATION = (
    MIGRATIONS_DIR / "0093_add_duplicate_identity_lookup_index.sql"
)
NONBLOCKING_GALLERY_PUBLICATION_MIGRATION = (
    MIGRATIONS_DIR / "0094_stage_gallery_projection_publication.sql"
)
ROOT_PREVIEW_ARTIST_ORDER_MIGRATION = (
    MIGRATIONS_DIR / "0095_add_root_preview_artist_order_index.sql"
)
GENERATED_PREVIEW_STORAGE_MIGRATION = (
    MIGRATIONS_DIR / "0096_create_generated_preview_storage.sql"
)
GENERATED_PREVIEW_STORAGE_CONSTRAINT_REPAIR_MIGRATION = (
    MIGRATIONS_DIR / "0097_repair_generated_preview_inventory_path_constraint.sql"
)
READONLY_ACCOUNT_PRIVILEGES_MIGRATION = (
    MIGRATIONS_DIR / "0062_narrow_readonly_account_privileges.sql"
)
BASELINE_MIGRATION = MIGRATIONS_DIR / "0001_create_current_stack_schemas.sql"
LOCAL_MBID_ASSERTIONS_MIGRATION = MIGRATIONS_DIR / "0002_create_local_mbid_assertions.sql"
LOCAL_MBID_PROJECTION_PROVENANCE_MIGRATION = (
    MIGRATIONS_DIR / "0003_add_local_mbid_projection_provenance.sql"
)
LASTFM_BACKFILL_IDENTITIES_MIGRATION = (
    MIGRATIONS_DIR / "0004_add_lastfm_backfill_identities.sql"
)
POLICY_CONTEXT_HOOKS_MIGRATION = (
    MIGRATIONS_DIR / "0005_add_policy_context_hooks.sql"
)
LASTFM_SYNC_SCOPED_IDENTITIES_MIGRATION = (
    MIGRATIONS_DIR / "0006_scope_lastfm_sync_identities.sql"
)
COVER_LOOKUP_SCOPED_IDENTITIES_MIGRATION = (
    MIGRATIONS_DIR / "0007_scope_cover_lookup_task_identities.sql"
)
SAVED_LOOPS_SCOPED_IDENTITIES_MIGRATION = (
    MIGRATIONS_DIR / "0008_scope_saved_loop_identities.sql"
)
USER_DISCOVERY_PREFERENCES_MIGRATION = (
    MIGRATIONS_DIR / "0009_create_user_discovery_preferences.sql"
)
VIRTUAL_ARTIST_SNAPSHOTS_MIGRATION = (
    MIGRATIONS_DIR / "0010_create_virtual_artist_snapshots.sql"
)
LOG_HISTORY_MIGRATION = MIGRATIONS_DIR / "0011_create_log_history.sql"
VIRTUAL_RELEASE_SNAPSHOTS_MIGRATION = (
    MIGRATIONS_DIR / "0013_create_virtual_release_snapshots.sql"
)
BOOTSTRAP_OWNER_NOMINEM_MIGRATION = (
    MIGRATIONS_DIR / "0014_update_bootstrap_owner_nominem.sql"
)
LOCAL_ARTIST_FAMILY_LINKS_MIGRATION = (
    MIGRATIONS_DIR / "0015_create_local_artist_family_links.sql"
)
LOCAL_ARTIST_FAMILY_LINK_DELETE_GRANT_MIGRATION = (
    MIGRATIONS_DIR / "0016_grant_local_artist_family_link_delete.sql"
)
E2E_PROBLEMATIC_FIXTURE_SEEDS_MIGRATION = (
    MIGRATIONS_DIR / "0017_create_e2e_problematic_fixture_seeds.sql"
)
REPAIR_SAVED_LOOP_RELATIONS_MIGRATION = (
    MIGRATIONS_DIR / "0018_repair_saved_loop_relations.sql"
)
LOCAL_ALBUM_FEATURED_ARTISTS_MIGRATION = (
    MIGRATIONS_DIR / "0019_create_local_album_featured_artists.sql"
)
RUNTIME_DELETE_PRIVILEGES_MIGRATION = (
    MIGRATIONS_DIR / "0020_grant_runtime_delete_privileges.sql"
)
PROBLEMATIC_FILE_GENERATED_PROJECTION_MIGRATION = (
    MIGRATIONS_DIR / "0021_add_problematic_file_generated_projection.sql"
)
LASTFM_SCROBBLE_CONFLICT_IDENTITY_REPAIR_MIGRATION = (
    MIGRATIONS_DIR / "0022_fix_lastfm_pending_scrobble_conflict_identity.sql"
)
LIBRARY_SEARCH_TRIGRAM_INDEXES_MIGRATION = (
    MIGRATIONS_DIR / "0024_add_library_search_trigram_indexes.sql"
)
LOCAL_ALBUM_FEATURED_ARTIST_DELETE_GRANT_MIGRATION = (
    MIGRATIONS_DIR / "0025_grant_local_album_featured_artist_delete.sql"
)
ALBUM_RATINGS_MIGRATION = MIGRATIONS_DIR / "0026_create_album_ratings.sql"
ALBUM_DISC_RATINGS_MIGRATION = MIGRATIONS_DIR / "0176_create_album_disc_ratings.sql"
COVER_LOOKUP_TASK_DELETE_GRANT_REPAIR_MIGRATION = (
    MIGRATIONS_DIR / "0027_repair_cover_lookup_task_delete_grant.sql"
)
COVER_LOOKUP_TASK_CONFLICT_IDENTITY_REPAIR_MIGRATION = (
    MIGRATIONS_DIR / "0028_repair_cover_lookup_task_conflict_identity.sql"
)
LASTFM_SESSION_CONFLICT_IDENTITY_REPAIR_MIGRATION = (
    MIGRATIONS_DIR / "0029_repair_lastfm_session_conflict_identity.sql"
)
DROP_LOG_HISTORY_MIGRATION = MIGRATIONS_DIR / "0030_drop_log_history.sql"
PROBLEMATIC_ACTIVE_TRACK_INDEX_MIGRATION = (
    MIGRATIONS_DIR / "0031_add_problematic_active_track_index.sql"
)
PROBLEMATIC_ACTIVE_PROJECTION_INDEX_MIGRATION = (
    MIGRATIONS_DIR / "0032_expand_problematic_active_track_index.sql"
)
PROBLEMATIC_CANDIDATE_INDEX_MIGRATION = (
    MIGRATIONS_DIR / "0036_add_problematic_candidate_index.sql"
)
PROBLEMATIC_TRACK_CANDIDATE_INDEX_MIGRATION = (
    MIGRATIONS_DIR / "0037_add_problematic_track_candidate_index.sql"
)
PROBLEMATIC_REQUIRED_TEXT_CANDIDATE_MIGRATION = (
    MIGRATIONS_DIR / "0038_add_problematic_required_text_candidate.sql"
)
WAVEFORM_PEAK_CACHE_MIGRATION = (
    MIGRATIONS_DIR / "0043_create_local_track_waveform_peaks.sql"
)
SAVED_LOOP_WAVEFORM_PEAK_CACHE_MIGRATION = (
    MIGRATIONS_DIR / "0074_create_saved_loop_waveform_peaks.sql"
)
TAG_EDIT_INTENTS_MIGRATION = (
    MIGRATIONS_DIR / "0044_create_tag_edit_intents.sql"
)
NON_ALBUM_CANDIDATE_INDEX_MIGRATION = (
    MIGRATIONS_DIR / "0045_add_non_album_candidate_index.sql"
)
SEMANTIC_ALBUM_DELETE_GRANT_REPAIR_MIGRATION = (
    MIGRATIONS_DIR
    / "0039_repair_semantic_album_reconciliation_delete_grants.sql"
)
IGNORED_REPAIRS_DELETE_GRANT_REPAIR_MIGRATION = (
    MIGRATIONS_DIR
    / "0040_repair_ignored_repairs_delete_grant.sql"
)
LOCAL_ALBUM_COVER_CANDIDATE_SNAPSHOTS_MIGRATION = (
    MIGRATIONS_DIR
    / "0041_create_local_album_cover_candidate_snapshots.sql"
)
DISTINCT_COVER_IMPROVEMENT_ALERTS_MIGRATION = (
    MIGRATIONS_DIR
    / "0042_track_distinct_cover_improvement_alerts.sql"
)
SECTION14_ALBUM_IDENTITY_REPAIR_MIGRATION = (
    MIGRATIONS_DIR / "0033_repair_section14_album_identity_corruption.sql"
)
SEMANTIC_LOCAL_ALBUM_RECONCILIATION_MIGRATION = (
    MIGRATIONS_DIR / "0034_reconcile_semantic_local_albums.sql"
)
SEMANTIC_LOCAL_ALBUM_IDENTITY_ENFORCEMENT_MIGRATION = (
    MIGRATIONS_DIR / "0035_enforce_semantic_local_album_identity.sql"
)
LOG_HISTORY_MIGRATION_SHA256 = (
    "834bfa7cfc219147652dc4f65dc326a88ab3f045ba65e80b1763cb79329c5215"
)


def _normalized_sql(sql: str) -> str:
    without_line_comments = re.sub(r"--.*", " ", sql)
    return re.sub(r"\s+", " ", without_line_comments.lower())


def _qualified_table_pattern(table_name: str) -> re.Pattern[str]:
    schema, table = table_name.split(".", 1)
    return re.compile(
        rf"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?{schema}\.{table}\b",
        re.IGNORECASE,
    )


def _qualified_index_pattern(table_name: str, columns: tuple[str, ...]) -> re.Pattern[str]:
    schema, table = table_name.split(".", 1)
    column_pattern = r"\s*,\s*".join(re.escape(column) for column in columns)
    return re.compile(
        rf"\bcreate\s+(?:unique\s+)?index\s+(?:if\s+not\s+exists\s+)?"
        rf"\w+\s+on\s+{schema}\.{table}\s*\([^)]*\b{column_pattern}\b[^)]*\)",
        re.IGNORECASE | re.DOTALL,
    )


def _table_sql(sql: str, table_name: str) -> str:
    schema, table = table_name.split(".", 1)
    match = re.search(
        rf"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?{schema}\.{table}\b[^;]*;",
        sql,
    )
    return match.group(0) if match else ""


@pytest.fixture
def local_mbid_assertions_sql() -> str:
    if not LOCAL_MBID_ASSERTIONS_MIGRATION.exists():
        pytest.skip(
            "local MBID assertions migration SQL is not present yet; "
            "test_local_mbid_assertions_migration_file_exists captures the TDD red state"
        )
    return LOCAL_MBID_ASSERTIONS_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def local_mbid_projection_provenance_sql() -> str:
    if not LOCAL_MBID_PROJECTION_PROVENANCE_MIGRATION.exists():
        pytest.skip(
            "local MBID projection provenance migration SQL is not present yet; "
            "test_local_mbid_projection_provenance_migration_file_exists captures the TDD red state"
        )
    return LOCAL_MBID_PROJECTION_PROVENANCE_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def lastfm_backfill_identities_sql() -> str:
    if not LASTFM_BACKFILL_IDENTITIES_MIGRATION.exists():
        pytest.skip(
            "Last.fm backfill identity migration SQL is not present yet."
        )
    return LASTFM_BACKFILL_IDENTITIES_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def policy_context_hooks_sql() -> str:
    if not POLICY_CONTEXT_HOOKS_MIGRATION.exists():
        pytest.skip("policy context hook migration SQL is not present yet.")
    return POLICY_CONTEXT_HOOKS_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def lastfm_sync_scoped_identities_sql() -> str:
    if not LASTFM_SYNC_SCOPED_IDENTITIES_MIGRATION.exists():
        pytest.skip("Last.fm scoped sync identity migration SQL is not present yet.")
    return LASTFM_SYNC_SCOPED_IDENTITIES_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def lastfm_scrobble_conflict_identity_repair_sql() -> str:
    return LASTFM_SCROBBLE_CONFLICT_IDENTITY_REPAIR_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def cover_lookup_scoped_identities_sql() -> str:
    if not COVER_LOOKUP_SCOPED_IDENTITIES_MIGRATION.exists():
        pytest.skip("Cover lookup scoped identity migration SQL is not present yet.")
    return COVER_LOOKUP_SCOPED_IDENTITIES_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def saved_loops_scoped_identities_sql() -> str:
    if not SAVED_LOOPS_SCOPED_IDENTITIES_MIGRATION.exists():
        pytest.skip("Saved loop scoped identity migration SQL is not present yet.")
    return SAVED_LOOPS_SCOPED_IDENTITIES_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def user_discovery_preferences_sql() -> str:
    if not USER_DISCOVERY_PREFERENCES_MIGRATION.exists():
        pytest.skip("User discovery preferences migration SQL is not present yet.")
    return USER_DISCOVERY_PREFERENCES_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def virtual_artist_snapshots_sql() -> str:
    if not VIRTUAL_ARTIST_SNAPSHOTS_MIGRATION.exists():
        pytest.skip("Virtual artist snapshots migration SQL is not present yet.")
    return VIRTUAL_ARTIST_SNAPSHOTS_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def log_history_sql() -> str:
    if not LOG_HISTORY_MIGRATION.exists():
        pytest.skip("Log history migration SQL is not present yet.")
    return LOG_HISTORY_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def drop_log_history_sql() -> str:
    if not DROP_LOG_HISTORY_MIGRATION.exists():
        pytest.skip(
            "Log History drop migration is not present; "
            "test_drop_log_history_migration_file_exists captures the TDD red state."
        )
    return DROP_LOG_HISTORY_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def section14_album_identity_repair_sql() -> str:
    if not SECTION14_ALBUM_IDENTITY_REPAIR_MIGRATION.exists():
        pytest.skip(
            "Section 14 album identity repair migration SQL is not present yet."
        )
    return SECTION14_ALBUM_IDENTITY_REPAIR_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def semantic_local_album_reconciliation_sql() -> str:
    if not SEMANTIC_LOCAL_ALBUM_RECONCILIATION_MIGRATION.exists():
        pytest.skip(
            "Semantic local-album reconciliation migration SQL is not present yet."
        )
    return SEMANTIC_LOCAL_ALBUM_RECONCILIATION_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def semantic_local_album_identity_enforcement_sql() -> str:
    if not SEMANTIC_LOCAL_ALBUM_IDENTITY_ENFORCEMENT_MIGRATION.exists():
        pytest.skip(
            "Semantic local-album identity enforcement migration SQL is not present yet."
        )
    return SEMANTIC_LOCAL_ALBUM_IDENTITY_ENFORCEMENT_MIGRATION.read_text(
        encoding="utf-8"
    )


@pytest.fixture
def virtual_release_snapshots_sql() -> str:
    if not VIRTUAL_RELEASE_SNAPSHOTS_MIGRATION.exists():
        pytest.skip("Virtual release snapshots migration SQL is not present yet.")
    return VIRTUAL_RELEASE_SNAPSHOTS_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def bootstrap_owner_nominem_sql() -> str:
    if not BOOTSTRAP_OWNER_NOMINEM_MIGRATION.exists():
        pytest.skip("Bootstrap owner nominem migration SQL is not present yet.")
    return BOOTSTRAP_OWNER_NOMINEM_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def local_artist_family_links_sql() -> str:
    if not LOCAL_ARTIST_FAMILY_LINKS_MIGRATION.exists():
        pytest.skip("Local artist family links migration SQL is not present yet.")
    return LOCAL_ARTIST_FAMILY_LINKS_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def local_artist_family_link_delete_grant_sql() -> str:
    if not LOCAL_ARTIST_FAMILY_LINK_DELETE_GRANT_MIGRATION.exists():
        pytest.skip("Local artist family link delete grant migration SQL is not present yet.")
    return LOCAL_ARTIST_FAMILY_LINK_DELETE_GRANT_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def e2e_problematic_fixture_seeds_sql() -> str:
    if not E2E_PROBLEMATIC_FIXTURE_SEEDS_MIGRATION.exists():
        pytest.skip("E2E problematic fixture seeds migration SQL is not present yet.")
    return E2E_PROBLEMATIC_FIXTURE_SEEDS_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def repair_saved_loop_relations_sql() -> str:
    if not REPAIR_SAVED_LOOP_RELATIONS_MIGRATION.exists():
        pytest.skip("Saved loop relation repair migration SQL is not present yet.")
    return REPAIR_SAVED_LOOP_RELATIONS_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def local_album_featured_artists_sql() -> str:
    if not LOCAL_ALBUM_FEATURED_ARTISTS_MIGRATION.exists():
        pytest.skip("Local album featured artists migration SQL is not present yet.")
    return LOCAL_ALBUM_FEATURED_ARTISTS_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def runtime_delete_privileges_sql() -> str:
    if not RUNTIME_DELETE_PRIVILEGES_MIGRATION.exists():
        pytest.skip("Runtime delete privilege migration SQL is not present yet.")
    return RUNTIME_DELETE_PRIVILEGES_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def album_ratings_sql() -> str:
    if not ALBUM_RATINGS_MIGRATION.exists():
        pytest.skip("Album ratings migration SQL is not present yet.")
    return ALBUM_RATINGS_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def cover_lookup_task_delete_grant_repair_sql() -> str:
    if not COVER_LOOKUP_TASK_DELETE_GRANT_REPAIR_MIGRATION.exists():
        pytest.skip("Cover lookup task DELETE grant repair migration SQL is not present yet.")
    return COVER_LOOKUP_TASK_DELETE_GRANT_REPAIR_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def cover_lookup_task_conflict_identity_repair_sql() -> str:
    if not COVER_LOOKUP_TASK_CONFLICT_IDENTITY_REPAIR_MIGRATION.exists():
        pytest.skip("Cover lookup task conflict-identity repair migration SQL is not present yet.")
    return COVER_LOOKUP_TASK_CONFLICT_IDENTITY_REPAIR_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def lastfm_session_conflict_identity_repair_sql() -> str:
    if not LASTFM_SESSION_CONFLICT_IDENTITY_REPAIR_MIGRATION.exists():
        pytest.skip("Last.fm session conflict-identity repair migration SQL is not present yet.")
    return LASTFM_SESSION_CONFLICT_IDENTITY_REPAIR_MIGRATION.read_text(encoding="utf-8")


@pytest.fixture
def local_album_cover_candidate_snapshots_sql() -> str:
    if not LOCAL_ALBUM_COVER_CANDIDATE_SNAPSHOTS_MIGRATION.exists():
        pytest.skip(
            "Local album cover candidate snapshots migration SQL is not present yet; "
            "test_local_album_cover_candidate_snapshots_migration_file_exists "
            "captures the TDD red state."
        )
    return LOCAL_ALBUM_COVER_CANDIDATE_SNAPSHOTS_MIGRATION.read_text(
        encoding="utf-8"
    )


@pytest.fixture
def baseline_sql() -> str:
    if not BASELINE_MIGRATION.exists():
        pytest.skip(
            "baseline migration SQL is not present yet; "
            "test_required_baseline_migration_file_exists captures the TDD red state"
        )
    return BASELINE_MIGRATION.read_text(encoding="utf-8")


def test_no_two_migrations_make_a_temporary_table_of_one_name():
    """A new database takes every migration in one transaction, where a table "on commit drop" stays until its end."""
    made = [name for path in MIGRATIONS_DIR.glob("*.sql") for name in re.findall(
        r"^create temp(?:orary)? table (?:if not exists )?(\w+)", path.read_text(encoding="utf-8"), re.MULTILINE | re.IGNORECASE)]
    assert len(made) > 1 and sorted(made) == sorted(set(made))


def test_postgres_migration_filenames_are_zero_padded_sql_and_lexically_ordered():
    migration_names = sorted(
        path.name
        for path in MIGRATIONS_DIR.iterdir()
        if path.is_file() and path.suffix.lower() == ".sql"
    )
    migration_numbers = [
        int(name[:4])
        for name in migration_names
        if name != "0117b_define_fold_search_accents.sql"
    ]

    # 0117b is the immutable compatibility bridge required before applied migration 0118.
    assert all(
        re.fullmatch(r"\d{4}_[a-z0-9_]+\.sql", name)
        or name == "0117b_define_fold_search_accents.sql"
        for name in migration_names
    )
    # Owner rule (2026-11-10): numbers may be applied out of order and may leave gaps,
    # but no two migrations ever share a number.
    assert len(set(migration_numbers)) == len(migration_numbers)
    assert migration_names[-524:] == [
        "0041_create_local_album_cover_candidate_snapshots.sql",
        "0042_track_distinct_cover_improvement_alerts.sql",
        "0043_create_local_track_waveform_peaks.sql",
        "0044_create_tag_edit_intents.sql",
        "0045_add_non_album_candidate_index.sql",
        "0046_add_local_auth_lifecycle.sql",
        "0047_add_auth_preauth_tokens.sql",
        "0048_add_password_reset_transactions.sql",
        "0049_enforce_single_use_password_reset_exchange.sql",
        "0050_add_security_audit_cleanup_index.sql",
        "0051_add_auth_throttle_cleanup_index.sql",
        "0052_add_managed_account_invitations.sql",
        "0053_create_user_appearance_preferences.sql",
        "0054_add_appearance_palettes_and_player_colors.sql",
        "0055_waveform_recent_colors.sql",
        "0056_compact_player_appearance_profiles.sql",
        "0057_aggregate_appearance_workspace.sql",
        "0058_album_details_appearance.sql",
        "0059_alert_appearance_family.sql",
        "0060_player_aware_interaction_outline.sql",
        "0061_create_missing_album_removal_function.sql",
        "0062_narrow_readonly_account_privileges.sql",
        "0063_replace_missing_album_removal_lock_snapshot.sql",
        "0064_grant_library_membership_delete.sql",
        "0065_native_player_component_provenance.sql",
        "0066_allow_appearance_panel_outline.sql",
        "0067_add_scanned_exception_candidate_index.sql",
        "0068_scoped_saved_loop_orders.sql",
        "0069_scoped_operational_log_versions.sql",
        "0070_appearance_loop_control_style.sql",
        "0071_allow_harbor_mint_appearance_palette.sql",
        "0072_measured_local_listen_sessions.sql",
        "0073_preserve_measured_listen_history.sql",
        "0074_create_saved_loop_waveform_peaks.sql",
        "0075_appearance_device_sections.sql",
        "0076_docked_compact_player_behavior.sql",
        "0077_allow_parchment_pine_appearance_palette.sql",
        "0078_add_compact_player_motion_and_floating_edge.sql",
        "0079_docked_compact_player_regular_style.sql",
        "0080_user_client_layout_preferences.sql",
        "0081_grant_move_policy_settings_delete.sql",
        "0082_preserve_relations_for_missing_album_removal.sql",
        "0083_add_album_raw_artist_search_index.sql",
        "0084_create_local_artist_search_projection.sql",
        "0085_add_stale_track_file_candidate_index.sql",
        "0086_create_root_gallery_projection.sql",
        "0087_library_source_indicators.sql",
        "0088_add_active_physical_parent_index.sql",
        "0089_allow_gallery_projection_featured_kind.sql",
        "0090_patch_local_artist_search_projection.sql",
        "0091_add_gallery_projection_artist_lookup_indexes.sql",
        "0092_add_locale_independent_search_prefilter.sql",
        "0093_add_duplicate_identity_lookup_index.sql",
        "0094_stage_gallery_projection_publication.sql",
        "0095_add_root_preview_artist_order_index.sql",
        "0096_create_generated_preview_storage.sql",
        "0097_repair_generated_preview_inventory_path_constraint.sql",
        "0098_track_generated_preview_current_path.sql",
        "0099_reconcile_cover_lookup_notification_album_identities.sql",
        "0100_archive_invalid_featured_track_cover_notifications.sql",
        "0101_create_local_album_identity_transitions.sql",
        "0102_narrow_synthetic_unknown_album_identity_guard.sql",
        "0103_repair_synthetic_unknown_cover_task_identities.sql",
        "0104_create_playback_claims.sql",
        "0105_add_playback_claim_handoffs.sql",
        "0106_create_android_artifact_access.sql",
        "0107_add_android_device_key_signer.sql",
        "0108_add_scoped_relation_projection.sql",
        "0109_add_incremental_gallery_membership.sql",
        "0110_journal_gallery_metadata_changes.sql",
        "0111_add_relation_projection_compatibility.sql",
        "0112_add_problematic_file_path_projection.sql",
        "0113_create_local_album_additional_artworks.sql",
        "0114_album_details_art_quality_alert.sql",
        "0115_aggregate_gallery_membership_per_artist.sql",
        "0116_add_problematic_text_corrections.sql",
        "0117_create_problematic_files_snapshots.sql",
        "0117b_define_fold_search_accents.sql",
        "0118_fold_accents_in_duplicate_identity.sql",
        "0119_create_cover_mutation_revisions.sql",
        "0120_create_deleted_loose_track_removal_function.sql",
        "0121_create_non_album_track_snapshots.sql",
        "0122_preserve_cover_notification_order.sql",
        "0123_index_cover_notification_track_sets.sql",
        "0124_index_accent_insensitive_artist_search.sql",
        "0125_add_local_cover_inventory.sql",
        "0171_create_musicbrainz_artist_enrichment.sql",
        "0172_add_musicbrainz_artist_discogs_link.sql",
        "0173_recheck_musicbrainz_matches_from_stored_artist_mbids.sql",
        "0174_add_musicbrainz_matcher_version_and_credit_name.sql",
        "0175_add_musicbrainz_match_album_evidence.sql",
        "0176_create_album_disc_ratings.sql",
        "0177_create_local_album_artist_identities.sql",
        "0178_add_musicbrainz_associated_artists.sql",
        "0179_add_ordered_cover_metadata_constraint.sql",
        "0180_add_confirmed_copy_retirement.sql",
        "0181_add_cue_virtual_tracks.sql",
        "0182_create_custom_collection_artwork.sql",
        "0183_add_custom_collection_name_index.sql",
        "0184_allow_empty_ordered_cover_selection.sql",
        "0185_add_local_cover_provenance.sql",
        "0186_keep_tag_saves_scoped.sql",
        "0187_index_physical_album_root.sql",
        "0188_create_problematic_files_index.sql",
        "0189_create_library_change_events.sql",
        "0190_create_musicbrainz_release_identity.sql",
        "0191_create_discogs_fallback_identity.sql",
        "0192_create_musicbrainz_album_credits_and_artist_groups.sql",
        "0193_create_musicbrainz_series.sql",
        "0194_create_musicbrainz_lookup_queue.sql",
        "0195_add_tracklist_sections.sql",
        "0196_create_musicbrainz_data_correction_queue.sql",
        "0197_add_musicbrainz_edition_track_order.sql",
        "0198_add_musicbrainz_correction_rows_and_decisions.sql",
        "0199_add_musicbrainz_series_size_checks.sql",
        "0200_create_cover_references.sql",
        "0201_backfill_cover_references.sql",
        "0202_create_playback_last_played.sql",
        "0203_create_track_references.sql",
        "0204_backfill_track_references.sql",
        "0210_create_schema_migration_attestations.sql",
        "0252_create_musicbrainz_release_transliterations.sql",
        "0253_create_musicbrainz_series_wikipedia.sql",
        "0254_add_musicbrainz_corrected_album_search_indexes.sql",
        "0255_add_track_latin_titles_and_release_language.sql",
        "0256_add_album_latin_titles.sql",
        "0257_add_musicbrainz_artist_area.sql",
        "0258_invalidate_gallery_on_split_labels.sql",
        "0259_create_album_artist_suggestions.sql",
        "0260_bound_musicbrainz_correction_reads.sql",
        "0266_mark_problematic_albums_named_by_rule_keys.sql",
        "0267_trust_relation_publication_marker.sql",
        "0268_create_album_duplicate_results.sql",
        "0269_index_stray_decision_lookups.sql",
        "0270_add_latin_title_reading_evidence.sql",
        "0271_create_musicbrainz_tag_exceptions.sql",
        "0272_create_album_discogs_lookups.sql",
        "0275_index_credited_album_artist_names.sql",
        "0277_add_artist_differs_release_diagnostic.sql",
        "0278_add_automatic_musicbrainz_correction_kinds.sql",
        "0279_create_album_disc_split_displays.sql",
        "0280_add_album_original_years.sql",
        "0281_create_musicbrainz_proposals.sql",
        "0282_add_musicbrainz_original_year_corrections.sql",
        "0283_extend_tag_exceptions_for_data_correction.sql",
        "0284_create_musicbrainz_album_credit_matches.sql",
        "0285_create_local_album_filename_evidence.sql",
        "0286_mark_musicbrainz_corrections_for_proposable_values.sql",
        "0287_widen_musicbrainz_series_list_names.sql",
        "0288_create_album_musicbrainz_leftovers.sql",
        "0289_create_musicbrainz_original_year_repair.sql",
        "0290_index_user_cover_choices.sql",
        "0292_index_local_cover_inventory_roots.sql",
        "0293_create_cover_provider_cache.sql",
        "0294_mark_loose_groups_for_problematic_index.sql",
        "0295_keep_loose_track_rows.sql",
        "0298_create_ignored_repair_intents.sql",
        "0299_create_android_attestation_revocations.sql",
        "0300_key_loose_track_rows_by_artist.sql",
        "0301_create_remote_cover_previews.sql",
        "0308_create_mp3_stream_maps.sql",
        "0309_create_cover_lookup_pasted_images.sql",
        "0310_key_problematic_items_by_track_path.sql",
        "0311_index_album_cover_min_edge.sql",
        "0312_retire_library_relation_views_copy.sql",
        "0313_index_remote_cover_previews_by_age.sql",
        "0314_index_auto_removal_touch_lookups.sql",
        "0315_revoke_unused_copy_retirement.sql",
        "0316_journal_library_root_activity_by_album.sql",
        "0317_keep_problematic_track_paths_index_without_pending_list.sql",
        "0318_index_loose_track_rows_for_search.sql",
        "0319_index_album_cover_paths.sql",
        "0320_create_exception_override_intents.sql",
        "0321_mark_track_file_updates_per_statement.sql",
        "0322_order_user_cover_saves.sql",
        "0323_key_gallery_membership_patch_lookups.sql",
        "0340_add_cover_provider_cache_expiry.sql",
        "0341_index_relation_alias_names_by_folded_identity.sql",
        "0343_create_change_journal_checkpoints.sql",
        "0344_create_gallery_membership_change_log.sql",
        "0345_fold_accents_in_copy_retirement.sql",
        "0347_publish_artist_search_projection_diffs.sql",
        "0348_add_schema_migration_attestation_retirements.sql",
        "0349_analyze_gallery_membership_after_full_seed.sql",
        "0350_index_lost_text_credit_candidates.sql",
        "0351_add_local_cover_provenance_album_url.sql",
        "0355_index_track_artist_duplicate_identity.sql",
        "0356_copy_retirement_across_album_artists.sql",
        "0357_mark_albums_on_artist_family_link_changes.sql",
        "0358_add_local_track_file_identity.sql",
        "0359_create_media_write_reservations.sql",
        "0360_create_library_double_index_records.sql",
        "0361_page_loose_track_rows.sql",
        "0362_create_local_folder_file_counts.sql",
        "0363_create_local_cover_signature_backfill.sql",
        "0364_create_local_track_decoded_lengths.sql",
        "0365_index_artistless_album_titles.sql",
        "0366_create_library_folder_checks.sql",
        "0367_create_background_jobs.sql",
        "0368_count_problematic_filter_reasons.sql",
        "0369_count_musicbrainz_artist_present_albums.sql",
        "0370_keep_album_with_tracks_when_unmarking_separate_release.sql",
        "0371_count_gallery_membership_header_artists.sql",
        "0372_index_local_track_file_path_prefix.sql",
        "0374_page_gallery_artist_tree.sql",
        "0375_store_ordered_additional_album_artworks.sql",
        "0376_list_cue_sheets_without_album_in_problematic_files.sql",
        "0377_skip_repeated_relation_album_marks.sql",
        "0378_index_casefold_sensitive_track_files.sql",
        "0379_index_local_artist_sort_order.sql",
        "0380_count_custom_collection_name_statistics.sql",
        "0381_index_ordered_cover_sources.sql",
        "0382_note_change_pending_once_per_transaction.sql",
        "0383_index_background_jobs_by_key.sql",
        "0390_mark_musicbrainz_corrections_for_untagged_discs.sql",
        "0391_mark_musicbrainz_corrections_for_placeholder_tags.sql",
        "0392_store_musicbrainz_corrections_to_write.sql",
        "0393_mark_musicbrainz_labels_for_problematic_index.sql",
        "0394_mark_musicbrainz_corrected_values_without_rows.sql",
        "0395_allow_musicbrainz_track_order_kind.sql",
        "0396_create_musicbrainz_track_order_backfill.sql",
        "0397_settle_same_name_musicbrainz_album_credit_matches.sql",
        "0398_create_series_tree_projection.sql",
        "0399_store_musicbrainz_collaborations.sql",
        "0400_store_discogs_credits_and_lookup_reasons.sql",
        "0401_ask_discogs_about_unresolved_albums.sql",
        "0402_compare_cyrillic_number_titles_again.sql",
        "0403_queue_albums_without_an_artist.sql",
        "0404_compare_discogs_only_albums.sql",
        "0405_store_whole_discogs_releases.sql",
        "0406_compare_album_releases_again.sql",
        "0407_mark_musicbrainz_corrections_for_rules_version_8.sql",
        "0408_store_musicbrainz_release_group_editions.sql",
        "0410_decide_no_release_for_copy_albums.sql",
        "0411_store_musicbrainz_release_group_tags.sql",
        "0412_create_musicbrainz_genre_catalog.sql",
        "0413_flag_musicbrainz_credits_repeating_an_artist.sql",
        "0414_allow_musicbrainz_part_number_kind.sql",
        "0415_create_copy_container_folders.sql",
        "0416_count_gallery_publications.sql",
        "0417_mark_less_than_certain_musicbrainz_decisions.sql",
        "0419_ask_discogs_about_discogs_only_artists_albums.sql",
        "0420_record_discogs_artist_identity_provenance.sql",
        "0421_store_approved_musicbrainz_corrections_to_write.sql",
        "0422_create_album_separation_parts.sql",
        "0423_create_musicbrainz_correction_notices.sql",
        "0424_mark_split_label_albums_not_the_gallery.sql",
        "0425_add_excluded_transliteration_languages.sql",
        "0426_mark_artist_undecided_albums_for_problematic_index.sql",
        "0427_store_musicbrainz_info_choices.sql",
        "0428_keep_discogs_artist_header_details.sql",
        "0429_part_album_semantic_identity.sql",
        "0430_mark_unlinked_albums_for_problematic_index.sql",
        "0431_retire_leftover_library_rows.sql",
        "0433_add_musicbrainz_broken_files_and_file_steps.sql",
        "0434_mark_edition_gap_albums_for_problematic_index.sql",
        "0435_allow_musicbrainz_named_edition_kind.sql",
        "0436_mark_musicbrainz_corrections_for_split_disc_siblings.sql",
        "0437_add_musicbrainz_other_edition_leftovers.sql",
        "0438_version_discogs_lookup_searches.sql",
        "0439_mark_bonus_disc_albums_for_problematic_index.sql",
        "0440_add_musicbrainz_bonus_disc_items.sql",
        "0442_allow_boxset_part_decisions.sql",
        "0443_add_musicbrainz_artist_renames.sql",
        "0444_create_album_regroup_backfill_state.sql",
        "0445_create_problematic_duplicate_item_repair.sql",
        "0446_add_discogs_release_musicbrainz_releases.sql",
        "0447_add_musicbrainz_corrected_track_number.sql",
        "0448_add_musicbrainz_release_folder_moves.sql",
        "0449_add_musicbrainz_leftovers_on_discogs_releases.sql",
        "0450_mark_rare_edition_albums_for_problematic_index.sql",
        "0452_record_editions_musicbrainz_lacks.sql",
        "0453_add_musicbrainz_album_folder_moves.sql",
        "0454_mark_editions_musicbrainz_lacks_for_problematic_index.sql",
        "0455_compare_richer_discogs_titles.sql",
        "0456_add_musicbrainz_correction_refresh_runs.sql",
        "0457_mark_edition_part_albums_for_problematic_index.sql",
        "0458_add_musicbrainz_album_artist_names.sql",
        "0459_add_musicbrainz_one_file_albums.sql",
        "0460_record_worker_instance_unclean_stops.sql",
        "0461_mark_lagging_gallery_headers.sql",
        "0462_vacuum_media_write_reservations_after_each_release.sql",
        "0463_restore_musicbrainz_label_inputs.sql",
        "0464_queue_album_separation.sql",
        "0465_index_musicbrainz_bonus_disc_decisions.sql",
        "0466_create_local_track_file_levels.sql",
        "0467_keep_musicbrainz_one_file_approved_plans.sql",
        "0468_carry_track_key_copies.sql",
        "0469_grant_musicbrainz_row_deletes.sql",
        "0470_read_folder_files_through_the_physical_parent_index.sql",
        "0471_keep_musicbrainz_replaced_cue_sheet_copy_path.sql",
        "0472_keep_series_marks_and_skip_repeated_relation_marks.sql",
        "0473_add_musicbrainz_one_file_sheet_catch_up.sql",
        "0474_keep_musicbrainz_corrected_cue_sheet_copy_path.sql",
        "0476_record_album_bonus_joins.sql",
        "0478_key_musicbrainz_written_cue_sheets_by_file.sql",
        "0479_name_the_songs_each_file_of_an_album_holds.sql",
        "0480_find_discogs_answers_of_an_earlier_search.sql",
        "0481_mark_release_group_title_changes.sql",
        "0482_read_cover_task_album_after_its_key_matches.sql",
        "0483_journal_no_retired_artist.sql",
        "0484_apply_album_bonus_joins.sql",
        "0485_mark_albums_in_one_file_for_their_cue_sheet.sql",
        "0486_analyze_tables_during_bulk_scan_saves.sql",
        "0487_record_discogs_lookup_step_and_requests.sql",
        "0488_add_musicbrainz_file_conversion_rows.sql",
        "0489_mark_compared_albums_for_rules_version_12.sql",
        "0490_index_album_titles_by_artist.sql",
        "0491_keep_relation_indexes_without_pending_lists.sql",
        "0492_index_artist_retirement_references.sql",
        "0493_recheck_albums_for_version_part_and_capital_rules.sql",
        "0494_record_user_titled_albums.sql",
        "0495_mark_series_only_for_albums_that_can_have_one.sql",
        "0496_keep_musicbrainz_written_cue_sheet_root.sql",
        "0498_count_only_an_artists_own_lookup_as_pending.sql",
        "0500_create_album_research.sql",
        "0501_show_album_research_answers.sql",
        "0502_create_web_facts.sql",
        "0503_set_album_research_scope.sql",
        "0504_create_ai_notices.sql",
        "0505_create_album_research_rounds.sql",
        "0506_group_albums_for_research.sql",
        "0507_approve_ai_runs.sql",
        "0508_keep_research_steps.sql",
        "0509_finish_free_steps_before_research.sql",
        "0510_add_page_lists_and_later_steps.sql",
        "0511_research_one_copy_of_an_album.sql",
        "0512_correct_tags_from_web_pages.sql",
        "0513_put_the_artists_own_pages_first.sql",
        "0514_learn_which_sites_help.sql",
        "0515_keep_genres_and_told_facts.sql",
        "0516_keep_the_words_of_a_web_fact.sql",
        "0517_decide_from_the_first_looks_evidence.sql",
        "0518_name_songs_of_a_note_as_shown.sql",
        "0519_connect_an_album_to_a_given_page.sql",
        "0520_keep_copied_track_lists.sql",
        "0521_list_connected_resources.sql",
        "0522_fill_missing_genres.sql",
        "0523_wait_for_deezer.sql",
        "0524_keep_every_musicbrainz_label_input.sql",
        "0525_compare_certain_pages_beside_uncertain_releases.sql",
        "0526_ask_about_each_album_once.sql",
        "0527_key_research_rows_for_deletes.sql",
        "0528_take_run_items_before_asking.sql",
        "0529_research_albums_that_lack_release_tracks.sql",
        "0530_create_album_discogs_editions.sql",
        "0531_queue_every_album_for_discogs.sql",
        "0532_record_what_discogs_lacks.sql",
        "0533_compare_web_facts_after_discogs_edition_check.sql",
        "0536_mark_discogs_album_titles_for_rules_version_12.sql",
        "0537_label_albums_discogs_lacks.sql",
        "0538_wait_for_one_copy_of_an_album.sql",
        "0539_store_bonus_tracks_of_other_discogs_editions.sql",
        "0540_make_room_for_the_original_year_of_discogs_masters.sql",
        "0541_read_the_original_year_of_discogs_masters.sql",
        "0542_compare_discogs_albums_by_the_shared_title_rules.sql",
        "0543_propose_the_edition_of_corrected_albums.sql",
        "0544_compare_albums_again_by_discogs_scorer_4.sql",
        "0545_read_an_albums_discogs_genres.sql",
        "0546_keep_the_years_of_discogs_masters_apart.sql",
        "0547_look_again_for_albums_discogs_did_not_match.sql",
        "0548_compare_again_once_a_discogs_match_has_the_files_titles.sql",
        "0560_create_musicbrainz_recordings_and_works.sql",
        "0561_propose_track_identity_tags.sql",
        "0562_follow_corrected_titles_in_track_identity.sql",
        "0563_keep_the_songs_inside_one_file.sql",
        "0564_list_unclear_recordings_in_problematic_files.sql",
        "0565_grant_track_identity_tables_by_name.sql",
        "0566_keep_machine_translations_of_titles.sql",
        "0567_name_three_more_reasons_a_track_has_no_recording.sql",
        "0568_list_three_more_unclear_recordings_in_problematic_files.sql",
        "0569_mark_an_album_when_a_tracks_artist_tag_changes.sql",
        "0570_store_the_isrcs_of_release_tracks.sql",
        "0571_leave_languages_out_of_title_translations.sql",
        "0573_keep_the_year_and_kind_of_related_recordings.sql",
        "0574_drop_the_track_identity_marks_of_a_removed_album.sql",
        "0575_apply_track_identity_tags_by_themselves.sql",
        "0576_match_changed_track_identities_without_comparing_each_with_each.sql",
        "0600_create_local_album_types.sql",
        "0601_create_artist_subsections.sql",
        "0602_choose_album_types_in_turn.sql",
        "0605_name_an_unknown_type_only_when_matched.sql",
        "0606_mark_only_matched_albums_of_unknown_type.sql",
        "0607_read_an_album_type_once.sql",
        "0608_match_changed_discogs_releases_once.sql",
        "0620_create_musicbrainz_artist_family.sql",
        "0621_create_artist_biographies.sql",
        "0622_remove_folder_family_sections.sql",
        "0623_follow_artist_family_in_duplicate_check.sql",
        "0624_remove_folder_family_links.sql",
        "0625_create_album_member_presence.sql",
        "0626_store_release_lineups.sql",
        "0627_find_people_of_the_librarys_bands.sql",
        "0628_queue_lineups_when_the_original_year_changes.sql",
        "0629_queue_discogs_biography_when_a_match_ends.sql",
        "0630_skip_a_family_already_due.sql",
        "0633_compare_discogs_relationships_without_a_join.sql",
        "0634_read_the_discogs_pages_of_family_members.sql",
        "0635_list_relationships_musicbrainz_lacks.sql",
        "0650_create_musicbrainz_contribution_items.sql",
        "0651_return_new_musicbrainz_releases.sql",
        "0652_let_the_app_forget_release_recording_reads.sql",
        "0653_list_what_the_discogs_edition_check_lacks.sql",
        "0654_list_members_only_discogs_names.sql",
        "0655_give_each_user_their_own_contributions.sql",
        "0657_list_a_chosen_type_musicbrainz_has_otherwise.sql",
        "0658_index_contribution_items_for_search.sql",
        "0659_read_an_albums_contributions_once.sql",
        "0660_match_changed_contribution_rows_once.sql",
        "0661_list_titles_only_where_discogs_proves_one.sql",
        "0662_ask_for_no_album_when_no_title_changed.sql",
        "0663_list_titles_and_read_albums_by_one_refresh.sql",
        "0700_create_cover_judgments.sql",
        "0701_queue_existing_cover_checks.sql",
        "0702_mark_doubtful_covers_for_problematic_index.sql",
        "0703_create_edition_covers.sql",
        "0704_create_other_recordings.sql",
        "0705_end_cover_approvals_with_ai.sql",
        "0706_name_other_release_in_cover_pairs.sql",
        "0707_store_question_version_of_cover_pairs.sql",
        "0708_add_compared_only_cover_pictures.sql",
        "0709_leave_undecided_covers_unlabelled.sql",
        "0710_keep_origin_of_covers_added_behind.sql",
        "0711_keep_cover_answers_of_a_corrected_album.sql",
        "0713_replace_wrong_covers.sql",
        "0714_look_again_at_covers_of_researched_albums.sql",
        "0715_tell_clearly_wrong_covers.sql",
        "0716_list_covers_that_look_wrong.sql",
        "0717_tell_paper_strips_on_covers.sql",
        "0718_keep_main_covers_of_albums.sql",
        "0719_look_twice_at_wrong_covers.sql",
        "0720_look_again_at_anothers_cover_after_a_release_change.sql",
        "0721_keep_what_the_check_saw_on_a_cover.sql",
        "0722_record_automatic_cover_changes.sql",
        "0723_walk_existing_covers_by_itself.sql",
        "0724_wait_for_a_releases_covers_once.sql",
        "0725_store_musicbrainz_release_facts.sql",
        "0726_look_further_for_albums_discogs_cannot_prove.sql",
        "0727_compare_a_discogs_release_read_again.sql",
        "0728_keep_a_cover_hint_with_an_answer.sql",
        "0729_compare_reordered_matches_beside_proven_pages.sql",
        "0730_album_track_table_edge.sql",
        "0731_lastfm_history_import.sql",
        "0750_foobar_import.sql",
        "0751_foobar_source_files.sql",
        "0752_playlists_and_album_tops.sql",
        "0753_speed_up_playlists_and_album_tops.sql",
        "0754_album_top_playing_time.sql",
        "0755_album_top_order.sql",
        "0756_album_top_display.sql",
        "0757_artist_spellings.sql",
        "0758_foobar_and_saved_list_deletes.sql",
        "0760_move_album_title_editions_to_the_edition_tag.sql",
        "0761_match_loose_tracks_with_musicbrainz.sql",
        "0762_store_musicbrainz_cover_credits.sql",
        "0763_retire_artists_whose_last_manual_choice_goes.sql",
        "0764_show_an_albums_own_values_until_approved.sql",
        "0765_store_where_an_editions_own_songs_stand.sql",
        "0766_flag_albums_with_another_local_edition.sql",
        "0767_allow_main_disc_sources_read_from_editions.sql",
        "0768_leave_edits_queue_seven_days_after_finishing.sql",
        "0769_add_replaced_files_for_the_recycle_bin.sql",
        "0770_skip_separation_queries_that_queue_nothing.sql",
        "0771_compare_album_titles_of_single_discs_again.sql",
        "0772_move_album_part_tracks_by_key.sql",
        "0773_read_attention_albums_of_changed_tracks_by_key.sql",
        "0774_add_edits_queue_search_text.sql",
        "0775_index_corrected_titles_beyond_latin.sql",
        "0776_count_other_local_editions_by_key.sql",
        "0777_place_and_join_editions_known_only_from_discogs.sql",
        "0778_mark_problematic_rows_written_for_a_folder_neighbour.sql",
        "0779_look_for_other_editions_once_per_album_of_new_files.sql",
        "0792_make_each_free_album_search_once.sql",
        "0793_let_a_refusing_site_rest.sql",
        "0794_ask_who_settled_an_album_only_for_a_group.sql",
        "0795_look_again_at_right_covers_of_rematched_albums.sql",
        "0796_compare_held_albums_again_when_a_cover_choice_changes.sql",
        "0797_keep_a_proven_release_beside_its_own_group.sql",
        "0799_mark_only_covers_that_look_wrong.sql",
        "0930_add_musicbrainz_correction_decision_runs.sql",
        "0931_keep_the_track_of_a_correction_decision.sql",
        "0932_index_albums_filed_by_choice.sql",
        "0933_look_for_other_editions_once_per_statement_of_new_albums.sql",
        "0934_index_musicbrainz_correction_marks_by_album.sql",
        "0936_join_an_albums_artist_changes.sql",
        "0938_index_release_groups_by_refresh.sql",
        "0939_correct_loose_track_tags.sql",
        "0940_show_song_corrections_a_pair_proves.sql",
        "0941_mark_changed_albums_by_their_own_rows.sql",
        "0942_tag_saves_ask_only_what_changed.sql",
        "0943_store_the_order_of_series_albums.sql",
        "0944_mark_albums_whose_lengths_differ_for_problematic_index.sql",
        "0945_let_separation_marks_never_wait.sql",
        "0946_clear_matcher_flags_of_releases_chosen_by_hand.sql",
        "0947_read_an_album_once_when_its_release_is_saved.sql",
        "0949_keep_what_a_selection_or_an_undo_covers.sql",
        "0950_store_the_flat_order_of_the_edits_queue.sql",
        "0951_let_a_join_follow_its_renamed_main_album.sql",
        "0952_match_untagged_folders_with_musicbrainz.sql",
        "0954_list_damaged_audio_files_in_problematic_files.sql",
        "0955_look_up_songs_by_their_sound.sql",
        "0956_mark_albums_of_proposed_folder_moves.sql",
        "0957_show_one_edition_of_an_album_in_a_series.sql",
        "0958_mark_albums_whose_musicbrainz_label_was_renamed.sql",
        "0959_index_albums_with_selected_covers.sql",
        "0961_store_the_edits_queue_by_state.sql",
        "0962_give_stored_songs_the_artist_beside_them.sql",
        "0963_queue_applied_joins_whose_songs_left.sql",
        "0964_flag_albums_whose_release_group_has_no_genre.sql",
        "0966_store_discogs_genre_pill_names.sql",
        "0967_ask_again_the_albums_release_rules_19_can_change.sql",
        "0968_look_again_at_a_broken_file_when_its_folder_changes.sql",
        "0969_ask_for_a_songs_discogs_match_by_its_album.sql",
        "0970_store_crossed_titles_of_an_album_in_order.sql",
        "0971_keep_every_song_set_of_a_folder.sql",
        "0972_try_failed_musicbrainz_writes_again.sql",
        "0973_let_an_unlink_refuse_one_release_only.sql",
        "0978_ask_again_albums_beside_a_group_of_their_year.sql",
        "0979_mark_corrections_of_changed_songs_once.sql",
        "0980_keep_both_parts_of_the_label_and_correction_functions.sql",
        "0981_let_lookup_requests_follow_a_renamed_album.sql",
        "0982_match_changed_rows_without_comparing_each_with_each.sql",
        "0983_look_on_for_albums_that_refuse_one_release.sql",
        "0984_mark_albums_of_web_pages_when_their_songs_change.sql",
    ]


def test_the_last_relation_mark_function_keeps_the_series_mark_and_the_repeated_mark_skip():
    """0377 and 0398 replace the same function, so the last definition must hold what each adds."""
    definition = "create or replace function library.mark_relation_album_dirty("
    last = [path for path in sorted(MIGRATIONS_DIR.glob("*.sql"))
            if definition in path.read_text(encoding="utf-8")][-1]
    body = " ".join(last.read_text(encoding="utf-8").split(definition, 1)[1].split())

    series = body.index("perform library.mark_series_tree_album_dirty(selected_library_id, selected_album_id);")
    skip = body.index("for no key update; if found then return; end if;")
    assert series < skip < body.index("update library.local_relation_dirty_albums dirty")


def test_other_edition_migration_adds_the_outcome_its_edition_tracks_and_a_refresh_mark():
    sql = (MIGRATIONS_DIR / "0437_add_musicbrainz_other_edition_leftovers.sql").read_text(encoding="utf-8")

    assert sql.startswith("-- depends on: 0288_create_album_musicbrainz_leftovers.sql")
    assert "add column if not exists edition_tracks jsonb not null default '[]'::jsonb" in sql
    assert "jsonb_array_length(edition_tracks) <= 500" in sql
    assert "check (outcome in ('edition_disc', 'own_release', 'other_edition', 'none', 'waiting'))" in sql
    assert "check (outcome not in ('edition_disc', 'own_release', 'other_edition') or release_mbid is not null)" in sql
    # Only a set on another edition refreshes the album's corrections, one mark per changed row.
    assert "'other_edition' not in (coalesce(new.outcome, ''), coalesce(old.outcome, ''))" in sql
    assert "after insert or update or delete on library.local_album_musicbrainz_leftovers" in sql
    assert "for each row execute function library.mark_musicbrainz_correction_edition_bonus()" in sql


def test_discogs_search_version_migration_versions_answers_and_marks_release_group_albums_once():
    sql = (MIGRATIONS_DIR / "0438_version_discogs_lookup_searches.sql").read_text(encoding="utf-8")

    assert sql.startswith("-- depends on: 0404_compare_discogs_only_albums.sql")
    assert "add column if not exists search_version smallint not null default 1 check (search_version > 0)" in sql
    # Insert-only marks, keyed: albums decided to a release group with a found Discogs release.
    assert "insert into library.musicbrainz_correction_refresh_marks (album_id)" in sql
    assert "where decision.state = 'release_group'" in sql
    assert "lookup.state = 'found'" in sql
    assert "update " not in sql and "delete " not in sql


def test_discogs_header_migration_keeps_country_genres_and_change_events_and_marks_found_identities():
    sql = (MIGRATIONS_DIR / "0428_keep_discogs_artist_header_details.sql").read_text(encoding="utf-8")

    assert sql.startswith("-- depends on: 0420_record_discogs_artist_identity_provenance.sql")
    assert "add column if not exists country text check (country is null or country ~ '^[A-Z]{2}$')" in sql
    assert "add column if not exists profile_read_at timestamptz" in sql
    assert "check (cardinality(genres) <= 3)" in sql
    assert "execute function library.note_table_change(%L, %L, %L, %L)" in sql
    assert "'musicbrainz', 'library', '', ''" in sql
    # Insert-only marks for the existing job: no row is changed here.
    assert "on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')" in sql
    assert not re.search(r"^\s*(update|delete)\s", sql, re.IGNORECASE | re.MULTILINE)
    # Comparison rules version 9: a track's length re-compares a Discogs album, and only albums with a
    # Discogs release (the fallback's, or a found lookup's) are marked, in one statement.
    assert "track_number, duration_seconds on library.local_tracks" in sql
    marks = sql.split("insert into library.musicbrainz_correction_refresh_marks", 1)[1]
    assert "library.local_album_discogs_releases" in marks and "lookup.state = 'found'" in marks
    assert "correction_decisions" not in marks and "tag_exceptions" not in marks


def test_relation_index_migration_only_drops_eight_pending_lists():
    """0491: a publication looks each name and connection key up in these GIN indexes of the tables it rewrites;
    with pending lists every lookup read all that was written since the last vacuum. The trigram index of the
    entries table is not one of them and keeps its pending list."""
    sql = " ".join(_normalized_sql((MIGRATIONS_DIR / "0491_keep_relation_indexes_without_pending_lists.sql").read_text(
        encoding="utf-8")).split()).strip()
    indexes = (
        "local_relation_connections_idx",
        "local_relation_low_value_idx",
        "local_relation_entry_artists_idx",
        "local_relation_entry_connections_idx",
        "local_relation_entry_low_values_idx",
        "local_relation_compatibility_entries_artist_names_idx",
        "local_relation_compatibility_entries_connection_keys_idx",
        "local_relation_compatibility_entries_low_value_keys_idx",
    )
    assert sql == " ".join(
        [f"alter index library.{index} set (fastupdate = off);" for index in indexes]
        + [f"select gin_clean_pending_list('library.{index}'::regclass);" for index in indexes])


def test_bulk_scan_save_statistics_function_only_analyzes_seven_tables_for_the_app_role():
    """0486: no argument, no other table, no other right."""
    sql = " ".join(_normalized_sql((MIGRATIONS_DIR / "0486_analyze_tables_during_bulk_scan_saves.sql").read_text(
        encoding="utf-8")).split()).strip()
    tables = ("local_artists", "local_albums", "local_album_featured_artists", "local_tracks", "local_track_files",
              "local_relation_dirty_albums", "musicbrainz_artist_attention")
    assert sql == (
        "create or replace function library.analyze_bulk_scan_save_tables() returns void "
        "language plpgsql security definer set search_path = pg_catalog, pg_temp as $$ begin analyze (skip_locked) "
        + ", ".join(f"library.{table}" for table in tables) + "; end $$; "
        "revoke all on function library.analyze_bulk_scan_save_tables() from public; "
        "do $grant$ begin if exists (select 1 from pg_roles where rolname = 'album_haven_app') then "
        "grant execute on function library.analyze_bulk_scan_save_tables() to album_haven_app; end if; end $grant$;")


def test_casefold_sensitive_index_predicate_is_the_pg17_duplicate_read_filter():
    """0378: the partial index answers pg17_casefold_files only while its predicate is that read's filter verbatim."""
    from music_app.services.library_browse_postgres import (
        _CASEFOLD_SENSITIVE_CLASS, _duplicate_candidate_album_ids_for_keys_sql,
    )

    source = (MIGRATIONS_DIR / "0378_index_casefold_sensitive_track_files.sql").read_text(encoding="utf-8")
    predicate = ("scan_cache_stale is false and scan_file_entry_is_object is true and "
                 f"(scan_file_album ~ '{_CASEFOLD_SENSITIVE_CLASS}' or scan_file_album_artist ~ '{_CASEFOLD_SENSITIVE_CLASS}')")
    # Case kept: the planner uses a partial index only for a filter identical to its predicate.
    def flat(sql):
        return " ".join(re.sub(r"--.*", " ", sql).split())

    assert f"on library.local_track_files (track_id) where {predicate};" in flat(source)
    assert predicate in flat(_duplicate_candidate_album_ids_for_keys_sql()).replace("files.", "")


def test_first_start_artist_index_is_the_preview_read_order():
    """0379: the first-start preview walks the index only while the index's expressions are its ORDER BY verbatim."""
    from music_app.services.library_browse_postgres import _FIRST_START_ARTIST_ORDER, _first_start_artist_names_sql

    def flat(sql):
        return " ".join(re.sub(r"--.*", " ", sql).split())

    order = ", ".join(_FIRST_START_ARTIST_ORDER)
    source = (MIGRATIONS_DIR / "0379_index_local_artist_sort_order.sql").read_text(encoding="utf-8")
    assert f"on library.local_artists ( library_id, {flat(order)} );" in flat(source)
    assert f"order by {flat(order)} limit 6" in flat(_first_start_artist_names_sql(6))


def test_track_artist_duplicate_identity_index_keys_the_track_artist_like_0093_keys_the_album_artist():
    """The keyed duplicate read's cross-artist lookup (owner, 2026-12-06) by track artist, title and year."""
    sql = _normalized_sql((MIGRATIONS_DIR / "0355_index_track_artist_duplicate_identity.sql").read_text(encoding="utf-8"))
    album_artist_index = _normalized_sql(
        (MIGRATIONS_DIR / "0093_add_duplicate_identity_lookup_index.sql").read_text(encoding="utf-8")
    ).split("create index if not exists local_track_files_active_duplicate_identity_idx", 1)[1]

    assert sql.strip() == (
        "create index if not exists local_track_files_active_track_artist_duplicate_identity_idx"
        + album_artist_index.replace("duplicate_identity_text(scan_file_album_artist)",
                                     "duplicate_identity_text(scan_file_artist)").rstrip()
    )


def test_gallery_membership_statistics_migration_analyzes_only_after_a_full_seed():
    """0349 (U6.3d): a full seed analyzes the membership tables so later keyed patches plan by key; a keyed patch
    never analyzes. The body is otherwise 0186's and keeps 0323's enable_seqscan = off."""
    def function(sql):
        return _normalized_sql(sql[sql.index("create or replace function library.patch_gallery_membership("):]
                               .split("$$;")[0])

    source = (MIGRATIONS_DIR / "0349_analyze_gallery_membership_after_full_seed.sql").read_text(encoding="utf-8")
    replaced = function(source)
    previous = function((MIGRATIONS_DIR / "0186_keep_tag_saves_scoped.sql").read_text(encoding="utf-8"))
    analyze = ("analyze library.gallery_membership_headers, library.gallery_membership_entries, "
               "library.gallery_membership_artists;")
    seed_branch = ("if affected_album_keys is null then "
                   "perform library.bridge_gallery_membership(target_library_id,target_scope_key); ")

    assert "security definer set search_path = pg_catalog set enable_seqscan = off as $$" in replaced
    # The only analysis in the function is the full seed's, after it bridged the scope.
    assert replaced.count("analyze ") == 1 and seed_branch + analyze + " end if; return true; end;" in replaced
    assert replaced.replace(analyze + " ", "").replace(" set enable_seqscan = off", "") == previous
    # The migration analyzes once, outside the function; it changes no rows or privileges.
    tail = _normalized_sql(source.split("$$;")[-1]).strip()
    assert tail == analyze
    for forbidden in ("grant ", "revoke ", "alter function", "insert into library", "update library.", "drop "):
        assert forbidden not in _normalized_sql(source.split("create or replace function")[0] + " " + tail)


def test_gallery_header_artist_count_migration_counts_artists_by_key_and_backfills_nothing():
    """0371 (audit 2026-12-09 S4): the header keeps its scope's artist count as it keeps album_count. A full seed
    starts it at 0; a patch counts the affected artists by key before and after it rewrites them. Headers published
    before it are not counted here. The function is otherwise 0349's."""
    def function(sql):
        return _normalized_sql(sql[sql.index("create or replace function library.patch_gallery_membership("):]
                               .split("$$;")[0])

    source = (MIGRATIONS_DIR / "0371_count_gallery_membership_header_artists.sql").read_text(encoding="utf-8")
    previous = function((MIGRATIONS_DIR / "0349_analyze_gallery_membership_after_full_seed.sql").read_text(
        encoding="utf-8"))
    replaced = function(source)
    count = ("from library.gallery_membership_artists where library_id=target_library_id "
             "and scope_key=target_scope_key and artist_id=any(affected_artists);")
    additions = (
        ("new_occurrences bigint; ", "new_occurrences bigint; old_artists bigint; new_artists bigint; "),
        ("insert into library.gallery_membership_headers values (target_library_id,target_scope_key,"
         "target_generation,projection_builder_version, content_revision,scope_state,0,0);",
         "insert into library.gallery_membership_headers (library_id,scope_key,source_generation,builder_version,"
         "revision,view_state,album_count,occurrence_count, artist_count) values (target_library_id,"
         "target_scope_key,target_generation,projection_builder_version, content_revision,scope_state,0,0,0);"),
        ("delete from library.gallery_membership_artists",
         f"select count(*) into old_artists {count} delete from library.gallery_membership_artists"),
        ("group by entry.artist_id,incoming.artist_sort,incoming.artist_display;",
         f"group by entry.artist_id,incoming.artist_sort,incoming.artist_display; "
         f"select count(*) into new_artists {count}"),
        ("occurrence_count=occurrence_count-old_occurrences+new_occurrences ",
         "occurrence_count=occurrence_count-old_occurrences+new_occurrences, "
         "artist_count=artist_count-old_artists+new_artists "),
    )
    for old, new in additions:
        assert previous.count(old) == 1, old
        previous = previous.replace(old, new)
    assert replaced == previous
    preamble = _normalized_sql(source.split("create or replace function")[0])
    assert ("alter table library.gallery_membership_headers add column if not exists artist_count bigint "
            "check (artist_count >= 0);") in preamble
    for forbidden in ("grant ", "revoke ", "insert into library", "update library.", "drop ", "analyze "):
        assert forbidden not in preamble


def test_change_journal_checkpoint_migration_keys_one_row_per_library_volume_and_setting():
    sql = (MIGRATIONS_DIR / "0343_create_change_journal_checkpoints.sql").read_text(encoding="utf-8")
    normalized = " ".join(sql.split()).lower()

    assert "create table if not exists library.change_journal_checkpoints" in normalized
    assert "primary key (library_id, volume_key)" in normalized
    assert "create table if not exists app.library_watch_recovery_settings" in normalized
    assert "library_id bigint primary key references library.libraries(id) on delete cascade" in normalized
    assert "grant select, insert, update, delete on library.change_journal_checkpoints to album_haven_app" in normalized
    # Positions only: no paths, names or library data.
    assert "path" not in normalized.replace("private_path", "")


def test_library_folder_check_migration_keeps_one_bounded_row_per_library():
    """0366: the background folder check's requests, cursor and progress; root ids only, never library data."""
    sql = (MIGRATIONS_DIR / "0366_create_library_folder_checks.sql").read_text(encoding="utf-8")
    normalized = " ".join(sql.split()).lower()

    assert "create table if not exists library.library_folder_checks" in normalized
    assert "library_id bigint primary key references library.libraries(id) on delete cascade" in normalized
    assert "grant select, insert, update, delete on library.library_folder_checks to album_haven_app" in normalized
    for forbidden in ("insert into library", "update library.", "drop ", "jsonb"):
        assert forbidden not in normalized


def test_problematic_track_paths_index_migration_only_drops_its_pending_list():
    """Loose Tracks looks up each path through 0310's GIN index; a pending list made every lookup scan it."""
    sql = _normalized_sql((MIGRATIONS_DIR / "0317_keep_problematic_track_paths_index_without_pending_list.sql")
                          .read_text(encoding="utf-8")).strip()
    assert sql == (
        "alter index library.problematic_index_items_track_paths_idx set (fastupdate = off); "
        "select gin_clean_pending_list('library.problematic_index_items_track_paths_idx'::regclass);"
    )


def test_album_cover_path_migration_adds_only_the_cover_path_index():
    """The inventory publish finds the albums whose cover it hashed by exact path, never by a table sweep."""
    sql = _normalized_sql((MIGRATIONS_DIR / "0319_index_album_cover_paths.sql").read_text(encoding="utf-8"))

    assert sql.strip() == (
        "create index if not exists local_albums_cover_path_idx "
        "on library.local_albums (library_id, cover_path) where cover_path is not null;"
    )


def test_lost_text_candidate_migration_adds_only_the_partial_index_the_startup_repair_reads():
    """The startup credit repair finds "??" credits through this index, never by a table sweep."""
    from music_app.services.scan_cache_persistence import _load_file_entries_sql

    sql = _normalized_sql((MIGRATIONS_DIR / "0350_index_lost_text_credit_candidates.sql").read_text(encoding="utf-8"))

    assert sql.strip() == (
        "create index if not exists local_track_files_lost_text_candidate_idx "
        "on library.local_track_files (id) "
        "where scan_cache_stale is false and scan_file_text_mojibake_candidate is true;"
    )
    # The reader's filter states the index predicate, so the planner can use it.
    assert _normalized_sql(_load_file_entries_sql(lost_text_candidates=True)).count(
        "library.local_track_files.scan_cache_stale is false "
        "and library.local_track_files.scan_file_text_mojibake_candidate is true"
    ) == 1


def test_remote_cover_preview_age_migration_adds_only_the_updated_at_index():
    """M8: stored previews are deleted by age through this index, never by a table sweep."""
    sql = _normalized_sql((MIGRATIONS_DIR / "0313_index_remote_cover_previews_by_age.sql").read_text(encoding="utf-8"))

    assert sql.strip() == (
        "create index if not exists remote_cover_previews_updated_at_idx "
        "on library.remote_cover_previews (updated_at);"
    )


def test_auto_removal_touch_index_migration_only_adds_the_keyed_lookup_indexes():
    """PR #159 review H3: each user-data reference of a deleted New Arrivals file is an index lookup."""
    sql = _normalized_sql((MIGRATIONS_DIR / "0314_index_auto_removal_touch_lookups.sql").read_text(encoding="utf-8"))

    for index, target in (
        ("track_preferences_track_key_idx", "app.track_preferences (track_key)"),
        ("listen_history_track_key_idx", "integration.listen_history (track_key)"),
        ("pending_scrobbles_track_key_idx", "integration.pending_scrobbles (track_key)"),
        ("lastfm_loved_tracks_track_key_idx", "integration.lastfm_loved_tracks (track_key)"),
        ("saved_loop_orders_track_id_idx", "app.saved_loop_orders (track_id)"),
        ("tag_edit_intents_changes_path_idx", "library.tag_edit_intents using gin (changes jsonb_path_ops)"),
    ):
        assert f"create index if not exists {index} on {target};" in sql
    assert sql.count("create index if not exists") == 6
    for forbidden in ("concurrently", "create table", "alter table", "insert into", "update ", "delete from", "drop "):
        assert forbidden not in sql


def test_unused_copy_retirement_migration_only_revokes_the_app_role_and_leaves_0180_unchanged():
    """PR #159 review M9: 0180 is applied and immutable; the uncalled SECURITY DEFINER delete loses its grant."""
    sql = _normalized_sql((MIGRATIONS_DIR / "0315_revoke_unused_copy_retirement.sql").read_text(encoding="utf-8"))
    applied = _normalized_sql((MIGRATIONS_DIR / "0180_add_confirmed_copy_retirement.sql").read_text(encoding="utf-8"))

    assert ("revoke execute on function library.retire_confirmed_duplicate_copy_files(bigint, jsonb, jsonb) "
            "from album_haven_app;") in sql
    assert "grant " not in sql and "drop " not in sql and "create " not in sql
    assert "grant execute on function library.retire_confirmed_duplicate_copy_files" in applied


def test_copy_retirement_grant_returns_with_the_accent_fold_for_its_one_caller():
    """0345: the follow-on's confirmed duplicate-copy deletion calls 0180's function, so the grant 0315 revoked
    comes back only with release identity folded by 0118's duplicate_identity_text, never plain lower()."""
    sql = _normalized_sql((MIGRATIONS_DIR / "0345_fold_accents_in_copy_retirement.sql").read_text(encoding="utf-8"))

    assert "create or replace function library.retire_confirmed_duplicate_copy_files(" in sql
    assert sql.count("library.duplicate_identity_text(") == 2
    assert "lower(" not in sql
    assert "security definer" in sql and "set search_path = pg_catalog, library" in sql
    assert ("grant execute on function library.retire_confirmed_duplicate_copy_files(bigint, jsonb, jsonb) "
            "to album_haven_app;") in sql
    for forbidden in ("insert into", "update library.", "drop ", "create table", "alter table"):
        assert forbidden not in sql
    callers = sorted(path.name for path in Path(__file__).resolve().parents[2].joinpath("music_app").rglob("*.py")
                     if "retire_confirmed_duplicate_copy_files" in path.read_text(encoding="utf-8"))
    assert callers == ["duplicate_copy_retirement.py"]


def test_copy_retirement_accepts_the_duplicate_rules_cross_artist_copies_and_nothing_else():
    """0356 (owner, 2026-12-07): "Delete this copy" works across album artists the duplicate rule joins: one
    folded title, and every two album artists one's single track artist or linked in the Artist Family."""
    source = (MIGRATIONS_DIR / "0356_copy_retirement_across_album_artists.sql").read_text(encoding="utf-8")
    sql = _normalized_sql(source)
    previous = _normalized_sql((MIGRATIONS_DIR / "0345_fold_accents_in_copy_retirement.sql").read_text(encoding="utf-8"))

    assert source.startswith("-- depends on: 0345_fold_accents_in_copy_retirement.sql")
    assert "create or replace function library.retire_confirmed_duplicate_copy_files(" in sql
    assert "count(distinct release_title) = 1" in sql
    assert "count(distinct (release_artist, release_title)) = 1" in previous
    assert "count(distinct (release_artist, release_title))" not in sql
    for kept in ("pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'))",
                 "for update of files, tracks, albums, roots", "and roots.is_active",
                 "files.scan_cache_stale is false", "where validated.ready and matched.selected"):
        assert kept in sql and kept in previous
    for store in ("library.local_artist_family_links_current links", "library.local_artist_family_links links"):
        assert store in sql
    assert sql.count("links.source_family <> 'folder_derived_runtime'") == 2
    assert "lower(" not in sql
    assert "security definer" in sql and "set search_path = pg_catalog, library" in sql
    for forbidden in ("insert into", "update library.", "drop ", "create table", "alter table"):
        assert forbidden not in sql


def test_artist_family_link_changes_mark_both_artists_title_matches_by_key_and_skip_unchanged_or_legacy_links():
    """0357 (owner rule 2026-11-19): a family link change marks, in the Problematic Files journal, the albums its
    two artists share a folded title for (the family arm's candidates), never either artist's whole discography
    (FTC-TAGS-026P: a save that relinked a 60-album artist marked all 60). One keyed statement per side;
    metadata-only rewrites and legacy folder-derived links mark nothing."""
    source = (MIGRATIONS_DIR / "0357_mark_albums_on_artist_family_link_changes.sql").read_text(encoding="utf-8")
    sql = _normalized_sql(source)

    assert source.startswith("-- depends on: 0294_mark_loose_groups_for_problematic_index.sql")
    for table in ("library.local_artist_family_links", "library.local_artist_family_links_current"):
        assert f"after insert or update or delete on {table} for each row" in sql
    for side in ("old", "new"):
        assert f"perform library.mark_problematic_album_dirty({side}.library_id, titled.id)" in sql
    assert sql.count("window same_title as (partition by library.duplicate_identity_text(albums.title))") == 2
    assert sql.count("min(albums.artist_id) over same_title <> max(albums.artist_id) over same_title as shared") == 2
    assert sql.count("where titled.shared") == 2
    assert sql.count("source_family <> 'folder_derived_runtime'") == 2
    assert "albums.artist_id = any(array[old.artist_id, old.related_artist_id])" in sql
    assert "albums.artist_id = any(array[new.artist_id, new.related_artist_id])" in sql
    assert "is not distinct from (new.library_id, new.artist_id, new.related_artist_id, new.source_family)" in sql
    assert "security definer" in sql and "set search_path = pg_catalog" in sql
    for forbidden in ("insert into", "update library.", "delete from", "create table", "alter table"):
        assert forbidden not in sql


def test_user_cover_choice_migration_adds_three_checked_partial_indexes_and_documents_its_restore_order():
    source = (MIGRATIONS_DIR / "0290_index_user_cover_choices.sql").read_text(encoding="utf-8")
    sql = _normalized_sql(source)

    assert sql.count("create index if not exists") == 3
    for name in (
        "local_albums_user_cover_path_idx", "local_albums_user_cover_source_idx",
        "local_album_additional_artworks_local_path_idx",
    ):
        assert f"create index if not exists {name} " in sql
        assert f"'{name}'," in sql, f"{name} is checked against its definition"
    assert sql.count("where metadata ->> 'cover_selection_origin' = 'user';") == 2
    assert "where source_kind = 'local';" in sql
    assert "indisvalid and indisready and indislive" in sql
    assert "raise exception" in sql
    # A plain pg_restore builds these before it grants schema use: the file says how to restore instead.
    assert "--section=pre-data" in source and "--section=data --section=post-data" in source
    for forbidden in ("concurrently", "create table", "alter table", "insert into", "update library", "delete from", "drop "):
        assert forbidden not in sql


def test_local_cover_inventory_root_index_migration_adds_exactly_two_checked_c_collated_indexes():
    source = (MIGRATIONS_DIR / "0292_index_local_cover_inventory_roots.sql").read_text(encoding="utf-8")
    sql = _normalized_sql(source)

    assert source.startswith("-- depends on: 0125_add_local_cover_inventory.sql")
    assert sql.count("create index") == 4, "two builds and the two definitions they are checked against"
    assert (
        "create index if not exists local_cover_inventories_root_path_c_idx "
        'on library.local_cover_inventories (library_id, (root_path collate "c"));'
    ) in sql
    assert (
        "create index if not exists local_cover_inventory_contexts_root_path_c_idx "
        'on library.local_cover_inventory_contexts (library_id, (root_path collate "c")) '
        "where root_path is not null;"
    ) in sql
    assert 'root_path collate "C"' in source, 'the "C" collation name is case-sensitive'
    assert "indisvalid and indisready and indislive" in sql
    assert "pg_get_indexdef(indexrelid)" in sql
    assert "raise exception" in sql
    for forbidden in (
        "concurrently", "create function", "create or replace", "using gin", "create table", "alter table",
        "grant ", "insert into", "update library", "delete from", "drop ",
    ):
        assert forbidden not in sql


def test_playback_last_played_migration_is_one_keyed_record_per_account_and_library():
    sql = (MIGRATIONS_DIR / "0202_create_playback_last_played.sql").read_text(encoding="utf-8")
    normalized = " ".join(sql.split()).lower()

    assert "create table if not exists app.playback_last_played" in normalized
    assert "primary key (account_id, library_id)" in normalized
    assert "references app.accounts(id) on delete cascade" in normalized
    assert "references library.libraries(id) on delete cascade" in normalized
    assert "check ((position_ms is null) = (duration_ms is null))" in normalized
    assert "grant select, insert, update, delete on app.playback_last_played to album_haven_app" in normalized
    # No token, holder or credential: only the song and the place it was last heard at.
    assert "token" not in normalized and "client_id" not in normalized


def test_gallery_projection_artist_lookup_migration_indexes_anchor_and_boundary_queries():
    sql = _normalized_sql(
        GALLERY_PROJECTION_ARTIST_LOOKUP_MIGRATION.read_text(encoding="utf-8")
    )

    assert (
        "on library.gallery_projection_occurrences "
        "(library_id, scope_key, (payload ->> 'artist_name'), ordinal)"
    ) in sql
    assert (
        "on library.gallery_projection_occurrences "
        "(library_id, scope_key, (payload ->> 'artist_id'), ordinal)"
    ) in sql


def test_locale_independent_search_prefilter_migration_adds_fixed_utf8_indexes():
    sql = _normalized_sql(
        LOCALE_INDEPENDENT_SEARCH_PREFILTER_MIGRATION.read_text(encoding="utf-8")
    )

    assert "create or replace function library.search_utf8_hex(value text)" in sql
    assert "immutable parallel safe strict" in sql
    assert "convert_to(value, 'utf8')" in sql
    assert "encode(" in sql
    assert "local_tracks_search_utf8_hex_trgm_idx" in sql
    assert "local_track_files_search_utf8_hex_trgm_idx" in sql
    assert "library.search_utf8_hex(lower(btrim(coalesce(title, ''))))" in sql
    assert "library.search_utf8_hex(lower(coalesce(private_path, '')))" in sql


def test_duplicate_identity_lookup_migration_adds_exact_unicode_index():
    sql = _normalized_sql(
        DUPLICATE_IDENTITY_LOOKUP_MIGRATION.read_text(encoding="utf-8")
    )

    assert "create or replace function library.duplicate_identity_text(value text)" in sql
    assert "current_setting('server_version_num')::integer >= 180000" in sql
    assert "normalize(casefold(value collate \"und-x-icu\"), nfc)" in sql
    assert "normalize(lower(value collate \"und-x-icu\"), nfc)" in sql
    assert "regexp_replace(" in sql
    assert "'[[:space:]]+', ' ', 'g'" in sql
    assert "create or replace function library.duplicate_identity_year(value text)" in sql
    assert "normalize(btrim(value), nfkc)" in sql
    assert (
        "revoke all on function library.duplicate_identity_text(text) from public"
        in sql
    )
    assert (
        "revoke all on function library.duplicate_identity_year(text) from public"
        in sql
    )
    for role in ("album_haven_app", "album_haven_migrator"):
        assert (
            f"grant execute on function library.duplicate_identity_text(text) to {role}"
            in sql
        )
        assert (
            f"grant execute on function library.duplicate_identity_year(text) to {role}"
            in sql
        )
    assert (
        "create index if not exists local_track_files_active_duplicate_identity_idx"
        in sql
    )
    assert "library.duplicate_identity_text(scan_file_album_artist)" in sql
    assert "library.duplicate_identity_text(scan_file_album)" in sql
    assert "library.duplicate_identity_year(scan_file_year)" in sql
    assert "where scan_cache_stale is false" in sql


def test_album_raw_artist_search_index_matches_search_preview_expression():
    sql = _normalized_sql(
        (MIGRATIONS_DIR / "0083_add_album_raw_artist_search_index.sql").read_text(
            encoding="utf-8"
        )
    )

    assert "create index concurrently" in sql
    assert "local_albums_normalized_raw_artists_trgm_idx" in sql
    assert "lower(btrim(coalesce(metadata ->> 'artists', '')))" in sql
    assert "gin_trgm_ops" in sql


def test_album_identity_lineage_migration_is_additive_scoped_and_trigger_owned():
    migration_path = MIGRATIONS_DIR / "0101_create_local_album_identity_transitions.sql"
    assert hashlib.sha256(migration_path.read_bytes()).hexdigest() == (
        "c08cc70188bd840a87502eda607c66d832373c054bbe232ac3ad70bb2fbb08e9"
    )
    sql = _normalized_sql(migration_path.read_text(encoding="utf-8"))

    assert "create table library.local_album_identity_transitions" in sql
    assert "predecessor_album_id bigint not null" in sql
    assert "successor_album_id bigint not null" in sql
    assert "predecessor_album_key text not null" in sql
    assert "successor_album_key text not null" in sql
    assert (
        "unique (library_id, predecessor_album_id, predecessor_album_key, "
        "successor_album_id, successor_album_key)"
    ) in sql
    assert "after update of album_id on library.local_tracks" in sql
    assert "after update of album_key on library.local_albums" in sql
    assert "old.library_id <> new.library_id" in sql
    assert "grant select on library.local_album_identity_transitions to album_haven_app" in sql


def test_unknown_album_identity_guard_only_rejects_the_synthetic_both_unknown_case():
    sql = _normalized_sql(
        (MIGRATIONS_DIR / "0102_narrow_synthetic_unknown_album_identity_guard.sql").read_text(
            encoding="utf-8"
        )
    )

    assert "create or replace function library.record_local_track_album_identity_transition()" in sql
    assert "create or replace function library.record_local_album_key_identity_transition()" in sql
    assert "lower(btrim(coalesce(successor_title, ''))) in" in sql
    assert "and lower(btrim(coalesce(successor_artist, ''))) in" in sql


def test_synthetic_unknown_cover_task_repair_requires_unique_exact_live_evidence():
    sql = _normalized_sql(
        (MIGRATIONS_DIR / "0103_repair_synthetic_unknown_cover_task_identities.sql").read_text(
            encoding="utf-8"
        )
    )

    assert "lower(btrim(artists.name)) = lower(btrim(tasks.source_artist))" in sql
    assert "lower(btrim(albums.title)) = lower(btrim(tasks.source_album))" in sql
    assert "having count(*) = 1" in sql
    assert "having count(distinct resolved_paths.private_path)" in sql
    assert "and count(distinct resolved_paths.current_album_id) = 1" in sql
    assert "having count(distinct mappings.target_album_id) > 1" in sql
    assert "delete from synthetic_unknown_cover_task_mappings as mappings" in sql
    assert "current_album.title" in sql and "current_artist.name" in sql
    assert "update library.local_tracks as tracks" in sql
    assert "update ops.cover_lookup_tasks as tasks" in sql
    assert "synthetic_unknown_identity_repair" in sql
    assert "417655" not in sql
    assert "751471" not in sql


def test_album_raw_artist_search_index_prerequisite_relocates_pg_trgm_without_rewriting_0083():
    migration_path = MIGRATIONS_DIR / "0083_add_album_raw_artist_search_index.sql"
    migration_source = migration_path.read_text(encoding="utf-8")
    migration_sql = _normalized_sql(migration_source)
    prerequisite_path = (
        REPO_ROOT / "scripts" / "postgres" / "prepare_0083_pg_trgm_schema.sql"
    )
    prerequisite_source = prerequisite_path.read_text(encoding="utf-8")
    prerequisite_sql = _normalized_sql(prerequisite_source)

    assert hashlib.sha256(migration_path.read_bytes()).hexdigest() == (
        "6531983a2ca6020cef9df58f968c855f160993fdd82582b81fed1b04af69c1f4"
    )
    assert "library.gin_trgm_ops" in migration_sql
    assert "album_haven_0083_pg_trgm_schema_v1" in prerequisite_source
    assert "create extension if not exists pg_trgm with schema library" in prerequisite_sql
    assert "from pg_catalog.pg_extension" in prerequisite_sql
    assert "alter extension pg_trgm set schema library" in prerequisite_sql
    assert "namespace.nspname = 'library'" in prerequisite_sql
    assert "operator_class.opcname = 'gin_trgm_ops'" in prerequisite_sql


def test_pg_trgm_prerequisite_creates_library_schema_for_fresh_database():
    source = (
        REPO_ROOT / "scripts" / "postgres" / "prepare_0083_pg_trgm_schema.sql"
    ).read_text(encoding="utf-8")
    normalized = _normalized_sql(source)

    assert "create schema if not exists library authorization %I" in source
    assert "where database.datname = current_database()" in normalized


def test_gallery_projection_featured_role_migration_extends_field_allowlist():
    assert GALLERY_PROJECTION_FEATURED_ROLE_MIGRATION.is_file()
    sql = _normalized_sql(
        GALLERY_PROJECTION_FEATURED_ROLE_MIGRATION.read_text(encoding="utf-8")
    )

    assert (
        "create or replace function library.replace_gallery_projection(" in sql
    )
    assert "security definer set search_path = pg_catalog" in sql
    occurrence_fields = re.search(
        r"jsonb_object_keys\(item\) field where field not in \(([^)]*)\)",
        sql,
    )
    assert occurrence_fields is not None
    assert "'featured_kind'" in occurrence_fields.group(1)


def test_gallery_projection_publication_stages_rows_before_locking_source_state():
    assert NONBLOCKING_GALLERY_PUBLICATION_MIGRATION.is_file()
    sql = _normalized_sql(
        NONBLOCKING_GALLERY_PUBLICATION_MIGRATION.read_text(encoding="utf-8")
    )

    stage_position = sql.index("insert into library.gallery_projection_occurrences")
    state_lock_position = sql.index(
        "from library.gallery_projection_state where library_id = target_library_id for update"
    )
    assert stage_position < state_lock_position
    assert "pg_advisory_xact_lock" not in sql
    assert "target_scope_key, content_revision" in sql
    assert "revision = excluded.revision" in sql
    assert "drop index if exists library.gallery_projection_occurrences_artist_name_ordinal_idx" in sql
    assert "drop index if exists library.gallery_projection_occurrences_artist_id_ordinal_idx" in sql
    assert (
        "(library_id, scope_key, revision, (payload ->> 'artist_name'), ordinal)"
    ) in sql
    assert (
        "(library_id, scope_key, revision, (payload ->> 'artist_id'), ordinal)"
    ) in sql


def test_root_preview_artist_order_migration_matches_startup_query():
    sql = _normalized_sql(
        ROOT_PREVIEW_ARTIST_ORDER_MIGRATION.read_text(encoding="utf-8")
    )

    assert "create index if not exists local_artists_library_root_preview_order_idx" in sql
    assert "on library.local_artists (" in sql
    assert "library_id," in sql
    assert "lower(coalesce(nullif(sort_name, ''), name))," in sql
    assert "coalesce(nullif(sort_name, ''), name)," in sql
    assert "lower(name)," in sql
    assert "name" in sql
    assert "include (id)" in sql


def test_generated_preview_storage_migration_is_durable_and_least_privileged():
    sql = _normalized_sql(
        GENERATED_PREVIEW_STORAGE_MIGRATION.read_text(encoding="utf-8")
    )

    for table in (
        "app.generated_preview_storage",
        "app.generated_preview_inventory",
        "app.generated_preview_relocation_items",
    ):
        assert _qualified_table_pattern(table).search(sql)
    assert "storage_key smallint primary key" in sql
    assert "check (storage_key = 1)" in sql
    assert "revision bigint not null default 0" in sql
    assert "managed_relative_path text not null unique" in sql
    assert "expected_sha256 text not null" in sql
    assert "foreign key (operation_id)" not in sql
    assert "unique (operation_id, inventory_id)" in sql
    assert "grant select, insert, update, delete on table" in sql
    assert "to album_haven_app" in sql
    assert "album_haven_readonly" not in sql
    assert "c:\\users\\rendref" not in sql


def test_generated_preview_inventory_path_repair_accepts_canonical_extensions():
    assert GENERATED_PREVIEW_STORAGE_CONSTRAINT_REPAIR_MIGRATION.is_file()
    sql = _normalized_sql(
        GENERATED_PREVIEW_STORAGE_CONSTRAINT_REPAIR_MIGRATION.read_text(
            encoding="utf-8"
        )
    )

    assert "drop constraint if exists generated_preview_inventory_relative_path_check" in sql
    assert r"managed_relative_path ~ '^v1/cover_variants/[0-9a-f]{2}/[0-9a-f]+\.[a-z0-9]+$'" in sql


def test_album_raw_artist_search_index_verifier_checks_the_complete_definition():
    sql = _normalized_sql(
        (
            REPO_ROOT
            / "scripts"
            / "postgres"
            / "verify_0083_album_raw_artist_index.sql"
        ).read_text(encoding="utf-8")
    )

    assert "index_namespace.nspname = 'library'" in sql
    assert "index_relation.relname = 'local_albums_normalized_raw_artists_trgm_idx'" in sql
    assert "index_state.table_schema = 'library'" in sql
    assert "index_state.table_name = 'local_albums'" in sql
    assert "index_state.access_method_name = 'gin'" in sql
    assert "not index_state.indisunique" in sql
    assert "not index_state.indisprimary" in sql
    assert "index_state.indisvalid" in sql
    assert "index_state.indisready" in sql
    assert "index_state.indnatts = 1" in sql
    assert "index_state.indnkeyatts = 1" in sql
    assert "index_state.indkey::text = '0'" in sql
    assert "index_state.indpred is null" in sql
    assert "index_state.operator_schema = 'library'" in sql
    assert "index_state.operator_class_name = 'gin_trgm_ops'" in sql
    assert "lower(btrim(coalesce(metadata->>''artists'','''')))" in sql
    assert "then 'ready'" in sql
    assert "then 'missing'" in sql
    assert "else 'mismatched'" in sql


def test_artist_search_projection_migration_is_keyed_and_runtime_read_only():
    sql = _normalized_sql(
        ARTIST_SEARCH_PROJECTION_MIGRATION.read_text(encoding="utf-8")
    )

    assert "create table if not exists library.local_artist_search_projection" in sql
    assert "primary key (library_id, normalized_artist_key)" in sql
    assert (
        "create index if not exists local_artist_search_projection_canonical_scope_idx "
        "on library.local_artist_search_projection ( "
        "library_id, canonical_artist_name, normalized_artist_key )"
    ) in sql
    assert "canonical_artist_name text not null" in sql
    assert "builder_version text not null" in sql
    assert "source_fingerprint text not null" in sql
    assert (
        "revoke insert, update, delete on table library.local_artist_search_projection "
        "from album_haven_app"
    ) in sql
    assert (
        "grant select on table library.local_artist_search_projection to album_haven_app"
    ) in sql
    assert "security definer" in sql
    assert "set search_path = pg_catalog" in sql
    assert "revoke all on function library.replace_local_artist_search_projection" in sql
    assert "grant execute on function library.replace_local_artist_search_projection" in sql
    assert "pg_column_size(projection_rows)" in sql
    assert "octet_length(rows.normalized_artist_key)" in sql
    assert "octet_length(rows.canonical_artist_name)" in sql
    assert "projection_source_fingerprint !~ '^[0-9a-f]{64}$'" in sql
    assert "'nan'::double precision" in sql
    assert "'infinity'::double precision" in sql


def test_targeted_artist_search_patch_migration_is_bounded_and_runtime_safe():
    sql = _normalized_sql(
        TARGETED_ARTIST_SEARCH_PATCH_MIGRATION.read_text(encoding="utf-8")
    )

    assert "create or replace function library.patch_local_artist_search_projection" in sql
    assert "security definer" in sql
    assert "set search_path = pg_catalog" in sql
    assert "cardinality(affected_normalized_keys) > 256" in sql
    assert "jsonb_array_length(projection_rows) > 256" in sql
    assert "pg_column_size(projection_rows) > 1048576" in sql
    assert "normalized_artist_key = any(affected_normalized_keys)" in sql
    assert "on conflict (library_id, normalized_artist_key) do update" in sql
    assert "revoke all on function library.patch_local_artist_search_projection" in sql
    assert "grant execute on function library.patch_local_artist_search_projection" in sql
    assert "grant insert" not in sql
    assert "grant update" not in sql
    assert "grant delete" not in sql
    assert "drop table" not in sql
    assert "drop function library.replace_local_artist_search_projection" not in sql


def test_docked_compact_player_regular_style_migration_is_additive_and_default_off():
    sql = _normalized_sql(
        (MIGRATIONS_DIR / "0079_docked_compact_player_regular_style.sql").read_text(
            encoding="utf-8"
        )
    )

    assert "add column docked_compact_player_regular_style boolean not null default false" in sql


def test_readonly_account_privilege_migration_is_upgrade_safe_and_identity_private():
    sql = _normalized_sql(
        READONLY_ACCOUNT_PRIVILEGES_MIGRATION.read_text(encoding="utf-8")
    )

    assert "revoke all on table app.accounts from album_haven_readonly" in sql
    assert "grant select (" in sql
    grant_columns = sql.split("grant select (", 1)[1].split(") on app.accounts", 1)[0]
    for private_column in (
        "username_display",
        "username_normalized",
        "contact_email",
        "contact_email_normalized",
        "metadata",
    ):
        assert private_column not in grant_columns


def test_album_details_appearance_migration_has_closed_defaults():
    sql = _normalized_sql(ALBUM_DETAILS_APPEARANCE_MIGRATION.read_text(encoding="utf-8"))

    assert "album_details_layout text not null default 'classic_bar'" in sql
    assert "album_playing_row_animation text not null default 'enabled'" in sql
    assert "album_details_layout in ('classic_bar', 'stacked_bar', 'editorial_canvas')" in sql
    assert "album_playing_row_animation in ('enabled', 'disabled')" in sql


def test_alert_appearance_migration_has_closed_curated_family_default():
    sql = _normalized_sql(ALERT_APPEARANCE_MIGRATION.read_text(encoding="utf-8"))

    assert "alert_family text not null default 'ember'" in sql
    assert "alert_family in ('ember', 'signal', 'quiet')" in sql


def test_player_aware_outline_migration_replaces_legacy_interaction_keys_with_closed_shape():
    assert PLAYER_AWARE_OUTLINE_MIGRATION.exists()
    sql = _normalized_sql(
        PLAYER_AWARE_OUTLINE_MIGRATION.read_text(encoding="utf-8")
    )

    assert "drop constraint if exists user_appearance_aggregate_shape" in sql
    assert (
        "coalesce(interaction_overrides->>'focus', "
        "interaction_overrides->>'button_hover_border')"
    ) in sql
    update_sql = sql[
        sql.index("update app.user_appearance_preferences"):
        sql.index("alter table app.user_appearance_preferences alter column")
    ]
    assert (
        "where interaction_overrides ? 'focus' "
        "or interaction_overrides ? 'button_hover_border'"
    ) in update_sql
    for value in ("automatic", "theme", "player", "custom", "item_outline"):
        assert value in sql
    for retained_key in (
        "item_hover",
        "item_selected",
        "button_hover_background",
        "button_pressed",
    ):
        assert retained_key in sql

    default_match = re.search(
        r"alter column interaction_overrides set default\s+'(?P<default>\{.*?\})'::jsonb",
        sql,
    )
    assert default_match is not None
    default_sql = default_match.group("default")
    assert "item_outline" in default_sql
    assert "button_hover_border" not in default_sql
    assert '"focus"' not in default_sql

    constraint_sql = sql[sql.index("add constraint user_appearance_aggregate_shape"):]
    assert "array['source', 'color']" in constraint_sql
    assert "button_hover_border" not in constraint_sql
    assert "'focus'" not in constraint_sql


def test_player_aware_outline_migration_validates_every_nested_appearance_value():
    sql = _normalized_sql(
        PLAYER_AWARE_OUTLINE_MIGRATION.read_text(encoding="utf-8")
    )

    assert "app.is_valid_player_appearance_style" in sql
    assert "app.is_valid_player_style_history" in sql
    assert "select coalesce(" in sql
    assert "jsonb_typeof(candidate) is distinct from 'object'" in sql
    assert "jsonb_typeof(candidate) is distinct from 'array'" in sql
    assert (
        "candidate->'surface'->>'mode' in "
        "('gradient', 'layered_gradient', 'solid')) is not true"
    ) in sql
    assert "jsonb_typeof(selection_accent->'enabled') = 'boolean'" in sql
    assert "selection_accent->>'color' ~ '^#[0-9a-f]{6}$') is true" in sql
    for field in (
        "item_hover",
        "item_selected",
        "button_hover_background",
        "button_pressed",
    ):
        assert f"interaction_overrides->'{field}'" in sql


@pytest.mark.parametrize("migration_path", [
    MISSING_ALBUM_REMOVAL_FUNCTION_MIGRATION,
    MISSING_ALBUM_REMOVAL_SNAPSHOT_MIGRATION,
    MISSING_ALBUM_RELATION_PRESERVATION_MIGRATION,
])
def test_missing_album_removal_uses_a_bounded_security_definer_capability(migration_path):
    assert migration_path.exists()
    sql = _normalized_sql(
        migration_path.read_text(encoding="utf-8")
    )

    assert "create or replace function library.confirm_missing_album_removal(target_album_key text)" in sql
    assert "security definer" in sql
    assert "set search_path = pg_catalog" in sql
    assert "app.bootstrap_owners.owner_key = 'local-bootstrap-owner'" in sql
    assert "library.local_albums.library_id = bootstrap_context.library_id" in sql
    assert "left join library.library_roots" in sql
    assert "library.library_roots.root_path" in sql
    assert "library.local_track_files.scan_cache_stale is false" in sql
    assert "delete from library.local_track_files" in sql
    assert "delete from library.local_tracks" in sql
    assert "delete from library.local_albums" in sql
    assert "revoke all on function library.confirm_missing_album_removal(text) from public" in sql
    assert "grant execute on function library.confirm_missing_album_removal(text) to album_haven_app" in sql
    assert "grant delete" not in sql
    assert "album_haven_readonly" not in sql
    assert "grant all" not in sql
    assert "on all tables" not in sql


@pytest.mark.parametrize("migration_path", [
    MISSING_ALBUM_REMOVAL_FUNCTION_MIGRATION,
    MISSING_ALBUM_REMOVAL_SNAPSHOT_MIGRATION,
])
def test_missing_album_removal_fails_closed_for_watcher_health_and_stales_relations(migration_path):
    assert migration_path.exists()
    sql = _normalized_sql(
        migration_path.read_text(encoding="utf-8")
    )

    assert "library_watch_health" in sql
    assert "root_id" in sql
    assert "'{scan_cache,relation_projection,status}'" in sql
    assert "to_jsonb('stale'::text)" in sql


def test_missing_album_removal_preserves_projection_built_from_active_files():
    assert MISSING_ALBUM_RELATION_PRESERVATION_MIGRATION.exists()
    sql = _normalized_sql(
        MISSING_ALBUM_RELATION_PRESERVATION_MIGRATION.read_text(encoding="utf-8")
    )

    assert "library.local_track_files.scan_cache_stale is false" in sql
    assert "delete from library.local_track_files" in sql
    assert "'{scan_cache,relation_projection,status}'" not in sql
    assert "to_jsonb('stale'::text)" not in sql
    assert "'{inventory_mutation_revision}'" in sql


def test_relation_preserving_missing_album_removal_keeps_lock_and_watcher_health_guards():
    sql = _normalized_sql(
        MISSING_ALBUM_RELATION_PRESERVATION_MIGRATION.read_text(encoding="utf-8")
    )
    assert "library_watch_health" in sql
    assert "root_id" in sql
    assert "album_state.unhealthy_root_count = 0" in sql
    assert "'{scan_cache,relation_projection,status}'" not in sql
    assert "to_jsonb('stale'::text)" not in sql


@pytest.mark.parametrize("migration_path", [
    MISSING_ALBUM_REMOVAL_SNAPSHOT_MIGRATION,
    MISSING_ALBUM_RELATION_PRESERVATION_MIGRATION,
])
def test_missing_album_removal_takes_a_fresh_snapshot_after_publication_lock(migration_path):
    assert migration_path.exists()
    sql = _normalized_sql(migration_path.read_text(encoding="utf-8"))
    assert "language sql volatile security definer" in sql
    body = sql.split("as $function$", 1)[1].split("$function$", 1)[0].strip()
    lock_statement, inventory_statement = body.split(";", 1)
    assert lock_statement == (
        "select pg_catalog.pg_advisory_xact_lock( "
        "pg_catalog.hashtext('album-haven:local-inventory-publication') )"
    )
    assert inventory_statement.strip().startswith("with bootstrap_context as (")
    assert "inventory_lock" not in inventory_statement


def test_aggregate_appearance_migration_adds_revisioned_bounded_workspace_state():
    assert AGGREGATE_APPEARANCE_MIGRATION.exists()
    sql = _normalized_sql(
        AGGREGATE_APPEARANCE_MIGRATION.read_text(encoding="utf-8")
    )

    for column in (
        "revision bigint not null default 0",
        "interaction_overrides jsonb",
        "selection_accent jsonb",
        "player_style_override jsonb",
        "player_recent_sets jsonb",
    ):
        assert column in sql
    assert "revision >= 0" in sql
    assert "jsonb_typeof(interaction_overrides) = 'object'" in sql
    assert "jsonb_typeof(selection_accent) = 'object'" in sql
    assert "selection_accent jsonb not null default '{\"enabled\":true,\"color\":\"#34ca78\"}'::jsonb" in sql
    assert "jsonb_object_length" not in sql
    assert "jsonb_typeof(player_style_override) = 'object'" in sql
    assert "jsonb_typeof(player_recent_sets) = 'array'" in sql
    assert "jsonb_array_length(player_recent_sets) <= 5" in sql
    assert "merge_player_recent_sets" in sql
    for closed_key in (
        "item_hover", "item_selected", "button_hover_background",
        "button_hover_border", "button_pressed", "focus",
        "surface", "controls", "waveform", "handles",
    ):
        assert closed_key in sql


def test_aggregate_appearance_migration_moves_legacy_accent_and_seeds_one_complete_player_set():
    assert AGGREGATE_APPEARANCE_MIGRATION.exists()
    sql = _normalized_sql(
        AGGREGATE_APPEARANCE_MIGRATION.read_text(encoding="utf-8")
    )

    assert "appearance_selection_accent_v1" in sql
    assert "app.accounts" in sql
    assert "player_background_color" in sql
    assert "player_waveform_fill_color" in sql
    assert "player_waveform_edge_color" in sql
    assert "player_recent_sets" in sql
    assert "jsonb_build_object" in sql


def test_non_album_candidate_migration_indexes_active_exact_album_markers():
    assert NON_ALBUM_CANDIDATE_INDEX_MIGRATION.exists()
    sql = _normalized_sql(
        NON_ALBUM_CANDIDATE_INDEX_MIGRATION.read_text(encoding="utf-8")
    )

    assert (
        "create index if not exists local_track_files_active_non_album_candidate_idx "
        "on library.local_track_files (track_id)"
    ) in sql
    assert "where scan_cache_stale is false" in sql
    assert "lower(btrim(coalesce(scan_file_album, '')))" in sql
    assert re.search(
        r"in\s*\(\s*'',\s*'unknown',\s*'unknown artist',\s*"
        r"'unknown album',\s*'none',\s*'null'\s*\)",
        sql,
    )
    assert " ~ " in sql


def test_distinct_cover_improvement_alerts_migration_adds_candidate_identity():
    assert DISTINCT_COVER_IMPROVEMENT_ALERTS_MIGRATION.exists()
    sql = _normalized_sql(
        DISTINCT_COVER_IMPROVEMENT_ALERTS_MIGRATION.read_text(encoding="utf-8")
    )
    assert "add column if not exists automatic_improvement_candidate_id text" in sql


def test_local_album_cover_candidate_snapshots_migration_file_exists():
    assert LOCAL_ALBUM_COVER_CANDIDATE_SNAPSHOTS_MIGRATION.exists(), (
        "missing local album cover candidate snapshots migration: "
        "migrations/postgres/0041_create_local_album_cover_candidate_snapshots.sql"
    )


def test_local_album_cover_candidate_snapshots_migration_creates_album_scoped_table(
    local_album_cover_candidate_snapshots_sql,
):
    sql = _normalized_sql(local_album_cover_candidate_snapshots_sql)

    assert _qualified_table_pattern(
        "library.local_album_cover_candidate_snapshots"
    ).search(local_album_cover_candidate_snapshots_sql)
    required_fragments = {
        "album_id bigint primary key references library.local_albums(id) on delete cascade",
        "search_generation uuid not null",
        "search_kind text not null",
        "status text not null",
        "revision bigint not null",
        "candidates jsonb not null",
        "best_candidate_id text",
        "automatic_improvement_revision bigint not null",
        "seen_automatic_improvement_revision bigint not null",
        "started_at timestamptz not null",
        "updated_at timestamptz not null",
        "finished_at timestamptz",
    }

    assert sorted(fragment for fragment in required_fragments if fragment not in sql) == []


def test_local_album_cover_candidate_snapshots_migration_enforces_payload_contract(
    local_album_cover_candidate_snapshots_sql,
):
    sql = _normalized_sql(local_album_cover_candidate_snapshots_sql)
    search_kind_check = re.search(r"search_kind\s+in\s*\(([^)]*)\)", sql)
    status_check = re.search(r"status\s+in\s*\(([^)]*)\)", sql)

    assert search_kind_check is not None
    assert set(re.findall(r"'([^']+)'", search_kind_check.group(1))) == {
        "automatic",
        "manual",
    }
    assert status_check is not None
    assert set(re.findall(r"'([^']+)'", status_check.group(1))) == {
        "running",
        "completed",
        "failed",
    }
    assert "revision >= 0" in sql
    assert "automatic_improvement_revision >= 0" in sql
    assert "seen_automatic_improvement_revision >= 0" in sql
    assert "jsonb_typeof(candidates) = 'array'" in sql


def test_local_album_cover_candidate_snapshots_migration_uses_primary_key_for_album_lookup(
    local_album_cover_candidate_snapshots_sql,
):
    assert not _qualified_index_pattern(
        "library.local_album_cover_candidate_snapshots", ("album_id",)
    ).search(local_album_cover_candidate_snapshots_sql)


def test_local_album_cover_candidate_snapshots_migration_grants_bounded_writes(
    local_album_cover_candidate_snapshots_sql,
):
    sql = _normalized_sql(local_album_cover_candidate_snapshots_sql)
    table = "library.local_album_cover_candidate_snapshots"

    assert "rolname = 'album_haven_app'" in sql
    assert "rolname = 'album_haven_migrator'" in sql
    assert f"grant select, insert, update on table {table} to album_haven_app" in sql
    assert (
        f"grant select, insert, update on table {table} to album_haven_migrator"
        in sql
    )
    assert "grant delete" not in sql
    assert "grant all" not in sql


def test_local_album_cover_candidate_snapshots_migration_backfills_legacy_cover_ownership(
    local_album_cover_candidate_snapshots_sql,
):
    sql = _normalized_sql(local_album_cover_candidate_snapshots_sql)

    assert "update library.local_albums" in sql
    assert "jsonb_set" in sql
    assert "'{cover_selection_origin}'" in sql
    assert "'\"user\"'::jsonb" in sql
    assert "nullif(btrim(cover_path), '') is not null" in sql
    assert "nullif(btrim(metadata ->> 'remote_cover_url'), '') is not null" in sql
    assert "metadata ->> 'cover_selection_origin' is null" in sql
    origin_check = re.search(
        r"metadata\s*->>\s*'cover_selection_origin'\s+not\s+in\s*\(([^)]*)\)",
        sql,
    )
    assert origin_check is not None
    assert set(re.findall(r"'([^']+)'", origin_check.group(1))) == {
        "user",
        "automatic",
    }


def test_section14_album_identity_repair_migration_file_exists():
    assert SECTION14_ALBUM_IDENTITY_REPAIR_MIGRATION.exists(), (
        "missing Section 14 album identity data repair migration: "
        "migrations/postgres/0033_repair_section14_album_identity_corruption.sql"
    )


def test_semantic_local_album_reconciliation_migration_file_exists():
    assert SEMANTIC_LOCAL_ALBUM_RECONCILIATION_MIGRATION.exists(), (
        "missing semantic local-album startup repair migration: "
        "migrations/postgres/0034_reconcile_semantic_local_albums.sql"
    )


def test_semantic_local_album_identity_enforcement_follows_cleanup_migration():
    assert SEMANTIC_LOCAL_ALBUM_IDENTITY_ENFORCEMENT_MIGRATION.exists()
    assert (
        SEMANTIC_LOCAL_ALBUM_RECONCILIATION_MIGRATION.name
        < SEMANTIC_LOCAL_ALBUM_IDENTITY_ENFORCEMENT_MIGRATION.name
    )


def test_semantic_local_album_identity_enforcement_uses_row_local_unique_index_and_triggers(
    semantic_local_album_identity_enforcement_sql,
):
    sql = _normalized_sql(semantic_local_album_identity_enforcement_sql)

    assert (
        "add column if not exists semantic_identity_discriminator "
        "text not null default ''"
    ) in sql
    assert (
        "create unique index if not exists "
        "local_albums_semantic_identity_key on library.local_albums"
    ) in sql
    assert "nulls not distinct" in sql
    assert "where artist_id is not null and nullif(btrim(title), '') is not null" in sql
    assert "deferrable initially deferred" not in sql
    assert (
        "create or replace function library.acquire_inventory_publication_lock()"
    ) in sql
    assert (
        "pg_advisory_xact_lock( "
        "hashtext('album-haven:local-inventory-publication')"
    ) in sql
    assert (
        "create trigger separate_releases_inventory_publication_lock "
        "before insert or delete or update on library.separate_releases "
        "for each statement"
    ) in sql
    assert (
        "create trigger local_artists_inventory_publication_lock "
        "before update on library.local_artists for each statement"
    ) in sql
    assert (
        "create or replace function "
        "library.enforce_semantic_local_album_identity()"
    ) not in sql
    assert (
        "execute function library.enforce_semantic_local_album_identity()"
    ) not in sql
    assert (
        "before insert or update of library_id, artist_id, album_key, title, "
        "release_year, metadata, semantic_identity_discriminator "
        "on library.local_albums"
    ) in sql
    assert (
        "after insert or delete or update of library_id, release_key "
        "on library.separate_releases"
    ) in sql
    assert "after update of library_id, name on library.local_artists" in sql
    assert "old.library_id is distinct from new.library_id" in sql
    assert "errcode = '23514'" in sql
    assert "constraint = 'local_artists_library_id_immutable'" in sql
    assert "semantic_identity_discriminator = albums.album_key" in sql
    assert "semantic_identity_discriminator = ''" in sql
    assert "nullif(btrim(albums.metadata ->> 'album_artist'), '')" in sql


def test_semantic_album_cleanup_uses_trimmed_album_artist_fallback(
    semantic_local_album_reconciliation_sql,
    semantic_local_album_identity_enforcement_sql,
):
    cleanup_sql = _normalized_sql(semantic_local_album_reconciliation_sql)
    enforcement_sql = _normalized_sql(
        semantic_local_album_identity_enforcement_sql
    )

    expected = "nullif( btrim( library.local_albums.metadata ->> 'album_artist' ), '' )"
    assert expected in cleanup_sql
    assert "nullif(btrim(albums.metadata ->> 'album_artist'), '')" in enforcement_sql


def test_semantic_local_album_reconciliation_migration_repairs_full_dependency_graph(
    semantic_local_album_reconciliation_sql,
):
    sql = _normalized_sql(semantic_local_album_reconciliation_sql)

    assert "min(library.local_albums.id)" in sql
    assert "library.local_albums.library_id" in sql
    assert "library.local_albums.artist_id" in sql
    assert "lower(btrim(library.local_albums.title))" in sql
    assert "library.local_albums.release_year" in sql
    assert "library.local_albums.metadata ->> 'edition'" in sql
    assert "library.separate_releases" in sql
    assert "library.local_albums.artist_id is not null" in sql
    assert "bootstrap_context" not in sql
    assert "local-bootstrap-owner" not in sql
    assert "update library.local_tracks" in sql
    assert "insert into library.local_album_featured_artists" in sql
    assert "update library.local_mbid_assertions" in sql
    assert "insert into app.album_ratings" in sql
    assert "insert into library.ignored_versions" in sql
    assert "on conflict (library_id, version_key) do update" in sql
    assert "delete from library.ignored_versions" in sql
    assert "insert into library.manual_versions" in sql
    assert "where mapped_version.child_key <> mapped_version.parent_key" in sql
    assert "on conflict (library_id, child_key) do update" in sql
    assert "delete from library.manual_versions" in sql
    assert "update ops.cover_lookup_tasks" in sql
    assert "update library.local_albums" in sql
    assert "cover_path" in sql
    assert "metadata" in sql
    assert "delete from library.local_albums" in sql


def test_semantic_local_album_reconciliation_migration_preserves_best_evidence_as_one_row(
    semantic_local_album_reconciliation_sql,
):
    sql = _normalized_sql(semantic_local_album_reconciliation_sql)

    ranking_fragments = [
        "(library.local_albums.mbid is not null) desc",
        "library.local_albums.mbid_assertion_state <> 'unreviewed' ) desc",
        "library.local_albums.evidence_confidence desc nulls last",
        (
            "semantic_album_members.album_id = "
            "semantic_album_members.canonical_album_id ) desc"
        ),
        "(library.local_albums.evidence_source is not null) desc",
        "semantic_album_members.album_id",
    ]
    ranking_positions = []
    search_from = sql.index(ranking_fragments[0])
    for fragment in ranking_fragments:
        position = sql.index(fragment, search_from)
        ranking_positions.append(position)
        search_from = position + len(fragment)
    assert ranking_positions == sorted(ranking_positions)
    assert (
        "join library.local_albums as best_evidence_album "
        "on best_evidence_album.id = "
        "merged_album_projection.best_evidence_album_id"
    ) in sql
    for evidence_field in (
        "mbid",
        "mbid_assertion_state",
        "evidence_source",
        "evidence_confidence",
        "mbid_assertion_migration_run_id",
        "mbid_assertion_scan_run_ref",
    ):
        assert f"{evidence_field} = best_evidence_album.{evidence_field}" in sql


def test_semantic_local_album_reconciliation_migration_prefers_meaningful_metadata_per_key(
    semantic_local_album_reconciliation_sql,
):
    sql = _normalized_sql(semantic_local_album_reconciliation_sql)

    meaningful_value_fragments = [
        "metadata_entry.value = 'null'::jsonb then false",
        "jsonb_typeof(metadata_entry.value) = 'string'",
        "nullif( btrim(metadata_entry.value #>> '{}'), '' ) is not null",
        "jsonb_typeof(metadata_entry.value) = 'array'",
        "metadata_entry.value <> '[]'::jsonb",
        "jsonb_typeof(metadata_entry.value) = 'object'",
        "metadata_entry.value <> '{}'::jsonb",
    ]
    assert all(fragment in sql for fragment in meaningful_value_fragments)
    assert (
        "( metadata_candidates.album_id = "
        "metadata_candidates.canonical_album_id and "
        "metadata_value_is_meaningful ) desc"
    ) in sql
    assert "metadata_value_is_meaningful desc" in sql


def test_section14_legacy_album_merge_is_restricted_to_exact_year_key_twins(
    section14_album_identity_repair_sql,
):
    sql = _normalized_sql(section14_album_identity_repair_sql)

    assert "year_album.artist_id is not distinct from base_album.artist_id" in sql
    assert "lower(btrim(year_album.title)) = lower(btrim(base_album.title))" in sql
    assert (
        "year_album.release_year is not distinct from base_album.release_year"
    ) in sql
    assert (
        "year_album.album_key = ( base_album.album_key || '::year::' "
        "|| base_album.release_year::text )"
    ) in sql
    assert sql.count("metadata ->> 'edition'") >= 3
    assert "base_album.album_key not like '%::year::%'" in sql
    assert ") = 2" in sql


def test_section14_empty_id3_repair_requires_one_track_artist_and_destination(
    section14_album_identity_repair_sql,
):
    sql = _normalized_sql(section14_album_identity_repair_sql)

    assert "btrim(bad_artist.name) = '['''']'" in sql
    assert "btrim(bad_artist.artist_key) = '['''']'" in sql
    assert "candidate.track_artist_count = 1" in sql
    assert (
        "destination.release_year is not distinct from bad_album.release_year"
    ) in sql
    assert "where unambiguous_candidates.destination_count = 1" in sql
    assert "where destination_claim_count = 1" in sql
    assert "raise warning" in sql
    assert "ambiguous literal empty-id3 album artist row(s) untouched" in sql


def test_section14_repair_preserves_relations_and_file_projection(
    section14_album_identity_repair_sql,
):
    sql = _normalized_sql(section14_album_identity_repair_sql)

    assert "insert into app.album_ratings" in sql
    assert "on conflict (account_id, library_id, album_key) do update" in sql
    assert "'preserved_merged_rating'" in sql
    assert "insert into library.local_album_featured_artists" in sql
    assert (
        "on conflict (library_id, album_id, artist_id, featured_kind) do update"
    ) in sql
    assert "update library.local_mbid_assertions as assertion" in sql
    assert "update library.local_artist_mbid_assertions as assertion" in sql
    assert "update library.local_track_files as track_file" in sql
    assert "'{scan_cache,file_entry,album_artist}'" in sql
    assert "set scan_file_album_artist" not in sql
    assert "delete from library.local_artist_family_links as family_link" in sql
    assert "family_link.artist_id = repaired.malformed_artist_id" in sql
    assert "family_link.related_artist_id = repaired.malformed_artist_id" in sql
    projection_sql = _normalized_sql(
        PROBLEMATIC_FILE_GENERATED_PROJECTION_MIGRATION.read_text(encoding="utf-8")
    )
    assert (
        "add column if not exists scan_file_album_artist text "
        "generated always as ( case when "
        "jsonb_typeof(metadata #> '{scan_cache,file_entry}') = 'object' "
        "then metadata #>> '{scan_cache,file_entry,album_artist}' end ) stored"
    ) in projection_sql
    assert "update library.local_tracks as track set album_id" in sql


def test_section14_repair_is_rerunnable_and_deletes_only_unreferenced_bad_artist(
    section14_album_identity_repair_sql,
):
    sql = _normalized_sql(section14_album_identity_repair_sql)

    assert "drop table if exists pg_temp.section14_album_merges" in sql
    assert "on conflict (redundant_album_id) do nothing" in sql
    assert "delete from library.local_albums as redundant" in sql
    assert "delete from library.local_artists as bad_artist" in sql
    for relation in (
        "library.local_albums",
        "library.local_tracks",
        "library.local_album_featured_artists",
        "library.local_artist_family_links",
        "library.local_artist_mbid_assertions",
        "library.local_mbid_assertions",
    ):
        assert f"select 1 from {relation}" in sql


def test_problematic_active_track_index_migration_supports_duplicate_candidate_scan():
    assert PROBLEMATIC_ACTIVE_TRACK_INDEX_MIGRATION.exists()
    sql = _normalized_sql(
        PROBLEMATIC_ACTIVE_TRACK_INDEX_MIGRATION.read_text(encoding="utf-8")
    )

    assert (
        "create index if not exists local_track_files_active_track_id_idx "
        "on library.local_track_files (track_id) where scan_cache_stale is false"
    ) in sql


def test_problematic_active_projection_index_covers_compact_candidate_scan():
    assert PROBLEMATIC_ACTIVE_PROJECTION_INDEX_MIGRATION.exists()
    sql = _normalized_sql(
        PROBLEMATIC_ACTIVE_PROJECTION_INDEX_MIGRATION.read_text(encoding="utf-8")
    )

    assert (
        "drop index if exists library.local_track_files_active_track_id_idx"
    ) in sql
    assert (
        "create index local_track_files_active_track_id_idx "
        "on library.local_track_files (track_id) include ("
    ) in sql
    for column_name in (
        "private_path",
        "scan_file_entry_is_object",
        "scan_file_album",
        "scan_file_album_artist",
        "scan_file_artist",
        "scan_file_title",
        "scan_file_year",
        "scan_file_track_number",
        "scan_file_text_mojibake_candidate",
        "scan_file_metadata_problem_candidate",
    ):
        assert column_name in sql
    assert "where scan_cache_stale is false" in sql
    assert "metadata" not in sql.replace(
        "scan_file_metadata_problem_candidate",
        "",
    )


def test_problematic_candidate_index_avoids_unneeded_path_and_title_columns():
    assert PROBLEMATIC_CANDIDATE_INDEX_MIGRATION.exists()
    sql = _normalized_sql(
        PROBLEMATIC_CANDIDATE_INDEX_MIGRATION.read_text(encoding="utf-8")
    )

    assert (
        "create index if not exists local_track_files_problem_candidate_idx "
        "on library.local_track_files (track_id) include ("
    ) in sql
    for column_name in (
        "scan_file_entry_is_object",
        "scan_file_album",
        "scan_file_album_artist",
        "scan_file_year",
        "scan_file_text_mojibake_candidate",
        "scan_file_metadata_problem_candidate",
    ):
        assert column_name in sql
    assert "where scan_cache_stale is false" in sql
    for excluded_column in (
        "private_path",
        "scan_file_artist",
        "scan_file_title",
        "scan_file_track_number",
    ):
        assert excluded_column not in sql


def test_problematic_required_text_candidate_upgrades_existing_candidate_index():
    assert PROBLEMATIC_REQUIRED_TEXT_CANDIDATE_MIGRATION.exists()
    sql = _normalized_sql(
        PROBLEMATIC_REQUIRED_TEXT_CANDIDATE_MIGRATION.read_text(encoding="utf-8")
    )

    assert (
        "create index if not exists local_track_files_problem_candidate_v5_idx "
        "on library.local_track_files (track_id) include ("
    ) in sql
    assert (
        "create index if not exists local_track_files_required_text_missing_candidate_idx "
        "on library.local_track_files (track_id) where scan_cache_stale is false "
        "and scan_file_entry_is_object is true"
    ) in sql
    assert "scan_file_artist" in sql
    assert "scan_file_title" in sql
    assert sql.count("!~ '[^[:space:]]'") == 4
    assert "metadata" not in sql.replace("scan_file_metadata_problem_candidate", "")
    assert "drop index if exists library.local_track_files_problem_candidate_idx" in sql
    assert "drop index if exists library.local_track_files_problem_candidate_v2_idx" in sql
    assert "drop index if exists library.local_track_files_problem_candidate_v3_idx" in sql
    assert "drop index if exists library.local_track_files_problem_candidate_v4_idx" in sql
    assert (
        "drop column if exists scan_file_required_text_missing_candidate"
        in sql
    )


def test_problematic_track_candidate_index_covers_the_active_join_projection():
    assert PROBLEMATIC_TRACK_CANDIDATE_INDEX_MIGRATION.exists()
    sql = _normalized_sql(
        PROBLEMATIC_TRACK_CANDIDATE_INDEX_MIGRATION.read_text(encoding="utf-8")
    )

    assert (
        "create index if not exists local_tracks_problem_candidate_idx "
        "on library.local_tracks (id) include ("
    ) in sql
    for column_name in (
        "library_id",
        "album_id",
        "disc_number",
        "track_number",
        "scan_title_problem_candidate",
    ):
        assert column_name in sql
    assert "metadata" not in sql


def test_cover_lookup_task_delete_grant_repair_migration_file_exists():
    assert COVER_LOOKUP_TASK_DELETE_GRANT_REPAIR_MIGRATION.exists(), (
        "missing required cover lookup task DELETE grant repair migration: "
        "migrations/postgres/0027_repair_cover_lookup_task_delete_grant.sql"
    )


def test_cover_lookup_task_conflict_identity_repair_migration_file_exists():
    assert COVER_LOOKUP_TASK_CONFLICT_IDENTITY_REPAIR_MIGRATION.exists(), (
        "missing required cover lookup task conflict-identity repair migration: "
        "migrations/postgres/0028_repair_cover_lookup_task_conflict_identity.sql"
    )


def test_lastfm_session_conflict_identity_repair_migration_file_exists():
    assert LASTFM_SESSION_CONFLICT_IDENTITY_REPAIR_MIGRATION.exists(), (
        "missing required Last.fm session conflict-identity repair migration: "
        "migrations/postgres/0029_repair_lastfm_session_conflict_identity.sql"
    )


def test_lastfm_session_conflict_identity_repair_adds_unconditional_identity(
    lastfm_session_conflict_identity_repair_sql,
):
    sql = _normalized_sql(lastfm_session_conflict_identity_repair_sql)

    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?lastfm_sessions_account_username_idx\b"
        r".*\bon\s+integration\.lastfm_sessions\s*\(\s*account_id\s*,\s*provider_username\s*\)",
        sql,
    )
    assert "where is_active" not in sql
    assert "create table" not in sql
    assert "grant " not in sql


def test_cover_lookup_task_conflict_identity_repair_replaces_legacy_index(
    cover_lookup_task_conflict_identity_repair_sql,
):
    sql = _normalized_sql(cover_lookup_task_conflict_identity_repair_sql)

    assert "drop index if exists ops.cover_lookup_tasks_task_key_idx" in sql
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?cover_lookup_tasks_task_key_idx\b"
        r".*\bon\s+ops\.cover_lookup_tasks\s*\("
        r".*\blibrary_id\b.*"
        r".*\(metadata->>'source_family'\).*"
        r".*\btask_key\b.*"
        r"\).*where\s+library_id\s+is\s+not\s+null\s+and\s+metadata\s+\?\s+'source_family'",
        sql,
    )
    assert "create table" not in sql
    assert "grant " not in sql


def test_cover_lookup_task_delete_grant_repair_is_role_guarded_and_least_privilege(
    cover_lookup_task_delete_grant_repair_sql,
):
    sql = _normalized_sql(cover_lookup_task_delete_grant_repair_sql)

    assert "rolname = 'album_haven_app'" in sql
    assert "grant delete on table ops.cover_lookup_tasks to album_haven_app" in sql
    assert sql.count("grant delete on table") == 1
    assert "album_haven_readonly" not in sql
    assert "album_haven_migrator" not in sql
    assert "grant all" not in sql
    assert "on all tables" not in sql
    assert not re.search(
        r"\bgrant\s+(?:select|insert|update|truncate|references|trigger)\b",
        sql,
    )


def test_album_disc_ratings_migration_scopes_nullable_disc_authority_to_the_local_album():
    sql = _normalized_sql(ALBUM_DISC_RATINGS_MIGRATION.read_text(encoding="utf-8"))

    required_fragments = {
        "create table if not exists app.album_disc_ratings",
        "account_id bigint not null references app.accounts(id) on delete cascade",
        "library_id bigint not null references library.libraries(id) on delete cascade",
        "album_key text not null",
        "disc_key text not null",
        "rating smallint,",
        "provenance text not null",
        "check ( disc_key <> '' and disc_key = lower(btrim(disc_key)) )",
        "rating is null or rating between 1 and 10",
        "references library.local_albums(library_id, album_key) on update cascade on delete cascade",
        "create unique index if not exists album_disc_ratings_account_library_album_disc_idx "
        "on app.album_disc_ratings (account_id, library_id, album_key, disc_key)",
        "grant select on table app.album_disc_ratings to album_haven_readonly",
        "grant select, insert, update on table app.album_disc_ratings to album_haven_app",
    }

    assert sorted(fragment for fragment in required_fragments if fragment not in sql) == []
    assert "delete on table app.album_disc_ratings" not in sql


def test_album_ratings_migration_file_exists():
    assert ALBUM_RATINGS_MIGRATION.exists(), (
        "missing app-owned album ratings migration: "
        "migrations/postgres/0026_create_album_ratings.sql"
    )


def test_album_ratings_migration_creates_nullable_scoped_authority(album_ratings_sql):
    sql = _normalized_sql(album_ratings_sql)

    assert _qualified_table_pattern("app.album_ratings").search(album_ratings_sql)
    required_fragments = {
        "id bigint generated always as identity primary key",
        "account_id bigint not null references app.accounts(id) on delete cascade",
        "library_id bigint not null references library.libraries(id) on delete cascade",
        "album_key text not null",
        "rating smallint",
        "provenance text not null",
        "created_at timestamptz not null default now()",
        "updated_at timestamptz not null default now()",
        "metadata jsonb not null default '{}'::jsonb",
    }

    assert sorted(fragment for fragment in required_fragments if fragment not in sql) == []
    assert "album_ratings_rating_range_check" in sql
    assert "rating is null or rating between 1 and 10" in sql
    assert "foreign key (library_id, album_key)" in sql
    assert (
        "references library.local_albums(library_id, album_key) on delete cascade"
        in sql
    )


def test_album_ratings_migration_indexes_stable_authority_identity(album_ratings_sql):
    required_indexes = {
        ("app.album_ratings", ("account_id", "library_id", "album_key")),
        ("app.album_ratings", ("library_id", "album_key")),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(album_ratings_sql)
    )
    sql = _normalized_sql(album_ratings_sql)

    assert missing_indexes == []
    assert "create unique index if not exists album_ratings_account_library_album_key_idx" in sql


def test_album_ratings_migration_grants_bounded_runtime_access(album_ratings_sql):
    sql = _normalized_sql(album_ratings_sql)

    assert "rolname = 'album_haven_readonly'" in sql
    assert "rolname = 'album_haven_app'" in sql
    assert "rolname = 'album_haven_migrator'" in sql
    assert "grant select on table app.album_ratings to album_haven_readonly" in sql
    assert "grant select, insert, update on table app.album_ratings to album_haven_app" in sql
    assert "grant select, insert, update on table app.album_ratings to album_haven_migrator" in sql
    assert "grant usage, select on sequence app.album_ratings_id_seq to album_haven_app" in sql
    assert "grant usage, select on sequence app.album_ratings_id_seq to album_haven_migrator" in sql
    assert "grant select, insert, update, delete" not in sql
    assert "grant all" not in sql


def test_local_album_featured_artist_delete_grant_is_runtime_scoped():
    sql = _normalized_sql(
        LOCAL_ALBUM_FEATURED_ARTIST_DELETE_GRANT_MIGRATION.read_text(encoding="utf-8")
    )

    assert "rolname = 'album_haven_app'" in sql
    assert (
        "grant delete on table library.local_album_featured_artists to album_haven_app"
        in sql
    )
    assert "album_haven_readonly" not in sql
    assert "album_haven_migrator" not in sql
    assert "grant all" not in sql


def test_library_search_trigram_migration_only_adds_extension_and_indexes():
    sql = _normalized_sql(
        LIBRARY_SEARCH_TRIGRAM_INDEXES_MIGRATION.read_text(encoding="utf-8")
    )

    for forbidden in (
        "create table",
        "alter table",
        "drop table",
        "delete from",
        "update ",
        "insert into",
        "grant ",
    ):
        assert forbidden not in sql


def test_library_search_trigram_migration_uses_explicit_non_public_extension_schema():
    sql = _normalized_sql(
        LIBRARY_SEARCH_TRIGRAM_INDEXES_MIGRATION.read_text(encoding="utf-8")
    )

    extension_install = re.search(
        r"\bcreate extension if not exists pg_trgm with schema "
        r"(?P<schema>[a-z_][a-z0-9_]*)\b",
        sql,
    )

    assert extension_install is not None
    assert extension_install.group("schema") != "public"


def test_library_search_trigram_migration_resolves_operator_class_schema_from_extension():
    sql = _normalized_sql(
        LIBRARY_SEARCH_TRIGRAM_INDEXES_MIGRATION.read_text(encoding="utf-8")
    )

    assert "pg_extension" in sql
    assert "pg_namespace" in sql
    assert ".extnamespace" in sql
    assert re.search(r"\bextname\s*=\s*'pg_trgm'", sql)
    assert re.search(r"%i(?:\.gin_trgm_ops|\.%i)", sql)


def test_problematic_file_generated_projection_removes_superseded_index():
    sql = _normalized_sql(
        PROBLEMATIC_FILE_GENERATED_PROJECTION_MIGRATION.read_text(encoding="utf-8")
    )

    assert "drop index if exists library.local_track_files_active_track_projection_idx" in sql


def test_problematic_file_generated_projection_is_stored_and_jsonb_derived():
    sql = _normalized_sql(
        PROBLEMATIC_FILE_GENERATED_PROJECTION_MIGRATION.read_text(encoding="utf-8")
    )

    for column in (
        "scan_cache_stale",
        "scan_file_entry_is_object",
        "scan_file_album",
        "scan_file_album_artist",
        "scan_file_artist",
        "scan_file_title",
        "scan_file_year",
        "scan_file_track_number",
        "scan_file_text_mojibake_candidate",
        "scan_file_metadata_problem_candidate",
    ):
        assert f"add column if not exists {column}" in sql
    assert sql.count("generated always as") == 12
    assert sql.count(" stored") == 12
    assert "scan_cache,file_entry,track_number" in sql
    assert "::boolean" not in sql
    assert "'true', 't', 'yes', 'y', 'on', '1'" in sql


def test_problematic_text_candidate_function_is_immutable_parallel_safe_and_least_privilege():
    sql = _normalized_sql(
        PROBLEMATIC_FILE_GENERATED_PROJECTION_MIGRATION.read_text(encoding="utf-8")
    )

    assert "create or replace function library.problematic_text_candidate(candidate_text text)" in sql
    assert "returns boolean language sql immutable parallel safe" in sql
    assert "revoke all on function library.problematic_text_candidate(text) from public" in sql
    assert "grant execute on function library.problematic_text_candidate(text) to album_haven_app" in sql
    assert "scan_file_text_mojibake_candidate boolean generated always as" in sql
    assert sql.count("library.problematic_text_candidate(metadata #>>") == 6
    assert "scan_title_problem_candidate boolean" in sql
    assert "scan_name_problem_candidate boolean" in sql


def test_required_baseline_migration_file_exists():
    assert BASELINE_MIGRATION.exists(), (
        "missing required baseline migration: "
        "migrations/postgres/0001_create_current_stack_schemas.sql"
    )


def test_local_mbid_assertions_migration_file_exists():
    assert LOCAL_MBID_ASSERTIONS_MIGRATION.exists(), (
        "missing required reviewable migration: "
        "migrations/postgres/0002_create_local_mbid_assertions.sql"
    )


def test_local_mbid_projection_provenance_migration_file_exists():
    assert LOCAL_MBID_PROJECTION_PROVENANCE_MIGRATION.exists(), (
        "missing required projection provenance migration: "
        "migrations/postgres/0003_add_local_mbid_projection_provenance.sql"
    )


def test_policy_context_hooks_migration_file_exists():
    assert POLICY_CONTEXT_HOOKS_MIGRATION.exists(), (
        "missing required policy context hook migration: "
        "migrations/postgres/0005_add_policy_context_hooks.sql"
    )


def test_user_discovery_preferences_migration_file_exists():
    assert USER_DISCOVERY_PREFERENCES_MIGRATION.exists(), (
        "missing required discovery preference migration: "
        "migrations/postgres/0009_create_user_discovery_preferences.sql"
    )


def test_virtual_artist_snapshots_migration_file_exists():
    assert VIRTUAL_ARTIST_SNAPSHOTS_MIGRATION.exists(), (
        "missing required virtual artist snapshots migration: "
        "migrations/postgres/0010_create_virtual_artist_snapshots.sql"
    )


def test_log_history_migration_file_exists():
    assert LOG_HISTORY_MIGRATION.exists(), (
        "missing required log history migration: "
        "migrations/postgres/0011_create_log_history.sql"
    )


def test_drop_log_history_migration_file_exists():
    assert DROP_LOG_HISTORY_MIGRATION.exists(), (
        "missing required Log History drop migration: "
        "migrations/postgres/0030_drop_log_history.sql"
    )


def test_original_log_history_migration_remains_unchanged():
    assert hashlib.sha256(LOG_HISTORY_MIGRATION.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == (
        LOG_HISTORY_MIGRATION_SHA256
    )


def test_log_history_history_guard_accepts_checkout_newlines_but_rejects_content_changes():
    original = LOG_HISTORY_MIGRATION.read_bytes().replace(b"\r\n", b"\n")
    for data in (original, original.replace(b"\n", b"\r\n")):
        assert hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() == LOG_HISTORY_MIGRATION_SHA256
    assert hashlib.sha256(original + b"-- modified\n").hexdigest() != LOG_HISTORY_MIGRATION_SHA256


def test_virtual_release_snapshots_migration_file_exists():
    assert VIRTUAL_RELEASE_SNAPSHOTS_MIGRATION.exists(), (
        "missing required virtual release snapshots migration: "
        "migrations/postgres/0013_create_virtual_release_snapshots.sql"
    )


def test_bootstrap_owner_nominem_migration_file_exists():
    assert BOOTSTRAP_OWNER_NOMINEM_MIGRATION.exists(), (
        "missing required bootstrap owner identity migration: "
        "migrations/postgres/0014_update_bootstrap_owner_nominem.sql"
    )


def test_local_artist_family_links_migration_file_exists():
    assert LOCAL_ARTIST_FAMILY_LINKS_MIGRATION.exists(), (
        "missing required local artist family links migration: "
        "migrations/postgres/0015_create_local_artist_family_links.sql"
    )


def test_e2e_problematic_fixture_seeds_migration_file_exists():
    assert E2E_PROBLEMATIC_FIXTURE_SEEDS_MIGRATION.exists(), (
        "missing required E2E problematic fixture seed migration: "
        "migrations/postgres/0017_create_e2e_problematic_fixture_seeds.sql"
    )


def test_repair_saved_loop_relations_migration_file_exists():
    assert REPAIR_SAVED_LOOP_RELATIONS_MIGRATION.exists(), (
        "missing required saved loop repair migration: "
        "migrations/postgres/0018_repair_saved_loop_relations.sql"
    )


def test_local_album_featured_artists_migration_file_exists():
    assert LOCAL_ALBUM_FEATURED_ARTISTS_MIGRATION.exists(), (
        "missing required featured-artist inventory migration: "
        "migrations/postgres/0019_create_local_album_featured_artists.sql"
    )


def test_policy_context_hooks_keep_grants_surfaces_and_origins_distinct(
    policy_context_hooks_sql,
):
    sql = _normalized_sql(policy_context_hooks_sql)
    required_tables = {
        "app.client_surface_classes",
        "app.deployment_mode_rules",
        "app.request_origins",
    }
    missing_tables = sorted(
        table
        for table in required_tables
        if not _qualified_table_pattern(table).search(policy_context_hooks_sql)
    )

    required_fragments = {
        "surface_key text primary key",
        "client_surface_class text not null references app.client_surface_classes(surface_key) on delete restrict",
        "capability_key text not null",
        "effect text not null default 'reserved'",
        "account_id bigint references app.accounts(id) on delete set null",
        "origin_type text not null",
        "origin_key text not null",
    }
    missing_fragments = sorted(
        fragment for fragment in required_fragments if fragment not in sql
    )

    for surface_key in ("cloud_web", "private_web", "desktop", "mobile", "tv", "node"):
        assert f"('{surface_key}'" in sql

    assert missing_tables == []
    assert missing_fragments == []
    assert "alter table app.capabilities" not in sql
    assert "client_surface_class" not in _table_sql(sql, "app.capabilities")
    assert "deployment_mode" not in _table_sql(sql, "app.capabilities")
    assert "origin_key" not in _table_sql(sql, "app.capabilities")


def test_policy_context_hooks_indexes_and_grants_are_bounded(policy_context_hooks_sql):
    sql = _normalized_sql(policy_context_hooks_sql)
    required_indexes = {
        ("app.deployment_mode_rules", ("deployment_mode", "rule_key", "client_surface_class", "capability_key")),
        ("app.deployment_mode_rules", ("client_surface_class", "capability_key")),
        ("app.request_origins", ("account_id",)),
        ("app.request_origins", ("client_surface_class", "last_seen_at")),
        ("app.request_origins", ("client_surface_class", "origin_type", "origin_key")),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(policy_context_hooks_sql)
    )

    assert missing_indexes == []
    assert "deployment_mode_rules_effect_check" in sql
    assert "effect in ('reserved', 'allow', 'deny')" in sql
    assert (
        "revoke insert, update, delete on table "
        "app.client_surface_classes, app.deployment_mode_rules from album_haven_app"
    ) in sql
    assert (
        "revoke usage, select on sequence app.deployment_mode_rules_id_seq from album_haven_app"
    ) in sql
    assert "grant select on table app.client_surface_classes, app.deployment_mode_rules to album_haven_app" in sql
    assert "grant select, insert, update on table app.request_origins to album_haven_app" in sql
    assert "grant select, insert, update, delete" not in sql


def test_local_mbid_projection_provenance_migration_adds_columns_and_indexes(
    local_mbid_projection_provenance_sql,
):
    sql = _normalized_sql(local_mbid_projection_provenance_sql)
    projection_tables = (
        "library.local_artists",
        "library.local_albums",
        "library.local_tracks",
    )

    for table_name in projection_tables:
        assert f"alter table {table_name}" in sql
        assert (
            "mbid_assertion_migration_run_id bigint "
            "references ops.migration_runs(id) on delete set null"
        ) in sql
        assert "mbid_assertion_scan_run_ref text" in sql

    required_indexes = {
        (table_name, ("mbid_assertion_migration_run_id",))
        for table_name in projection_tables
    } | {
        (table_name, ("library_id", "evidence_source", "mbid_assertion_state", "mbid_assertion_migration_run_id"))
        for table_name in projection_tables
    }
    required_indexes.add(
        (
            "library.local_artist_mbid_assertions",
            ("migration_run_id",),
        )
    )
    required_indexes.add(
        (
            "library.local_artist_mbid_assertions",
            ("mbid_assertion_scan_run_ref",),
        )
    )

    missing = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(local_mbid_projection_provenance_sql)
    )

    assert missing == []


def test_local_mbid_projection_provenance_migration_adds_artist_assertion_run_fk(
    local_mbid_projection_provenance_sql,
):
    sql = _normalized_sql(local_mbid_projection_provenance_sql)

    assert "alter table library.local_artist_mbid_assertions" in sql
    assert (
        "migration_run_id bigint references ops.migration_runs(id) on delete set null"
    ) in sql
    assert "mbid_assertion_scan_run_ref text" in sql


def test_local_mbid_assertions_migration_creates_review_table(local_mbid_assertions_sql):
    sql = _normalized_sql(local_mbid_assertions_sql)

    assert _qualified_table_pattern("library.local_mbid_assertions").search(sql)
    required_fragments = {
        "id bigint generated always as identity primary key",
        "library_id bigint not null references library.libraries(id) on delete cascade",
        "artist_id bigint references library.local_artists(id) on delete cascade",
        "album_id bigint references library.local_albums(id) on delete cascade",
        "track_id bigint references library.local_tracks(id) on delete cascade",
        "target_kind text not null",
        "target_key text not null",
        "evidence_source text not null",
        "mbid uuid",
        "mbid_assertion_state text not null",
        "confidence numeric(5, 4)",
        "explanation text",
        "observed_at timestamptz not null default now()",
        "migration_run_id bigint references ops.migration_runs(id) on delete set null",
        "source_payload jsonb not null default '{}'::jsonb",
    }

    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    assert missing == []


def test_local_mbid_assertions_migration_uses_safe_check_constraints(local_mbid_assertions_sql):
    sql = _normalized_sql(local_mbid_assertions_sql)

    assert "add constraint if not exists" not in sql
    assert "local_mbid_assertions_target_kind_check" in sql
    assert "target_kind in ('artist', 'album', 'track')" in sql
    assert "local_mbid_assertions_target_fk_match_check" in sql
    assert "(target_kind = 'artist' and artist_id is not null and album_id is null and track_id is null)" in sql
    assert "(target_kind = 'album' and artist_id is null and album_id is not null and track_id is null)" in sql
    assert "(target_kind = 'track' and artist_id is null and album_id is null and track_id is not null)" in sql
    assert "pg_constraint" in sql
    assert "conrelid = 'library.local_mbid_assertions'::regclass" in sql


def test_local_mbid_assertions_target_fk_deletes_cascade_to_preserve_match_check(
    local_mbid_assertions_sql,
):
    sql = _normalized_sql(local_mbid_assertions_sql)

    assert "artist_id bigint references library.local_artists(id) on delete cascade" in sql
    assert "album_id bigint references library.local_albums(id) on delete cascade" in sql
    assert "track_id bigint references library.local_tracks(id) on delete cascade" in sql

    forbidden_target_fk_fragments = {
        "artist_id bigint references library.local_artists(id) on delete set null",
        "album_id bigint references library.local_albums(id) on delete set null",
        "track_id bigint references library.local_tracks(id) on delete set null",
    }
    present = sorted(fragment for fragment in forbidden_target_fk_fragments if fragment in sql)

    assert present == []


def test_local_mbid_assertions_migration_declares_fk_and_review_indexes(local_mbid_assertions_sql):
    required_indexes = {
        ("library.local_mbid_assertions", ("library_id",)),
        ("library.local_mbid_assertions", ("artist_id",)),
        ("library.local_mbid_assertions", ("album_id",)),
        ("library.local_mbid_assertions", ("track_id",)),
        ("library.local_mbid_assertions", ("migration_run_id",)),
        ("library.local_mbid_assertions", ("library_id", "target_kind", "mbid_assertion_state")),
        ("library.local_mbid_assertions", ("evidence_source", "mbid_assertion_state")),
    }

    missing = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(local_mbid_assertions_sql)
    )

    assert missing == []


def test_local_mbid_assertions_migration_grants_least_privilege(local_mbid_assertions_sql):
    sql = _normalized_sql(local_mbid_assertions_sql)

    assert "rolname = 'album_haven_readonly'" in sql
    assert "rolname = 'album_haven_app'" in sql
    assert "rolname = 'album_haven_migrator'" in sql
    assert "grant select on table library.local_mbid_assertions to album_haven_readonly" in sql
    assert "grant select, insert, update on table library.local_mbid_assertions to album_haven_app" in sql
    assert "grant select, insert, update on table library.local_mbid_assertions to album_haven_migrator" in sql
    assert "grant usage, select on sequence library.local_mbid_assertions_id_seq to album_haven_app" in sql
    assert "grant usage, select on sequence library.local_mbid_assertions_id_seq to album_haven_migrator" in sql
    assert "grant select, insert, update, delete" not in sql


def test_baseline_creates_current_stack_schemas_and_migration_status_table(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    for schema_name in ("app", "library", "integration", "ops"):
        assert re.search(rf"\bcreate\s+schema\s+if\s+not\s+exists\s+{schema_name}\b", sql)
    assert _qualified_table_pattern("ops.schema_migrations").search(sql)


def test_baseline_includes_current_stack_table_families(baseline_sql):
    required_tables = {
        "library.libraries",
        "library.library_roots",
        "library.library_root_provenance",
        "library.library_root_settings",
        "library.move_policy_settings",
        "library.local_artists",
        "library.local_albums",
        "library.local_tracks",
        "library.local_track_files",
        "library.ignored_versions",
        "library.ignored_repairs",
        "library.manual_versions",
        "library.separate_releases",
        "library.exception_overrides",
        "integration.lastfm_settings",
        "integration.lastfm_sessions",
        "integration.pending_scrobbles",
        "integration.scrobble_retry_state",
        "integration.listen_history",
        "integration.lastfm_loved_tracks",
        "app.track_preferences",
        "app.saved_loops",
        "app.bootstrap_owners",
        "app.accounts",
        "app.account_sessions",
        "app.capabilities",
        "library.library_memberships",
        "ops.migration_runs",
        "ops.migration_source_summaries",
    }

    missing = sorted(
        table
        for table in required_tables
        if not _qualified_table_pattern(table).search(baseline_sql)
    )

    assert missing == []


def test_baseline_separates_app_track_love_from_lastfm_provider_love(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    assert re.search(
        r"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?app\.track_preferences\b[^;]*\blove_tier\b",
        sql,
    )
    assert re.search(
        r"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?integration\.lastfm_loved_tracks\b",
        sql,
    )
    assert "lastfm_loved" in sql


def test_baseline_pins_current_track_preference_domains(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    assert re.search(
        r"\btrack_preferences_love_tier_check\b.*\blove_tier\s+is\s+null\s+or\s+love_tier\s+in\s*"
        r"\(\s*'off'\s*,\s*'loved'\s*,\s*'obsessed'\s*\)",
        sql,
    )
    assert re.search(
        r"\btrack_preferences_rating_range_check\b.*\brating\s+is\s+null\s+or\s+rating\s+between\s+1\s+and\s+5\b",
        sql,
    )
    assert "rating between 0 and 100" not in sql


def test_baseline_pins_account_owned_current_state_columns(baseline_sql):
    sql = _normalized_sql(baseline_sql)
    account_owned_tables = (
        "app.capabilities",
        "app.track_preferences",
        "integration.lastfm_settings",
        "integration.lastfm_sessions",
        "integration.lastfm_loved_tracks",
    )

    for table_name in account_owned_tables:
        schema, table = table_name.split(".", 1)
        assert re.search(
            rf"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?{schema}\.{table}\b[^;]*"
            rf"\baccount_id\s+bigint\s+not\s+null\s+references\s+app\.accounts\(id\)",
            sql,
        ), f"{table_name}.account_id must be not null and account-owned"

    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?capabilities_active_scope_idx\s+"
        r"on\s+app\.capabilities\s*"
        r"\(\s*account_id\s*,\s*capability_key\s*,\s*scope_kind\s*,\s*scope_id\s*\)\s+"
        r"nulls\s+not\s+distinct\s+where\s+revoked_at\s+is\s+null\b",
        sql,
    )
    assert re.search(
        r"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?integration\.lastfm_loved_tracks\b[^;]*"
        r"\btrack_key\s+text\s+not\s+null\b",
        sql,
    )


def test_baseline_pins_phase_7_account_and_permission_hook_tables(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    required_fragments = {
        "create table if not exists app.accounts",
        "account_kind text not null default 'bootstrap_owner'",
        "create table if not exists app.account_sessions",
        "session_token_hash text not null",
        "create table if not exists app.capabilities",
        "capability_key text not null",
        "scope_kind text not null default 'global'",
        "create table if not exists library.libraries",
        "owner_account_id bigint references app.accounts(id) on delete set null",
        "create table if not exists library.library_memberships",
        "membership_role text not null default 'owner'",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)

    required_indexes = {
        ("app.account_sessions", ("account_id",)),
        ("app.account_sessions", ("session_token_hash",)),
        ("app.capabilities", ("account_id",)),
        ("app.capabilities", ("account_id", "capability_key", "scope_kind", "scope_id")),
        ("library.libraries", ("owner_account_id",)),
        ("library.libraries", ("owner_account_id", "name", "library_kind")),
        ("library.library_memberships", ("account_id",)),
        ("library.library_memberships", ("library_id",)),
        ("library.library_memberships", ("library_id", "account_id")),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(baseline_sql)
    )

    assert missing == []
    assert missing_indexes == []
    assert "create table if not exists app.refresh_token_families" not in sql
    assert "create table if not exists app.external_identity_bindings" not in sql


def test_baseline_defers_future_feature_tables_and_unsupported_sql(baseline_sql):
    sql = _normalized_sql(baseline_sql)
    forbidden_terms = {
        "pinboard",
        "album_tops",
        "playlists",
        "musicbrainz",
        "listenbrainz",
        "perfect_search",
        "search_documents",
        "catalog.artists",
        "catalog.releases",
        "catalog_artists",
        "catalog_releases",
    }

    present_terms = sorted(term for term in forbidden_terms if term in sql)

    assert present_terms == []
    assert "add constraint if not exists" not in sql


def test_baseline_declares_fk_and_common_filter_indexes(baseline_sql):
    required_indexes = {
        ("library.library_roots", ("library_id",)),
        ("library.library_root_provenance", ("library_root_id",)),
        ("library.local_artists", ("library_id",)),
        ("library.local_albums", ("library_id",)),
        ("library.local_albums", ("artist_id",)),
        ("library.local_album_featured_artists", ("library_id",)),
        ("library.local_album_featured_artists", ("album_id",)),
        ("library.local_album_featured_artists", ("artist_id",)),
        ("library.local_album_featured_artists", ("library_id", "artist_id")),
        ("library.local_tracks", ("library_id",)),
        ("library.local_tracks", ("album_id",)),
        ("library.local_track_files", ("track_id",)),
        ("library.library_memberships", ("account_id",)),
        ("library.library_memberships", ("library_id",)),
        ("integration.pending_scrobbles", ("library_id",)),
        ("integration.listen_history", ("library_id", "played_at")),
        ("app.track_preferences", ("account_id",)),
        ("app.saved_loops", ("account_id",)),
        ("app.saved_loops", ("library_id",)),
        ("app.saved_loops", ("track_id",)),
        ("app.saved_loops", ("parent_loop_id",)),
        ("ops.migration_source_summaries", ("migration_run_id",)),
    }

    missing = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(baseline_sql)
    )

    assert missing == []


def test_baseline_declares_saved_loops_metadata_table_and_constraints(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    assert _qualified_table_pattern("app.saved_loops").search(baseline_sql)
    required_fragments = {
        "account_id bigint references app.accounts(id) on delete set null",
        "library_id bigint references library.libraries(id) on delete cascade",
        "track_id bigint references library.local_tracks(id) on delete set null",
        "loop_key text not null",
        "source_private_path text",
        "loop_private_path text",
        "start_seconds numeric(12, 3) not null",
        "end_seconds numeric(12, 3) not null",
        "parent_loop_id bigint references app.saved_loops(id) on delete set null",
        "metadata jsonb not null default '{}'::jsonb",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    required_indexes = {
        ("app.saved_loops", ("account_id",)),
        ("app.saved_loops", ("library_id",)),
        ("app.saved_loops", ("track_id",)),
        ("app.saved_loops", ("parent_loop_id",)),
        ("app.saved_loops", ("loop_key",)),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(baseline_sql)
    )

    assert missing == []
    assert missing_indexes == []
    assert "saved_loops_time_order_check" in sql
    assert "check (end_seconds > start_seconds)" in sql


def test_baseline_declares_inline_projection_attribution_columns_and_indexes(baseline_sql):
    sql = _normalized_sql(baseline_sql)
    projection_tables = (
        "library.local_artists",
        "library.local_albums",
        "library.local_tracks",
    )

    for table_name in projection_tables:
        schema, table = table_name.split(".", 1)
        assert re.search(
            rf"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?{schema}\.{table}\b[^;]*"
            rf"\bmbid_assertion_state\s+text\s+not\s+null\s+default\s+'unreviewed'[^;]*"
            rf"\bevidence_source\s+text\b[^;]*"
            rf"\bevidence_confidence\s+numeric\(5,\s*4\)",
            sql,
        ), f"{table_name} must keep inline source-attributed MBID projection columns"

    required_indexes = {
        (table_name, ("library_id", "evidence_source", "mbid_assertion_state"))
        for table_name in projection_tables
    }
    missing = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(baseline_sql)
    )

    assert missing == []


def test_baseline_declares_local_album_featured_artists_table_and_constraints(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    required_fragments = {
        "create table if not exists library.local_album_featured_artists",
        "library_id bigint not null references library.libraries(id) on delete cascade",
        "album_id bigint not null references library.local_albums(id) on delete cascade",
        "artist_id bigint not null references library.local_artists(id) on delete cascade",
        "featured_kind text not null",
        "metadata jsonb not null default '{}'::jsonb",
        "constraint local_album_featured_artists_featured_kind_check check ( featured_kind in ('owner', 'featured_member', 'featured_track_artist') )",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    assert missing == []

    required_indexes = {
        ("library.local_album_featured_artists", ("library_id",)),
        ("library.local_album_featured_artists", ("album_id",)),
        ("library.local_album_featured_artists", ("artist_id",)),
        ("library.local_album_featured_artists", ("library_id", "artist_id")),
        ("library.local_album_featured_artists", ("library_id", "album_id", "artist_id", "featured_kind")),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(baseline_sql)
    )
    assert missing_indexes == []


def test_baseline_declares_listen_history_source_identity(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    assert re.search(
        r"\bcreate\s+table\s+(?:if\s+not\s+exists\s+)?integration\.listen_history\b[^;]*"
        r"\bsource_family\s+text\b[^;]*\bsource_entry_id\s+text\b",
        sql,
    )
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?listen_history_source_identity_idx\b"
        r".*\bon\s+integration\.listen_history\s*\(\s*source_family\s*,\s*source_entry_id\s*\)"
        r".*\bwhere\s+source_family\s+is\s+not\s+null\s+and\s+source_entry_id\s+is\s+not\s+null\b",
        sql,
    )


def test_baseline_declares_cover_lookup_task_operational_table(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    assert _qualified_table_pattern("ops.cover_lookup_tasks").search(baseline_sql)
    required_fragments = {
        "task_key text not null",
        "status text not null",
        "requested_at timestamptz not null default now()",
        "completed_at timestamptz",
        "album_key text",
        "selected_cover_private_path text",
        "provider_payload jsonb not null default '{}'::jsonb",
        "error_message text",
        "metadata jsonb not null default '{}'::jsonb",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    required_indexes = {
        ("ops.cover_lookup_tasks", ("library_id",)),
        ("ops.cover_lookup_tasks", ("status", "requested_at")),
        ("ops.cover_lookup_tasks", ("task_key",)),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(baseline_sql)
    )

    assert missing == []
    assert missing_indexes == []
    assert "grant select, insert, update on table ops.cover_lookup_tasks to album_haven_app" in sql
    assert "grant usage, select on sequence ops.cover_lookup_tasks_id_seq to album_haven_app" in sql


def test_lastfm_backfill_identity_migration_adds_only_unique_indexes(
    lastfm_backfill_identities_sql,
):
    sql = _normalized_sql(lastfm_backfill_identities_sql)

    assert "create table" not in sql
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?lastfm_sessions_active_account_username_idx\b"
        r".*\bon\s+integration\.lastfm_sessions\s*\(\s*account_id\s*,\s*provider_username\s*\)"
        r".*\bwhere\s+is_active\b",
        sql,
    )
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?pending_scrobbles_source_identity_idx\b"
        r".*\bon\s+integration\.pending_scrobbles\s*\(\s*\(payload->>'source_family'\)\s*,\s*\(payload->>'source_key'\)\s*\)"
        r".*\bwhere\s+payload\s+\?\s+'source_family'\s+and\s+payload\s+\?\s+'source_key'",
        sql,
    )
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?scrobble_retry_state_source_identity_idx\b"
        r".*\bon\s+integration\.scrobble_retry_state\s*\("
        r".*\(metadata->>'source_family'\).*"
        r".*\(metadata->>'source_section'\).*"
        r".*\(metadata->>'source_key'\).*"
        r"\).*where\s+metadata\s+\?\s+'source_family'\s+and\s+metadata\s+\?\s+'source_section'\s+and\s+metadata\s+\?\s+'source_key'",
        sql,
    )


def test_lastfm_sync_scoped_identity_migration_replaces_global_indexes(
    lastfm_sync_scoped_identities_sql,
):
    sql = _normalized_sql(lastfm_sync_scoped_identities_sql)

    assert "create unique index if not exists lastfm_sessions_account_username_idx" in sql
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?lastfm_sessions_account_username_idx\b"
        r".*\bon\s+integration\.lastfm_sessions\s*\(\s*account_id\s*,\s*provider_username\s*\)",
        sql,
    )
    assert "drop index if exists pending_scrobbles_source_identity_idx" in sql
    assert "drop index if exists scrobble_retry_state_source_identity_idx" in sql
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?pending_scrobbles_source_identity_idx\b"
        r".*\bon\s+integration\.pending_scrobbles\s*\("
        r".*\baccount_id\b.*\blibrary_id\b.*"
        r".*\(payload->>'source_family'\).*"
        r".*\(payload->>'source_key'\).*"
        r"\).*where\s+account_id\s+is\s+not\s+null\s+and\s+library_id\s+is\s+not\s+null",
        sql,
    )
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?scrobble_retry_state_source_identity_idx\b"
        r".*\bon\s+integration\.scrobble_retry_state\s*\("
        r".*\(metadata->>'account_id'\).*"
        r".*\(metadata->>'library_id'\).*"
        r".*\(metadata->>'source_family'\).*"
        r".*\(metadata->>'source_section'\).*"
        r".*\(metadata->>'source_key'\).*"
        r"\).*where\s+metadata\s+\?\s+'account_id'\s+and\s+metadata\s+\?\s+'library_id'",
        sql,
    )
    assert "jsonb_build_object( 'account_id', bootstrap_context.account_id::text, 'library_id'" in sql


def test_lastfm_scrobble_conflict_identity_repair_qualifies_replaced_indexes(
    lastfm_scrobble_conflict_identity_repair_sql,
):
    sql = _normalized_sql(lastfm_scrobble_conflict_identity_repair_sql)

    assert "drop index if exists integration.pending_scrobbles_source_identity_idx" in sql
    assert "drop index if exists integration.scrobble_retry_state_source_identity_idx" in sql
    assert re.search(
        r"create\s+unique\s+index\s+pending_scrobbles_source_identity_idx"
        r".*on\s+integration\.pending_scrobbles\s*\(\s*account_id\s*,\s*library_id\s*,"
        r".*\(payload->>'source_family'\).*\(payload->>'source_key'\).*\)"
        r".*where\s+account_id\s+is\s+not\s+null\s+and\s+library_id\s+is\s+not\s+null",
        sql,
    )
    assert re.search(
        r"create\s+unique\s+index\s+scrobble_retry_state_source_identity_idx"
        r".*on\s+integration\.scrobble_retry_state\s*\("
        r".*\(metadata->>'account_id'\).*\(metadata->>'library_id'\)"
        r".*\(metadata->>'source_family'\).*\(metadata->>'source_section'\)"
        r".*\(metadata->>'source_key'\).*\)",
        sql,
    )
    assert "grant " not in sql


def test_cover_lookup_scoped_identity_migration_replaces_global_task_key_index(
    cover_lookup_scoped_identities_sql,
):
    sql = _normalized_sql(cover_lookup_scoped_identities_sql)

    assert "drop index if exists ops.cover_lookup_tasks_task_key_idx" in sql
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?cover_lookup_tasks_task_key_idx\b"
        r".*\bon\s+ops\.cover_lookup_tasks\s*\("
        r".*\blibrary_id\b.*"
        r".*\(metadata->>'source_family'\).*"
        r".*\btask_key\b.*"
        r"\).*where\s+library_id\s+is\s+not\s+null\s+and\s+metadata\s+\?\s+'source_family'",
        sql,
    )


def test_saved_loops_scoped_identity_migration_replaces_global_loop_key_index(
    saved_loops_scoped_identities_sql,
):
    sql = _normalized_sql(saved_loops_scoped_identities_sql)

    assert "drop index if exists app.saved_loops_loop_key_idx" in sql
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?saved_loops_loop_key_idx\b"
        r".*\bon\s+app\.saved_loops\s*\("
        r"\s*account_id\s*,\s*library_id\s*,\s*loop_key\s*"
        r"\).*where\s+account_id\s+is\s+not\s+null\s+and\s+library_id\s+is\s+not\s+null",
        sql,
    )


def test_repair_saved_loop_relations_migration_repairs_scope_parent_links_and_track_links(
    repair_saved_loop_relations_sql,
):
    sql = _normalized_sql(repair_saved_loop_relations_sql)

    assert "drop index if exists app.saved_loops_loop_key_idx" in sql
    assert re.search(
        r"\bcreate\s+unique\s+index\s+(?:if\s+not\s+exists\s+)?saved_loops_loop_key_idx\b"
        r".*\bon\s+app\.saved_loops\s*\("
        r"\s*account_id\s*,\s*library_id\s*,\s*loop_key\s*"
        r"\).*where\s+account_id\s+is\s+not\s+null\s+and\s+library_id\s+is\s+not\s+null",
        sql,
    )
    assert "update app.saved_loops as loop_row" in sql
    assert "metadata_track_candidates" in sql
    assert "source_track_matches" in sql
    assert "parent_loop_matches" in sql
    assert "parent_loop_id = coalesce(resolved.parent_loop_id, loop_row.parent_loop_id)" in sql
    assert "track_id = coalesce(loop_row.track_id, resolved.track_id)" in sql
    assert "'repair_migration', '0018_repair_saved_loop_relations'" in sql


def test_local_album_featured_artists_migration_creates_repairable_relation(local_album_featured_artists_sql):
    sql = _normalized_sql(local_album_featured_artists_sql)

    required_fragments = {
        "create table if not exists library.local_album_featured_artists",
        "library_id bigint not null references library.libraries(id) on delete cascade",
        "album_id bigint not null references library.local_albums(id) on delete cascade",
        "artist_id bigint not null references library.local_artists(id) on delete cascade",
        "featured_kind text not null",
        "metadata jsonb not null default '{}'::jsonb",
        "constraint local_album_featured_artists_featured_kind_check check ( featured_kind in ('owner', 'featured_member', 'featured_track_artist') )",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    assert missing == []

    required_indexes = {
        ("library.local_album_featured_artists", ("library_id",)),
        ("library.local_album_featured_artists", ("album_id",)),
        ("library.local_album_featured_artists", ("artist_id",)),
        ("library.local_album_featured_artists", ("library_id", "artist_id")),
        ("library.local_album_featured_artists", ("library_id", "album_id", "artist_id", "featured_kind")),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(local_album_featured_artists_sql)
    )
    assert missing_indexes == []


def test_local_album_featured_artists_migration_grants_no_runtime_delete(
    local_album_featured_artists_sql,
):
    sql = _normalized_sql(local_album_featured_artists_sql)

    assert "rolname = 'album_haven_readonly'" in sql
    assert "rolname = 'album_haven_app'" in sql
    assert "rolname = 'album_haven_migrator'" in sql
    assert "grant select on table library.local_album_featured_artists to album_haven_readonly" in sql
    assert (
        "grant select, insert, update on table library.local_album_featured_artists to album_haven_app"
    ) in sql
    assert (
        "grant select, insert, update on table library.local_album_featured_artists to album_haven_migrator"
    ) in sql
    assert "grant usage, select on sequence library.local_album_featured_artists_id_seq to album_haven_app" in sql
    assert (
        "grant usage, select on sequence library.local_album_featured_artists_id_seq to album_haven_migrator"
    ) in sql
    assert "grant select, insert, update, delete" not in sql
    assert "delete on table library.local_album_featured_artists" not in sql


def test_user_discovery_preferences_migration_creates_scoped_table(
    user_discovery_preferences_sql,
):
    sql = _normalized_sql(user_discovery_preferences_sql)

    assert _qualified_table_pattern("app.user_discovery_preferences").search(
        user_discovery_preferences_sql
    )
    required_fragments = {
        "id bigint generated always as identity primary key",
        "account_id bigint not null references app.accounts(id) on delete cascade",
        "preference_scope text not null",
        "preferences_payload jsonb not null default '{}'::jsonb",
        "metadata jsonb not null default '{}'::jsonb",
        "updated_at timestamptz not null default now()",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    required_indexes = {
        ("app.user_discovery_preferences", ("account_id",)),
        ("app.user_discovery_preferences", ("account_id", "preference_scope")),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(user_discovery_preferences_sql)
    )

    assert missing == []
    assert missing_indexes == []
    assert "create unique index if not exists user_discovery_preferences_account_scope_idx" in sql


def test_user_discovery_preferences_migration_grants_no_runtime_delete(
    user_discovery_preferences_sql,
):
    sql = _normalized_sql(user_discovery_preferences_sql)

    assert "rolname = 'album_haven_readonly'" in sql
    assert "rolname = 'album_haven_app'" in sql
    assert "grant select on table app.user_discovery_preferences to album_haven_readonly" in sql
    assert (
        "grant select, insert, update on table app.user_discovery_preferences "
        "to album_haven_app"
    ) in sql
    assert (
        "grant usage, select on sequence app.user_discovery_preferences_id_seq "
        "to album_haven_app"
    ) in sql
    assert "grant select, insert, update, delete" not in sql
    assert "delete on table app.user_discovery_preferences" not in sql


def test_virtual_artist_snapshots_migration_creates_snapshot_tables(
    virtual_artist_snapshots_sql,
):
    sql = _normalized_sql(virtual_artist_snapshots_sql)

    assert _qualified_table_pattern("app.virtual_artist_snapshots").search(
        virtual_artist_snapshots_sql
    )
    assert _qualified_table_pattern("app.virtual_artist_recent_lookups").search(
        virtual_artist_snapshots_sql
    )
    required_fragments = {
        "account_id bigint not null references app.accounts(id) on delete cascade",
        "virtual_artist_ref text not null",
        "candidate_ref text not null",
        "provider text not null",
        "provider_artist_id text not null",
        "default_release_scope text not null",
        "actor_key text not null",
        "active_release_scope text not null",
        "metadata jsonb not null default '{}'::jsonb",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    required_indexes = {
        ("app.virtual_artist_snapshots", ("account_id",)),
        ("app.virtual_artist_snapshots", ("account_id", "virtual_artist_ref")),
        ("app.virtual_artist_snapshots", ("account_id", "expires_at")),
        ("app.virtual_artist_recent_lookups", ("account_id",)),
        (
            "app.virtual_artist_recent_lookups",
            ("account_id", "actor_key", "virtual_artist_ref"),
        ),
        (
            "app.virtual_artist_recent_lookups",
            ("account_id", "actor_key", "recorded_at"),
        ),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(virtual_artist_snapshots_sql)
    )

    assert missing == []
    assert missing_indexes == []


def test_virtual_artist_snapshots_migration_grants_no_runtime_delete(
    virtual_artist_snapshots_sql,
):
    sql = _normalized_sql(virtual_artist_snapshots_sql)

    assert "rolname = 'album_haven_readonly'" in sql
    assert "rolname = 'album_haven_app'" in sql
    assert "rolname = 'album_haven_migrator'" in sql
    assert (
        "grant select on table app.virtual_artist_snapshots, app.virtual_artist_recent_lookups "
        "to album_haven_readonly"
    ) in sql
    assert (
        "grant select, insert, update on table app.virtual_artist_snapshots, "
        "app.virtual_artist_recent_lookups to album_haven_app"
    ) in sql
    assert "grant select, insert, update, delete" not in sql
    assert "delete on table app.virtual_artist_snapshots" not in sql
    assert "delete on table app.virtual_artist_recent_lookups" not in sql


def test_log_history_migration_creates_scoped_runtime_table(log_history_sql):
    sql = _normalized_sql(log_history_sql)

    assert _qualified_table_pattern("ops.log_history").search(log_history_sql)
    required_fragments = {
        "id bigint generated always as identity primary key",
        "account_id bigint references app.accounts(id) on delete set null",
        "library_id bigint references library.libraries(id) on delete cascade",
        "entry_key text not null",
        "logged_at timestamptz not null default now()",
        "metadata jsonb not null default '{}'::jsonb",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    required_indexes = {
        ("ops.log_history", ("account_id", "logged_at")),
        ("ops.log_history", ("library_id", "logged_at")),
        ("ops.log_history", ("account_id", "library_id", "entry_key")),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(log_history_sql)
    )

    assert missing == []
    assert missing_indexes == []


def test_log_history_migration_grants_no_runtime_delete(log_history_sql):
    sql = _normalized_sql(log_history_sql)

    assert "rolname = 'album_haven_readonly'" in sql
    assert "rolname = 'album_haven_app'" in sql
    assert "grant select on table ops.log_history to album_haven_readonly" in sql
    assert "grant select, insert, update on table ops.log_history to album_haven_app" in sql
    assert "grant usage, select on sequence ops.log_history_id_seq to album_haven_app" in sql
    assert "grant select, insert, update, delete" not in sql
    assert "delete on table ops.log_history" not in sql


def test_drop_log_history_migration_removes_postgres_table(drop_log_history_sql):
    sql = _normalized_sql(drop_log_history_sql)

    assert re.search(
        r"\bdrop\s+table\s+if\s+exists\s+ops\.log_history\b",
        sql,
    )


def test_virtual_release_snapshots_migration_creates_scoped_snapshot_table(
    virtual_release_snapshots_sql,
):
    sql = _normalized_sql(virtual_release_snapshots_sql)

    assert _qualified_table_pattern("ops.virtual_release_snapshots").search(
        virtual_release_snapshots_sql
    )
    required_fragments = {
        "library_id bigint not null references library.libraries(id) on delete cascade",
        "virtual_release_ref text not null",
        "title text not null",
        "artist_credit jsonb not null default '[]'::jsonb",
        "release_date_precision text not null default 'unknown'",
        "source_attributions jsonb not null default '[]'::jsonb",
        "source_provenance jsonb not null default '{}'::jsonb",
        "expires_at timestamptz not null",
        "metadata jsonb not null default '{}'::jsonb",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    required_indexes = {
        ("ops.virtual_release_snapshots", ("library_id",)),
        ("ops.virtual_release_snapshots", ("library_id", "expires_at")),
        ("ops.virtual_release_snapshots", ("library_id", "virtual_release_ref")),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(virtual_release_snapshots_sql)
    )

    assert missing == []
    assert missing_indexes == []
    assert "where not metadata ? 'purged_at'" in sql


def test_virtual_release_snapshots_migration_grants_no_runtime_delete(
    virtual_release_snapshots_sql,
):
    sql = _normalized_sql(virtual_release_snapshots_sql)

    assert "rolname = 'album_haven_readonly'" in sql
    assert "rolname = 'album_haven_app'" in sql
    assert "grant select on table ops.virtual_release_snapshots to album_haven_readonly" in sql
    assert "grant select, insert, update on table ops.virtual_release_snapshots to album_haven_app" in sql
    assert "grant usage, select on sequence ops.virtual_release_snapshots_id_seq to album_haven_app" in sql
    assert "grant select, insert, update, delete" not in sql
    assert "delete on table ops.virtual_release_snapshots" not in sql


def test_bootstrap_owner_nominem_migration_updates_existing_bootstrap_identity(
    bootstrap_owner_nominem_sql,
):
    sql = _normalized_sql(bootstrap_owner_nominem_sql)

    assert "where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'" in sql
    assert "set display_name = 'nominem'" in sql
    assert "'display_name', 'nominem'" in sql
    assert "update app.bootstrap_owners" in sql
    assert "phase_6_bootstrap_owner_nominem_migration" in sql
    assert "insert into app.accounts" not in sql


def test_local_artist_family_links_migration_creates_scoped_table(
    local_artist_family_links_sql,
):
    sql = _normalized_sql(local_artist_family_links_sql)

    assert _qualified_table_pattern("library.local_artist_family_links").search(
        local_artist_family_links_sql
    )
    required_fragments = {
        "library_id bigint not null references library.libraries(id) on delete cascade",
        "artist_id bigint not null references library.local_artists(id) on delete cascade",
        "related_artist_id bigint not null references library.local_artists(id) on delete cascade",
        "relationship_weight smallint not null default 1",
        "source_family text not null",
        "source_ref text",
        "metadata jsonb not null default '{}'::jsonb",
        "check (artist_id <> related_artist_id)",
    }
    missing = sorted(fragment for fragment in required_fragments if fragment not in sql)
    required_indexes = {
        ("library.local_artist_family_links", ("library_id",)),
        ("library.local_artist_family_links", ("artist_id",)),
        ("library.local_artist_family_links", ("related_artist_id",)),
        ("library.local_artist_family_links", ("library_id", "artist_id", "relationship_weight")),
        ("library.local_artist_family_links", ("library_id", "related_artist_id")),
        (
            "library.local_artist_family_links",
            ("library_id", "artist_id", "related_artist_id", "relationship_weight", "source_family"),
        ),
    }
    missing_indexes = sorted(
        f"{table}({', '.join(columns)})"
        for table, columns in required_indexes
        if not _qualified_index_pattern(table, columns).search(local_artist_family_links_sql)
    )

    assert missing == []
    assert missing_indexes == []


def test_local_artist_family_links_migration_grants_no_runtime_delete(
    local_artist_family_links_sql,
):
    sql = _normalized_sql(local_artist_family_links_sql)

    assert "rolname = 'album_haven_readonly'" in sql
    assert "rolname = 'album_haven_app'" in sql
    assert "rolname = 'album_haven_migrator'" in sql
    assert "grant select on table library.local_artist_family_links to album_haven_readonly" in sql
    assert "grant select, insert, update on table library.local_artist_family_links to album_haven_app" in sql
    assert "grant usage, select on sequence library.local_artist_family_links_id_seq to album_haven_app" in sql
    assert "grant select, insert, update on table library.local_artist_family_links to album_haven_migrator" in sql
    assert "grant usage, select on sequence library.local_artist_family_links_id_seq to album_haven_migrator" in sql
    assert "grant select, insert, update, delete" not in sql


def test_local_artist_family_link_delete_grant_migration_enables_writer_refresh(
    local_artist_family_link_delete_grant_sql,
):
    sql = _normalized_sql(local_artist_family_link_delete_grant_sql)

    assert "rolname = 'album_haven_app'" in sql
    assert "rolname = 'album_haven_migrator'" in sql
    assert "grant delete on table library.local_artist_family_links to album_haven_app" in sql
    assert "grant delete on table library.local_artist_family_links to album_haven_migrator" in sql
    assert "album_haven_readonly" not in sql


def test_runtime_delete_privileges_migration_grants_only_required_table_deletes(
    runtime_delete_privileges_sql,
):
    sql = _normalized_sql(runtime_delete_privileges_sql)
    required_tables = {
        "integration.pending_scrobbles",
        "integration.scrobble_retry_state",
        "integration.listen_history",
        "library.move_policy_settings",
        "library.ignored_versions",
        "library.ignored_repairs",
        "library.manual_versions",
        "library.separate_releases",
        "library.exception_overrides",
        "ops.cover_lookup_tasks",
    }
    grant_match = re.search(
        r"\bgrant delete on table (?P<tables>.+?) to album_haven_app\b",
        sql,
    )

    assert "rolname = 'album_haven_app'" in sql
    assert grant_match is not None
    assert {table_name.strip() for table_name in grant_match.group("tables").split(",")} == required_tables
    assert sql.count("grant delete on table") == 1
    assert "to album_haven_app" in sql
    assert "album_haven_readonly" not in sql
    assert "album_haven_migrator" not in sql
    assert "grant all" not in sql
    assert "on all tables" not in sql
    assert not re.search(r"\bgrant\s+(?:select|insert|update|truncate|references|trigger)\b", sql)


def test_semantic_album_delete_grant_repair_is_least_privileged():
    sql = _normalized_sql(
        SEMANTIC_ALBUM_DELETE_GRANT_REPAIR_MIGRATION.read_text(encoding="utf-8")
    )

    assert (
        "grant delete on table library.ignored_versions, "
        "library.manual_versions to album_haven_app"
    ) in sql
    assert sql.count("grant delete on table") == 1
    assert "album_haven_readonly" not in sql
    assert "grant all" not in sql
    assert "on all tables" not in sql


def test_ignored_repairs_delete_grant_repair_is_least_privileged():
    sql = _normalized_sql(
        IGNORED_REPAIRS_DELETE_GRANT_REPAIR_MIGRATION.read_text(encoding="utf-8")
    )

    assert "rolname = 'album_haven_app'" in sql
    assert "grant delete on table library.ignored_repairs to album_haven_app" in sql
    assert sql.count("grant delete on table") == 1
    assert "album_haven_readonly" not in sql
    assert "grant all" not in sql
    assert "on all tables" not in sql


def test_e2e_problematic_fixture_seeds_migration_creates_seed_table_and_bootstrap_seed(
    e2e_problematic_fixture_seeds_sql,
):
    sql = _normalized_sql(e2e_problematic_fixture_seeds_sql)

    assert _qualified_table_pattern("app.e2e_problematic_file_fixture_seeds").search(
        e2e_problematic_fixture_seeds_sql
    )
    assert "seed_key text not null" in sql
    assert "payload jsonb not null default '{}'::jsonb" in sql
    assert "create unique index if not exists e2e_problematic_file_fixture_seeds_seed_key_idx" in sql
    assert "insert into app.e2e_problematic_file_fixture_seeds" in sql
    assert "'problematic-files-small'" in sql
    assert "grant select on table app.e2e_problematic_file_fixture_seeds to album_haven_app" in sql


def test_baseline_grants_runtime_and_readonly_roles(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    assert "rolname = 'album_haven_readonly'" in sql
    assert "rolname = 'album_haven_app'" in sql
    assert "grant usage on schema app, library, integration, ops to album_haven_readonly" in sql
    assert "grant select on all tables in schema app, library, integration, ops to album_haven_readonly" in sql
    assert "grant usage on schema app, library, integration, ops to album_haven_app" in sql
    assert "revoke all on all tables in schema app, library, integration, ops from album_haven_app" in sql
    assert (
        "grant select, insert, update on all tables in schema app, library, integration "
        "to album_haven_app"
    ) in sql
    assert "grant select, insert, update on table ops.cover_lookup_tasks to album_haven_app" in sql
    assert "ops.schema_migrations to album_haven_app" not in sql
    assert "ops.migration_runs to album_haven_app" not in sql
    assert "ops.migration_source_summaries to album_haven_app" not in sql
    assert "grant select, insert, update, delete" not in sql
    assert "alter default privileges in schema app grant select on tables to album_haven_readonly" in sql
    assert (
        "alter default privileges in schema app grant select, insert, update on tables "
        "to album_haven_app"
    ) in sql
    assert "alter default privileges in schema ops grant select, insert, update on tables to album_haven_app" not in sql
    assert "alter default privileges in schema ops grant usage, select on sequences to album_haven_app" not in sql


def test_baseline_avoids_duplicate_single_column_indexes_when_unique_index_exists(baseline_sql):
    sql = _normalized_sql(baseline_sql)

    assert _qualified_index_pattern("library.libraries", ("owner_account_id", "name", "library_kind")).search(
        baseline_sql
    )
    assert "library_root_settings_library_id_idx" not in sql
    assert "lastfm_settings_account_id_idx" not in sql
    assert _qualified_index_pattern("library.library_root_settings", ("library_id",)).search(
        baseline_sql
    )
    assert _qualified_index_pattern("integration.lastfm_settings", ("account_id",)).search(
        baseline_sql
    )


def test_waveform_peak_cache_has_bounded_payload_identity_and_least_privilege_grants():
    sql = _normalized_sql(
        WAVEFORM_PEAK_CACHE_MIGRATION.read_text(encoding="utf-8")
    )

    assert "create table if not exists library.local_track_waveform_peaks" in sql
    assert (
        "track_file_id bigint not null references library.local_track_files(id) on delete cascade"
        in sql
    )
    assert "sample_count integer not null" in sql
    assert "analyzer_version text not null" in sql
    assert "file_size_bytes bigint not null" in sql
    assert "modified_at_ns bigint not null" in sql
    assert "content_signature text" in sql
    assert "left_peaks real[] not null" in sql
    assert "right_peaks real[] not null" in sql
    assert "primary key (track_file_id, sample_count)" in sql
    assert "sample_count > 0" in sql
    assert "cardinality(left_peaks) = sample_count" in sql
    assert "cardinality(right_peaks) = sample_count" in sql
    assert "grant select, insert, update on table" in sql
    assert "library.local_track_waveform_peaks" in sql
    assert "to album_haven_app" in sql
    assert "grant select on table" in sql
    assert "to album_haven_readonly" in sql
    assert "grant delete" not in sql
    assert "grant all" not in sql


def test_saved_loop_waveform_peak_cache_is_scoped_rebuildable_and_cascade_owned():
    sql = _normalized_sql(
        SAVED_LOOP_WAVEFORM_PEAK_CACHE_MIGRATION.read_text(encoding="utf-8")
    )

    assert "create table if not exists app.saved_loop_waveform_peaks" in sql
    assert (
        "saved_loop_id bigint not null references app.saved_loops(id) on delete cascade"
        in sql
    )
    assert "primary key (saved_loop_id, sample_count)" in sql
    assert "sample_count integer not null" in sql
    assert "analyzer_version text not null" in sql
    assert "file_size_bytes bigint not null" in sql
    assert "modified_at_ns bigint not null" in sql
    assert "left_peaks real[] not null" in sql
    assert "right_peaks real[] not null" in sql
    assert "sample_count > 0" in sql
    assert "cardinality(left_peaks) = sample_count" in sql
    assert "cardinality(right_peaks) = sample_count" in sql
    assert "grant select, insert, update, delete on table" in sql
    assert "to album_haven_app" in sql
    assert "to album_haven_migrator" in sql
    assert "grant select on table" in sql
    assert "to album_haven_readonly" in sql
    assert "grant all" not in sql


def test_tag_edit_intents_migration_creates_recoverable_least_privilege_journal():
    sql = _normalized_sql(TAG_EDIT_INTENTS_MIGRATION.read_text(encoding="utf-8"))

    assert "create table if not exists library.tag_edit_intents" in sql
    assert "id uuid primary key" in sql
    assert "library_root_identity text not null" in sql
    assert "changes jsonb not null" in sql
    assert "jsonb_typeof(changes) = 'array'" in sql
    for status in (
        "prepared",
        "files_verified",
        "completed",
        "rolled_back",
        "reconciled_external",
        "recovery_failed",
    ):
        assert f"'{status}'" in sql
    assert "create index if not exists tag_edit_intents_unfinished_idx" in sql
    assert (
        "on library.tag_edit_intents (library_root_identity, created_at, id)"
        in sql
    )
    assert "where status in ('prepared', 'files_verified', 'recovery_failed')" in sql
    assert "grant select, insert, update on table" in sql
    assert "to album_haven_app" in sql
    assert "to album_haven_migrator" in sql
    assert (
        "revoke select on table library.tag_edit_intents from album_haven_readonly"
        in sql
    )
    assert "grant select on table library.tag_edit_intents to album_haven_readonly" not in sql
    assert "grant delete" not in sql
    assert "grant all" not in sql


def test_missing_album_candidate_index_matches_generated_stale_predicate():
    sql = _normalized_sql((MIGRATIONS_DIR / "0085_add_stale_track_file_candidate_index.sql").read_text(encoding="utf-8"))
    assert "create index if not exists local_track_files_stale_track_id_idx" in sql
    assert "on library.local_track_files (track_id) where scan_cache_stale is true" in sql
    assert "update " not in sql and "delete " not in sql
    assert "grant " not in sql


def test_relation_compatibility_migration_is_additive_and_has_no_backfill():
    sql = _normalized_sql((Path(__file__).parents[2] / 'migrations' / 'postgres' / '0111_add_relation_projection_compatibility.sql').read_text(encoding='utf-8'))
    assert 'create table library.local_relation_compatibility_entries' in sql
    assert 'like library.local_relation_projection_entries including all' in sql
    assert 'create table library.local_relation_compatibility_state' in sql
    assert "legacy_semantics = 'legacy-v11-broad-aliases'" in sql
    assert "current_semantics = 'current-v11-explicit-collaboration'" in sql
    assert 'last_publication_xid xid8 not null' in sql
    assert 'revoke all on function library.local_relation_compatibility_views(bigint) from public' in sql
    import re
    ddl = re.sub(r'create(?: or replace)? function.*?\$\$;', '', sql, flags=re.S)
    assert 'create view library.local_artist_search_projection_current' in sql
    assert 'create table library.local_artist_search_projection_current_entries' in sql
    assert 'insert into' not in ddl
    assert 'update library.' not in ddl
    assert 'delete from' not in ddl
    assert 'drop table' not in sql


def test_cover_mutation_revisions_migration_starts_empty_and_leaves_the_library_row_alone():
    # Owner UI-14: the counter's own table keeps cover saves from rewriting the library row.
    sql = _normalized_sql((Path(__file__).parents[2] / "migrations" / "postgres" / "0119_create_cover_mutation_revisions.sql").read_text(encoding="utf-8"))
    assert "create table if not exists library.cover_mutation_revisions" in sql
    assert "update library.libraries" not in sql
    assert "insert into" not in sql, "rows start when the first cover is saved; nothing is copied or inferred"
    assert "grant delete" not in sql and "select, insert, update on library.cover_mutation_revisions to album_haven_app" in sql


def test_non_album_track_snapshot_migration_is_empty_and_library_scoped():
    sql = _normalized_sql(
        (
            Path(__file__).parents[2]
            / "migrations"
            / "postgres"
            / "0121_create_non_album_track_snapshots.sql"
        ).read_text(encoding="utf-8")
    )

    assert "create table if not exists library.non_album_track_snapshots" in sql
    assert "library_id bigint primary key references library.libraries(id) on delete cascade" in sql
    assert "payload jsonb not null" in sql
    assert "insert into" not in sql
    assert "update library." not in sql
    assert "select, insert, update, delete on library.non_album_track_snapshots" in sql


def test_loose_track_removal_function_rechecks_deleted_files_and_root_health():
    # Owner 2026-11-08: only untouched files that were truly deleted leave no trace.
    sql = _normalized_sql((Path(__file__).parents[2] / "migrations" / "postgres" / "0120_create_deleted_loose_track_removal_function.sql").read_text(encoding="utf-8"))
    assert "create or replace function library.remove_deleted_loose_track(target_track_id bigint)" in sql
    assert "security definer" in sql and "set search_path = pg_catalog" in sql
    assert "library.local_tracks.album_id is null" in sql, "albums go through confirm_missing_album_removal"
    assert "missing_reason is distinct from 'deleted'" in sql, "an unreachable file never removes a track"
    assert "root_unhealthy" in sql and "pg_advisory_xact_lock" in sql
    assert "revoke all on function library.remove_deleted_loose_track(bigint) from public" in sql
    assert "grant execute on function library.remove_deleted_loose_track(bigint) to album_haven_app" in sql


def test_text_corrections_migration_never_rewrites_local_track_files():
    # local_track_files is large on real libraries: no column, default or
    # backfill on it, only a side table that a write trigger keeps current.
    sql = _normalized_sql((Path(__file__).parents[2] / "migrations" / "postgres" / "0116_add_problematic_text_corrections.sql").read_text(encoding="utf-8"))
    assert "alter table library.local_track_files" not in sql
    assert "generated always" not in sql
    assert "update library.local_track_files" not in sql
    assert "from library.local_track_files" not in sql
    assert "create table if not exists library.local_track_file_text_corrections" in sql
    assert "after insert or update of metadata on library.local_track_files" in sql

SCHEMA_MIGRATION_ATTESTATIONS_MIGRATION = (
    MIGRATIONS_DIR / "0210_create_schema_migration_attestations.sql"
)


def test_schema_migration_attestations_are_append_only_and_owner_written():
    sql = " ".join(SCHEMA_MIGRATION_ATTESTATIONS_MIGRATION.read_text(encoding="utf-8").lower().split())

    assert "create table if not exists ops.schema_migration_attestations" in sql
    # One attestation per (name, repository checksum, observed ledger checksum); an absent
    # ledger name is a null checksum and still counts once.
    assert (
        "on ops.schema_migration_attestations (migration_name, repository_checksum, ledger_checksum) "
        "nulls not distinct" in sql
    )
    for disposition in (
        "'contract-present'", "'contract-present-with-extras'", "'superseded-by-unmerged'",
        "'not-applied'", "'historical-ledger-row'",
    ):
        assert disposition in sql
    assert "evidence_manifest_sha256 ~ '^[0-9a-f]{64}$'" in sql
    assert "approved_at timestamptz not null" in sql
    # Append-only: row changes and truncation are rejected, and the privileges are gone.
    assert "before update or delete on ops.schema_migration_attestations for each row" in sql
    assert "before truncate on ops.schema_migration_attestations for each statement" in sql
    assert "revoke update, delete, truncate on table ops.schema_migration_attestations from current_user" in sql
    assert "revoke all on table ops.schema_migration_attestations from album_haven_app" in sql
    assert "grant select on table ops.schema_migration_attestations to album_haven_readonly" in sql
    # Rows are written per database by the reconciliation tooling, never by the migration.
    assert "insert into ops.schema_migration_attestations" not in sql
    # The historical ledger itself is never rewritten.
    for statement in ("update ops.schema_migrations", "delete from ops.schema_migrations",
                      "insert into ops.schema_migrations", "truncate ops.schema_migrations"):
        assert statement not in sql


SERIES_WIKIPEDIA_MIGRATION = MIGRATIONS_DIR / "0253_create_musicbrainz_series_wikipedia.sql"


def test_series_wikipedia_migration_stores_only_a_found_link_with_its_capped_introduction():
    """A series shows general information only from Wikipedia."""
    text = SERIES_WIKIPEDIA_MIGRATION.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "-- depends on: 0193_create_musicbrainz_series.sql"
    sql = _normalized_sql(text)
    assert "create table if not exists integration.musicbrainz_series_wikipedia" in sql
    assert "series_mbid uuid primary key references integration.musicbrainz_series(mbid) on delete cascade" in sql
    # A row is a found link with its text: never a type, an edition or a count.
    for column in ("language text not null", "title text not null", "url text not null",
                   "extract text not null", "fetched_at timestamptz not null"):
        assert column in sql
    assert "char_length(extract) between 1 and 2000" in sql
    assert "url ~ '^https://[a-z0-9-]+\.wikipedia\.org/wiki/.'" in sql
    # The lookup state lives on the series: last success, failures and the next try.
    for column in ("wikipedia_checked_at timestamptz", "wikipedia_failure_count integer not null default 0",
                   "wikipedia_next_attempt_at timestamptz"):
        assert f"add column if not exists {column}" in sql
    assert "revoke all on table integration.musicbrainz_series_wikipedia from public" in sql
    assert "grant select on table integration.musicbrainz_series_wikipedia to album_haven_readonly" in sql
    for role in ("album_haven_app", "album_haven_migrator"):
        assert f"grant select, insert, update, delete on table integration.musicbrainz_series_wikipedia to {role}" in sql
    assert "drop " not in sql and "delete from" not in sql and "update integration" not in sql


# Decision D5 (approved 2026-12-04): a migration that adds a jsonb column, or writes into
# library.libraries.metadata, names the entity one value belongs to in a comment on that statement,
# `-- jsonb-bound: per album`, so no column grows into a whole-library document.
# One-time grandfather cut-off, not a list of call sites: migrations are never edited after a shared
# apply, so every file numbered at or below this is exempt. 0293 is the highest number on main below
# the numbers then reserved for open pull requests and in-flight work (0294 through 0340); those must
# comply when they merge. Main's 0299 and 0308 sit inside that range and are checked. Never raise it.
JSONB_BOUND_GRANDFATHERED_THROUGH = 293
# Above the cut-off, only migrations applied on a shared database or merged to main before the lint
# existed are skipped,
# by exact file name. The file may only shrink: adding a name also means widening the pinned set.
JSONB_BOUND_FROZEN_EXCEPTIONS_FILE = Path(__file__).with_name("jsonb_bound_frozen_exceptions.txt")
JSONB_BOUND_FROZEN_EXCEPTIONS_ALLOWED = frozenset(
    {
        "0295_keep_loose_track_rows.sql",
        "0298_create_ignored_repair_intents.sql",
        "0320_create_exception_override_intents.sql",
    }
)

_JSONB_BOUND_COMMENT = re.compile(r"--\s*jsonb-bound\s*:(?P<value>.*)", re.IGNORECASE)
# A bound names one entity: "per <unit>", and no unit word may mean the whole library.
_WHOLE_LIBRARY_WORDS = frozenset(
    {"library", "libraries", "all", "whole", "entire", "every", "everything", "global"}
)
_DOLLAR_QUOTE = re.compile(r"\$(?:[A-Za-z_]\w*)?\$")
_ESCAPE_STRING_PREFIX = re.compile(r"(?<!\w)[eE]'")  # E'...' takes backslash escapes
_JSONB_TYPE = r"(?:pg_catalog\s*\.\s*)?jsonb\b"  # \b also matches jsonb[], never jsonb_set
_NOT_A_COLUMN = r"(?!(?:constraint|primary|unique|check|foreign|exclude|like)\b)"
_CREATE_TABLE = re.compile(
    r"\bcreate\s+(?:(?:global|local)\s+)?(?P<temporary>(?:temp|temporary)\s+)?(?:unlogged\s+)?"
    r"table\s+(?:if\s+not\s+exists\s+)?[\w.]+\s*\("
)
_JSONB_COLUMN_DEFINITION = re.compile(rf"\s*{_NOT_A_COLUMN}\w+\s+{_JSONB_TYPE}")
_ALTER_TABLE = re.compile(r"\balter\s+table\b[^;]*")
_ALTER_ADDS_JSONB = re.compile(
    rf"\badd\s+(?:column\s+)?(?:if\s+not\s+exists\s+)?{_NOT_A_COLUMN}\w+\s+{_JSONB_TYPE}"
    rf"|\balter\s+(?:column\s+)?\w+\s+(?:set\s+data\s+)?type\s+{_JSONB_TYPE}"
)
_LIBRARIES_TABLE = r"(?:library\s*\.\s*)?libraries\b"
_UPDATE_LIBRARIES = re.compile(
    rf"\bupdate\s+(?:only\s+)?{_LIBRARIES_TABLE}(?:\s+(?:as\s+)?(?!set\b)\w+)?\s+set\b"
    r"(?P<assignments>(?:(?!\b(?:where|from|returning)\b)[^;])*)"
)
_INSERT_LIBRARIES = re.compile(
    rf"\binsert\s+into\s+{_LIBRARIES_TABLE}(?:\s+as\s+\w+)?\s*\((?P<columns>[^)]*)\)"
)


def _sql_statements(sql: str) -> list[tuple[str, list[str]]]:
    """Split SQL into top-level statements as (lowercase code, line comments).

    Comments and string literals are blanked out of the code. Dollar-quoted bodies stay code, so
    DO blocks and function bodies are linted, and a top-level statement ends only outside them.
    A statement's comments include the comment lines directly above it.
    """
    statements: list[tuple[str, list[str]]] = []
    code: list[str] = []
    comments: list[str] = []
    open_dollar_tags: list[str] = []
    index = 0
    while index < len(sql):
        if sql.startswith("--", index):
            end = sql.find("\n", index)
            end = len(sql) if end < 0 else end
            comments.append(sql[index:end])
            code.append(" ")
            index = end
        elif sql.startswith("/*", index):
            depth, index = 1, index + 2
            while index < len(sql) and depth:
                if sql.startswith("/*", index):
                    depth, index = depth + 1, index + 2
                elif sql.startswith("*/", index):
                    depth, index = depth - 1, index + 2
                else:
                    index += 1
            code.append(" ")
        elif sql[index] in "'\"":
            quote = sql[index]
            backslash_escapes = index > 0 and _ESCAPE_STRING_PREFIX.match(sql, index - 1) is not None
            end = index + 1
            while end < len(sql):
                if backslash_escapes and sql[end] == "\\":
                    end += 2
                elif sql[end] == quote and sql[end + 1 : end + 2] == quote:
                    end += 2
                elif sql[end] == quote:
                    break
                else:
                    end += 1
            # A quoted identifier keeps its name; a string literal is not code.
            code.append(f" {sql[index + 1:end]} " if quote == '"' else " ")
            index = end + 1
        elif (dollar := _DOLLAR_QUOTE.match(sql, index)) is not None:
            if open_dollar_tags and open_dollar_tags[-1] == dollar.group(0):
                open_dollar_tags.pop()
            else:
                open_dollar_tags.append(dollar.group(0))
            code.append(" ")
            index = dollar.end()
        elif sql[index] == ";" and not open_dollar_tags:
            statements.append(("".join(code).lower(), comments))
            code, comments = [], []
            index += 1
        else:
            code.append(sql[index])
            index += 1
    if "".join(code).strip():
        statements.append(("".join(code).lower(), comments))
    return statements


def _split_top_level(text: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for position, character in enumerate(text):
        depth += {"(": 1, ")": -1}.get(character, 0)
        if character == "," and depth == 0:
            parts.append(text[start:position])
            start = position + 1
    parts.append(text[start:])
    return parts


def _parenthesized(text: str, open_index: int) -> str:
    depth = 0
    for position in range(open_index, len(text)):
        depth += {"(": 1, ")": -1}.get(text[position], 0)
        if depth == 0:
            return text[open_index + 1 : position]
    return text[open_index + 1 :]


def _unbounded_jsonb_writes(code: str) -> list[str]:
    """What in one statement needs a jsonb bound: a persistent jsonb column, or a write into
    library.libraries.metadata. A jsonb variable, parameter, return type or cast is none of these."""
    found = [
        "a jsonb table column"
        for table in _CREATE_TABLE.finditer(code)
        if not table.group("temporary")
        and any(
            _JSONB_COLUMN_DEFINITION.match(element)
            for element in _split_top_level(_parenthesized(code, table.end() - 1))
        )
    ]
    found += [
        "an added jsonb column"
        for alter in _ALTER_TABLE.finditer(code)
        if _ALTER_ADDS_JSONB.search(alter.group(0))
    ]
    found += [
        "a library.libraries.metadata write"
        for update in _UPDATE_LIBRARIES.finditer(code)
        if any(
            re.search(r"\bmetadata\b", assignment.split("=", 1)[0])
            for assignment in _split_top_level(update.group("assignments"))
        )
    ]
    found += [
        "a library.libraries.metadata write"
        for insert in _INSERT_LIBRARIES.finditer(code)
        if re.search(r"\bmetadata\b", insert.group("columns"))
    ]
    return found


def _is_per_entity_bound(value: str) -> bool:
    words = re.sub(r"[^a-z0-9]+", " ", value.lower()).split()
    return len(words) >= 2 and words[0] == "per" and not _WHOLE_LIBRARY_WORDS.intersection(words)


def jsonb_bound_violations(sql: str) -> list[str]:
    violations = []
    for code, comments in _sql_statements(sql):
        writes = _unbounded_jsonb_writes(code)
        if not writes:
            continue
        statement = " ".join(code.split())[:100]
        bounds = [
            match.group("value").strip()
            for comment in comments
            if (match := _JSONB_BOUND_COMMENT.match(comment)) is not None
        ]
        if not bounds:
            violations.append(f"{writes[0]} without a '-- jsonb-bound: per <entity>' comment: {statement}")
        violations += [
            f"jsonb-bound {bound!r} is not one per-entity unit: {statement}"
            for bound in bounds
            if not _is_per_entity_bound(bound)
        ]
    return violations


def _jsonb_bound_frozen_exceptions() -> dict[str, str]:
    """File name -> reason, one per non-comment line of the frozen exceptions file."""
    entries = {}
    for line in JSONB_BOUND_FROZEN_EXCEPTIONS_FILE.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            name, _, reason = line.strip().partition(" ")
            entries[name] = reason.strip()
    return entries


def test_jsonb_bound_frozen_exceptions_only_shrink_and_each_has_a_reason():
    exceptions = _jsonb_bound_frozen_exceptions()

    assert set(exceptions) <= JSONB_BOUND_FROZEN_EXCEPTIONS_ALLOWED
    for name, reason in exceptions.items():
        assert re.fullmatch(r"\d{4}_[a-z0-9_]+\.sql", name), name
        assert int(name[:4]) > JSONB_BOUND_GRANDFATHERED_THROUGH, name
        assert reason, name


def test_migrations_after_the_cutoff_bound_each_jsonb_column_and_library_metadata_write():
    frozen = _jsonb_bound_frozen_exceptions()
    checked = [
        path
        for path in sorted(MIGRATIONS_DIR.glob("*.sql"))
        if int(path.name[:4]) > JSONB_BOUND_GRANDFATHERED_THROUGH and path.name not in frozen
    ]
    failures = {
        path.name: violations
        for path in checked
        if (violations := jsonb_bound_violations(path.read_text(encoding="utf-8")))
    }

    assert checked
    assert failures == {}


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "create table if not exists library.album_notes (\n"
            "  album_id uuid primary key,\n  metadata jsonb not null default '{}'::jsonb\n);",
            id="new-jsonb-column-without-comment",
        ),
        pytest.param(
            "-- jsonb-bound: library\n"
            "create table library.album_notes (album_id uuid primary key, metadata jsonb);",
            id="bound-to-library",
        ),
        pytest.param(
            "-- jsonb-bound: per library-wide snapshot\n"
            "alter table library.albums add column if not exists snapshot jsonb;",
            id="bound-to-library-wide-unit",
        ),
        pytest.param(
            "-- jsonb-bound: whole library\n"
            "ALTER TABLE library.albums\n  ADD COLUMN snapshot JSONB;",
            id="bound-to-whole-library",
        ),
        pytest.param(
            "update library.libraries\nset metadata = jsonb_set(metadata, '{watch}', '{}'::jsonb)\n"
            "where library_id = 1;",
            id="library-metadata-jsonb-set",
        ),
        pytest.param(
            "update libraries l set name = 'x', metadata = metadata || '{}'::jsonb;",
            id="library-metadata-concatenation-with-alias",
        ),
        pytest.param(
            "insert into library.libraries (library_id, metadata) values (1, '{}'::jsonb);",
            id="library-metadata-insert",
        ),
        pytest.param(
            "do $$ begin\n  if true then\n    alter table library.albums add column tags jsonb[];\n"
            "  end if;\nend $$;",
            id="array-column-added-inside-do-block",
        ),
        pytest.param(
            "create function library.touch() returns void language plpgsql as $body$\n"
            "begin\n  update library.libraries set metadata = '{}'::jsonb;\nend;\n$body$;",
            id="library-metadata-write-inside-function",
        ),
        pytest.param(
            "-- jsonb-bound: per album\ncreate table library.album_notes (album_id uuid, a jsonb);\n"
            "create table library.album_extras (album_id uuid, b jsonb);",
            id="comment-covers-only-its-own-statement",
        ),
        pytest.param(
            "alter table library.albums alter column snapshot type jsonb using snapshot::jsonb;",
            id="column-retyped-to-jsonb",
        ),
    ],
)
def test_jsonb_bound_lint_flags_seeded_unbounded_jsonb(sql):
    assert jsonb_bound_violations(sql)


@pytest.mark.parametrize(
    "sql",
    [
        pytest.param(
            "-- One note per album.\n-- jsonb-bound: per album\n"
            "create table if not exists library.album_notes (\n"
            "  album_id uuid primary key,\n  metadata jsonb not null,\n"
            "  constraint album_notes_metadata_check check (jsonb_typeof(metadata) = 'object')\n);",
            id="commented-per-album-column",
        ),
        pytest.param(
            "create or replace function library.summarize(p_input jsonb) returns jsonb\n"
            "language plpgsql as $$\ndeclare\n  v_summary jsonb := '{}'::jsonb;\n"
            "  v_items jsonb[];\nbegin\n  create temporary table scratch (payload jsonb) on commit drop;\n"
            "  return jsonb_set(v_summary, '{n}', to_jsonb(1));\nend;\n$$;",
            id="function-body-with-jsonb-variables",
        ),
        pytest.param(
            "-- a jsonb column, metadata jsonb, in a comment\n/* create table t (m jsonb); */\n"
            "select 'alter table t add column m jsonb' as text;\n"
            "update library.libraries set name = metadata ->> 'name' where metadata ? 'name';",
            id="jsonb-only-in-comments-strings-and-reads",
        ),
        pytest.param(
            "-- jsonb-bound: per provider answer\n"
            "alter table library.cover_provider_cache_entries add column payload_v2 jsonb;",
            id="commented-per-provider-answer-column",
        ),
    ],
)
def test_jsonb_bound_lint_passes_bounded_or_non_column_jsonb(sql):
    assert jsonb_bound_violations(sql) == []


@pytest.mark.parametrize(
    ("bound", "accepted"),
    [
        ("per album", True),
        ("per provider answer", True),
        ("Per Album Track", True),
        ("library", False),
        ("per library", False),
        ("per library root", False),
        ("whole library", False),
        ("per whole library", False),
        ("library-wide", False),
        ("per library-wide index", False),
        ("all albums", False),
        ("per all albums", False),
        ("per entire catalog", False),
        ("per every album", False),
        ("global", False),
        ("album", False),
        ("per", False),
        ("", False),
    ],
)
def test_jsonb_bound_is_one_per_entity_unit(bound, accepted):
    assert _is_per_entity_bound(bound) is accepted


def test_attestation_retirements_are_append_only_and_written_by_a_later_reconciliation():
    """0348: a later reconciliation retires or re-attests history instead of rewriting it."""
    sql = _normalized_sql((MIGRATIONS_DIR / "0348_add_schema_migration_attestation_retirements.sql")
                          .read_text(encoding="utf-8"))

    assert "create table if not exists ops.schema_migration_attestation_retirements" in sql
    # One retirement per attestation, only for a reason the release migrator re-checks.
    assert "attestation_id bigint primary key," in sql
    # No foreign key: its FOR KEY SHARE check needs the UPDATE privilege 0210 revoked.
    assert "references ops.schema_migration_attestations" not in sql
    assert "check (reason in ('repository-file-arrived', 'reattested'))" in sql
    # A renumbered migration is accepted only by naming the ledger row that holds its bytes.
    assert "add column if not exists applied_as text" in sql
    assert "(disposition = 'applied-under-former-name') = (applied_as is not null)" in sql
    # A re-attestation by a later reconciliation is its own row; the migrator accepts one active match.
    assert (
        "(migration_name, repository_checksum, ledger_checksum, reconciliation_migration_name) "
        "nulls not distinct" in sql
    )
    assert "before update or delete on ops.schema_migration_attestation_retirements for each row" in sql
    assert "before truncate on ops.schema_migration_attestation_retirements for each statement" in sql
    assert "revoke update, delete, truncate on table ops.schema_migration_attestation_retirements from current_user" in sql
    assert "revoke all on table ops.schema_migration_attestation_retirements from album_haven_app" in sql
    assert "grant select on table ops.schema_migration_attestation_retirements to album_haven_readonly" in sql
    # Rows are written per database by the reconciliation tooling; nothing existing is rewritten.
    for statement in ("insert into ops.schema_migration_", "update ops.schema_migration", "delete from ops.",
                      "truncate ops.", "insert into ops.schema_migrations"):
        assert statement not in sql


def test_decoded_lengths_are_one_row_per_track_file_validated_by_its_size_and_time():
    """Owner rule (2026-12-08): raw audio is never sent; a file without a header length is measured once."""
    source = (MIGRATIONS_DIR / "0364_create_local_track_decoded_lengths.sql").read_text(encoding="utf-8")
    assert source.startswith("-- depends on: 0043_create_local_track_waveform_peaks.sql\n")
    sql = _normalized_sql(source)
    assert (
        "track_file_id bigint primary key references library.local_track_files(id) on delete cascade" in sql
    )
    for column in ("file_size_bytes bigint not null", "modified_at_ns bigint not null",
                   "sample_rate integer not null", "frame_count bigint not null"):
        assert column in sql
    assert "grant select, insert, update on library.local_track_decoded_lengths to album_haven_app" in sql
    assert "grant select on library.local_track_decoded_lengths to album_haven_readonly" in sql
    assert "grant delete" not in sql
    assert "update library." not in sql and "insert into" not in sql, "the migration changes no rows"


def test_one_file_levels_are_one_row_per_track_file_validated_by_its_size_time_and_analyzer():
    """A one-file album's loudness is measured once in the background and kept while the file is unchanged."""
    source = (MIGRATIONS_DIR / "0466_create_local_track_file_levels.sql").read_text(encoding="utf-8")
    assert source.startswith("-- depends on: 0403_queue_albums_without_an_artist.sql\n")
    sql = _normalized_sql(source)
    assert "track_file_id bigint primary key references library.local_track_files(id) on delete cascade" in sql
    for column in ("file_size_bytes bigint not null", "modified_at_ns bigint not null",
                   "analyzer_version text not null", "frame_count integer,", "levels bytea,", "problem text,",
                   "(levels is not null and frame_count > 0 and octet_length(levels) = frame_count and problem is null)",
                   "or (levels is null and frame_count is null and char_length(problem) between 1 and 1024)"):
        assert column in sql
    assert "grant select, insert, update on library.local_track_file_levels to album_haven_app" in sql
    assert "grant select on library.local_track_file_levels to album_haven_readonly" in sql
    assert "revoke all on table library.local_track_file_levels from public" in sql
    # The app is granted no delete because it never deletes there; the cascade removes a gone file's levels.
    assert "grant delete" not in sql
    services = Path(__file__).parents[2] / "music_app"
    assert not [path for path in services.rglob("*.py")
                if "delete from library.local_track_file_levels" in path.read_text(encoding="utf-8").casefold()]
    # Measuring jobs share the enrichment queue, keyed by their file; the one-time backfill only inserts them.
    assert ("add column if not exists local_track_file_id bigint references library.local_track_files(id)"
            " on delete cascade") in sql
    assert "check (target_kind in ('artist', 'album', 'track_file'))" in sql
    assert ("on ops.metadata_enrichment_jobs (library_id, local_track_file_id, job_kind) where state in ('queued',"
            " 'leased', 'retry_wait') and local_track_file_id is not null") in sql
    assert sql.count("insert into") == 1 and "insert into ops.metadata_enrichment_jobs" in sql
    # Every album decided as one file holding its whole release, whatever its format, with or without a waiting
    # Edits Queue row, behind the albums the matcher queues from now on.
    assert "'whole_release_in_one_file' = any(decision.signals)" in sql and "corrections" not in sql
    assert "'one_file_backfill', 'queued', 0," in sql
    assert "update library." not in sql and "delete from" not in sql, "no row changes but the queued jobs"


def test_musicbrainz_info_migration_adds_provenance_group_credit_and_bounded_release_suggestions():
    """MusicBrainz Info (0427): who chose an album's identity and when, a release group's own credit, and at most
    five stored release suggestions per album, re-keyed with the album. Additive: no backfill, no gallery trigger."""
    sql = (MIGRATIONS_DIR / "0427_store_musicbrainz_info_choices.sql").read_text(encoding="utf-8")
    lowered = " ".join(sql.lower().split())
    assert sql.startswith("-- depends on: 0424_mark_split_label_albums_not_the_gallery.sql")
    for table in ("library.local_album_artist_identities", "library.local_album_musicbrainz_releases"):
        assert f"alter table {table} add column if not exists decided_by_account_id bigint" in lowered
        assert f"alter table {table} add column if not exists decided_at timestamptz" in lowered
    assert "alter table integration.musicbrainz_release_groups add column if not exists artist_credit jsonb" in lowered
    assert "create table if not exists library.local_album_musicbrainz_release_suggestions" in lowered
    assert "rank smallint not null check (rank between 1 and 5)" in lowered
    assert "primary key (library_id, album_key, rank)" in lowered
    assert "on update cascade on delete cascade" in lowered
    assert "references integration.musicbrainz_release_groups(mbid)" in lowered
    for forbidden in ("update library.", "insert into", "create trigger", "gallery_projection"):
        assert forbidden not in lowered, forbidden


def test_discogs_release_link_migration_keeps_one_answer_per_discogs_release():
    sql = (MIGRATIONS_DIR / "0446_add_discogs_release_musicbrainz_releases.sql").read_text(encoding="utf-8")

    assert "create table if not exists integration.discogs_release_musicbrainz_releases" in sql
    assert "discogs_release_id bigint primary key references integration.discogs_releases(id) on delete cascade" in sql
    assert "check (state in ('found', 'not_found'))" in sql
    assert "check (how in ('url_relation', 'tracks'))" in sql
    assert "check ((state = 'found') = (release_mbid is not null and how is not null))" in sql
    # Which Discogs releases name a MusicBrainz release, read by that release.
    assert ("create index if not exists discogs_release_musicbrainz_releases_release_mbid_idx\n"
            "  on integration.discogs_release_musicbrainz_releases (release_mbid);") in sql
    # Each row is asked for by the matcher; the migration backfills nothing.
    assert "insert into" not in sql


def test_editions_musicbrainz_lacks_migration_adds_the_reasons_the_fact_and_queues_unfound_artists_once():
    sql = (MIGRATIONS_DIR / "0452_record_editions_musicbrainz_lacks.sql").read_text(encoding="utf-8")

    assert sql.startswith("-- depends on: 0438_version_discogs_lookup_searches.sql")
    # 0419's reasons are kept and one is added.
    for reason in ("'no_title_match'", "'credit_disagrees'", "'artist_unsure'", "'musicbrainz_unresolved'",
                   "'musicbrainz_tracklist_malformed'", "'order_differs'", "'discogs_artist_only'",
                   "'musicbrainz_tracks_missing'", "'no_artist_found'"):
        assert reason in sql
    assert "check (mb_needs_update is null or mb_needs_update in ('discogs_edition', 'files_edition'))" in sql
    # The only write: one queued lookup per artist neither provider found, insert-only and idempotent.
    assert sql.casefold().count("insert into") == 1
    assert "insert into ops.metadata_enrichment_jobs" in sql and "on conflict do nothing;" in sql
    for forbidden in ("update library.", "delete from", "create trigger", "create or replace function"):
        assert forbidden not in sql.casefold(), forbidden


def test_file_runs_migration_adds_one_bounded_list_per_decision_and_one_cause_and_changes_no_row():
    sql = (MIGRATIONS_DIR / "0479_name_the_songs_each_file_of_an_album_holds.sql").read_text(encoding="utf-8")

    assert sql.startswith("-- depends on: 0452_record_editions_musicbrainz_lacks.sql")
    assert sql.count("add column if not exists file_runs jsonb not null default '[]'::jsonb") == 3
    assert sql.count("jsonb_array_length(file_runs) <= 500") == 3
    # 0410's causes are kept and one is added.
    assert "in ('alphabetical_order', 'titles_on_wrong_files', 'songs_exchanged')" in sql
    for forbidden in ("insert into", "update library.", "delete from", "create trigger", "create or replace function"):
        assert forbidden not in sql.casefold(), forbidden


def test_crossed_titles_migration_allows_one_cause_with_files_in_order_and_changes_no_row():
    name = "add constraint local_album_musicbrainz_releases_track_order_check check ("
    before, sql = ((MIGRATIONS_DIR / file).read_text(encoding="utf-8").split(name)[1].split(";")[0] for file in (
        "0410_decide_no_release_for_copy_albums.sql", "0970_store_crossed_titles_of_an_album_in_order.sql"))
    added = " or match_quality = 'order_exact' and track_order_cause = 'titles_on_wrong_files'"

    assert added in " ".join(sql.split())
    assert " ".join(sql.split()).replace(added, "") == " ".join(before.split()), "every other condition is 0410's"
    whole = (MIGRATIONS_DIR / "0970_store_crossed_titles_of_an_album_in_order.sql").read_text(encoding="utf-8")
    assert whole.startswith("-- depends on: 0479_name_the_songs_each_file_of_an_album_holds.sql")
    for forbidden in ("insert into", "update library.", "delete from", "create trigger", "create or replace function"):
        assert forbidden not in whole.casefold(), forbidden


def test_richer_discogs_titles_migration_watches_the_match_pairing_and_the_artist_identity():
    sql = (MIGRATIONS_DIR / "0455_compare_richer_discogs_titles.sql").read_text(encoding="utf-8")

    assert sql.startswith("-- depends on: 0404_compare_discogs_only_albums.sql")
    assert "after update of discogs_release_id, track_pairing on library.local_album_discogs_releases" in sql
    assert "after update of state, discogs_release_id, track_pairing on library.local_album_discogs_lookups" in sql
    assert sql.count("execute function library.mark_discogs_correction_album();") == 2
    # 0404's function stays as it is, and the one-time marks are 0456's: its only function marks the albums an
    # artist identity or match change names, keyed, and nothing else writes.
    assert "create or replace function library.mark_discogs_correction_album" not in sql
    assert sql.count("create or replace function") == 1
    assert sql.count("insert into library.musicbrainz_correction_refresh_marks") == 2
    assert sql.count("insert into") == 2
    for table in ("local_album_artist_identities", "local_artist_musicbrainz_matches"):
        assert f"after insert or delete on library.{table}" in sql, table
    assert "when (old.artist_mbid is distinct from new.artist_mbid)" in sql
    for forbidden in ("update library.", "delete from"):
        assert forbidden not in sql, forbidden


def test_a_rebuilt_musicbrainz_label_input_keeps_every_input_an_earlier_migration_watched() -> None:
    inputs: set[tuple[str, str]] = set()
    definitions = 0
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        body = re.search(
            r"create or replace function library\.musicbrainz_label_input\(.*?as \$\$(.*?)\$\$;",
            path.read_text(encoding="utf-8"), re.DOTALL)
        if body is None:
            continue
        definitions += 1
        found = {(watched, column)
                 for watched, reads in re.findall(r"when '(\w+)' then(.*?)(?=\n    when '|\Z)", body[1], re.DOTALL)
                 for column in re.findall(r"row_value ->>? '(\w+)'", reads) or [""]}
        lost = inputs - found
        # 0450 and 0454 were rebuilt without 0439's inputs and are applied already; 0501 watches them again.
        # 0958 was written without 0524's two tables; 0980 watches them again.
        if path.name[:4] not in {"0450", "0454", "0958"}:
            assert not lost, f"{path.name} no longer watches {sorted(lost)}"
        inputs |= found
    assert definitions >= 8
