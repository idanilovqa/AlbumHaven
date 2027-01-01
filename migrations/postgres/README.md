# Postgres Migrations

A statement that adds a `jsonb` column or writes `library.libraries.metadata` carries a comment directly above it naming the one entity a value belongs to, such as `-- jsonb-bound: per album`; a missing comment, or a unit meaning the whole library (`library`, `whole library`, `library-wide`, `all albums`), fails `tests/py/test_postgres_migrations.py` for every migration numbered above 0293, except the already-applied or already-merged files frozen in `tests/py/jsonb_bound_frozen_exceptions.txt`, a list that only shrinks.

## User-action provenance

Migrations and backfills must never invent a user action from existing data.
An existing cover path or remote URL does not prove that a user selected it in
the app. Migration 0041's blanket `cover_selection_origin = 'user'` assignment
is a historical error, not a precedent. Do not rewrite that migration or its
ledger checksum. Correct proven inherited contamination with an additive,
auditable repair. Existing flags cannot distinguish actual historical selections
from migration backfills. The owner authorized replacing undersized legacy covers
regardless of those flags: the next repair run requires both dimensions to meet
2000 pixels, then the automatic minimum returns to 1200. New explicit in-app
selection provenance retains manual protection. Never reset all user-cover
ownership flags as a repair shortcut; guard each replacement against concurrent
manual selections.

`0088_add_active_physical_parent_index.sql` adds a nonunique partial expression
index for active files grouped by root and normalized immediate parent. It
changes no catalog rows or media. Existing large databases should prebuild the
same exact index with `CREATE INDEX CONCURRENTLY` in autocommit before ordinary
migration application; never run concurrent index creation inside the migration
transaction. Verify the exact target, index definition, validity and readiness
before rollout. A failed concurrent build requires investigation and removal of
only the exact invalid index before retry. Application rollback can retain this
additive index; optional later removal uses `DROP INDEX CONCURRENTLY` after
checking rollout dependencies. Do not rewrite migration ledger history.

`0087_library_source_indicators.sql` is the byte-identical canonical name for
the historical `0080_library_source_indicators.sql` collision. The only accepted
alias checksum is `e1a292e50a08e4043d2ce3ceda13b87ad90462deb898590c147bab492a01b5e1`.
Isolated/demo migration readers resolve this alias in memory, without replaying
SQL or changing historical ledger rows. Other unknown identities and checksum
conflicts remain errors. Fresh databases record the canonical filename.

Existing sandbox deployments require the checksum-aware deployment controller
before using this checkout. Keep that controller during rollback to older
checkouts; its reverse alias is independent of the selected source. The alias
does not authorize rollback across other missing migrations, ledger rewriting,
or automatic reconciliation of incomplete production history.

This directory contains repo-owned Postgres SQL migrations for Album Haven.

Migration `0065_native_player_component_provenance.sql` permits an optional
`native_components` array in structured player styles and recent sets. Its unique
values are `surface`, `controls`, `waveform`, and `handles`. An omitted or empty
array means every component is explicitly customized, preserving older saved
styles. Named components retain the native player treatment until edited; their
stored color groups remain complete editor values. The account Appearance API
validates and round-trips this field with the existing revisioned preferences.
The migration replaces the existing JSON validator without changing columns,
saved rows, capabilities, or function privileges.

Migration `0066_allow_appearance_panel_outline.sql` permits an optional
`panel_outline` RGB color or JSON null in interaction overrides. Omitted values
retain the default outline. It replaces only the aggregate shape constraint,
preserving existing rows, other validation, and function privileges.

Migration `0067_add_scanned_exception_candidate_index.sql` adds a partial index
for active files tagged Interview or Non-album rarity, including the accepted
non-hyphenated alias. The Loose Tracks query uses a separate candidate branch
with the matching predicate, preserving the album-name index from `0045`.
Final classification still honors explicit exception overrides, including clears.
The migration changes no saved rows or privileges.

Use lowercase, zero-padded filenames and apply them in lexical order:

```text
0001_create_current_stack_schemas.sql
0002_create_local_mbid_assertions.sql
0003_add_local_mbid_projection_provenance.sql
0004_add_lastfm_backfill_identities.sql
0005_add_policy_context_hooks.sql
0006_scope_lastfm_sync_identities.sql
0007_scope_cover_lookup_task_identities.sql
0008_scope_saved_loop_identities.sql
0009_create_user_discovery_preferences.sql
0010_create_virtual_artist_snapshots.sql
0011_create_log_history.sql
0012_create_discovery_lookup_snapshots.sql
0013_create_virtual_release_snapshots.sql
0014_update_bootstrap_owner_nominem.sql
0015_create_local_artist_family_links.sql
0016_grant_local_artist_family_link_delete.sql
0017_create_e2e_problematic_fixture_seeds.sql
0018_repair_saved_loop_relations.sql
0019_create_local_album_featured_artists.sql
0020_grant_runtime_delete_privileges.sql
0021_add_problematic_file_generated_projection.sql
0022_fix_lastfm_pending_scrobble_conflict_identity.sql
0023_link_local_track_files_to_library_roots.sql
0024_add_library_search_trigram_indexes.sql
0025_grant_local_album_featured_artist_delete.sql
0026_create_album_ratings.sql
0027_repair_cover_lookup_task_delete_grant.sql
0028_repair_cover_lookup_task_conflict_identity.sql
0029_repair_lastfm_session_conflict_identity.sql
0030_drop_log_history.sql
0031_add_problematic_active_track_index.sql
0032_expand_problematic_active_track_index.sql
0033_repair_section14_album_identity_corruption.sql
0034_reconcile_semantic_local_albums.sql
0035_enforce_semantic_local_album_identity.sql
0036_add_problematic_candidate_index.sql
0037_add_problematic_track_candidate_index.sql
0038_add_problematic_required_text_candidate.sql
0039_repair_semantic_album_reconciliation_delete_grants.sql
0040_repair_ignored_repairs_delete_grant.sql
0041_create_local_album_cover_candidate_snapshots.sql
0042_track_distinct_cover_improvement_alerts.sql
0043_create_local_track_waveform_peaks.sql
0044_create_tag_edit_intents.sql
0045_add_non_album_candidate_index.sql
0046_add_local_auth_lifecycle.sql
0047_add_auth_preauth_tokens.sql
0048_add_password_reset_transactions.sql
0049_enforce_single_use_password_reset_exchange.sql
0050_add_security_audit_cleanup_index.sql
0051_add_auth_throttle_cleanup_index.sql
0052_add_managed_account_invitations.sql
0053_create_user_appearance_preferences.sql
0054_add_appearance_palettes_and_player_colors.sql
0055_waveform_recent_colors.sql
0056_compact_player_appearance_profiles.sql
0057_aggregate_appearance_workspace.sql
0058_album_details_appearance.sql
0059_alert_appearance_family.sql
0060_player_aware_interaction_outline.sql
0061_create_missing_album_removal_function.sql
0062_narrow_readonly_account_privileges.sql
0063_replace_missing_album_removal_lock_snapshot.sql
0064_grant_library_membership_delete.sql
0065_native_player_component_provenance.sql
0066_allow_appearance_panel_outline.sql
0067_add_scanned_exception_candidate_index.sql
0068_scoped_saved_loop_orders.sql
0069_scoped_operational_log_versions.sql
0070_appearance_loop_control_style.sql
0071_allow_harbor_mint_appearance_palette.sql
0072_measured_local_listen_sessions.sql
0073_preserve_measured_listen_history.sql
0074_create_saved_loop_waveform_peaks.sql
0075_appearance_device_sections.sql
0076_docked_compact_player_behavior.sql
0077_allow_parchment_pine_appearance_palette.sql
0078_add_compact_player_motion_and_floating_edge.sql
0079_docked_compact_player_regular_style.sql
0080_user_client_layout_preferences.sql
0081_grant_move_policy_settings_delete.sql
0082_preserve_relations_for_missing_album_removal.sql
0083_add_album_raw_artist_search_index.sql
0084_create_local_artist_search_projection.sql
0085_add_stale_track_file_candidate_index.sql
0086_create_root_gallery_projection.sql
0087_library_source_indicators.sql
0088_add_active_physical_parent_index.sql
0089_allow_gallery_projection_featured_kind.sql
0090_patch_local_artist_search_projection.sql
0091_add_gallery_projection_artist_lookup_indexes.sql
0092_add_locale_independent_search_prefilter.sql
0093_add_duplicate_identity_lookup_index.sql
0094_stage_gallery_projection_publication.sql
0095_add_root_preview_artist_order_index.sql
0096_create_generated_preview_storage.sql
0097_repair_generated_preview_inventory_path_constraint.sql
0098_track_generated_preview_current_path.sql
0099_reconcile_cover_lookup_notification_album_identities.sql
0100_archive_invalid_featured_track_cover_notifications.sql
0101_create_local_album_identity_transitions.sql
0102_narrow_synthetic_unknown_album_identity_guard.sql
0103_repair_synthetic_unknown_cover_task_identities.sql
0104_create_playback_claims.sql
0105_add_playback_claim_handoffs.sql
0106_create_android_artifact_access.sql
0107_add_android_device_key_signer.sql
```

Section 3 owns the first baseline schema migration. Do not add future-feature reservation schemas here. Phase 6 migration files should stay current-stack scoped and target app-owned durable data for `album_haven_core`.

`0011_create_log_history.sql` records the former Postgres Log History design. `0030_drop_log_history.sql` removes that table after the owner rejected database persistence for diagnostic history. Keep both migrations unchanged and apply them in order. The live runtime has no Postgres Log History seam. FastAPI exposes only a bounded process-memory snapshot, and the browser owns durable Log History in origin/profile-scoped IndexedDB.

`0033_repair_section14_album_identity_corruption.sql` is a bounded data repair. It merges only exact legacy base-key/year-key album twins with matching library, artist, normalized title, release year, and blank edition, and repairs only the literal malformed empty-ID3 artist projection `['']` when the tracks identify one real artist and one same-title/year destination album. Ambiguous malformed projections are left untouched and reported as migration warnings.

`0034_reconcile_semantic_local_albums.sql` is the one-time full dependency-graph repair for album rows that share one normalized library, canonical artist, title, release year, and edition. Explicit separate-release markers are preserved; blank or whitespace-only album-artist tags fall back to the canonical artist name.

`0035_enforce_semantic_local_album_identity.sql` adds the row-local `semantic_identity_discriminator` and an immediate `NULLS NOT DISTINCT` partial unique index. Ordinary albums use the empty discriminator, while an exact pre-existing separate-release marker assigns each row its `album_key`. Because uniqueness is immediate, a marker must be written before inserting a second otherwise-identical explicit release. Marker removal is rejected atomically while duplicate rows still depend on it. Full scan publication relies on this index instead of running a full-library duplicate validation pass.

`0036_add_problematic_candidate_index.sql` and `0037_add_problematic_track_candidate_index.sql` add narrow covering indexes for cold Problematic Files candidate discovery. Migration `0038_add_problematic_required_text_candidate.sql` upgrades both fresh and already-migrated databases with a small partial index for files whose generated album, album-artist, artist, or title projection is blank. Candidate discovery unions those rare album identities into the main narrow result without evaluating four text expressions across every active file or reading wide metadata/path payloads.

`0039_repair_semantic_album_reconciliation_delete_grants.sql` restores only the two runtime `DELETE` privileges needed by semantic-album reconciliation on upgraded databases whose migration ledger omitted `0020_grant_runtime_delete_privileges.sql`. It grants `album_haven_app` access to `library.ignored_versions` and `library.manual_versions` without changing readonly or unrelated privileges.

`0040_repair_ignored_repairs_delete_grant.sql` restores the runtime `DELETE` privilege needed to replace legacy ignored-repair rows atomically on upgraded databases whose migration ledger omitted `0020_grant_runtime_delete_privileges.sql`. It grants only `library.ignored_repairs` deletion to `album_haven_app`.

`0041_create_local_album_cover_candidate_snapshots.sql` adds the album-scoped Postgres snapshot for up to 24 durable remote cover candidates, search-generation status, and automatic-improvement review revisions. It also classifies legacy albums with existing local or remote covers as user-controlled and grants the application and migrator only the bounded read-and-upsert privileges needed by the snapshot repository.

`0042_track_distinct_cover_improvement_alerts.sql` records the stable candidate ID behind the latest automatic-improvement alert. Repeated automatic generations that rediscover that same candidate do not create another unseen alert; a later distinct qualifying candidate does.

`0043_create_local_track_waveform_peaks.sql` adds a compact, track-file-scoped cache for generated stereo waveform peaks. File stat and scan-owned content validators plus the analyzer version invalidate stale results; the table never exposes or duplicates raw media.

`0044_create_tag_edit_intents.sql` adds the durable cross-boundary journal for Edit Tags. Each row records old and requested per-path values before media I/O; unfinished rows are reconciled against real files before startup hydration, and terminal completion is committed with the canonical inventory mutation. The application and migrator retain their bounded journal privileges, while the migration explicitly revokes readonly `SELECT` because the rows contain private paths and tag snapshots.

`0045_add_non_album_candidate_index.sql` adds a narrow partial index for active track files whose generated album marker identifies a non-album candidate, keeping that cold discovery path off the full active-file set.

`0046_add_local_auth_lifecycle.sql` adds normalized managed-account identity and contact fields, focused credentials, hashed reset tokens, durable throttles, bounded revocable sessions, append-only security audit events, and a durable mail outbox. Existing accounts receive unique transitional `pending-account-*` identities with non-routable `.invalid` contact addresses for later owner reconciliation, and all legacy sessions are hashed and explicitly revoked rather than promoted into Phase 7 authentication. Named foreign-key and runtime lookup indexes support the lifecycle queries; explicit application and migrator grants preserve role separation, while readonly access is revoked from secret-adjacent auth and delivery tables.

`0047_add_auth_preauth_tokens.sql` adds short-lived, purpose-bound login preflight state for one-time CSRF enforcement. Only SHA-256 token hashes are stored; consumed and expired rows are queryable for bounded cleanup, and the runtime role receives only the privileges needed to issue, consume, and clean up this state.

`0048_add_password_reset_transactions.sql` adds short-lived, hashed clean-URL reset transactions so raw emailed reset tokens leave the browser address bar before a password is submitted.

`0049_enforce_single_use_password_reset_exchange.sql` makes each emailed password-reset token exchangeable only once. It retains the earliest transaction if a pre-release database contains duplicate exchanges, then enforces the invariant with a unique index.

`0050_add_security_audit_cleanup_index.sql` adds the global UTC timestamp and ID index used by the migrator-owned bounded audit-retention command. It grants no runtime deletion privilege; `album_haven_app` remains append-only for security audit events.

`0051_add_auth_throttle_cleanup_index.sql` adds the expiry and ID index used by the bounded throttle cleanup command. It does not expand privileges; the runtime role already owns the narrow delete permission required to remove expired HMAC-keyed buckets.

`0053_create_user_appearance_preferences.sql` adds two optional RGB background overrides keyed directly by account ID. The primary key also supports account-scoped reads; a null value preserves each surface's existing default. Both values update together. The application role receives only select, insert, and update, while account deletion cascades to preferences. No new sequence, bootstrap-owner lookup, or file-backed fallback is introduced.

`0054_add_appearance_palettes_and_player_colors.sql` extends account appearance with a validated palette ID, one of three panel companions, and an optional complete player-background/waveform-fill/waveform-edge color group. Existing custom background rows remain unchanged. Palette selection excludes conflicting legacy colors, and legacy background writes preserve the player group. Existing account-keyed table privileges and index cover these additions; no new sequence or grant is required.

`0055_waveform_recent_colors.sql` adds a per-account newest-first history of up to five distinct waveform colors. It seeds only persisted custom fill and edge values when adding the column. A bounded immutable helper deduplicates ordered candidates during the same account upsert; explicit selections merge with current server history instead of replacing it with a client snapshot. Constraints reject invalid RGB, null members, duplicates, oversized or multidimensional arrays. Only app and migration roles receive helper execution privileges; existing table grants remain sufficient.

`0056_compact_player_appearance_profiles.sql` adds the Docked/Floating Compact Player choice and scopes Appearance rows by trusted client profile. Existing account rows become `desktop` without changing their saved colors, palette, player group, or waveform history; web desktop and Tauri share that profile. Composite account/profile ownership prevents cross-profile collisions, while constraints reserve independent `mobile`, `tv`, and `apple` rows for future clients. Existing table grants remain sufficient and no client-controlled account or profile field is introduced.

`0057_aggregate_appearance_workspace.sql` stores the revisioned Main elements, Player & Seekbar, and Selection accent workspace in one account/profile row. It migrates the legacy accent and custom player colors, bounds complete player history to five sets, and supplies the conditional-save revision used to prevent lost updates.

`0058_album_details_appearance.sql` adds the account-owned Album Details layout and currently-playing perimeter-animation choices to that same revisioned appearance row. Closed constraints preserve the three approved layouts and enabled/disabled motion choices; no separate preference store or client-selected owner/profile key is introduced.

`0059_alert_appearance_family.sql` adds the account-owned curated alert-family choice to the revisioned appearance row. The closed `ember`, `signal`, and `quiet` values coordinate Error, Warning, and Info treatments; `ember` preserves the approved default red-black alert style.

`0060_player_aware_interaction_outline.sql` replaces the legacy Item hover border and Keyboard focus keys with one source-aware `item_outline` object. Existing rows preserve the visible focus color first, fall back to the hover-border color, and otherwise use the automatic source. Reruns rewrite only rows that still carry either legacy key. The replacement constraint accepts the four retained interaction colors plus the closed automatic, theme, player, or custom outline contract.

`0061_create_missing_album_removal_function.sql` moves confirmed missing-album deletion behind a bounded security-definer function. The application role can execute the function without receiving direct delete privileges on library inventory tables.

`0062_narrow_readonly_account_privileges.sql` removes table-wide readonly access to account identity data and restores only the non-private operational columns needed for approved verification. The sanitized security-audit table remains readable under the deployment's operator-access policy.

`0063_replace_missing_album_removal_lock_snapshot.sql` acquires the inventory publication lock in a separate statement before the volatile missing-album removal function reads inventory. A removal that waits for a publisher sees its committed active files before deciding whether deletion is allowed. The function retains its original guards, result shape, security-definer scope, and execution grants.

`0064_grant_library_membership_delete.sql` grants the application role `DELETE` only on `library.library_memberships` so the existing authorized access-removal transaction can complete. Other runtime and readonly privileges are unchanged.

`0081_grant_move_policy_settings_delete.sql` grants the application role the scoped `DELETE` privilege required when root-setting saves replace move-policy rows in one transaction.

`0082_preserve_relations_for_missing_album_removal.sql` replaces the bounded missing-album removal function without marking the relation projection stale. The function deletes only track files already marked stale, while relation sources include only active files, so the active relation projection remains valid. The inventory mutation revision still advances atomically.

`0083_add_album_raw_artist_search_index.sql` adds the concurrent trigram index used to prefilter raw album-artist arrays before exact JSON element matching.

`0084_create_local_artist_search_projection.sql` adds the library-scoped,
normalized exact-artist lookup published atomically with relation readiness.
Its B-tree covers the library-and-canonical-name scope lookup in normalized-key
order. The runtime role can read the table and invoke only the bounded
replacement function; it has no direct table-write privileges.

`0099` through `0107` are unreleased branch migrations.
Their presence in a
working checkout or sandbox does not establish that a deployment ledger has
recorded them. Release rollout must apply and checksum them in lexical order
before starting the matching application version. Run `0083` outside an
explicit transaction because it uses `CREATE INDEX CONCURRENTLY`; record its
ledger entry only after PostgreSQL reports the index valid. Apply `0084`
transactionally, then let normal relation readiness publish the first matching
artist-search projection. Migrations `0087` and `0088` add library-source
indicator storage and the active physical-parent lookup index respectively.
Migration `0091_add_gallery_projection_artist_lookup_indexes.sql` adds
library/scope/artist/ordinal indexes for anchored root-gallery lookup and
artist-boundary reads without changing projection rows or runtime privileges.
Apply `0091` transactionally during a controlled migration window because its
ordinary index builds can briefly block projection writes; reads remain
available.

`0092_add_locale_independent_search_prefilter.sql` adds an immutable UTF-8 hex
normalizer and two ordinary GIN trigram indexes for track-title and private-path
search. Apply it transactionally during a controlled migration window: reads
remain available, but the index builds briefly block writes to
`library.local_tracks` and `library.local_track_files`. Roll back the matching
application query first, then drop the two indexes and finally drop
`library.search_utf8_hex(text)`.

Rollback is migration-specific. Revoke the `0081` delete grant only after the
root-setting writer is rolled back. Restore the `0063` missing-album function to
undo `0082`; confirmed deletions are not reversible, and restoring `0063`
intentionally makes subsequent removals mark relation data stale. Drop the
`0083` index concurrently; search stays correct on the slower scan path. Drop
both `0091` indexes to roll back that migration; anchored lookup remains
correct on the slower scan path. Roll back the projection-reading application
code before dropping the `0084`
function and table, preventing a relation-ready process from querying an absent
table. Keep the live-SQL fallback for absent, stale, or incompatible projection
readiness throughout rollout and rollback.

Set `PGPASSFILE` when passwordless local automation is required. Keep migration SQL idempotent and review query plans for index-sensitive changes.

Migration `0085_add_stale_track_file_candidate_index.sql` indexes the generated stale-file predicate used by missing-album discovery. It avoids scanning every active file when the stale set is empty or small. The partial index is maintained by PostgreSQL as files become stale or return; it changes no rows, result semantics, or privileges. Older application versions remain compatible. Rollback removes only this index through a subsequent migration.

This ordinary transactional index build allows reads but temporarily blocks writes to the track-file table. Apply it during a controlled migration window before starting application writers.

Migration `0100_archive_invalid_featured_track_cover_notifications.sql` archives only notification tasks that migration `0099` incorrectly reconciled from a synthetic one-track featured-artist album to an unrelated multi-track album. It changes the task source family so old and new application versions omit the notification, records the exact reason and former source family for rollback, and preserves task rows and candidate snapshots. Reruns are idempotent. Rollback restores `metadata.source_family` from `album_identity_reconciliation_repair.previous_source_family` and removes the two repair keys.

Migration `0101_create_local_album_identity_transitions.sql` adds append-only album identity lineage for scan, watcher, and structural-edit moves. Migration `0102_narrow_synthetic_unknown_album_identity_guard.sql` keeps valid VA and known-artist loose-track successors while excluding the synthetic `Unknown Artist / Unknown Album` catch-all. Migration `0103_repair_synthetic_unknown_cover_task_identities.sql` repairs only legacy cover tasks with complete active paths and one exact artist/title/year target; ambiguous rows remain unchanged.

Migration `0104_create_playback_claims.sql` adds the durable, account-and-library-
scoped playback ownership lease used by web and mobile clients. PostgreSQL stores
only the 32-byte digest of each renewable claim token; the raw credential is not
persisted. The table is additive, and older application versions leave it unused.

Migration `0105_add_playback_claim_handoffs.sql` extends each claim with four
nullable fields: the one-time handoff ID, 32-byte handoff-token digest, 32-byte
completion fingerprint, and handoff expiry. Its constraint requires all four
fields to be null or present together and validates both digests. These fields
hold short-lived ownership-transfer state only; they do not add credentials or
metadata markers to listen history.

Apply `0104` and then `0105`, with their checksums recorded, before starting an
application version that reads or writes playback claims or reload handoffs.

Migration `0202_create_playback_last_played.sql` adds one keyed record per account
and library: the song a claim last played and the place it was last heard at, once
no client can take that claim up any more. Play here continues it; any start and
sign-out remove it. It stores no holder, token or credential. The table is
additive, and older application versions leave it unused.
Existing application versions remain compatible with both additive migrations.
For rollback, stop or roll back the claim-aware application before changing this
schema. Prefer retaining the table and nullable columns: expired claim and
handoff rows are harmless, while rewriting or removing an applied migration
would invalidate ledger history. Dropping the table discards only transient
ownership leases, not listen-history rows, but must not occur while any running
application depends on durable ownership.

Migration `0203_create_track_references.sql` adds `library.track_references`: one
random 22-character reference per track file of a library, so pages, the player
and the streaming socket can name a track without its file path. The runtime
role may only read and insert. `0204_backfill_track_references.sql` names every
track file of the inventory once and writes nothing else; it is idempotent.
Both are additive; older application versions leave the table unused.

Migration `0106_create_android_artifact_access.sql` adds two additive tables for
attested Android update downloads. `app.android_artifact_challenges` holds only the
SHA-256 of each single-use, two-minute attestation or request nonce, bound to the
account, session, channel and purpose. `app.android_device_keys` holds the attested
public key (SubjectPublicKeyInfo DER), its digest and security level per account and
channel; no private key, token or certificate chain is stored. Older application
versions leave both tables unused. For rollback, roll back the application first;
retaining the tables is harmless, and dropping them only forces every device to
attest again.

Migration `0107_add_android_device_key_signer.sql` adds the nullable
`signing_certificate_sha256` (32 bytes) to `app.android_device_keys`: the allowed
signing certificate a key's attestation matched. The server rechecks it, and the
key's security level, against the current configuration on every signed request
and download. It is a separate migration rather than an edit of `0106`, whose
checksum sandboxes may already have recorded. Existing rows keep null; nothing is
inferred for them, so those devices are refused until the app attests again. The
table's existing grants cover the column. For rollback, roll back the application
first; the column can stay.

Migration `0299_create_android_attestation_revocations.sql` adds
`app.android_attestation_revocations`, the revoked attestation certificate serials
(lowercase hex, keyed by serial, from Google's status list or the operator), and
`app.android_attestation_revocation_sources`, which records when Google's list was
last imported; a server configured to use that list fails closed until it has a row. It replaces the status file the server parsed on every attest request. The
application role may read both tables and insert into them: when the list is configured but
has never been loaded, startup imports the old file once, off the request path, and records it.
`scripts/android_attestation_revocations.py` makes later updates through the migrator role. For rollback, roll back the application first
(the older version reads the file again); the tables can stay.

Migration `0309_create_cover_lookup_pasted_images.sql` adds
`library.cover_lookup_pasted_images`: the images a signed-in user pasted into an album's Cover Look Up
(PASTED IMAGES), keyed by account, album and content hash, so they are shown again on the next opening. Only
the pasting account reads its rows. The application keeps at most 10 per account and album (an eleventh
drops the oldest), 32 MB each, and removes a row when its card is deleted, when it is saved as the album
cover, or after 7 days unused (found through the `last_used_at` index); deleting the album or the account
cascades. For rollback, roll back the application first; the table can stay or be dropped.

Migration `0310_key_problematic_items_by_track_path.sql` adds a GIN expression index on
`library.problematic_index_items (item -> 'track_paths')`, so Loose Tracks reads, per track path, whether
Problematic Files lists a track and with which reasons (never the whole list), and the nullable
`progress_done`, `progress_total`, `progress_after`, `build_started_at` and `build_horizon` columns on
`library.non_album_track_store_state`. The one-time Loose Tracks store build writes them with each committed
batch: the page's "Preparing Loose Tracks… N%" note reads the first two, and a build a restart stopped
continues after `progress_after` with its first start's time and horizon instead of reading the library again.
It also adds `local_track_files_active_scanned_loose_exception_idx`, a partial index with the loader's exact
scanned-exception predicate (0067's leaves out Custom Collection), so the one-time build finds its candidate
tracks through indexes (0045, 0294 and this one) and reads only those, never every track.
It changes no rows; the tables' existing grants cover both. For rollback, roll back the application first;
the index and columns can stay unused.

Migration `0321_mark_track_file_updates_per_statement.sql` runs four `library.local_track_files` UPDATE
triggers once per statement over transition tables instead of once per row: the relation journal
(`local_files_relation_dirty_update`), the gallery invalidation (`gallery_source_update`), the loose-track
marks (`local_track_files_loose_track_updated`) and the text-correction mirror
(`local_track_files_sync_text_corrections_update`). Each compares the changed rows column by column and marks
each album, loose track or library once, writing the same marks the per-row triggers wrote. A rescan that
marks a removed root's files missing no longer rewrites one album's journal row once per file. Inserts and
deletes keep their per-row triggers. It changes no rows. For rollback, run the per-row trigger definitions
from 0086, 0108, 0116 and 0295 again.

Migration `0319_index_album_cover_paths.sql` adds the partial index `local_albums_cover_path_idx` on
`library.local_albums (library_id, cover_path)`. When the local cover inventory publishes a folder's images
with their hashes, the application records `metadata.cover_file_hash` (the image's path and hash) on the
albums whose `cover_path` is one of those images, found through this index. Gallery and Album Details cover
addresses use it as their revision when `cover_revision` is empty; it is not a cover revision, and cover
ownership and selection never read it. The migration changes no rows. For rollback, roll back the
application first; the index can stay unused and the recorded hashes are ignored.

Migration `0317_keep_problematic_track_paths_index_without_pending_list.sql` turns GIN fast update off
for `library.problematic_index_items_track_paths_idx` (0310) and flushes its pending list once. Loose Tracks
looks up each listed track path through that index; with fast update, entries written since the last vacuum
waited in a pending list every lookup scanned whole, so a library-wide page right after a Problematic Files
rebuild took seconds. It changes no rows. For rollback, the setting can stay.

Migration `0368_count_problematic_filter_reasons.sql` lets the first Problematic Files page name the list's
filter reasons by key instead of reading the reasons of every indexed item. It adds
`library.problematic_filter_reason` (the reason mapping the page filter and the counts share),
`library.problematic_index_reason_counts` (library, root key, filter reason, item count; root key 0 for album
items; a count that reaches 0 is deleted), kept current by three statement triggers on
`library.problematic_index_items` that aggregate each statement's transition tables once, and the
completion-marker table `library.problematic_index_reason_counts_state`. It counts nothing itself: the
Problematic Files background pass counts the items indexed before it once, in batches with progress, and
writes the marker; until then the first page names no reasons. Rollback: drop the three triggers; the tables
are then unused.

Migration `0372_index_local_track_file_path_prefix.sql` adds
`library.local_track_files_private_path_prefix_idx`, a `text_pattern_ops` index on `private_path`. A move or
deleted-folder publication reads the files under one folder by the folder's byte range in each separator
spelling, which this index answers whatever the collation, instead of reading every track file. It changes no
rows. A large database may prebuild the same index concurrently in autocommit first. Rollback: drop the index.

Migration `0313_index_remote_cover_previews_by_age.sql` adds an index on
`library.remote_cover_previews (updated_at)`. Before storing a Cover Look Up card preview, the application
deletes at most 100 previews written more than 30 days earlier, found through this index; a deleted preview
is fetched again from its provider on the next open. Previews are derived provider data with no user choice.
It changes no rows itself. For rollback, roll back the application first; the index can stay unused.

Migration `0086_create_root_gallery_projection.sql` adds the derived,
library-scoped Gallery projection and its transactional invalidation boundary.
Rollback first disables projection readers and writers, then removes its triggers,
functions, and projection tables in dependency order; local inventory remains the
source of truth.

Migration `0172_add_musicbrainz_artist_discogs_link.sql` follows it for the same
reason. It adds a nullable, range-checked `discogs_artist_id` to
`integration.musicbrainz_artists`: the Discogs artist named by the MusicBrainz
artist's url-rels, or null when MusicBrainz lists none or several. Only the ID is
stored; the public link is derived from it. Rollback drops the column after
readers stop selecting it.

Migration `0173_recheck_musicbrainz_matches_from_stored_artist_mbids.sql` repairs
Delivery 1 data: it deletes only automatic, matched artist rows whose evidence is
"MusicBrainz embedded evidence agreed.", because that evidence was a stored local
artist MBID from Last.fm's name lookup rather than file tags, and was accepted
without the album check. Manual choices and search-evidence matches are kept. The
startup backfill and the owner's MusicBrainz sync then re-check those artists with
the corrected matcher. It is idempotent; rollback is the next re-check, which
re-creates any row the albums confirm.

Migration `0174_add_musicbrainz_matcher_version_and_credit_name.sql` adds two
columns to `library.local_artist_musicbrainz_matches`. `matcher_version` (existing
rows are 1) lets the startup backfill re-check every non-manual decision made by
an older matcher; a re-check that finds another artist moves a match to conflict
instead of replacing it. `credit_name` keeps the local name an artist was matched
under through a release credit ("credited as 3 Crows"). Adding columns with a
constant default does not rewrite the table. Rollback stops the readers and drops
both columns; the next backfill then treats every row as version 1 again.

Migration `0175_add_musicbrainz_match_album_evidence.sql` adds the nullable
`album_evidence` array to `library.local_artist_musicbrainz_matches`. Matcher
version 3 writes the albums a later data-correction list can propose fixing: every
agreeing album of an artist matched under another credited name, and every album
that matched one disc of a multi-disc release (a box-set disc or a bonus EP tagged
as its own album), each with the MusicBrainz release group, release, disc and
agreeing signals. Existing rows stay null until their re-check. Adding a nullable
column does not rewrite the table. Rollback drops the column.

Migration `0176_create_album_disc_ratings.sql` adds the app-owned per-account
`app.album_disc_ratings` table: one rating per disc of a local album, read from
the disc's own file tags and shown on a later disc's heading only when it differs
from the album's. Its number follows 0175 because sandbox ledgers already record a
different `0099`. Rows follow album re-keys by cascade; when a scan empties an
album row, its disc ratings are carried to the successor row like album ratings,
or the row is kept. Rollback drops the table; album ratings are unaffected.

Migration `0177_create_local_album_artist_identities.sql` adds
`library.local_album_artist_identities`, one row per local album naming the
MusicBrainz artist the album certainly belongs to (its title, track titles and
track count agree with one of that artist's releases), with the matched release
as evidence and a `tag_differs` flag for a later approved tag correction. It also
adds the `per_album` state to `local_artist_musicbrainz_matches`, for a local
name whose albums belong to several MusicBrainz artists. Rows follow an album's
re-key by cascade and are carried to a successor row like ratings when a scan
empties an album row. The runtime role may delete rows, because a re-check
replaces an artist's automatic identities; owner choices are kept. Rollback stops
the readers, drops the table and restores the state check without `per_album`
(after re-checking those artists).

Migration `0178_add_musicbrainz_associated_artists.sql` adds the nullable
`associated_artist_mbids` array to `local_artist_musicbrainz_matches`: the
same-named MusicBrainz groups a matched person is a member of (Alice Cooper and
his 1969-74 group), shown under the one local artist while each album keeps its
own MBID. It is additive; running code that does not know the column ignores it.
Rollback stops the readers and drops the column.

Migration `0210_create_schema_migration_attestations.sql` adds the append-only
`ops.schema_migration_attestations` table used to reconcile a database's
`ops.schema_migrations` ledger with the repository without rewriting history. A
row binds a migration name, its repository checksum, the checksum the ledger
actually holds (null when the name is absent), the SHA-256 of the catalog
evidence manifest proving the database's state, the reconciliation migration and
the owner's approval. Updates, deletes and truncation are rejected by triggers and
privileges; the runtime role has no access and the read-only role may select. The
migration creates an empty table: rows are written per database by the reviewed
reconciliation tooling. Fresh databases built from the repository never need
attestations. Rollback is not expected; removing the table also removes the
reconciliation evidence, so it requires an owner-approved contraction.

Migration `0348_add_schema_migration_attestation_retirements.sql` lets a later
reconciliation explain the ledger again without rewriting it. It adds the
append-only `ops.schema_migration_attestation_retirements` table: one row retires
one attestation, recorded by a later reconciliation migration with the owner's
approval and a reason the strict release migrator re-checks
(`repository-file-arrived` for a historical ledger row whose name is now a
repository file, `reattested` when the same reconciliation recorded a fresh
attestation of the same name and checksums from current catalog evidence). It
adds the `applied-under-former-name` disposition with `applied_as`, which accepts
a renumbered repository file only when the named ledger row holds its exact
bytes, and widens the attestation identity with the reconciliation migration so a
re-attestation is its own row; the migrator still accepts exactly one active
match. Like 0210 it writes no rows, and fresh databases never need any. Rollback
is not expected, for the same reason as 0210.

Migration `0349_analyze_gallery_membership_after_full_seed.sql` keeps keyed gallery
membership patches keyed on tables that have no statistics yet (a fresh database, a
restored copy, a library autovacuum has not reached). It replaces
`library.patch_gallery_membership` with 0186's body plus one `ANALYZE` of the three
membership tables at the end of a full seed (null affected album keys); a keyed
patch never analyzes. The function keeps 0323's `enable_seqscan = off`, its
SECURITY DEFINER owner and its privileges. The migration analyzes the three tables
once and changes no rows. Rollback re-runs 0186's definition and then 0323.

Migration `0369_count_musicbrainz_artist_present_albums.sql` adds
`library.musicbrainz_artist_attention`, one row per artist: its name, album count,
present-album count (albums with a track), current active MusicBrainz problem and
pending first lookup. Statement triggers on albums, tracks, artist renames, problems
and jobs recompute only the artists a statement touched, by key; `changed_xid` stamps
the transaction that last changed what the Gallery status shows. Keyset partial
indexes page the review, status and Problematic Files Artist lists in SQL, and an
unchanged status poll is one keyed probe. Artists that exist when it runs are counted
once by the application's background backfill
(`library.backfill_musicbrainz_artist_attention`, batches with logged progress);
`library.musicbrainz_artist_attention_backfills.completed_at` is its completion
marker, and the lists answer nothing (the status reports progress) until it is set.
It also indexes each artist's latest enrichment job. Rollback drops the triggers,
the functions, both tables and `metadata_enrichment_jobs_artist_latest_idx`.

Migration `0371_count_gallery_membership_header_artists.sql` adds
`library.gallery_membership_headers.artist_count`, so Home reads a scope's artist
count by key instead of counting its published artists. It replaces
`library.patch_gallery_membership` with 0349's body plus the count: a full seed
starts it at 0, and every patch counts the affected artists by key before and after
it rewrites them, as it does for albums. Headers published before the migration are
not counted; their count stays null until the scope's next full seed, and while it
is null Home's counts omit it so the client keeps the one it holds. The function
keeps its privileges, SECURITY DEFINER owner and `enable_seqscan = off`. Rollback
re-runs 0349's definition, then drops the column.

Migration `0373_page_loose_track_list.sql` pages the library-wide Loose Tracks
list. `library.loose_track_list_rows` keeps one row per listed file of a stored
Loose Tracks row, with the section and sort key the page shows it under, keyed
for keyset paging by root, category, section and sort key. The store writes
those fields into each file of its row as `_list`, and a row trigger on
`library.non_album_track_rows` replaces a track's listed files whenever its row
is written or deleted, so the list never differs from the store.
`library.loose_track_list_counts` keeps each root, category and section's file
count and length, current per file through a row trigger on the list rows, so
the first page names every section's count by key. Nothing is backfilled in SQL:
rows stored before carry no `_list` and list nothing; the store's builder
version 5 rewrites every stored row once at start-up, with the Loose Tracks
preparation progress, and until then the page lists the rows written so far as
partial. Rollback: drop both triggers and both tables, and return the store to
builder version 4.

Migration `0374_page_gallery_artist_tree.sql` lets the artist tree be read by
window. A scope's membership artists sit in counted blocks
(`library.gallery_artist_tree_blocks`, 32 to 256 artists each), grouped in
counted upper blocks (`library.gallery_artist_tree_upper_blocks`, 32 to 256
blocks each), so an artist's rank, the artist at a rank and a window from either
read a bounded number of rows at any size. A full seed builds the tree in one
pass after its artists. A keyed patch upserts the affected artists in place, so
an artist keeps its block while its sort is unchanged; only an added, removed or
re-sorted artist changes block counts. A block that arrivals would take past
256 is cut into parts of at most 128 before the write, so each artist is written
once; a block left under 32 is merged afterwards. Headers carry
`artist_tree_ready`, false until the scope's tree is built; readers answer
pending meanwhile. Membership payloads also carry each album's eligible
`track_count` and `total_duration_seconds`, so page cards and previews read no
tracks or files; a keyed patch rewrites an album whose rollup changed. Nothing is
backfilled in SQL: the gallery builder version `root-gallery-v7` re-seeds every
scope once at start-up behind the existing preparation state. The gallery
header's sidebar now holds only the tree's first window (100 artists); `GET /library/artist-tree` reads any other window by rank
or around an artist. Rollback: re-run 0371's function, drop the two tree
functions and both tables, then the two columns and the two artist indexes.

Migration `0377_skip_repeated_relation_album_marks.sql` stops the relation
journal from rewriting an album's dirty row when the row already holds every key
a mark adds. Every track and file without an album marks the same row (album
zero), so one transaction that wrote many of them, such as a first scan, made a
row version per file and walked all of them on each next mark: the cost grew
with the square of the loose files. Such a mark now takes the row lock the
update took and returns. The migration changes no rows. Rollback: reapply
0188's function body.

Migration `0378_index_casefold_sensitive_track_files.sql` adds a partial index
of the track files whose album or album-artist text holds a character that
PostgreSQL 17's lower() and casefold() treat differently. The duplicate
candidate read takes those files on 17 only, and without an index it walked
every track file on each album-details or Edit Tags folder read. The predicate
is that read's filter verbatim, so the read scans only the indexed files. Delete
it with the PostgreSQL 17 arm (P9-CI-024). The migration changes no rows.
Rollback: drop the index.

Migration `0171_create_musicbrainz_artist_enrichment.sql` uses a reserved number:
`0099` through `0170` are already taken by unmerged branches or recorded in the
production ledger, so it skips them instead of colliding. It adds the bounded
artist-only MusicBrainz canonical projection, aliases, countries, complete tag
facts, current library-scoped matches and candidates, durable jobs, and diagnostic
history. The display view chooses at most three official genres, preferring
positive-vote genres and using zero-vote genres only when the artist has no
positive-vote genre; negative-vote and non-genre tags remain retained but are not
displayed. Rollback first disables scheduling, workers, and enrichment readers.
The additive tables remain as retained identity and audit evidence until a
separately authorized contraction.

Migration `0112_add_problematic_file_path_projection.sql` also uses a reserved
number: it comes from the Problematic Files performance work and is already in
the production ledger. It adds stored generated columns to
`library.local_track_files` that project the existing path and file-album tags
(path-key presence, physical parent, source directory, physical album container,
and duplicate album identity), plus a partial index on the projected membership
problem. No user-owned value is read or changed. Adding stored columns rewrites
the table under an exclusive lock, so apply it in a controlled migration window
before starting application writers. Problematic Files falls back to the inline
expressions on databases without these columns, so rollback only drops the index
and the columns; a running server retries with the inline form once it finds them gone.

Migration `0116_add_problematic_text_corrections.sql` is an already-applied
historical identity with SHA-256
`0a9ba1063966f69c87b494f9d0be2608cd2c15d9026d94c5a62077c70b206b0d`.
It preserves derived reversible text corrections in a side table synchronized
from scan metadata without rewriting `library.local_track_files`. Preserve this
filename and exact SQL bytes; do not renumber, rewrite, replay, or edit its
ledger row.

Migration `0121_create_non_album_track_snapshots.sql` is the reserved historical
identity for the derived Loose Tracks snapshot, with SHA-256
`62033a60b750a82aeab66728e7ec4045a7a49129aa45fe10dcf4d75979de7ac8`.
It creates an empty library-scoped cache table and infers no user action or
owned value. Preserve this filename and exact SQL bytes; do not renumber,
rewrite, replay, or edit a retained ledger row.

`0179_add_ordered_cover_metadata_constraint.sql` adds a structural CHECK for
optional ordered cover references in `library.local_albums.metadata`. Existing
nonobject metadata and objects without `selected_covers` remain legacy values,
including orphan revision/request fields. No rows, image files or provenance
are rewritten. A malformed present list fails migration validation and must be
investigated, not silently cleared or repaired.

The guard bounds each list to one through three source-reference objects and
checks supported fields/types, plain text, nonempty required text, exact ID and
source-string uniqueness, nonnegative integer revisions/dimensions and receipt
shape/hash. Python remains the authority for UUID interpretation, URL/path
validation, normalized-source uniqueness and source authorization. SQL must not
substitute locale-dependent lowercasing or stricter UUID parsing for that
contract. JSONB may erase numeric syntax such as `1e0`; the guard validates the
stored number representation, not the original request token.

Apply the migration transactionally during a controlled window before starting
matching writers. CHECK validation scans album metadata and the ALTER TABLE
locks can block concurrent operations. Audit unexpected explicit lists before
rollout. The function is immutable, security-invoker and has a fixed catalog
search path; only existing application/migration roles receive execution, with
no new table permissions. For rollback, stop incompatible writers first, drop
`local_albums_selected_cover_metadata_shape`, then drop
`library.valid_selected_cover_metadata(jsonb)` in a subsequent migration. Keep
saved metadata and migration ledger history; removing the guard is not proof
that older servers preserve ordered selections.


`0180_add_confirmed_copy_retirement.sql` adds the internal exact-generation
physical-row retirement function. It follows the existing bounded
security-definer mutation pattern: the application can execute this function,
but receives no direct DELETE permission on `local_track_files`. PUBLIC cannot
execute it. The fixed search path and bootstrap-library, active-root, generation,
nonoverlap and surviving-release checks restrict its database scope. The caller
must separately authorize and confirm the selected copy, verify completed
filesystem deletion, and hold media reservations through inventory publication.
The database function does not delete media or establish audio equivalence.

Apply it transactionally before deploying the matching internal publisher. It
changes no existing rows. Retirement preserves semantic album/track and user
relationships; existing waveform-cache cascades and gallery-invalidation
triggers remain in effect. Roll back the caller before revoking execution and
dropping the function in a subsequent migration. Previously retired physical
rows are not restored by rollback. No standalone HTTP deletion action is added.

`0181_add_cue_virtual_tracks.sql` adds the hidden CUE ingestion foundation:
immutable external or embedded program revisions, contained physical media
sources, ordinary-track segment relations, and reversible database correction
rows. `0178` is already recorded by the retained sandbox6 ledger, while fetched
branch history and the retained production/sandbox ledgers contain no `0181`;
the identity was allocated only after those read-only checks.

The schema is additive and does not activate CUE rows in browse or playback.
Program/source private identities remain backend-only. Runtime reconciliation
may insert and update programs and media sources, replace segment relations,
and insert or restore corrections; it receives no broad table privileges or
program/source/correction delete grant. Roll back application readers and
writers first. Retaining these tables is harmless; a later contraction may drop
them only after preserving any correction and revision history still required.

`0189_create_library_change_events.sql` adds the live library change log behind
`GET /api/live/library-events`. Triggers record, inside the writer's own
transaction, which library or account surfaces changed: inventory and cover
revision bumps on `library.libraries`, Custom Collection artwork, library root
and move-policy settings, MusicBrainz artist matches, album and disc ratings,
track preferences, saved loops and Appearance. Rows carry kinds and identities
already present in view payloads, never values, paths or media. A deferred
trigger writes one row per audience at commit under an advisory lock, so
revisions become visible in order, and announces the newest revision on the
`album_haven_library_changes` channel. The running app prunes rows older than
24 hours and records the highest pruned revision in
`library.change_event_watermark`; readers below it resync.

The recording functions run as the migration owner, so writers need no
privileges on the log and a missing grant can never make a library write fail.
The running app's role reads and prunes it: `select, delete` on
`library.change_events` and `select, update` on
`library.change_event_watermark`, granted to `album_haven_app`. A deployment
with its own app role (for example a sandbox copy) grants the same to that
role; without them live updates stay off and the status poll keeps pages
current. Rolling back the application leaves the triggers recording
harmlessly; a later contraction may drop the triggers, functions and tables
together.
Migration `0290_index_user_cover_choices.sql` adds three partial expression
indexes, so the automatic cover writer can ask which album's user chose a file
without reading every album: user-chosen album covers, user-chosen cover sources
and local second artboxes, each by `library.local_path_key`. It writes no row,
and a prebuilt index of the same name must match its definition and be valid.
Restoring a dump: when the `library` schema's owner is not its tables' owner, a
plain `pg_restore` builds these indexes (and those of `0088` and `0187`) before
it grants schema use, and they fail. Restore `--section=pre-data`, grant usage on
schema `library` to each owner of its tables, restore
`--section=data --section=post-data`, then confirm the indexes are valid.

Migration `0308_create_mp3_stream_maps.sql` adds `library.mp3_stream_maps`, the frame
map of an MP3 file (where each frame starts, its sample rate and gapless trim), one row per
media file keyed by path and valid only while the file's size and modified time match. The
server reads a row on a stream's first open and writes one after scanning a file it had no row
for, so the first play after a restart reads one row instead of the whole file. Nothing is
filled at startup. A browse-only app reads rows but never writes them. Rows are derived from
the files and hold no user choice. For rollback, roll back the application first; the table
can stay unused.

Migration `0340_add_cover_provider_cache_expiry.sql` adds `expires_at` to
`library.cover_provider_cache_entries` (migration `0293`) and a partial index over the rows
that have one. Cover Art Archive results expire 6 hours after they were fetched and "not
found" answers after 30 days, the longest any reader trusts them; found covers and
MusicBrainz release lists keep null. The migration backfills existing rows from the time in
each payload, walking the primary key in batches and writing only rows that can expire. The
application sets the column on every write, skips expired rows on reads, and a writable app
deletes expired rows hourly, at most 500 per transaction, through the partial index. A
browse-only app never deletes them. For rollback, roll back the application first; the column
and index can stay unused.

## Serving after 0268: duplicate results

Stop every writer, apply the migrations, run
`python scripts/prepare_duplicate_results.py` with the app's environment, and
start the app once it exits 0 (1 means not ready). Run it from its own terminal,
not inside the app's service or scheduled task, whose restart would stop it.

At startup, before any writer, watcher, worker or prewarm starts and before the
port is bound, the app checks the results with read-only queries. It refuses to
start when:

- `0268` is missing (the line names the migration);
- the fill step is running, through its last pass (the line names the command);
- the library has albums and its results are not ready (the line names the
  command);
- the library has albums and `ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED` switches
  the results off (the line names the setting);
- the database does not answer within 120 seconds, retried every 5 seconds with
  a warning each time, or cannot be checked (the line names the database).

A refused start logs one line to standard error,
`STARTUP REFUSED (exit code 78): Album Haven will not start: <reason>`, with no
traceback, and the process exits with code 78 without running shutdown
handlers. uvicorn uses code 3 for every other failed start. A service manager
or scheduler sees a process that ended with 78 (0x4E in Windows Task Scheduler's
last run result) and never listened on its port, so a health probe finds the
connection refused. With a development reloader, the child process exits and
the reloader itself keeps running.

Restarting a refusing app is safe during a fill: it takes none of the fill's
locks, writes nothing to the database, and refuses again until the fill is
ready. An empty library serves; a browse-only instance cannot fill, so it
refuses on a later restart once its library has albums without results.

## 0312: relation views live only in their indexed rows

Migration `0312_retire_library_relation_views_copy.sql` retires the whole-library
copy of the relation views in `library.libraries.metadata -> 'scan_cache' ->
'relation_views'`. Readers use the per-entry rows in
`library.local_relation_projection_entries` (current relations, through
`library.local_relation_views`) and `library.local_relation_compatibility_entries`
(the legacy contract). Saves no longer patch, hash or rewrite that copy, and full
publications and scan snapshots write `scan_cache` without it. The
`capture_gallery_metadata_changes` trigger recognises a relation publication by
the marker its transaction recorded in `library.local_relation_projection_state`
and no longer compares a stored views copy.

The migration changes no rows. An existing `relation_views` key stays until the
next full publication or scan snapshot rewrites `scan_cache`. Until then it is
read only as the last legacy publication of a library without compatibility
entries (the one-time compatibility preparation), and by
`library.local_relation_views` for a library that has no relation projection.

Rollback: application builds that read or write `scan_cache.relation_views`
directly are not supported against a database with `0312` (owner decision,
2026-11-29); they would read a frozen or missing copy.

## 0316: removing a library root journals its albums

Migration `0316_journal_library_root_activity_by_album.sql` replaces the
`library_roots` branch of `library.capture_gallery_metadata_changes`. Removing a
root in Settings deactivates its row and keeps its files, so adding it back needs
no rescan. When a root's activity, kind or path changes, each album with a file
under that root is journaled through `library.mark_relation_album_dirty`, which
also marks it for the Problematic Files index. The lookup is keyed by the root
(`local_track_files_library_root_id_idx`); the drains then rebuild only those
albums. The gallery, search, Artist Tree and Problematic Files readers skip files
under an inactive root, including the files of an album already shown as "Album
not found". A save that leaves every root as it was journals nothing;
a root with no files still journals album zero, as before.

The migration changes no rows and infers nothing. Rollback: restore the 0312
function body; the root's albums then stay visible after a removal until the next
change to each of them.

## 0350: stored "??" credits are found by index

Migration `0350_index_lost_text_credit_candidates.sql` adds the partial index
`library.local_track_files_lost_text_candidate_idx` over active track files whose
stored text is a mojibake candidate (`scan_file_text_mojibake_candidate`). At
startup the application reads these entries (about a hundred on a 163k-file
library), re-derives the ones whose stored credit lost its characters (reader 7:
"??" falls back to the album artist) without opening the files, and republishes
only those files through the targeted publication, which journals their albums.
A library with nothing to repair costs one empty keyed read.

The migration changes no rows and infers nothing. Rollback: drop the index; the
startup repair then reads the same rows by a table scan.

## 0351: a downloaded cover keeps its album page

Migration `0351_add_local_cover_provenance_album_url.sql` adds the nullable
`album_url` column to `library.local_cover_provenance`. When an ordered Cover Look
Up Save downloads an online cover, it records the provider's page for that album
(the http(s) link the provider answered with), so the Album Details badge links
there instead of to the provider's search.

The migration changes no rows and infers nothing: covers downloaded earlier keep a
null URL and the search link. Rollback: drop the column; badges then link to the
provider search again.

## 0355: cross-artist copies are found by index

Migration `0355_index_track_artist_duplicate_identity.sql` adds
`library.local_track_files_active_track_artist_duplicate_identity_idx`, the
0093 duplicate identity index keyed by the track artist instead of the album
artist. One release can be copied under two album artists, one album's album
artist being the other's track artist (an album credited to a band whose every
track names its singer, and the singer's own copy). The keyed duplicate read and
the Problematic Files scope find such a copy from either side by index lookups:
0093's by the requested album's track artists, this one by its album artist.
Python's exact track-list check then decides each candidate.

The migration changes no rows and infers nothing. Rollback: drop the index; the
cross-artist lookup by track artist then reads every active file of the server.

## 0356: "Delete this copy" works across album artists

Migration `0356_copy_retirement_across_album_artists.sql` (depends on 0345)
replaces `library.retire_confirmed_duplicate_copy_files`. It used to retire a
confirmed copy only when every selected and surviving file belonged to one
(album artist, title). It now retires exactly the copies the duplicate rule
joins: one folded title, and album artists that are one, or where every two are
joined because one's album artist is the other's single track artist, or because
the two artists are linked in the stored Artist Family
(`local_artist_family_links_current` or `local_artist_family_links`, either
direction, never the legacy `folder_derived_runtime` links). Exact physical
generations, the publication lock, the row locks and the grant are unchanged.
The Python caller applies the same rule before it reaches the function.

The keyed duplicate read finds a related artist's album through the same family
links by artist id, then that artist's albums by `local_albums_artist_id_idx`;
no index was needed for it.

The migration changes no rows. Rollback: apply 0345 again; a copy filed under
another album artist then conflicts as before.

## 0357: Artist Family link changes mark their albums

Migration `0357_mark_albums_on_artist_family_link_changes.sql` (depends on 0294)
adds row triggers on `local_artist_family_links` and
`local_artist_family_links_current`. Adding, removing or re-pointing a link
marks, with `library.mark_problematic_album_dirty`, the albums its two artists
share a folded title for (the duplicate read's family candidates; one lookup per
side by `local_albums_artist_id_idx`), so the Problematic Files drain
re-evaluates them and their stored duplicate results follow the family change
album by album. An album the other artist has no title match for cannot change
and is not marked: a save that relinks an artist costs its title matches, not
both discographies. A metadata-only rewrite and the legacy
`folder_derived_runtime` links the Gallery never reads mark nothing.

The migration changes no rows. Rollback: drop both triggers and
`library.capture_artist_family_link_changes()`; a family change then reaches
stored duplicate results only when the albums are next saved or rescanned.

## 0361: the library-wide Loose Tracks list is read a page at a time

Migration `0361_page_loose_track_rows.sql` (depends on 0295) adds two columns
to `library.non_album_track_rows`: `list_key` (`collate "C"`), the row's place
in the list, and `tally`, one entry per listed file (root, source category,
section, length). The partial index `non_album_track_rows_list_key` on
`(library_id, list_key, track_id)` serves "the next page after this key". The
new table `library.non_album_track_tallies` holds one row per library, root,
source category and section. Statement-level triggers with transition tables
keep it current by the difference each write to the stored rows makes, so the
list's counts and lengths are a read of a few tally rows, never of the list.

The application computes both columns when it writes a stored row. Existing
rows keep null values, which list and count nothing, until the store's builder
version change rewrites each row once at the next start, with its visible
progress. The migration infers nothing from existing data. Rollback: drop the
triggers, `library.tally_loose_track_rows()`, the tallies table, the index and
both columns; the page then reads every stored row again.
## 0363: one-time cover picture signature backfill

Migration `0363_create_local_cover_signature_backfill.sql` (depends on 0125)
adds `library.local_cover_signature_backfill`, one row per library. Since
2026-12-08 each listed cover image stores a picture signature, which the two
Album Details artboxes compare to keep one picture out of both. A background
pass of the local cover inventory worker reads the listings stored before that
again, 100 `local_cover_inventories` rows at a time in primary-key order. The
row keeps the pass's cursor (`after_root_path`) and its progress
(`walked_folders` of `total_folders`, shown on `/status` as
`cover_signature_backfill`). The cursor moves past a batch only once its
folders are listed, so a restart resumes there. `completed_at` is the
completion marker: from then on a start reads this row and nothing else.
Opening an unsigned folder still lists it at once, ahead of the pass.

The migration changes no rows. Rollback: run code without the pass, then drop
the table; unsigned folders are then listed again only when opened.

## 0364: decoded lengths of files whose header gives none

Migration `0364_create_local_track_decoded_lengths.sql` (depends on 0043)
adds `library.local_track_decoded_lengths`, one row per track file. Raw audio is
never streamed (owner rule, 2026-12-08), and a stream declares its exact length,
so a file whose header gives no length is decoded once at its first play to count
its samples. The row keeps that count with the file's size and modification time;
a later play reads it by primary key, and a changed file is measured again.

The migration changes no rows. Rollback: run code without the read, then drop
the table; such files are then measured at every play.

## 0370: un-marking a separate release keeps the album that holds the tracks

Migration `0370_keep_album_with_tracks_when_unmarking_separate_release.sql`
replaces `library.reconcile_removed_separate_release` (0035), which merges a
release's albums of one artist, title, year and edition when its separate
release marker is removed. The survivor was the lowest id; it is now the oldest
album that holds tracks or a user decision (the empty-album retirement guards
without the separate-release and cover-task key guards), else the oldest. An
older empty row kept only under the bare release key no longer takes the tracks
and changes the album's id (owner, 2026-12-09). The rest of the function is
unchanged. The migration changes no rows. Rollback: re-run the function
definition from 0035.

## 0376: CUE sheets without album are journaled for Problematic Files

Migration `0376_list_cue_sheets_without_album_in_problematic_files.sql` adds
`library.problematic_dirty_cue_sources` and a trigger on `library.cue_programs`
that marks a sheet's source whenever a revision of it has or had the problem
"The audio file this CUE sheet plays has no album in the library." The
Problematic Files index reads each marked source's latest revision by key and
lists or removes its "CUE sheet without album" entry (owner, 2026-12-11). Item
keys are a hash of the root and source, never its path. The migration changes
no rows: sheets stored before it are listed by the index backfill (builder
version 10, with its progress). Rollback: drop the trigger, the three
functions and the table; builder version 9 lists none of these entries.

## 0382: a transaction's first change writes its pending row

`library.note_change` (0189) now inserts the transaction's
`library.change_event_pending` row only on its first change. A later change in
the same transaction skipped nothing it needed: the row already exists, and the
transaction-local hints it adds to are read at commit as before. Before, every
write statement repeated the insert, and its conflict check read the existing
row back, one table row per write (owner option 2, 2026-12-15: cut the reads
before setting row limits). The hints and the row roll back together with a
savepoint, so a change undone there still leaves the next change its row. The
migration changes no rows. Rollback: re-run 0189's `create or replace function
library.note_change`.

## 0416: Gallery publications are counted

Migration `0416_count_gallery_publications.sql` adds
`library.gallery_projection_state.publication_revision` and a statement-level
trigger on `library.gallery_membership_headers` that raises it once per
statement that inserts headers, that is, each time a scope's gallery is
published. Keyed patches, catch-ups and edits only update headers or the
generation and never move it. `/status` reports it as
`gallery_publication_revision`, and a root artist tree that was answered
"pending" asks again only when it moves (owner, 2026-12-16), instead of
retrying on a timer. `patch_gallery_membership` is unchanged. The migration
changes no rows. Rollback: drop the trigger, the function and the column.

## 0460: Worker instances record an unclean stop

Migration `0460_record_worker_instance_unclean_stops.sql` adds
`process_started_at` and `unclean_stop_at` to `ops.worker_instances`, with a
partial index on the heartbeat of rows not yet found stopped. A process records
its OS start time when it registers; a graceful stop still deletes its own row.
A process that died without stopping (a reboot, a kill) is marked by the next
process on its host that finds its pid gone or reused, or by any process once
its heartbeat is older than 90 s, and its running jobs are queued again at
once. Rows are still pruned a day after their last heartbeat. Existing rows
keep nulls. The migration changes no rows. Rollback: drop the index and the
two columns.

## 0461: Lagging gallery headers are marked per builder version

Migration `0461_mark_lagging_gallery_headers.sql` adds
`library.gallery_header_generations`: per library and builder version, the
lowest `source_generation` among that version's membership headers. Row
triggers on `library.gallery_membership_headers` keep each version's row
current through the new index `(library_id, builder_version)`, which reads
that version's headers (at most one per gallery scope) per header write and
leaves `source_generation` out so publications stay HOT updates; a header of one version
never changes another version's row. `/status` now reads whether a published
artist tree lags the gallery generation from the running builder's row, by
key, instead of reading every header of the library. The running builder's
full seed of a scope deletes the library's headers of every other version
(`library.retire_other_gallery_builders`), with their entries, artists and tree blocks, so a builder bump leaves no headers
behind. The migration removes, once, the headers earlier bumps left (a library
keeps the version of its most recently published header) and writes each
remaining version's row. Rollback: drop the three triggers, the three functions,
the table and the index.

## 0462: Media write reservations are vacuumed after each release

Migration `0462_vacuum_media_write_reservations_after_each_release.sql` sets
`autovacuum_vacuum_threshold` and `autovacuum_vacuum_scale_factor` to 0 on
`library.media_write_reservations`. A whole-root catch-up reserves one row
holding every file's keys, and that row, once released, is one dead row whose
index entries every later reservation's overlap check reads again. With the
default settings autovacuum left the table alone until about 50 such rows had
piled up; now one dead row is enough, so autovacuum cleans the table at its
next visit (one minute by default), well inside the 15 minutes between two
attempts at a failed root. Normal saves keep the table to a few small rows, so
the visits are short, and vacuum never blocks a reservation. The migration
changes settings only and no rows. Rollback: reset the two settings on the
table.

Migration `0491_keep_relation_indexes_without_pending_lists.sql` turns GIN fast update off for the eight array
GIN indexes of `library.local_relation_album_facts`, `library.local_relation_projection_entries` and
`library.local_relation_compatibility_entries` (0108, 0111) and flushes their pending lists once. The trigram
index `local_relation_alias_names_folded_trgm_idx` (0341) keeps its pending list: a publication never looks
values up through it, and its writes cost more without one. A
relation publication looks each name and connection key up through these indexes and rewrites the rows of
the albums it publishes; with fast update, every lookup also read all that was written since the last
vacuum, so a journal replay's batches slowed until autovacuum ran. It changes no rows. Each index is locked
exclusively until the migration commits. For rollback, the setting can stay.

## 0620 and 0621: Artist Family from MusicBrainz, and artists' biographies

Migration `0620_create_musicbrainz_artist_family.sql` adds `integration.musicbrainz_family_artists` and
`integration.musicbrainz_artist_relationships`; `0621_create_artist_biographies.sql` adds
`integration.artist_biographies`. Triggers queue an artist when its match or its certain Discogs identity is
stored; the enrichment worker reads MusicBrainz, Wikipedia, Wikidata and Discogs, never a page load. Each fills
its queue once and changes no other row: 0620 from the artists already matched, 0621 from the artists MusicBrainz
lacks that have a certain Discogs identity (a matched artist's biography waits for its MusicBrainz page). The links
made by hand stay. Rollback: drop the three triggers, their two functions and the three tables.

## 0622: no family from folders

Migration `0622_remove_folder_family_sections.sql` removes the folder-derived family from the published relations:
the sections `family_to_artists`, `folder_related` and `sidebar_families` leave
`library.local_relation_projection_entries` and `library.local_relation_compatibility_entries`, and
`library.local_relation_views` and `library.local_relation_compatibility_views` no longer return them. Artists,
counts and aliases are unchanged and nothing is rebuilt. It also drops
`library.patch_relation_compatibility_views`, which nothing has called since 0312, and compares a scan receipt left
just before the update (`local_relation_compatibility_state.pending_scan_receipt`) with the shorter contract. It
must be deployed with the application build that stopped reading the sections. Rollback: restore the two view
functions from `0111` (and the dropped function from the migration that last defined it, if the older build is older
than 0312) and start the older build, which rebuilds the relations once.

## 0623: the duplicate check follows the Artist Family

Migration `0623_follow_artist_family_in_duplicate_check.sql` makes copies under related album artists follow what
the Gallery shows: links made by hand, MusicBrainz relationships and what Discogs adds, no longer links guessed from
folders. The enrichment worker keeps the derived links in `library.local_artist_family_links_current` (sources
`musicbrainz_family`, `discogs_family`), one artist at a time from `library.artist_family_link_queue`; triggers on
the matches, the stored MusicBrainz pages and the Discogs identities, relationships and aliases queue whom a change
can alter. `library.retire_confirmed_duplicate_copy_files` (0356) and `library.capture_artist_family_link_changes`
(0357) now leave out both folder sources. Once, the albums the folder links joined are marked for the Problematic
Files index and the artists already read are queued; no link is changed. Rollback: drop the seven
`artist_family_links_*` triggers this migration made, its six functions and the queue, delete the two derived
sources, and restore the two functions from 0356 and 0357.

## 0624: the links guessed from folders are removed

Migration `0624_remove_folder_family_links.sql` deletes the Artist Family links an older version guessed from
folders, by their exact sources (`folder_derived_runtime`, `folder_derived_current_v11`), from
`library.local_artist_family_links` and `library.local_artist_family_links_current`. Nothing has read them since
0623. Links made by hand and links from MusicBrainz or Discogs stay. There is no rollback: no version makes these
links any more, and a backup taken before the migration is the only copy.

## 0625: who of a band is on which album

Migration `0625_create_album_member_presence.sql` adds the stored answer to "is this member on this album":
`library.album_member_presence`, one row per album and member of the album's band, with the evidence it rests on.
The album's own lineup decides: the performer credits of its MusicBrainz release
(`integration.musicbrainz_release_performers`, stored by the track identity reader of 0560 with each release it
reads), then the stored credits of its Discogs release (0405), then the lineup of a web page proven to be the
album, then the years of the membership, else unknown. A lineup that does not name the member means the member is
not on the album, even when the membership has no end date. MusicBrainz or Discogs credits are such a lineup only
when they name at least two of the band's members, or when they give the member's own role in the band (lead
vocals, drums, bass, or keyboards where the band has one keyboard player) to somebody else for the whole release or
most of its tracks; a guest's or an additional credit takes nobody's role.

`library.album_member_presence_queue` says which albums to work out again; triggers add an album when its release,
its credits, its Discogs release, its web pages, its artist's match or a membership of its band changes. An update
of the album's own rows queues it only when a column the lineup reads really changed; a release read again and an
artist page read again queue their albums each time. New albums are queued once per statement, however many a scan adds, and no trigger searches the queue for a row that is already there: the worker takes an album that waits more than once as one. The migration queues every album once
(`library.album_member_presence_fill` counts that one-time fill for the Library status line); the worker drains the
queue in the background. It asks MusicBrainz nothing: a release the track identity reader had read before this
migration has no stored performers until it is read again (it goes stale after 90 days), and its album is answered
from the other evidence until then. There is no rollback beyond dropping the five tables, the triggers and the
functions; nothing else reads them but the artist page.

## 0626: whether any source has an album's lineup

Migration `0626_store_release_lineups.sql` keeps the number of tracks and "guest" of each performer of a release (its
`position`, `name` and `roles` columns are no longer written: nothing reads them, and a later release may drop them),
and adds `library.album_lineup_sources`: one row per album with what MusicBrainz, Discogs and
the web each say of its lineup: `given`, `none` (the source answered and names no performer but guests) or
`not_asked` (it was not asked, waits or failed). Problematic Files lists an album as "MBID: Lineup unknown" only while
all three are `none`. The worker of 0625 writes the row with the album's other lineup answers, and the album is marked
for the index only when it starts or stops being unknown.

MusicBrainz has answered once the album's release was read, or once its search ended without the album. Discogs has
once the album's release was read whole, or once every release of the title was compared and none is the album (0537).
The web has once the research question about the album has its last answer, or a page is proven to be the album; an
album that was matched for certain is never asked there, so it is never listed. A library 0625 has already gone over is
gone over once more, from stored rows, counted on the Library status line. It asks no provider anything. It also
creates 0625's trigger `album_member_presence_web_page_changed` again, now also for a page the library owner refuses
or takes back. Rollback: drop the table and the triggers this migration creates, and create that trigger again as
0625 has it.

## 0627: a person who is only inside bands

Migration `0627_find_people_of_the_librarys_bands.sql` adds three indexes and no data. A member of a band of the
library who has no artist of their own opens like an artist: the page lists the bands and, of their albums, those the
member is on (0625). The person is found by name through
`integration.musicbrainz_family_artists (lower(name))` and `(lower(native_name))`, and their albums through
`library.album_member_presence (library_id, artist_mbid, state)`. Rollback: drop the three indexes.

## 0628: a changed original year

Migration `0628_queue_lineups_when_the_original_year_changes.sql` adds one trigger on
`integration.musicbrainz_release_groups`: a release group whose first release year changes queues its albums for the
lineup worker of 0625, which compares that year with the years of each membership. A date rewritten within the same
year queues nothing. Rollback: drop the trigger and its function.

## 0629: a biography for an artist whose match ends

Migration `0629_queue_discogs_biography_when_a_match_ends.sql` adds two triggers on
`library.local_artist_musicbrainz_matches`: an artist that stops being matched, or whose match is removed, and has a
certain Discogs identity waits for its Discogs profile (0621 queued it only when the identity was stored). A third
trigger, on `library.local_artist_discogs_identities`, makes a matched artist without a text due again when its
certain Discogs identity is found: the look-up before it could ask Wikipedia only. It changes no stored row.
Rollback: drop the three triggers and their two functions.

## 0607: an album's type with fewer reads

Migration `0607_read_an_album_type_once.sql` replaces the refresh of 0606 and its trigger of 0600 and changes no stored
row. An answer stored again as it was refreshes nothing; one that changed hands the album its trigger found to the
refresh, which reads the stored type once, where it locks it, and marks a matched album for the Problematic Files index
by that same read. The foreign key of `library_id` goes: the album's own row already ties the type to its library.
Rollback: create the refresh again as 0606 has it and its trigger function as 0600 has it.

## 0608: changed Discogs releases matched once

Migration `0608_match_changed_discogs_releases_once.sql` replaces the trigger function of 0600 that refreshes album types
after an update of Discogs releases, and changes no stored row. It matches a statement's old rows with its new ones by a
full join, which costs the same whatever the session updated before. Rollback: create the function again as 0600 has it.

## 0659: an album's Contribute items with fewer reads

Migration `0659_read_an_albums_contributions_once.sql` replaces the album refresh of 0657 and its trigger of 0650 and
changes no stored row. An answer stored again as it was refreshes nothing, the album is read once, and its artist's
name and its Discogs comparison are read only for an album that needs them. Rollback: create both functions again.

## 0724: covers that wait after another release

Migration `0724_wait_for_a_releases_covers_once.sql` puts the album's own cover (0713, 0720) and its editions' covers
(0718) back into their queues with one read of the album, and leaves a row alone that already waits as it should. It
changes no stored row. Rollback: create `wait_for_cover` again as 0713 has it and `wait_for_cover_of_release_change` as
0720 has it, and drop `wait_for_covers_of`.

## 0725: the facts below an album's tracks

Migration `0725_store_musicbrainz_release_facts.sql` adds `integration.musicbrainz_release_facts`, one row per
MusicBrainz release: its labels and catalogue numbers, its ℗ and © lines, its studios, and who plays, writes,
produces, records, mixes, masters and draws the cover, each with the tracks they are credited on. The track
identity reader of 0560 stores the row from the release it reads anyway (three more words in that request, no
request more). Album Details reads one album's row by the release of its own decision, beside the album's Discogs
release (0405) and web facts (0502); each section is taken from the one source that says most.

The migration queues once more every album whose release was read before this table, one request each, after new and
changed albums, and reopens the 0560 count, so the Library status line shows the progress ("Finding songs and
credits on MusicBrainz"). On a database where that first pass has not come to an album yet, that pass stores the row
and nothing is added. Reading such a release again also stores its performers for 0625, with that migration's own
writer: one request and one progress count for both.

`library.track_identity_albums` gains `release_read_mbid` and `release_read_state` ('asked' or 'failed'): what became
of the album's last look for its decided release. `track_identity_postgres.release_read_state_sql` answers with them
whether MusicBrainz was asked, could not answer, or was not asked yet. Rollback: drop the table and the two columns;
the reader before this migration does not know them. Nothing here is written into a file.

## 0630: an album whose artist's family is already due

Migration `0630_skip_a_family_already_due.sql` replaces the function `library.want_musicbrainz_artist_family()` of 0620
and changes no stored row. An album that gets its artist asks for that artist's family; when the family already waits to
be read, now or later, the trigger ends after one read by key and writes nothing. It holds that row with a share lock, so
the family worker cannot put the artist aside before the album is stored. Rollback: create the function again as 0620
has it.

## 0795: right covers of albums that come to another release

Migration `0795_look_again_at_right_covers_of_rematched_albums.sql` lets a cover that came with its album, and was found
right, wait for one more free look when the album's MusicBrainz release or release group changes. It changes no stored
row. A cover chosen in the app is left alone, no question is asked, and a look that finds nothing to say leaves the album
as it was. For albums that were matched anew before this migration, call
`library.look_again_at_right_covers(library_id, album_keys)` with their keys. The album is read once, as in 0724.
Rollback: create `library.wait_for_cover_of_release` again as 0700 has it and `library.wait_for_covers_of` of five
parameters as 0724 has it, and drop the one of six and `library.look_again_at_right_covers`.

## 0634: the Discogs pages of bands' members

Migration `0634_read_the_discogs_pages_of_family_members.sql` lets a band Discogs says a member belongs to be family of
the member's other bands. `integration.discogs_family_people` lists the members whose own Discogs page is wanted: the
step that keeps an artist's family links (0623) asks for them, and the enrichment worker reads one per call, one request
each, when nothing else waits for Discogs. `library.queue_discogs_family_links` also queues the bands whose MusicBrainz
page names the person of a page, and a new trigger on `library.local_artist_discogs_identities` queues the other bands of
the members of a band that gets its Discogs identity. An index finds a MusicBrainz artist by its Discogs page. Every
artist whose family is known is worked out once more; `integration.discogs_family_people_fill` counts that one-time fill
for the Library status line. No other stored row changes. Rollback: drop the trigger
`artist_family_links_discogs_people` with its function, create `library.queue_discogs_family_links` again as 0623 has it,
drop the two tables and the index.

## 0635: memberships MusicBrainz lacks

Migration `0635_list_relationships_musicbrainz_lacks.sql` lets Problematic Files list a membership Discogs states and
MusicBrainz lacks, one entry per band and member. `library.missing_artist_relationships` decides which pairs those are:
each of the two is the Discogs page of exactly one MusicBrainz artist whose page was read to its end, and neither page
names the other. Four triggers mark a pair when a Discogs page, a MusicBrainz page or an artist's match changes it; the
marks lie in `library.problematic_dirty_cue_sources` (0376) with the source kind `artist_relationship`. The migration
changes no stored row, and the app lists no pair until its own switch is on. Rollback: drop the four triggers and the
six functions, and delete the marks of that source kind.

## 0663: one refresh of an album's Contribute items

Migration `0663_list_titles_and_read_albums_by_one_refresh.sql` gives `library.refresh_known_album_contributions` (0659)
the rule of 0661, that "Track titles differ" is listed only with a title to propose, and makes
`library.refresh_album_contributions` call it again, so every refresh of an album has that rule and 0659's few reads.
Once, it removes the open rows of that kind with nothing to propose; a row any user has done something with stays.
Rollback: create the two functions again as 0659 and 0661 have them.


## 0989: an album read once for all who ask

Migration `0989_read_a_matched_album_once_for_all_who_ask.sql` changes how often rows are read when a release and an
artist are saved for an album, never what is stored or marked. A new release decision reads its album's family and its
release group once, in `library.capture_album_releases_added` (0947), for the cover, the type, the Contribute items,
the separation, the corrections, series and Problematic Files marks, the songs' identities and the missing genre. A new
artist identity does the same in `library.capture_album_identities_added`. The triggers that asked for each of these on
an insert are dropped; those on an update or a delete stay. Album research and the check of web facts read an album only
where they have something to store for it, and a gallery change reads the library's row only where it has no generation
yet. Each waiting cover state is looked up by its album's id, never by a read of all of them, and written where it was
found. One partial index holds the decisions that lie on a disc of their own or share a release with another album.
Rollback: create the functions and triggers again as the migrations the file names have them, then drop the index and
the functions it adds.

## 0549: a closest Discogs edition counts only by its songs

Migration `0549_show_a_closest_discogs_edition_only_by_its_songs.sql` (depends on 0294, 0537 and 0545) adds
`library.discogs_edition_songs_support(jsonb)`, the application's rule for showing an album's closest Discogs edition,
over the reasons stored with it. The view `library.local_album_discogs_genres` keeps its columns and gives no row any
more for an album whose only Discogs release is a closest edition that rule refuses. No album gains a row, and no row
of a certain release changes. It marks, once, the albums whose stored Problematic Files item has a closest edition
without its counts although the rule accepts it; the application refreshes them like any changed album. No stored
answer changes and Discogs is not asked. Running it again marks only what is still stored that way. Rollback: run
0545's view definition again, then drop the function; the marks need none.
