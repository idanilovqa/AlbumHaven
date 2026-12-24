const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const repoRoot = path.join(__dirname, '..', '..', '..');
const {
  analyzeSource,
  checkManifest,
  componentClosure,
  computeModules,
  loadManifest,
} = require(path.join(repoRoot, 'scripts', 'component-manifest.cjs'));
const { RUNTIME_SCRIPT_PATHS } = require(path.join(repoRoot, 'scripts', 'build-runtime-bundle.cjs'));

test('the committed component manifest declares every file and global its modules need', () => {
  assert.deepEqual(checkManifest(loadManifest()), []);
});

test('the runtime bundle takes its load order from the component manifest', () => {
  assert.deepEqual(RUNTIME_SCRIPT_PATHS, loadManifest().bundle.modules);
});

test('a component closure lists production modules in bundle order', () => {
  const manifest = loadManifest();
  const closure = componentClosure(manifest, 'SearchInput');
  assert.ok(closure.includes('js/runtime/search-input.js'));
  const order = manifest.bundle.modules;
  const bundled = closure.filter((file) => order.includes(file));
  assert.deepEqual(bundled, [...bundled].sort((a, b) => order.indexOf(a) - order.indexOf(b)));
});

test('analysis finds top-level, window and IIFE exports, and free reads', () => {
  const result = analyzeSource(`
    const local = 1;
    function helper(value) { const inner = value; return inner + local + freeRead; }
    if (typeof optionalProbe === 'function') optionalProbe.name;
    window.exported = helper;
    (function (scope) {
      const api = { fromApi };
      function fromApi() { return shadowed; }
      Object.assign(scope, api);
      scope.assigned = true;
    })(typeof window !== 'undefined' ? window : globalThis);
  `);
  assert.deepEqual([...result.provides].sort(), ['assigned', 'exported', 'fromApi', 'helper', 'local']);
  assert.equal(result.reads.get('freeRead'), 'required');
  assert.equal(result.reads.get('shadowed'), 'required');
  assert.equal(result.reads.get('optionalProbe'), 'required', 'a probed name that is also used is required');
  assert.equal(analyzeSource('typeof onlyProbed === "function";').reads.get('onlyProbed'), 'optional');
  assert.equal(result.reads.has('inner'), false);
  assert.equal(result.reads.has('value'), false);
});

// ---- Seeded defects: an in-memory manifest whose files are given as source text ----

function fixture(overrides = {}) {
  const sources = {
    'js/runtime/a.js': 'function provideA() { return 1; }',
    'js/runtime/b.js': 'function useA() { return provideA() + hostThing; }',
    'js/host.js': 'window.hostThing = 2;',
    ...overrides.sources,
  };
  const manifest = {
    bundle: { modules: ['js/runtime/a.js', 'js/runtime/b.js'] },
    host: { hostThing: 'js/host.js' },
    components: {
      Widget: { templates: ['partials/widget.html'], modules: ['js/runtime/b.js'], selectors: ['widget'], css: ['css/widget.css'], reads: ['hostThing'] },
    },
    modules: {},
    ...overrides.manifest,
  };
  const options = {
    analyze: (file) => analyzeSource(sources[file]),
    exists: (file) => Object.prototype.hasOwnProperty.call(sources, file),
    templateFileExists: (name) => name === 'partials/widget.html',
    readTemplate: () => '<div class="widget"></div>',
    readModule: (file) => sources[file],
    runtimeFiles: manifest.bundle.modules.filter((file) => file.startsWith('js/runtime/')).concat(overrides.extraRuntimeFiles || []),
    sheets: overrides.sheets || [{ file: 'css/widget.css', source: '.widget { color: red; }' }, { file: 'css/other.css', source: '.widget-row {}' }],
  };
  if (!overrides.keepStaleModules) manifest.modules = computeModules(manifest, options.analyze).modules;
  return { manifest, options };
}

test('the seeded fixture is complete', () => {
  const { manifest, options } = fixture();
  assert.deepEqual(checkManifest(manifest, options), []);
});

test('an undeclared global read fails', () => {
  const { manifest, options } = fixture({ sources: { 'js/runtime/b.js': 'function useA() { return provideA() + hostThing + nobodyProvides; }' } });
  assert.ok(checkManifest(manifest, options).some((problem) => /b\.js reads undeclared global nobodyProvides/.test(problem)));
});

test('an undeclared typeof probe fails', () => {
  const { manifest, options } = fixture({ sources: { 'js/runtime/b.js': 'function useA() { if (typeof ghost === "function") return 0; return provideA() + hostThing; }' } });
  assert.ok(checkManifest(manifest, options).some((problem) => /undeclared global ghost \(typeof probe\)/.test(problem)));
});

test('a window read nothing declares fails, and an external one that nothing reads is stale', () => {
  const sources = { 'js/runtime/b.js': 'function useA() { return provideA() + hostThing + (window.ghost?.draw() || window.innerWidth); }' };
  const undeclared = fixture({ sources });
  assert.ok(checkManifest(undeclared.manifest, undeclared.options).some((problem) => /b\.js reads undeclared global ghost \(window read\)/.test(problem)));
  const declared = fixture({ sources, manifest: { external: { ghost: 'the page' } } });
  assert.deepEqual(checkManifest(declared.manifest, declared.options), []);
  const stale = fixture({ manifest: { external: { ghost: 'the page' } } });
  assert.ok(checkManifest(stale.manifest, stale.options).includes('external global ghost is read by no manifest module'));
});

test('a missing module file fails', () => {
  const { manifest, options } = fixture({ manifest: { bundle: { modules: ['js/runtime/a.js', 'js/runtime/b.js', 'js/runtime/gone.js'] } } });
  assert.ok(checkManifest(manifest, options).includes('missing module file js/runtime/gone.js'));
});

test('a runtime module outside the bundle fails', () => {
  const { manifest, options } = fixture({ extraRuntimeFiles: ['js/runtime/stray.js'] });
  assert.ok(checkManifest(manifest, options).includes('runtime module js/runtime/stray.js is not in bundle.modules'));
});

test('an out-of-date dependency section fails', () => {
  const { manifest, options } = fixture({ keepStaleModules: true });
  assert.ok(checkManifest(manifest, options).some((problem) => /modules\["js\/runtime\/b\.js"\] is out of date/.test(problem)));
});

test('a host global its provider does not define fails', () => {
  const { manifest, options } = fixture({ sources: { 'js/host.js': 'window.somethingElse = 2;' } });
  assert.ok(checkManifest(manifest, options).includes('host global hostThing: js/host.js does not provide it'));
});

test('a component with a stale stylesheet list or an unused selector fails', () => {
  const stale = fixture({ sheets: [{ file: 'css/widget.css', source: '.widget {}' }, { file: 'css/late.css', source: '.widget:hover {}' }] });
  assert.ok(checkManifest(stale.manifest, stale.options).some((problem) => /Widget: css is out of date/.test(problem)));
  const typo = fixture({ manifest: { components: { Widget: { templates: ['partials/widget.html'], modules: ['js/runtime/b.js'], selectors: ['wigdet'], css: [], reads: ['hostThing'] } } } });
  assert.ok(checkManifest(typo.manifest, typo.options).includes('Widget: selector wigdet does not appear in its templates or modules'));
});
