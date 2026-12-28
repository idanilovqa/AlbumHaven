import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { resolvePsqlCommands } from './postgresClientCommand.js';

const execFileAsyncDefault = promisify(execFile);
const STALE_PROJECTION_SQL = `
with target as (
  select libraries.id
  from library.libraries libraries
  join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
  where libraries.library_kind = 'local'
  order by libraries.id
  limit 1
), updated as (
  update library.libraries libraries
  set metadata = jsonb_set(
    coalesce(libraries.metadata, '{}'::jsonb),
    '{scan_cache}',
    coalesce(libraries.metadata -> 'scan_cache', '{}'::jsonb)
      - 'relation_projection' - 'relation_views' - 'relations_last_built',
    true
  )
  from target
  where libraries.id = target.id
  returning libraries.id
)
select count(*) from updated;
`;

export async function markRelationProjectionStale(options = {}) {
  const env = options.env || process.env;
  const connection = resolveIsolatedE2ESetupConnection(
    env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL,
  );
  const childEnv = { ...env, PGCLIENTENCODING: 'UTF8' };
  delete childEnv.PGDATABASE;
  if (connection.password) childEnv.PGPASSWORD = connection.password;
  const commands = resolvePsqlCommands(env, options.platform || process.platform);
  const execute = options.execFileAsync || execFileAsyncDefault;

  for (let index = 0; index < commands.length; index += 1) {
    try {
      const result = await execute(commands[index], [
        '--no-psqlrc', '--quiet', '--tuples-only', '--no-align',
        `--dbname=${connection.databaseTarget}`,
        '--set=ON_ERROR_STOP=1', '--command', STALE_PROJECTION_SQL,
      ], { encoding: 'utf8', env: childEnv, windowsHide: true });
      const affected = Number.parseInt(String(result.stdout || '').trim(), 10);
      if (affected !== 1) throw new Error(`Expected one isolated library; updated ${affected || 0}.`);
      return affected;
    } catch (error) {
      if (error?.code !== 'ENOENT' || index === commands.length - 1) throw error;
    }
  }
  throw new Error('No PostgreSQL client command was available.');
}

// An older writer's library: the scoped index has no compatibility evidence, so edits commit and their relation
// publication waits in the journal until the reconciliation owner proves the evidence (FTC-GALLERY-STARTUP-005Q).
const REMOVE_COMPATIBILITY_EVIDENCE_SQL = `
with removed as (
  delete from library.local_relation_compatibility_state state
  using library.libraries libraries
  join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
  where state.library_id = libraries.id and libraries.library_kind = 'local'
  returning state.library_id
)
select count(*) from removed;
`;

// One statement on the case's own isolated database (setup only); returns psql's single-value output.
export async function runIsolatedSetupStatement(statement, options = {}) {
  const env = options.env || process.env;
  const connection = resolveIsolatedE2ESetupConnection(env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL);
  const childEnv = { ...env, PGCLIENTENCODING: 'UTF8' };
  delete childEnv.PGDATABASE;
  if (connection.password) childEnv.PGPASSWORD = connection.password;
  const commands = resolvePsqlCommands(env, options.platform || process.platform);
  const execute = options.execFileAsync || execFileAsyncDefault;
  for (let index = 0; index < commands.length; index += 1) {
    try {
      const result = await execute(commands[index], [
        '--no-psqlrc', '--quiet', '--tuples-only', '--no-align',
        `--dbname=${connection.databaseTarget}`,
        '--set=ON_ERROR_STOP=1', '--command', statement,
      ], { encoding: 'utf8', env: childEnv, windowsHide: true });
      return String(result.stdout || '').trim();
    } catch (error) {
      if (error?.code !== 'ENOENT' || index === commands.length - 1) throw error;
    }
  }
  throw new Error('No PostgreSQL client command was available.');
}

// No relation index at all, as a database restored without it (U6.3a): start-up readiness has to build it from the
// inventory. Returns once exactly one library lost its index state and its published marker.
const LOCAL_LIBRARY_ID_SQL = `(select libraries.id from library.libraries libraries
  join app.bootstrap_owners owners on owners.account_id = libraries.owner_account_id
  where libraries.library_kind = 'local' order by libraries.id limit 1)`;
const REMOVE_RELATION_INDEX_SQL = [
  'local_relation_compatibility_entries', 'local_relation_compatibility_state', 'local_relation_projection_entries',
  'local_relation_album_facts', 'local_relation_dirty_albums',
].map((table) => `delete from library.${table} where library_id = ${LOCAL_LIBRARY_ID_SQL};`).join('\n') + `
with state as (
  delete from library.local_relation_projection_state where library_id = ${LOCAL_LIBRARY_ID_SQL} returning 1
), marker as (
  update library.libraries libraries
  set metadata = jsonb_set(
    coalesce(libraries.metadata, '{}'::jsonb), '{scan_cache}',
    coalesce(libraries.metadata -> 'scan_cache', '{}'::jsonb) - 'relation_projection' - 'relation_views' - 'relations_last_built',
    true)
  where libraries.id = ${LOCAL_LIBRARY_ID_SQL}
  returning 1
)
select (select count(*) from state) || ' ' || (select count(*) from marker);
`;

export async function removeRelationIndex(options = {}) {
  const removed = await runIsolatedSetupStatement(REMOVE_RELATION_INDEX_SQL, options);
  if (removed !== '1 1') throw new Error(`Expected one library's relation index and marker; removed ${removed || 'none'}.`);
  return removed;
}

export async function removeRelationCompatibilityEvidence(options = {}) {
  const removed = Number.parseInt(await runIsolatedSetupStatement(REMOVE_COMPATIBILITY_EVIDENCE_SQL, options), 10);
  if (removed !== 1) throw new Error(`Expected one library's compatibility evidence; removed ${removed || 0}.`);
  return removed;
}

// The Loose Tracks store as a deploy finds it before migration 0300's rebuild: its rows without their artist
// scope keys and its builder version older, so the next start rebuilds every row.
const RESET_LOOSE_TRACK_STORE_TO_PRE_0300_SQL = `
with rows_reset as (
  update library.non_album_track_rows set scope_keys = '{}' returning 1
), state_reset as (
  update library.non_album_track_store_state set builder_version = 2 returning 1
)
select (select count(*) from state_reset) || ' ' || (select count(*) from rows_reset);
`;

export async function resetLooseTrackStoreToPre0300(options = {}) {
  const [states, rows] = (await runIsolatedSetupStatement(RESET_LOOSE_TRACK_STORE_TO_PRE_0300_SQL, options))
    .split(/\s+/).map(value => Number.parseInt(value, 10));
  if (states !== 1 || !(rows > 0)) throw new Error(`Expected one Loose Tracks store with rows; reset ${states} / ${rows}.`);
  return rows;
}

// What the app's first start still has to build after a deploy: published relationships and gallery scopes.
const FIRST_START_WORK_SQL = `
select (select count(*) from library.local_relation_projection_state)
  || ' ' || (select count(*) from library.gallery_membership_headers);
`;

// Read-only: the cold-start target's precondition that nothing but the deploy step has run.
export async function readFirstStartWork(options = {}) {
  const [relationStates, galleryHeaders] = (await runIsolatedSetupStatement(FIRST_START_WORK_SQL, options))
    .split(/\s+/).map((value) => Number.parseInt(value, 10));
  return { relationStates, galleryHeaders };
}

// Call only while the managed app is stopped (FTC-LOOSE-PREP-001P). Owner exceptions for many tracks, as Edit
// Tags saves them, so the Loose Tracks store has tens of thousands of candidates, and the store as a builder
// change leaves it: the next start rebuilds it while serving, long enough to watch its progress.
export const LOOSE_TRACKS_BUILD_SCALE_TRACKS = 30000;
const SEED_LOOSE_TRACKS_BUILD_SCALE_SQL = `
with seeded as (
  insert into library.exception_overrides (library_id, track_id, track_key, override_payload)
  select t.library_id, t.id, t.track_key, '{"exception_type": "Interview"}'::jsonb
  from library.local_tracks t
  where not exists (select 1 from library.exception_overrides o where o.library_id = t.library_id and o.track_key = t.track_key)
  order by t.id
  limit ${LOOSE_TRACKS_BUILD_SCALE_TRACKS}
  returning 1
), outdated as (
  update library.non_album_track_store_state set builder_version = 2 returning 1
)
select (select count(*) from seeded) || ' ' || (select count(*) from outdated);
`;

export async function seedLooseTracksBuildScale(options = {}) {
  const [seeded, outdated] = (await runIsolatedSetupStatement(SEED_LOOSE_TRACKS_BUILD_SCALE_SQL, options))
    .split(/\s+/).map((value) => Number.parseInt(value, 10));
  if (seeded !== LOOSE_TRACKS_BUILD_SCALE_TRACKS || outdated !== 1) {
    throw new Error(`Expected ${LOOSE_TRACKS_BUILD_SCALE_TRACKS} seeded loose tracks and one outdated store; got ${seeded} / ${outdated}.`);
  }
  return seeded;
}

// A database restored from before an album was published, under the running app (owner, 2026-12-04: "updated on
// the fly on UI, even with restore case"): the gallery membership predates that album and every later change, and
// the change log holds nothing that old, so the app has to catch up in the background (migration 0344).
function rewindGalleryProjectionSql(albumTitle) {
  const title = String(albumTitle).replaceAll("'", "''");
  return `
with album as (
  select album_key from library.local_albums where title = '${title}'
), removed as (
  delete from library.gallery_membership_entries entries using album
  where entries.album_key = album.album_key returning 1
), headers as (
  update library.gallery_membership_headers set source_generation = 0 returning 1
), coverage as (
  update library.gallery_membership_change_log_state state set covered_from_generation = projection.generation
  from library.gallery_projection_state projection where projection.library_id = state.library_id returning 1
), logged as (
  delete from library.gallery_membership_change_log returning 1
)
select (select count(*) from removed) || ' ' || (select count(*) from headers);
`;
}

export async function rewindGalleryProjectionToAnOlderDatabase(albumTitle, options = {}) {
  const [removed, headers] = (await runIsolatedSetupStatement(rewindGalleryProjectionSql(albumTitle), options))
    .split(/\s+/).map((value) => Number.parseInt(value, 10));
  if (!(removed > 0) || !(headers > 0)) {
    throw new Error(`Expected the album in a published gallery; removed ${removed || 0} entries of ${headers || 0} headers.`);
  }
  return { removed, headers };
}

// A gallery header an older gallery builder left behind (owner, 2026-12-08, Sandbox1): never served and never
// patched by the current builder. The status poll's coverage check counted it as behind, so it restarted a
// whole-library gallery catch-up every 10 s, each batch moving the inventory revision every open page refreshes to.
// A scope key hashes its builder version, so the older builder's header keeps a key of its own.
const OLDER_BUILDER_SCOPE_KEY = "encode(sha256('e2e-root-gallery-v0'::bytea), 'hex')";

export async function seedGalleryHeaderOfAnOlderBuilder(options = {}) {
  const seeded = Number.parseInt(await runIsolatedSetupStatement(`
with seeded as (
  insert into library.gallery_membership_headers
  select library_id, ${OLDER_BUILDER_SCOPE_KEY}, 0, 'root-gallery-v0', revision, view_state, 0, 0
  from library.gallery_membership_headers order by scope_key limit 1
  on conflict do nothing returning 1
)
select count(*) from seeded;
`, options), 10);
  if (seeded !== 1) throw new Error(`Expected one seeded older-builder gallery header; got ${seeded}.`);
}

export async function removeGalleryHeaderOfAnOlderBuilder(options = {}) {
  await runIsolatedSetupStatement(`
with removed as (
  delete from library.gallery_membership_headers where scope_key = ${OLDER_BUILDER_SCOPE_KEY} returning 1
)
select count(*) from removed;
`, options);
}

// The whole library's root gallery scope (every source) without its published header, under the running app: a
// database restored without it. No request and no status poll builds a scope; the next Full Rescan publishes it.
export async function removeWholeLibraryGalleryScope(options = {}) {
  const removed = Number.parseInt(await runIsolatedSetupStatement(`
with removed as (
  delete from library.gallery_membership_headers
  where view_state ->> 'gallery_scope' = 'all'
    and jsonb_array_length(view_state -> 'visible_library_categories') = 3
  returning 1
)
select count(*) from removed;
`, options), 10);
  if (removed !== 1) throw new Error(`Expected one whole-library gallery header; removed ${removed || 0}.`);
}

// A database restored from before an artist was published, under the running app: the published gallery lists
// neither the artist nor its albums, every scope lags the current generation, and the change log holds nothing that
// old, so the background catch-up publishes them again (FTC-GALLERY-PUBLICATION-002).
function rewindArtistOutOfGalleryProjectionSql(artistName) {
  const name = String(artistName).replaceAll("'", "''");
  return `
with artist as (
  select library_id, scope_key, artist_id from library.gallery_membership_artists where artist_name = '${name}'
), entries as (
  delete from library.gallery_membership_entries entries using artist
  where entries.library_id = artist.library_id and entries.scope_key = artist.scope_key
    and entries.artist_id = artist.artist_id
  returning 1
), artists as (
  delete from library.gallery_membership_artists artists using artist
  where artists.library_id = artist.library_id and artists.scope_key = artist.scope_key
    and artists.artist_id = artist.artist_id
  returning 1
), headers as (
  update library.gallery_membership_headers set source_generation = 0 returning 1
), coverage as (
  update library.gallery_membership_change_log_state state set covered_from_generation = projection.generation
  from library.gallery_projection_state projection where projection.library_id = state.library_id returning 1
), logged as (
  delete from library.gallery_membership_change_log returning 1
)
select (select count(*) from artists) || ' ' || (select count(*) from entries) || ' ' || (select count(*) from headers);
`;
}

export async function rewindArtistOutOfGalleryProjection(artistName, options = {}) {
  const [artists, entries, headers] = (await runIsolatedSetupStatement(
    rewindArtistOutOfGalleryProjectionSql(artistName), options)).split(/\s+/).map((value) => Number.parseInt(value, 10));
  if (!(artists > 0) || !(entries > 0) || !(headers > 0)) {
    throw new Error(`Expected the artist in a published gallery; removed ${artists || 0} artist rows and ${entries || 0} entries of ${headers || 0} headers.`);
  }
  return { artists, entries, headers };
}

// One change of a kind no gallery follows, in the log of library changes. Returns its revision, the log's head.
export async function logOneLibraryChange(options = {}) {
  await runIsolatedSetupStatement(
    `select library.note_change(${LOCAL_LIBRARY_ID_SQL}, null, 'appearance');`, options);
  const head = Number.parseInt(await runIsolatedSetupStatement(
    'select max(revision) from library.change_events;', options), 10);
  if (!(head > 0)) throw new Error('Expected the change to be logged.');
  return head;
}

// The log of library changes as the hourly prune leaves it once nothing has changed for longer than it keeps
// (library_change_events_postgres.py): no change, and the highest revision ever removed. Returns that revision.
export async function emptyChangeLogAsAfterAQuietDay(options = {}) {
  const prunedThrough = Number.parseInt(await runIsolatedSetupStatement(`
with removed as (
  delete from library.change_events returning revision
)
update library.change_event_watermark
set pruned_through = greatest(pruned_through, (select max(revision) from removed))
returning pruned_through;
`, options), 10);
  if (!(prunedThrough > 0)) throw new Error('Expected the row migration 0189 seeds, to note the removed changes in.');
  return prunedThrough;
}
