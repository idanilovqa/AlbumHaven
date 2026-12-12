// The functional cases that use the managed app's restart controller (`managedAppLifecycle`), found
// by parsing their specs (P9-CI-031). Not wired into the shard contract yet: it lists which cases a
// shared app process could not serve, because they restart the app mid-test.
//
// A test uses the controller when its own callback, a hook of an enclosing describe (or of the
// file), or a fixture the file defines with `extend` (directly or through another such fixture)
// destructures `managedAppLifecycle`; such a fixture marked `auto: true` runs for every test in the
// file. A title written as a template literal matches any text in place of each expression.

const fs = require('node:fs');
const path = require('node:path');
const acorn = require('acorn');

const RESTART_FIXTURE = 'managedAppLifecycle';
const HOOKS = new Set(['beforeAll', 'beforeEach', 'afterEach', 'afterAll']);
const TEST_MODIFIERS = new Set(['only', 'skip', 'fixme', 'fail', 'slow']);

// Calls `visit(node)` for each node under `node`; a `false` return skips that node's children.
function walk(node, visit) {
  if (!node || typeof node.type !== 'string' || visit(node) === false) return;
  for (const [key, value] of Object.entries(node)) {
    if (key === 'loc') continue;
    for (const child of Array.isArray(value) ? value : [value]) {
      if (child && typeof child.type === 'string') walk(child, visit);
    }
  }
}

function isFunction(node) {
  return node?.type === 'ArrowFunctionExpression' || node?.type === 'FunctionExpression';
}

function destructuredNames(fn) {
  const param = fn?.params?.[0];
  if (param?.type !== 'ObjectPattern') return [];
  return param.properties
    .filter((property) => property.type === 'Property' && property.key?.type === 'Identifier')
    .map((property) => property.key.name);
}

// The member names after the root identifier: `[]` for `test(...)`, `['describe', 'serial']` for
// `test.describe.serial(...)`; null when the callee is not such a chain.
function memberChain(callee) {
  const chain = [];
  let node = callee;
  while (node?.type === 'MemberExpression' && !node.computed && node.property.type === 'Identifier') {
    chain.unshift(node.property.name);
    node = node.object;
  }
  return node?.type === 'Identifier' ? chain : null;
}

function titleMatcher(node) {
  if (node?.type === 'Literal' && typeof node.value === 'string') return { exact: node.value };
  if (node?.type === 'TemplateLiteral') {
    const escape = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return { pattern: new RegExp(`^${node.quasis.map((quasi) => escape(quasi.value.cooked)).join('.+')}$`) };
  }
  return null;
}

function isAutoFixture(definition) {
  const options = definition?.type === 'ArrayExpression' ? definition.elements[1] : null;
  return options?.type === 'ObjectExpression' && options.properties.some((property) => (
    property.type === 'Property' && property.key?.name === 'auto' && property.value?.value === true
  ));
}

// The fixtures the file's `extend({...})` objects define that need the controller (with it), and
// whether one of them runs for every test.
function restartFixtures(ast) {
  const definitions = new Map();
  const autos = new Set();
  walk(ast, (node) => {
    if (node.type !== 'CallExpression' || memberChain(node.callee)?.at(-1) !== 'extend') return;
    if (node.arguments[0]?.type !== 'ObjectExpression') return;
    for (const property of node.arguments[0].properties) {
      if (property.type !== 'Property' || property.key?.type !== 'Identifier') continue;
      const value = property.value?.type === 'ArrayExpression' ? property.value.elements[0] : property.value;
      if (!isFunction(value)) continue;
      definitions.set(property.key.name, destructuredNames(value));
      if (isAutoFixture(property.value)) autos.add(property.key.name);
    }
  });
  const needing = new Set([RESTART_FIXTURE]);
  for (let grew = true; grew;) {
    grew = false;
    for (const [name, uses] of definitions) {
      if (!needing.has(name) && uses.some((use) => needing.has(use))) {
        needing.add(name);
        grew = true;
      }
    }
  }
  return { needing, everyTest: [...autos].some((name) => needing.has(name)) };
}

// Title matchers for the tests in `source` that use the restart controller; a test whose title is
// not a literal or template yields `{ unresolved }`.
function restartUsingTests(source) {
  const ast = acorn.parse(source, { ecmaVersion: 'latest', sourceType: 'module', locations: true });
  const { needing, everyTest } = restartFixtures(ast);
  const uses = (fn) => isFunction(fn) && destructuredNames(fn).some((name) => needing.has(name));
  const found = [];
  // The calls of one scope (the file or a describe callback), not those of the describes inside it.
  const scopeCalls = (statements) => {
    const calls = [];
    for (const statement of statements) {
      walk(statement, (node) => {
        if (isFunction(node) && node !== statement) {
          return false;
        }
        if (node.type === 'CallExpression' && memberChain(node.callee)) calls.push(node);
        return undefined;
      });
    }
    return calls;
  };
  const visitScope = (statements, inherited) => {
    const calls = scopeCalls(statements);
    const scopeUses = inherited || calls.some((call) => (
      HOOKS.has(memberChain(call.callee).at(-1)) && call.arguments.some(uses)
    ));
    for (const call of calls) {
      const chain = memberChain(call.callee);
      const callback = call.arguments.find(isFunction);
      if (!callback) continue;
      if (chain.includes('describe')) {
        visitScope(callback.body.type === 'BlockStatement' ? callback.body.body : [], scopeUses);
      } else if ((chain.length === 0 || (chain.length === 1 && TEST_MODIFIERS.has(chain[0])))
        && call.arguments.length >= 2 && (scopeUses || uses(callback))) {
        found.push(titleMatcher(call.arguments[0]) || { unresolved: `line ${call.loc.start.line}` });
      }
    }
  };
  visitScope(ast.body, everyTest);
  return found;
}

function stripTags(title) {
  return String(title).replace(/(?:\s+@[a-z][a-z0-9:-]*)+$/i, '');
}

// The matrix cases of `specPaths` whose tests use the restart controller, and each controller use
// that matched no case.
function detectRestartCases(repoRoot, matrixRows, specPaths) {
  const casesBySpec = new Map();
  for (const row of matrixRows) {
    if (!specPaths.has(row.test)) continue;
    if (!casesBySpec.has(row.test)) casesBySpec.set(row.test, []);
    casesBySpec.get(row.test).push(row.case);
  }
  const restartCases = new Set();
  const unmatched = [];
  for (const [spec, cases] of casesBySpec) {
    const source = fs.readFileSync(path.join(repoRoot, spec), 'utf8');
    if (!source.includes(RESTART_FIXTURE)) continue;
    for (const title of restartUsingTests(source)) {
      const matches = cases.filter((caseName) => {
        const bare = stripTags(caseName);
        return title.exact !== undefined ? stripTags(title.exact) === bare : Boolean(title.pattern?.test(bare));
      });
      if (!matches.length) unmatched.push(`${spec}: ${title.exact ?? title.pattern ?? title.unresolved}`);
      matches.forEach((caseName) => restartCases.add(caseName));
    }
  }
  return { restartCases, unmatched };
}

module.exports = { RESTART_FIXTURE, detectRestartCases, restartUsingTests };
