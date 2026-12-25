const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const test = require('node:test');
const acorn = require('acorn');

const repoRoot = path.resolve(__dirname, '..', '..');
const load = () => import(pathToFileURL(path.join(repoRoot, 'tests/e2e/helpers/workerAccountReset.js')).href);
const readJson = (relativePath) => JSON.parse(fs.readFileSync(path.join(repoRoot, relativePath), 'utf8'));
const RESET_SOURCE = fs.readFileSync(path.join(repoRoot, 'tests/e2e/support/worker_account_reset.py'), 'utf8');
const tableNames = (text) => [...text.matchAll(/"([a-z_.]+)"/gu)].map((match) => match[1]);
// The tables tests/e2e/support/worker_account_reset.py accepts.
const RESET_TABLES = tableNames(RESET_SOURCE.match(/^TABLES = \(([\s\S]*?)\)$/mu)[1]);
const guardedTables = (name) => tableNames(RESET_SOURCE.match(new RegExp(`^${name} = frozenset\\(\\{(.*?)\\}\\)$`, 'mu'))[1]);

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

// The restore's Last.fm rules, by the guard's own lists (worker_account_reset.py): DISCONNECTED_TABLES go back only
// once the account is disconnected, SESSIONLESS_TABLES only once it holds no session row at all. So a case that
// connects and declares any of them declares the disconnected tables too, which are restored first, and disconnects
// in its own body. "Connects" is read from the source: a call of connectLastfm or ensureLastfmConnected in the
// case's own test(...) call, or anywhere in its spec outside every test (hooks, helpers of the file). Not seen: a
// connection made another way (a direct request, a renamed action), which the last assertion below narrows by
// refusing any shared e2e file that connects. The known-polluter list above only knows writes a run was charged with.
const LASTFM_CONNECTION_TABLES = guardedTables('DISCONNECTED_TABLES');
const LASTFM_RESET_TABLES = [...LASTFM_CONNECTION_TABLES, ...guardedTables('SESSIONLESS_TABLES')];
const CONNECTS_LASTFM = /\b(?:connectLastfm|ensureLastfmConnected)\(/u;
const DISCONNECTS_LASTFM = /\bdisconnectLastfmAfterTest\(/u;
const E2E_ROOT = 'tests/e2e';
const CONNECT_OWNER = 'tests/e2e/actions/utilityIntegrationsActions.js';

function sourceFiles(relativeDir) {
  return fs.readdirSync(path.join(repoRoot, relativeDir), { withFileTypes: true }).flatMap((entry) => {
    const relativePath = `${relativeDir}/${entry.name}`;
    if (entry.isDirectory()) return entry.name === 'node_modules' ? [] : sourceFiles(relativePath);
    return /\.[cm]?js$/u.test(entry.name) ? [relativePath] : [];
  });
}

// Each test(...) call of a spec, with the fixed text of its title, and the spec's source outside every test.
function specTests(source) {
  const tests = [];
  const visit = (node) => {
    if (!node || typeof node.type !== 'string') return;
    const callee = node.type === 'CallExpression' ? node.callee : null;
    const title = callee && (callee.name === 'test' || (callee.object?.name === 'test' && /^(?:only|skip|fixme|fail)$/u.test(callee.property?.name)))
      ? node.arguments[0] : null;
    // A plain title is the case's whole title; a template's fixed pieces appear in it in order.
    const parts = title?.type === 'Literal' && typeof title.value === 'string' ? [title.value]
      : title?.type === 'TemplateLiteral' ? title.quasis.map((quasi) => quasi.value.cooked).filter(Boolean) : null;
    if (parts) {
      tests.push({ parts, whole: title.type === 'Literal', start: node.start, end: node.end });
      return;
    }
    for (const value of Object.values(node)) {
      for (const child of Array.isArray(value) ? value : [value]) visit(child);
    }
  };
  visit(acorn.parse(source, { ecmaVersion: 'latest', sourceType: 'module' }));
  let outside = source;
  for (const { start, end } of tests) outside = outside.slice(0, start) + ' '.repeat(end - start) + outside.slice(end);
  return { tests: tests.map((entry) => ({ ...entry, source: source.slice(entry.start, entry.end) })), outside };
}

function lastfmResetProblems(rows, readSource) {
  const problems = [];
  const specs = new Map();
  for (const row of rows) {
    const declared = row.workerAccountReset || [];
    if (!declared.some((table) => LASTFM_RESET_TABLES.includes(table))) continue;
    if (!specs.has(row.test)) {
      const source = readSource(row.test);
      specs.set(row.test, CONNECTS_LASTFM.test(source) ? specTests(source) : null);
    }
    const spec = specs.get(row.test);
    if (!spec) continue; // nothing in the spec connects
    const found = spec.tests.filter(({ parts, whole }) => {
      if (whole) return parts[0] === row.case;
      let from = 0;
      return parts.length > 0 && parts.every((part) => {
        const at = row.case.indexOf(part, from);
        from = at + part.length;
        return at >= 0;
      });
    });
    if (found.length !== 1) {
      problems.push(`${row.case}: ${found.length} tests of ${row.test} carry this title, so its Last.fm connection cannot be read`);
      continue;
    }
    if (!CONNECTS_LASTFM.test(found[0].source) && !CONNECTS_LASTFM.test(spec.outside)) continue;
    const missing = LASTFM_CONNECTION_TABLES.filter((table) => !declared.includes(table));
    if (missing.length) problems.push(`${row.case}: connects to Last.fm and declares ${declared.join(', ')} without ${missing.join(' and ')}`);
    if (!DISCONNECTS_LASTFM.test(found[0].source)) problems.push(`${row.case}: connects to Last.fm and declares a reset without disconnectLastfmAfterTest in its own body`);
  }
  return problems;
}

test('a case that connects to Last.fm declares the settings and sessions with its reset and disconnects itself', () => {
  // Both lists were read from the guard: neither is empty, and each names reset tables.
  for (const name of ['DISCONNECTED_TABLES', 'SESSIONLESS_TABLES']) {
    const tables = guardedTables(name);
    assert.ok(tables.length > 0 && tables.every((table) => RESET_TABLES.includes(table)), name);
  }
  const readSource = (relativePath) => fs.readFileSync(path.join(repoRoot, relativePath), 'utf8');
  assert.deepEqual(lastfmResetProblems(readJson('tests/ci/test-data-matrix.json'), readSource), []);
  // The check reads each spec's own source, so nothing shared between specs may connect for them.
  assert.deepEqual(
    sourceFiles(E2E_ROOT).filter((file) => !file.startsWith(`${E2E_ROOT}/specs/`) && file !== CONNECT_OWNER
      && CONNECTS_LASTFM.test(readSource(file))),
    [],
  );
});

test('the Last.fm reset check names a connecting case that declares listen history alone, and passes its fixed form', () => {
  const spec = [
    "import { test } from '../support/baseFixtures.js';",
    "const ID = 'FTC-X-001';",
    "test('FTC-X-002 plays without connecting', async ({ page }) => { await page.goto('/'); });",
    'test(`${ID} connects and stays connected`, async ({ actions }) => { await actions.ensureLastfmConnected({}); });',
    "test('FTC-X-003 connects and disconnects', async ({ actions, page }) => {",
    '  try { await actions.connectLastfm({}); } finally { await disconnectLastfmAfterTest(page); }',
    '});',
  ].join('\n');
  const row = (title, tables) => ({ case: title, test: 'spec.js', workerAccountReset: tables });
  const history = ['app.playback_last_played', 'integration.listen_history'];
  const full = ['app.playback_last_played', ...LASTFM_RESET_TABLES];
  assert.deepEqual(lastfmResetProblems([
    row('FTC-X-002 plays without connecting', history),
    row('FTC-X-003 connects and disconnects', full),
    { case: 'FTC-X-001 connects and stays connected', test: 'spec.js' },
  ], () => spec), []);
  assert.deepEqual(lastfmResetProblems([row('FTC-X-001 connects and stays connected', history)], () => spec), [
    'FTC-X-001 connects and stays connected: connects to Last.fm and declares app.playback_last_played, integration.listen_history without integration.lastfm_settings and integration.lastfm_sessions',
    'FTC-X-001 connects and stays connected: connects to Last.fm and declares a reset without disconnectLastfmAfterTest in its own body',
  ]);
  assert.deepEqual(lastfmResetProblems([row('FTC-X-003 connects and disconnects', history)], () => spec), [
    'FTC-X-003 connects and disconnects: connects to Last.fm and declares app.playback_last_played, integration.listen_history without integration.lastfm_settings and integration.lastfm_sessions',
  ]);
  assert.deepEqual(lastfmResetProblems([row('FTC-X-009 renamed', history)], () => spec), [
    'FTC-X-009 renamed: 0 tests of spec.js carry this title, so its Last.fm connection cannot be read',
  ]);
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
