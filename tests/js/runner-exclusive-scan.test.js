const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const {
  helperInventoryErrors,
  runnerExclusiveScanErrors,
  titleMatcher,
} = require('../../scripts/ci/runner-exclusive-scan.cjs');

const repoRoot = path.join(__dirname, '..', '..');
const spec = 'tests/e2e/specs/example.spec.js';

function scan(source, cases) {
  return runnerExclusiveScanErrors(cases.map((entry) => ({ test: spec, ...entry })), {
    repoRoot: '/repo', readFile: () => source,
  });
}

test('a case reaching a timing helper or CPU load without the tag fails, through local functions too', () => {
  const source = [
    "import { expectTimingBudget } from '../helpers/timingBudget.js';",
    "import { startCpuLoad } from '../helpers/cpuLoad.js';",
    'async function openAlbum(page) {',
    '  await page.click("x");',
    '  expectTimingBudget(expect, 1, BUDGET, "open");',
    '}',
    "test('FTC-X-001 opens within budget', { tag: '@area:playback' }, async ({ page }) => {",
    '  await openAlbum(page);',
    '});',
    "test('FTC-X-002 plays under load', { tag: '@area:playback' }, async ({ page }) => {",
    '  const load = await startCpuLoad([page]);',
    '});',
    "test('FTC-X-003 only reads text', { tag: '@area:playback' }, async ({ page }) => {",
    '  await expect(page.getByText("{ not code }")).toBeVisible();',
    '});',
  ].join('\n');
  const errors = scan(source, [
    { case: 'FTC-X-001 opens within budget' },
    { case: 'FTC-X-002 plays under load' },
    { case: 'FTC-X-003 only reads text' },
  ]);
  assert.equal(errors.length, 2);
  assert.match(errors[0], /openAlbum -> expectTimingBudget\): FTC-X-001/);
  assert.match(errors[1], /startCpuLoad\): FTC-X-002/);
});

test('a tagged case passes, and an untagged neighbour is not blamed for a later test', () => {
  const source = [
    "test('FTC-X-010 plain', { tag: '@area:settings' }, async () => {",
    '  const text = `a ${"b"} can\'t // c`;',
    '});',
    "test('FTC-X-011 timed', { tag: ['@area:settings', '@runner-exclusive'] }, async () => {",
    '  expect(Date.now() - started).toBeLessThan(500);',
    '  expect(elapsedMs).toBeLessThanOrEqual(OPEN_WITHIN_MS);',
    '});',
  ].join('\n');
  assert.deepEqual(scan(source, [
    { case: 'FTC-X-010 plain' },
    { case: 'FTC-X-011 timed', runnerExclusive: true },
  ]), []);
  assert.equal(scan(source, [{ case: 'FTC-X-011 timed' }]).length, 1, 'both hand-written checks are seen');
});

test('template titles resolve through the spec constant and loop parameters, and a promised time counts', () => {
  const source = [
    "const CASE_ID = 'FTC-X-020';",
    'test(`${CASE_ID} starts quickly`, async () => { startCpuLoad([]); });',
    "for (const { id } of [{ id: '021' }, { id: '022' }]) {",
    '  test(`FTC-X-${id} recovers`, async () => { expectShownWithinBudgetAndKept([], () => true, "x"); });',
    '}',
    "test('FTC-X-023 shows the page within 2 s', async () => {});",
  ].join('\n');
  const errors = scan(source, [
    { case: 'FTC-X-020 starts quickly' },
    { case: 'FTC-X-021 recovers' },
    { case: 'FTC-X-022 recovers', runnerExclusive: true },
    { case: 'FTC-X-023 shows the page within 2 s' },
  ]);
  assert.deepEqual(errors.map((error) => error.split('): ')[1]), [
    'FTC-X-020 starts quickly', 'FTC-X-021 recovers', 'FTC-X-023 shows the page within 2 s',
  ]);
  assert.ok(titleMatcher('${CASE_ID} a', { CASE_ID: 'FTC-Y-1' }).test('FTC-Y-1 a'));
});

test('an exported helper that asserts time or loads the machine must be listed', () => {
  const files = {
    '/repo/tests/e2e/helpers/new.js': [
      'export function expectFastOpen(ms) {',
      '  expect(ms).toBeLessThan(OPEN_BUDGET_MS);',
      '}',
      'export function readTitle(page) { return page.title(); }',
    ].join('\n'),
    '/repo/tests/e2e/support/load.cjs': [
      'function burnAll() { return startCpuLoad([]); }',
      'module.exports = { burnAll };',
    ].join('\n'),
  };
  const errors = helperInventoryErrors({
    repoRoot: '/repo',
    listFiles: (root) => Object.keys(files).filter((file) => file.startsWith(root.replaceAll('\\', '/'))),
    readFile: (file) => files[file.replaceAll('\\', '/')],
  });
  assert.equal(errors.length, 2);
  assert.match(errors[0], /helpers\/new\.js exports expectFastOpen/);
  assert.match(errors[1], /support\/load\.cjs exports burnAll/);
});

test('every timing or load helper in this checkout is listed', () => {
  assert.deepEqual(helperInventoryErrors({ repoRoot }), []);
});
