const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const repoRoot = path.join(__dirname, '..', '..', '..');
const { checkBoundary } = require(path.join(repoRoot, 'scripts', 'ci', 'component-test-boundary.cjs'));

const LISTED_FILES = 115;
const e2e = (source) => ({ file: 'tests/e2e/specs/seeded.spec.js', kind: 'e2e', source });
const spec = (source) => ({ file: 'tests/components/seeded.spec.js', kind: 'spec', source });
const problems = (files, allowList = {}) => checkBoundary({ files, allowList });

test('the current tree keeps the component test boundary', () => {
  assert.deepEqual(checkBoundary(), []);
});

test('an end-to-end test may not import the SDK or intercept a request', () => {
  assert.match(problems([e2e("import { test } from '../../components/sdk/index.js';")]).join('\n'), /seeded\.spec\.js:1 imports the component test SDK/);
  assert.match(problems([e2e("const sdk = require('../../components/sdk/geometry.js');")]).join('\n'), /imports the component test SDK/);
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
    'template-text': "const { expandTemplate } = require('./templateSource.js');",
    interception: "await page.route('**/*', (route) => route.fulfill({ body: '' }));",
    'stubbed-global': 'await page.evaluate(() => { window.escapeHtml = (value) => String(value); });',
    'assigned-global': 'Object.assign(window, { escapeHtml: String });',
    'defined-global': "Object.defineProperty(window, 'fetch', { value: () => {} });",
  };
  for (const [name, source] of Object.entries(seeded)) {
    assert.equal(problems([spec(source)]).length, 1, name);
  }
  // Page scaffolding the SDK owns is not a stub: a host region and a spec's own window names.
  assert.deepEqual(problems([spec("await page.evaluate(() => { window.seededCount = 1; document.body.insertAdjacentHTML('beforeend', '<nav></nav>'); });")]), []);
});

test('the allow-list covers one file rule by rule, never an SDK spec, and only shrinks', () => {
  const file = 'tests/components/seeded.spec.js';
  const source = "await page.setContent('<div></div>');";
  assert.deepEqual(problems([spec(source)], { [file]: ['set-content'] }), []);
  assert.match(problems([spec(`${source} window.escapeHtml = String;`)], { [file]: ['set-content'] }).join('\n'), /replaces a global/);
  assert.match(problems([spec(`const { test } = require('./sdk'); ${source}`)], { [file]: ['set-content'] }).join('\n'), /mounts through the SDK, so it may not be listed/);
  assert.match(problems([spec("await page.goto('/');")], { [file]: ['set-content'] }).join('\n'), /no longer builds its page with setContent; delete the entry/);
  assert.match(problems([], { [file]: ['set-content'] }).join('\n'), /no such file/);
  // Raise this number for no reason: a new component spec mounts through the SDK (tests/components/sdk).
  const listed = Object.keys(require(path.join(repoRoot, 'tests', 'ci', 'component-test-boundary.json')).legacySpecs).length;
  assert.ok(listed <= LISTED_FILES, `${listed} files are listed; at most ${LISTED_FILES} may be`);
});
