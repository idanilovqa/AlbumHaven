const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const test = require('node:test');

const repoRoot = path.resolve(__dirname, '..', '..');
const load = () => import(pathToFileURL(path.join(repoRoot, 'tests/e2e/helpers/workerAccountReset.js')).href);
const readJson = (relativePath) => JSON.parse(fs.readFileSync(path.join(repoRoot, relativePath), 'utf8'));
// The tables tests/e2e/support/worker_account_reset.py accepts.
const RESET_TABLES = (() => {
  const source = fs.readFileSync(path.join(repoRoot, 'tests/e2e/support/worker_account_reset.py'), 'utf8');
  return [...source.match(/^TABLES = \(([\s\S]*?)\)$/mu)[1].matchAll(/"([a-z_.]+)"/gu)].map((match) => match[1]);
})();

const CASE = 'FTC-RESET-001 keeps the layout';
const resets = new Map([[CASE, ['app.user_client_layout_preferences']]]);
const testInfo = (title, workers = 1) => ({ title, config: { workers } });

test('declared resets name only the reset tables, and the declaring cases no longer list those writes', () => {
  assert.deepEqual(RESET_TABLES, [
    'app.user_client_layout_preferences', 'app.user_appearance_preferences', 'app.playback_last_played',
    'app.saved_loops', 'app.saved_loop_orders', 'integration.lastfm_settings', 'integration.lastfm_sessions',
    'integration.listen_history', 'app.playback_claims',
  ]);
  const declaring = readJson('tests/ci/test-data-matrix.json').filter((row) => row.workerAccountReset);
  assert.ok(declaring.length >= 33, `${declaring.length} declaring cases`);
  const polluters = readJson('tests/ci/functional-known-polluters.json').entries;
  for (const row of declaring) {
    assert.ok(row.workerAccountReset.length && row.workerAccountReset.every((table) => RESET_TABLES.includes(table)), row.case);
    assert.equal(new Set(row.workerAccountReset).size, row.workerAccountReset.length, row.case);
    const listed = polluters.filter((entry) => entry.case === row.case).flatMap((entry) => entry.violations);
    for (const table of row.workerAccountReset) {
      assert.ok(!listed.some((violation) => violation.startsWith(`${table}:`)), `${row.case} still lists ${table}`);
    }
    // Listen history is never reset under a Last.fm session: a case that connects one does not declare it.
    if (row.workerAccountReset.includes('integration.listen_history')) {
      assert.ok(!listed.some((violation) => violation.startsWith('integration.lastfm_sessions:')), row.case);
    }
    // A session goes back only with its settings, after the case has disconnected through the app. The settings
    // alone are a case that saves them but never connects: a session it starts is unowned and fails the guard.
    if (row.workerAccountReset.includes('integration.lastfm_sessions')) {
      assert.ok(row.workerAccountReset.includes('integration.lastfm_settings'), row.case);
    }
  }
});

test('a case is found by its title without area tags, and an undeclared case opens nothing', async () => {
  const { openWorkerAccountReset, workerAccountResetTables } = await load();
  assert.deepEqual(workerAccountResetTables(`${CASE} @area:layout @area:gallery`, resets), ['app.user_client_layout_preferences']);
  assert.deepEqual(workerAccountResetTables(`${CASE} extra`, resets), []);
  const run = () => assert.fail('an undeclared case runs no reset');
  assert.equal(openWorkerAccountReset(testInfo('FTC-OTHER-001 reads'), { resets, run }), null);
});

test('the capture names the declared tables and the restore sends that capture back', async () => {
  const { openWorkerAccountReset } = await load();
  const calls = [];
  const snapshot = '{"account_id": 7, "rows": {"app.user_client_layout_preferences": [{"x": 1.50}]}}\n';
  const run = (mode, args, input) => {
    calls.push({ mode, args, input });
    return mode === 'capture' ? snapshot : { 'app.user_client_layout_preferences': { deleted: 1, inserted: 0 } };
  };
  const reset = openWorkerAccountReset(testInfo(CASE), { resets, run });
  assert.deepEqual(calls, [{ mode: 'capture', args: ['--table=app.user_client_layout_preferences'], input: undefined }]);
  const report = reset.restore();
  // The capture goes back byte for byte.
  assert.deepEqual(calls[1], { mode: 'restore', args: [], input: snapshot });
  assert.equal(report.case, CASE);
  assert.deepEqual(report.restored, { 'app.user_client_layout_preferences': { deleted: 1, inserted: 0 } });
  assert.ok(Number.isInteger(report.captureMs) && Number.isInteger(report.restoreMs));
});

test('the reset refuses more than one worker and a second open reset, and a failed restore closes it', async () => {
  const { openWorkerAccountReset } = await load();
  const capture = (mode) => {
    if (mode === 'restore') throw new Error('restore failed');
    return '{"account_id": 7, "rows": {}}';
  };
  assert.throws(() => openWorkerAccountReset(testInfo(CASE, 2), { resets, run: capture }), /needs one worker; this run has 2/u);
  const first = openWorkerAccountReset(testInfo(CASE), { resets, run: capture });
  assert.throws(() => openWorkerAccountReset(testInfo(CASE), { resets, run: capture }), /already open for "FTC-RESET-001/u);
  assert.throws(() => first.restore(), /restore failed/u);
  // The failed restore still closed it: the next case may open its own (and the failure fails the test).
  openWorkerAccountReset(testInfo(CASE), { resets, run: (mode) => (mode === 'capture' ? '{}' : {}) }).restore();
});

test('every functional test runs the reset fixture first, before any page exists', () => {
  const source = fs.readFileSync(path.join(repoRoot, 'tests/e2e/support/baseFixtures.js'), 'utf8');
  const extend = source.slice(source.indexOf('export const test = base.extend({'));
  const firstFixture = /base\.extend\(\{\s*(?:\/\/[^\n]*\n\s*)*([A-Za-z]+): \[async \(\{\}, use, testInfo\)/u.exec(extend);
  assert.equal(firstFixture?.[1], 'workerAccountReset');
  assert.match(extend.slice(0, extend.indexOf('layoutPreferenceIsolation:')), /\}, \{ auto: true \}\],/u);
});
