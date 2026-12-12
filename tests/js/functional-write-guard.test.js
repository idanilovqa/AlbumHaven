const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const guard = require('../../scripts/ci/functional-write-guard.cjs');
const validator = require('../../scripts/ci/validate-functional-shards.cjs');

const repoRoot = path.resolve(__dirname, '..', '..');
const ALLOWLIST = { tables: { 'app.account_sessions': { ops: ['insert', 'update'] } } };
const NO_POLLUTERS = { entries: [] };

function row(caseName, folder, extra = {}) {
  return {
    case: caseName,
    config: 'playwright.config.js',
    project: 'functional',
    test: 'tests/e2e/specs/guard.spec.js',
    setupScope: 'isolated',
    stateMode: 'owned-mutation',
    executionWave: 1,
    mutationOwnership: { databaseIdentity: caseName, filesystemCopy: `media/${folder}` },
    ...extra,
  };
}

function write(table, op, owner, rows = 1) {
  return { table, op, owner, rows, samples: ['1'] };
}

function violations(writes, rows = [row('FTC-A owns its copy', 'cases/a-copy')], known = NO_POLLUTERS) {
  return guard.invocationViolations({ writes, catalog_problems: [] }, rows, ALLOWLIST, known);
}

test('a row in a folder the invocation declares is charged to that case and passes', () => {
  assert.deepEqual(violations([
    write('library.local_tracks', 'update', { folders: ['cases/a-copy/CD 1'], match: 'all' }),
    write('library.gallery_projection_state', 'update', { kind: 'aggregate' }),
  ]), []);
});

// Seeded defects: each must be reported.
test('a row in a shared base album is an unowned-folder violation', () => {
  const found = violations([write('library.local_tracks', 'update', { folders: ['ДДТ/Студийные записи'], match: 'all' }, 16)]);
  assert.deepEqual(found.map((entry) => [entry.table, entry.reason, entry.rows]), [['library.local_tracks', 'unowned-folder', 16]]);
});

test('a table group charges only the rows in unowned folders and names them', () => {
  const found = violations([write('library.local_tracks', 'update', {
    folders: { 'cases/a-copy': 3, 'ДДТ/Студийные записи': 16, 'Mastodon/Crack The Skye': 2 }, match: 'all',
  }, 21)]);
  assert.deepEqual(found.map((entry) => [entry.reason, entry.rows, entry.folders]),
    [['unowned-folder', 18, ['ДДТ/Студийные записи', 'Mastodon/Crack The Skye']]]);
});

test('an album-level row spanning an owned and a shared folder is unowned; an artist row needs only one', () => {
  const found = violations([
    write('library.local_albums', 'update', { folders: ['cases/a-copy', 'Mastodon/Crack The Skye'], match: 'all' }),
    write('library.local_artists', 'update', { folders: ['cases/a-copy', 'Mastodon/Crack The Skye'], match: 'any' }),
  ]);
  assert.deepEqual(found.map((entry) => entry.table), ['library.local_albums']);
});

test('a row moved out of the owned folder into a shared one is unowned', () => {
  const found = violations([write('library.local_track_files', 'update', {
    moved: { from: { folders: ['cases/a-copy'], match: 'all' }, to: { folders: ['E2E Rarity Artist/Two Track Rarity Fixture'], match: 'all' } },
  })]);
  assert.equal(found[0].reason, 'unowned-folder');
});

test('worker-account, global, unclassified and unresolved rows are violations; ephemeral and created accounts are not', () => {
  const found = violations([
    write('app.user_appearance_preferences', 'update', { account: 'worker' }),
    write('library.library_root_settings', 'update', { kind: 'global' }),
    write('library.new_table', 'insert', { kind: 'unclassified' }),
    write('library.local_tracks', 'insert', { unresolved: 'track:id' }),
    write('ops.background_jobs', 'insert', { kind: 'ephemeral' }),
    write('app.accounts', 'insert', { account: 'created' }),
  ]);
  assert.deepEqual(found.map((entry) => entry.reason), ['worker-account', 'global', 'unclassified-table', 'unresolved']);
});

test('an append table accepts new rows but not a change to an image row', () => {
  const found = violations([
    write('library.cover_provider_cache_entries', 'insert', { kind: 'append' }),
    write('library.cover_provider_cache_entries', 'delete', { kind: 'append' }, 40),
  ]);
  assert.deepEqual(found.map((entry) => [entry.op, entry.reason]), [['delete', 'changed-image-row']]);
});

test('an aggregate write without any owned folder write is a violation', () => {
  const found = violations([write('library.gallery_membership_headers', 'update', { kind: 'aggregate' }, 12)]);
  assert.equal(found[0].reason, 'aggregate-without-owned-change');
});

test('the shared allowlist passes its tables and operations only', () => {
  const found = violations([
    write('app.account_sessions', 'update', { account: 'worker' }),
    write('app.account_sessions', 'delete', { account: 'worker' }),
  ]);
  assert.deepEqual(found.map((entry) => entry.op), ['delete']);
});

test('in a shared invocation a row is charged to the case declaring it, never to a neighbour', () => {
  const rows = [row('FTC-A owns a', 'cases/a-copy'), row('FTC-B owns b', 'cases/b-copy')];
  assert.deepEqual(violations([write('library.local_tracks', 'update', { folders: ['cases/b-copy'], match: 'all' })], rows), []);
  assert.equal(violations([write('library.local_tracks', 'update', { folders: ['cases/c-copy'], match: 'all' })], rows)[0].reason,
    'unowned-folder');
});

test('a known polluter entry marks its own violation known, and grants nothing to other tables', () => {
  const known = { entries: [{ case: 'FTC-A owns its copy', fix: 'c', violations: ['library.local_tracks:unowned-folder'] }] };
  const found = violations([
    write('library.local_tracks', 'update', { folders: ['ДДТ/Ремиксы'], match: 'all' }),
    write('library.library_roots', 'update', { kind: 'global' }),
  ], undefined, known);
  assert.deepEqual(found.map((entry) => [entry.table, entry.known]), [['library.local_tracks', true], ['library.library_roots', false]]);
});

test('catalog problems are violations', () => {
  const found = guard.invocationViolations({ writes: [], catalog_problems: ['unclassified table library.x'] }, [], ALLOWLIST);
  assert.deepEqual(found, [{ reason: 'catalog', detail: 'unclassified table library.x', known: false }]);
});

test('the known-polluter list rejects entries without a fix item or violations', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'known-polluters-'));
  try {
    const file = path.join(dir, 'list.json');
    fs.writeFileSync(file, JSON.stringify({ entries: [{ case: 'FTC-A', fix: 'z', violations: ['t:global'] }] }));
    assert.throws(() => guard.loadKnownPolluters(file), /fix item/);
    fs.writeFileSync(file, JSON.stringify({ entries: [{ case: 'FTC-A', fix: 'a', violations: [] }] }));
    assert.throws(() => guard.loadKnownPolluters(file), /violations/);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('the committed known-polluter list loads and names only matrix cases', () => {
  const list = guard.loadKnownPolluters();
  const matrixCases = new Set(require('../ci/test-data-matrix.json').map((entry) => entry.case));
  for (const entry of list.entries) assert.ok(matrixCases.has(entry.case), entry.case);
});

test('a known polluter never shares an invocation, even a read-only one', () => {
  const rows = [
    row('FTC-R1 reads', '', { setupScope: 'suite', stateMode: 'read-only', mutationOwnership: undefined }),
    row('FTC-R2 reads', '', { setupScope: 'suite', stateMode: 'read-only', mutationOwnership: undefined }),
    row('FTC-R3 reads', '', { setupScope: 'suite', stateMode: 'read-only', mutationOwnership: undefined }),
  ];
  const cases = rows.map(({ config, project, test: spec, case: title }) => ({ config, project, test: spec, case: title }));
  const shared = validator.functionalInvocationGroups(cases, rows, new Set());
  assert.equal(shared.length, 1);
  const split = validator.functionalInvocationGroups(cases, rows, new Set(['FTC-R2 reads']));
  assert.deepEqual(split.map((group) => group.invocation.cases.map((entry) => entry.case)),
    [['FTC-R1 reads', 'FTC-R3 reads'], ['FTC-R2 reads']]);
});

test('declared folders that neither the fixture, the run nor any source creates are reported', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'declared-paths-'));
  try {
    fs.mkdirSync(path.join(dir, 'Mastodon', 'Crack The Skye'), { recursive: true });
    const rows = [
      row('FTC-1 base album', 'Mastodon/Crack The Skye'),
      row('FTC-2 created by the run', 'cases/created-copy'),
      row('FTC-3 named by its spec', 'cases/spec-named-copy'),
      row('FTC-4 label only', 'cases/ddt-remixes-label'),
    ];
    const missing = guard.declaredPathsNeverCreated(rows, {
      fixtureMediaRoot: dir,
      changedPaths: ['cases/created-copy/01 Track.mp3'],
      sourceText: () => "const folder = 'spec-named-copy';",
    });
    assert.deepEqual(missing, [{ case: 'FTC-4 label only', path: 'media/cases/ddt-remixes-label' }]);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('the shard runner fingerprints the image and reports each invocation\'s writes against its variant', () => {
  const runnerTemp = fs.mkdtempSync(path.join(os.tmpdir(), 'album-haven-write-guard-'));
  const fixtureWorkRoot = path.join(runnerTemp, 'fixture-work');
  const fixtureRoot = path.join(fixtureWorkRoot, 'shared');
  const sourceFixtureRoot = path.join(runnerTemp, 'downloaded-fixture');
  fs.mkdirSync(path.join(fixtureRoot, 'media'), { recursive: true });
  fs.mkdirSync(path.join(sourceFixtureRoot, 'media'), { recursive: true });
  const specPath = 'tests/e2e/specs/coverLookup.spec.js';
  const matrix = [row('FTC-GUARD-1 writes the shared album', 'cases/guard-copy', { test: specPath })];
  const shard = { name: 'guard', invocations: [{ config: 'playwright.config.js', project: 'functional', workers: 1,
    cases: [{ config: 'playwright.config.js', project: 'functional', test: specPath, case: matrix[0].case }] }] };
  const imageCalls = [];
  const output = [];
  const write = process.stdout.write;
  process.stdout.write = (chunk) => { output.push(String(chunk)); return true; };
  try {
    validator.runFunctionalShard({ shards: [shard] }, 'guard', {
      repoRoot,
      caseMatrix: matrix,
      knownPolluters: NO_POLLUTERS,
      env: {
        RUNNER_TEMP: runnerTemp,
        ALBUM_HAVEN_FUNCTIONAL_OUTPUT_ROOT: path.join(runnerTemp, 'output'),
        ALBUM_HAVEN_FUNCTIONAL_BLOB_ROOT: path.join(runnerTemp, 'blob'),
        ALBUM_HAVEN_FUNCTIONAL_FIXTURE_WORK_ROOT: fixtureWorkRoot,
        ALBUM_HAVEN_FUNCTIONAL_SOURCE_FIXTURE_ROOT: sourceFixtureRoot,
        ALBUM_HAVEN_FUNCTIONAL_PORT_BASE: '5200',
        ALBUM_HAVEN_FIXTURE_ROOT: fixtureRoot,
        DATABASE_MIGRATOR_URL: 'postgresql://album_haven_migrator_g_1@localhost/album_haven_ci_g_1',
        DATABASE_IMAGE_CLONER_URL: 'postgresql://album_haven_cloner_g_1@localhost/postgres',
        PLAYWRIGHT_PYTHON: 'fixture-python',
      },
      spawnSyncFn(executable, args) {
        if (executable === 'fixture-python') imageCalls.push(args);
        if (args.includes('--mode=build')) {
          return { status: 0, signal: null, stdout: `${JSON.stringify({ golden_image: 'built', key: 'a'.repeat(64) })}\n` };
        }
        if (args.includes('--mode=touched')) {
          return { status: 0, signal: null, stdout: `${JSON.stringify({ golden_image: 'touched', tables: {} })}\n` };
        }
        if (args.includes('--mode=writes')) {
          return { status: 0, signal: null, stdout: `${JSON.stringify({ golden_image: 'writes', changed_tables: 1, catalog_problems: [],
            writes: [{ table: 'library.local_tracks', op: 'update', rows: 16, samples: ['7'],
              owner: { folders: ['ДДТ/Студийные записи'], match: 'all' } }] })}\n` };
        }
        if (args[0].endsWith('restore-functional-media.cjs') && args.includes('--mode=restore')) {
          return { status: 0, signal: null, stdout: `${JSON.stringify({ changed: [] })}\n` };
        }
        return { status: 0, signal: null };
      },
    });
  } finally {
    process.stdout.write = write;
    fs.rmSync(runnerTemp, { recursive: true, force: true });
  }
  const guardRoot = `--guard-root=${path.join(fixtureWorkRoot, 'write-guard')}`;
  assert.ok(imageCalls.find((args) => args.includes('--mode=build')).includes(guardRoot));
  const writes = imageCalls.find((args) => args.includes('--mode=writes'));
  assert.ok(writes.includes(guardRoot) && writes.includes('--variant=ready'));
  const report = output.find((line) => line.startsWith('[functional-shard-write-guard]'));
  const parsed = JSON.parse(report.slice(report.indexOf('{')));
  assert.deepEqual(parsed.violations.map((entry) => [entry.table, entry.reason, entry.known]),
    [['library.local_tracks', 'unowned-folder', false]]);
});

test('an allowlist entry limited to keys and columns allows only a whole group inside them', () => {
  const allowlist = { tables: { 'app.generated_preview_inventory': { ops: ['update'], keys: ['1', '2'], columns: ['updated_at'] } } };
  const bump = (extra) => ({
    table: 'app.generated_preview_inventory', op: 'update', owner: { kind: 'append' }, rows: 1, samples: ['1'],
    keys: ['1'], keys_complete: true, columns: ['updated_at'], ...extra,
  });
  const charged = (entry) => guard.invocationViolations(
    { writes: [entry], catalog_problems: [] }, [row('FTC-A owns its copy', 'cases/a-copy')], allowlist,
  ).map((violation) => violation.reason);
  assert.deepEqual(charged(bump()), []);
  assert.deepEqual(charged(bump({ keys: ['1', '2'], rows: 2 })), []);
  assert.deepEqual(charged(bump({ keys: ['1', '3'], rows: 2 })), ['changed-image-row'], 'another key');
  assert.deepEqual(charged(bump({ columns: ['updated_at', 'sha256'] })), ['changed-image-row'], 'another column');
  assert.deepEqual(charged(bump({ keys_complete: false })), ['changed-image-row'], 'keys cut short');
  assert.deepEqual(charged(bump({ keys: undefined, keys_complete: undefined, columns: undefined })), ['changed-image-row'], 'no detail');
  assert.deepEqual(charged(bump({ table: 'app.other_inventory' })), ['changed-image-row'], 'another table');
  // The table-level check never counts a limited entry as allowing the table.
  assert.deepEqual(
    validator.unownedTableWrites({ 'app.generated_preview_inventory': { updated: 1 } }, [], allowlist).unowned,
    ['app.generated_preview_inventory:update'],
  );
  assert.deepEqual(validator.unownedTableWrites(
    { 'app.generated_preview_inventory': { updated: 1 } }, [],
    { tables: { 'app.generated_preview_inventory': { ops: ['update'] } } },
  ).unowned, []);
});

test('the preview inventory entry allows only rows whose single change is the updated_at bump', () => {
  const allowlist = JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'functional-write-allowlist.json'), 'utf8'));
  // As the guard reports with detail: updates grouped by the exact columns each row changed.
  const group = (op, extra = {}) => ({
    table: 'app.generated_preview_inventory', op, owner: { kind: 'append' }, rows: 1, samples: ['41'],
    keys: ['41'], keys_complete: true, ...extra,
  });
  const charged = (writes) => guard.invocationViolations(
    { writes, catalog_problems: [] }, [row('FTC-A owns its copy', 'cases/a-copy')], allowlist,
  ).map((violation) => `${violation.op}:${violation.reason}`);
  assert.deepEqual(charged([group('update', { columns: ['updated_at'] })]), [], 'updated_at only, any key');
  assert.deepEqual(charged([group('update', { columns: ['updated_at'], keys: ['7', '12', '300'], rows: 3 })]), []);
  assert.deepEqual(charged([group('update', { columns: ['sha256', 'updated_at'] })]), ['update:changed-image-row']);
  assert.deepEqual(charged([
    group('update', { columns: ['updated_at'], keys: ['1'] }),
    group('update', { columns: ['byte_count', 'updated_at'], keys: ['2'] }),
  ]), ['update:changed-image-row'], 'per row: only the row with another column is charged');
  assert.deepEqual(charged([group('update', { columns: undefined })]), ['update:changed-image-row'], 'no detail');
  assert.deepEqual(charged([group('delete')]), ['delete:changed-image-row']);
  assert.deepEqual(validator.unownedTableWrites(
    { 'app.generated_preview_inventory': { inserted: 1, updated: 1, deleted: 1 } }, [], allowlist,
  ).unowned, ['app.generated_preview_inventory:delete', 'app.generated_preview_inventory:insert',
    'app.generated_preview_inventory:update']);
});
