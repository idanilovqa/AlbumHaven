const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const repoRoot = path.resolve(__dirname, '..', '..');
const { detectRestartCases, restartUsingTests } = require('../../scripts/ci/functional-restart-cases.cjs');

const titles = (source) => restartUsingTests(source).map((found) => found.exact ?? String(found.pattern));

test('a test that destructures the restart controller restarts; one that does not, does not', () => {
  assert.deepEqual(titles(`
    test('restarts', async ({ page, managedAppLifecycle }) => {});
    test('reads only', async ({ page }) => {});
    test.skip('skipped restart', async ({ managedAppLifecycle }) => {});
  `), ['restarts', 'skipped restart']);
});

test('a hook of an enclosing describe makes every test of that describe restart, and no other', () => {
  assert.deepEqual(titles(`
    test.describe('restarting group', () => {
      test.afterEach(async ({ managedAppLifecycle }) => {});
      test('inside', async ({ page }) => {});
    });
    test('outside', async ({ page }) => {});
  `), ['inside']);
});

test('an in-file fixture that needs the controller counts, directly, through another fixture or as auto', () => {
  assert.deepEqual(titles(`
    const restartTest = base.extend({
      cleanup: async ({ managedAppLifecycle }, use) => { await use(); },
      watched: async ({ cleanup }, use) => { await use(); },
    });
    restartTest('uses the chain', async ({ watched }) => {});
    restartTest('uses neither', async ({ page }) => {});
  `), ['uses the chain']);
  assert.deepEqual(titles(`
    const autoTest = base.extend({
      reset: [async ({ managedAppLifecycle }, use) => { await use(); }, { auto: true }],
    });
    autoTest('every test', async ({ page }) => {});
  `), ['every test']);
});

test('a template-literal title matches any text in place of each expression', () => {
  const [found] = restartUsingTests('for (const x of xs) test(`watcher ${x} survives`, async ({ managedAppLifecycle }) => {});');
  assert.ok(found.pattern.test('watcher curly survives'));
  assert.ok(!found.pattern.test('watcher survives later'));
});

test('every restart-using test of the functional matrix maps to a matrix case', () => {
  const matrix = JSON.parse(fs.readFileSync(path.join(repoRoot, 'tests', 'ci', 'test-data-matrix.json'), 'utf8'));
  const specs = new Set(matrix.filter((row) => row.project === 'functional' || row.profile === 'functional-core')
    .map((row) => row.test).filter((spec) => fs.existsSync(path.join(repoRoot, spec))));
  const { restartCases, unmatched } = detectRestartCases(repoRoot, matrix, specs);
  assert.deepEqual(unmatched, []);
  assert.ok(restartCases.size > 0);
  assert.ok([...restartCases].some((name) => name.startsWith('FTC-LIBROOTS-027 ')),
    'the offline tag-edit restart case tests a start');
});
