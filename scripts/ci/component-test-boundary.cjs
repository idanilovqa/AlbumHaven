// Component test boundary guard (P9-COMPSDK-006).
//
// End-to-end tests drive the real app: no file under tests/e2e imports the component test SDK or
// intercepts a request (route, routeFromHAR, routeWebSocket). Component specs load production code:
// no spec builds its page with setContent, injects inline script, reads files or template text,
// answers requests with route, or replaces a global that a production module provides. The fake
// backend inside the SDK is the one place requests are answered (owner decision, 2026-11-30).
//
// Specs that predate the SDK are listed, rule by rule, in tests/ci/component-test-boundary.json. The
// list only shrinks: an entry whose rule no longer occurs fails until it is deleted, a spec that
// mounts through the SDK may not be listed, and P9-COMPSDK-005 empties it. Helpers beside the specs
// follow the same rules, so scaffolding cannot move into one.
//
//   node scripts/ci/component-test-boundary.cjs     report violations (exit 1 on any)

const fs = require('node:fs');
const path = require('node:path');
const acorn = require('acorn');
const { analyzeSource, loadManifest } = require('../component-manifest.cjs');

const repoRoot = path.join(__dirname, '..', '..');
const allowListPath = path.join(repoRoot, 'tests', 'ci', 'component-test-boundary.json');
const SDK_ROOT = 'tests/components/sdk';
const INTERCEPTION_METHODS = new Set(['route', 'routeFromHAR', 'routeWebSocket']);
const GLOBAL_OBJECTS = new Set(['window', 'globalThis', 'self']);

const RULES = {
  'sdk-import': 'imports the component test SDK',
  interception: 'intercepts a request',
  'set-content': 'builds its page with setContent',
  'inline-script': 'injects inline script with addScriptTag({ content })',
  'source-slice': 'reads a file or template text instead of loading it through the SDK',
  'stubbed-global': 'replaces a global a production module provides',
  'listed-sdk-spec': 'mounts through the SDK, so it may not be listed in tests/ci/component-test-boundary.json',
};

let productionGlobals = null;
// Every top-level name a manifest module provides: replacing one in a spec tests a stub, not the app.
function providedGlobals() {
  if (!productionGlobals) {
    productionGlobals = new Set();
    for (const file of Object.keys(loadManifest().modules)) {
      for (const name of analyzeSource(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', file), 'utf8')).provides) productionGlobals.add(name);
    }
  }
  return productionGlobals;
}

const toPosix = (file) => file.split(path.sep).join('/');

function listFiles(directory, accept) {
  const root = path.join(repoRoot, directory);
  if (!fs.existsSync(root)) return [];
  return fs.readdirSync(root, { recursive: true })
    .map((entry) => toPosix(path.join(directory, entry)))
    .filter((file) => accept(file) && fs.statSync(path.join(repoRoot, file)).isFile());
}

function parse(source) {
  const options = { ecmaVersion: 'latest', locations: true, allowHashBang: true, allowAwaitOutsideFunction: true };
  try {
    return acorn.parse(source, { ...options, sourceType: 'module' });
  } catch (_error) {
    return acorn.parse(source, { ...options, sourceType: 'script' });
  }
}

// Calls `visit` on every node of the tree.
function eachNode(node, visit) {
  if (!node || typeof node.type !== 'string') return;
  visit(node);
  for (const [key, value] of Object.entries(node)) {
    if (key === 'loc') continue;
    if (Array.isArray(value)) value.forEach((child) => eachNode(child, visit));
    else if (value && typeof value === 'object') eachNode(value, visit);
  }
}

const propertyName = (member) => (member.computed ? member.property.value : member.property.name);

// Where a require() or import of `specifier` from `file` lands, repository-relative.
function resolvedImport(file, specifier) {
  if (typeof specifier !== 'string' || !specifier.startsWith('.')) return '';
  return toPosix(path.relative(repoRoot, path.resolve(repoRoot, path.dirname(file), specifier)));
}

const isGlobalObject = (node) => node?.type === 'Identifier' && GLOBAL_OBJECTS.has(node.name);

// The names a node sets on the global object: `window.x = ...`, `Object.assign(window, { x })` or
// `Object.defineProperty(window, 'x', ...)`.
function assignedGlobals(node) {
  if (node.type === 'AssignmentExpression' && node.left.type === 'MemberExpression' && isGlobalObject(node.left.object)) return [propertyName(node.left)];
  if (node.type !== 'CallExpression' || node.callee.type !== 'MemberExpression' || node.callee.object.name !== 'Object' || !isGlobalObject(node.arguments[0])) return [];
  if (propertyName(node.callee) === 'defineProperty') return [node.arguments[1]?.value];
  if (propertyName(node.callee) !== 'assign') return [];
  return node.arguments.slice(1).flatMap((source) => (source.properties || []).map((property) => property.key?.name || property.key?.value));
}

// Every rule a file breaks, with its line. `kind` is 'e2e' or 'spec'.
function scanSource(file, source, kind) {
  const found = [];
  const report = (rule, node, detail) => found.push({ file, line: node.loc.start.line, rule, detail });
  const checkImport = (node, specifier) => {
    const target = resolvedImport(file, specifier);
    if (target === SDK_ROOT || target.startsWith(`${SDK_ROOT}/`)) {
      if (kind === 'e2e') report('sdk-import', node, specifier);
      else found.mountsThroughSdk = true;
    }
    if (kind === 'spec' && /(^|\/)templateSource(\.js)?$/.test(target)) report('source-slice', node, specifier);
  };
  eachNode(parse(source), (node) => {
    if (node.type === 'ImportDeclaration' || node.type === 'ImportExpression') checkImport(node, node.source.value);
    if (node.type === 'CallExpression' && node.callee.type === 'Identifier' && node.callee.name === 'require') checkImport(node, node.arguments[0]?.value);
    if (node.type === 'CallExpression' && node.callee.type === 'MemberExpression') {
      const method = propertyName(node.callee);
      if (INTERCEPTION_METHODS.has(method)) report('interception', node, method);
      if (kind !== 'spec') return;
      if (method === 'setContent') report('set-content', node, method);
      if (method === 'addScriptTag' && node.arguments[0]?.type === 'ObjectExpression'
        && node.arguments[0].properties.some((property) => property.key && (property.key.name || property.key.value) === 'content')) {
        report('inline-script', node, method);
      }
      if (method === 'readFileSync' || method === 'readFile') report('source-slice', node, method);
    }
    if (kind === 'spec') {
      for (const name of assignedGlobals(node)) if (providedGlobals().has(name)) report('stubbed-global', node, name);
    }
  });
  return found;
}

function loadAllowList() {
  return JSON.parse(fs.readFileSync(allowListPath, 'utf8')).legacySpecs;
}

// Violations not covered by the allow-list, plus allow-list entries that no longer hold.
function checkBoundary({ files, allowList = loadAllowList() } = {}) {
  const sources = files || [
    ...listFiles('tests/e2e', (file) => /\.(c|m)?js$/.test(file)).map((file) => ({ file, kind: 'e2e' })),
    ...listFiles('tests/components', (file) => file.endsWith('.js') && !file.startsWith(`${SDK_ROOT}/`)).map((file) => ({ file, kind: 'spec' })),
  ].map((entry) => ({ ...entry, source: fs.readFileSync(path.join(repoRoot, entry.file), 'utf8') }));

  const problems = [];
  const seen = new Set();
  const scanned = new Set(sources.map((entry) => entry.file));
  for (const { file, source, kind } of sources) {
    const violations = scanSource(file, source, kind);
    if (violations.mountsThroughSdk && allowList[file]) problems.push(`${file} ${RULES['listed-sdk-spec']}.`);
    for (const violation of violations) {
      const key = `${file}\u0000${violation.rule}`;
      seen.add(key);
      const allowed = kind === 'spec' && (allowList[file] || []).includes(violation.rule);
      if (!allowed) problems.push(`${file}:${violation.line} ${RULES[violation.rule]} (${violation.detail}).`);
    }
  }
  for (const [file, rules] of Object.entries(allowList)) {
    if (!scanned.has(file)) problems.push(`${file}: listed in the allow-list, but no such file is under tests/components.`);
    for (const rule of rules) {
      if (!RULES[rule]) problems.push(`${file}: unknown rule ${rule} in the allow-list.`);
      else if (!seen.has(`${file}\u0000${rule}`)) problems.push(`${file}: no longer ${RULES[rule]}; delete the entry from tests/ci/component-test-boundary.json.`);
    }
  }
  return problems;
}

module.exports = { RULES, checkBoundary, scanSource };

if (require.main === module) {
  const problems = checkBoundary();
  for (const problem of problems) console.error(problem);
  if (problems.length) process.exit(1);
  console.log('Component test boundary: no violations.');
}
