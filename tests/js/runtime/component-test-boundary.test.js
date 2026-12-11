const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const repoRoot = path.join(__dirname, '..', '..', '..');
const { checkBoundary } = require(path.join(repoRoot, 'scripts', 'ci', 'component-test-boundary.cjs'));

const e2e = (source) => ({ file: 'tests/e2e/specs/seeded.spec.js', kind: 'e2e', source });
const sdkSpec = (source) => ({ file: 'tests/component-sdk/specs/seeded.spec.js', kind: 'spec', source });
const legacySpec = (source) => ({ file: 'tests/components/seeded.spec.js', kind: 'spec', source });
const problems = (files, allowList = {}) => checkBoundary({ files, allowList });

test('the current tree keeps the component test boundary', () => {
  assert.deepEqual(checkBoundary(), []);
});

test('an end-to-end test may not import the SDK or intercept a request', () => {
  assert.match(problems([e2e("import { test } from '../../component-sdk/index.js';")]).join('\n'), /seeded\.spec\.js:1 imports the component test SDK/);
  assert.match(problems([e2e("const sdk = require('../../component-sdk/geometry.js');")]).join('\n'), /imports the component test SDK/);
  for (const call of ["page.route('**/api/**', (route) => route.abort());", 'context.route(/x/, handler);', 'this.page.routeWebSocket(/socket/, handler);', "page.routeFromHAR('run.har');"]) {
    assert.match(problems([e2e(call)]).join('\n'), /intercepts a request/, call);
  }
  assert.deepEqual(problems([e2e("await page.goto('/'); await expect(page.getByRole('main')).toBeVisible();")]), []);
});

test('a component spec may not build its page by hand or stub production code', () => {
  const seeded = {
    'set-content': "await page.setContent('<div id=\"table\"></div>');",
    'inline-script': "await page.addScriptTag({ content: 'window.x = 1' });",
    'source-slice': "const source = fs.readFileSync('music_app/static/js/runtime/album-track-table.js', 'utf8').slice(10);",
    'template-text': "const { expandTemplate } = require('../components/templateSource.js');",
    'stubbed-global': 'await page.evaluate(() => { window.escapeHtml = (value) => String(value); });',
  };
  for (const [name, source] of Object.entries(seeded)) {
    assert.equal(problems([sdkSpec(source)]).length, 1, name);
  }
  // Page scaffolding the SDK owns is not a stub: a host region and a spec's own window names.
  assert.deepEqual(problems([sdkSpec("await page.evaluate(() => { window.seededCount = 1; document.body.insertAdjacentHTML('beforeend', '<nav></nav>'); });")]), []);
});

test('the allow-list covers only legacy specs, rule by rule, and only shrinks', () => {
  const source = "await page.setContent('<div></div>');";
  assert.deepEqual(problems([legacySpec(source)], { 'tests/components/seeded.spec.js': ['set-content'] }), []);
  assert.match(problems([legacySpec(`${source} window.escapeHtml = String;`)], { 'tests/components/seeded.spec.js': ['set-content'] }).join('\n'), /replaces a global/);
  assert.match(problems([sdkSpec(source)], { 'tests/component-sdk/specs/seeded.spec.js': ['set-content'] }).join('\n'), /only specs under tests\/components\//);
  assert.match(problems([legacySpec("await page.goto('/');")], { 'tests/components/seeded.spec.js': ['set-content'] }).join('\n'), /no longer builds its page with setContent; delete the entry/);
});
