const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const acorn = require('acorn');

// A file under tests/e2e that uses a name another tests/e2e module exports must import or declare it. Nothing
// else reads a spec before its browser job runs it, so a removed import that is still used (FTC-SEARCH-NAV-005A
// lost observeInteractionBreakdown) otherwise fails as a ReferenceError in the hosted run.
//
// Scope: names tests/e2e exports. A name declared anywhere in the file counts as declared, so a callback that
// runs in the page may keep using the page's own globals (document, state), which no tests/e2e module exports.

const repoRoot = path.resolve(__dirname, '..', '..');
const E2E_ROOT = path.join(repoRoot, 'tests', 'e2e');

function sourceFiles(directory) {
  return fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const entryPath = path.join(directory, entry.name);
    if (entry.isDirectory()) return sourceFiles(entryPath);
    return /\.(?:js|mjs)$/u.test(entry.name) ? [entryPath] : [];
  });
}

function parse(source) {
  return acorn.parse(source, { ecmaVersion: 'latest', sourceType: 'module', allowHashBang: true, locations: true });
}

function exportedNames(ast) {
  return ast.body.filter((node) => node.type === 'ExportNamedDeclaration').flatMap((node) => [
    ...node.specifiers.map((specifier) => specifier.exported.name),
    ...(node.declaration?.id ? [node.declaration.id.name] : []),
    ...(node.declaration?.declarations || []).filter(({ id }) => id.type === 'Identifier').map(({ id }) => id.name),
  ]);
}

/** Every identifier the file reads or writes that it declares nowhere: [{ name, line }]. */
function undeclaredNames(ast) {
  const declared = new Set();
  const used = [];
  const declare = (pattern) => {
    if (!pattern) return;
    if (pattern.type === 'Identifier') declared.add(pattern.name);
    else if (pattern.type === 'ObjectPattern') pattern.properties.forEach((property) => declare(property.argument || property.value));
    else if (pattern.type === 'ArrayPattern') pattern.elements.forEach(declare);
    else if (pattern.type === 'RestElement') declare(pattern.argument);
    else if (pattern.type === 'AssignmentPattern') declare(pattern.left);
  };
  const isNameOnly = (parent, key) => (
    (parent.type === 'MemberExpression' && key === 'property' && !parent.computed)
    || (['Property', 'MethodDefinition', 'PropertyDefinition'].includes(parent.type) && key === 'key' && !parent.computed)
    || (['LabeledStatement', 'BreakStatement', 'ContinueStatement'].includes(parent.type) && key === 'label')
    || parent.type === 'ExportSpecifier'
    || parent.type === 'MetaProperty'
  );
  const visit = (node, parent, key) => {
    if (node.type.startsWith('Import') && node.local) {
      declared.add(node.local.name);
      return;
    }
    if (node.type === 'Identifier') {
      if (!isNameOnly(parent, key)) used.push({ name: node.name, line: node.loc.start.line });
      return;
    }
    if (node.type === 'VariableDeclarator') declare(node.id);
    if (node.type === 'CatchClause') declare(node.param);
    if (node.id && /^(?:Function|Class)/u.test(node.type)) declared.add(node.id.name);
    if (node.params) node.params.forEach(declare);
    for (const [childKey, child] of Object.entries(node)) {
      if (childKey === 'loc') continue;
      for (const item of Array.isArray(child) ? child : [child]) {
        if (item && typeof item.type === 'string') visit(item, node, childKey);
      }
    }
  };
  visit(ast, { type: 'Root' }, '');
  return used.filter(({ name }) => !declared.has(name));
}

test('a removed import that is still used is found, and page globals in a callback are not', () => {
  const names = (source) => undeclaredNames(parse(source)).map(({ name }) => name);
  assert.deepEqual(names("import { kept } from './helpers.js';\nawait kept(); await dropped(page);"), ['dropped', 'page']);
  assert.deepEqual(
    names('const read = async (page, { a, b: [c], ...rest }) => page.evaluate(() => document.title + a + c + rest);'),
    ['document'],
  );
  assert.deepEqual(names('function f(x = 1) { try { f(x); } catch (error) { return { f, x: error.x }; } }'), []);
  assert.deepEqual(exportedNames(parse('export const a = 1; export function b() {} const c = 2; export { c as d };')), ['a', 'b', 'd']);
});

test('no file under tests/e2e uses a tests/e2e export it neither imports nor declares', () => {
  const files = sourceFiles(E2E_ROOT).map((filePath) => ({ filePath, ast: parse(fs.readFileSync(filePath, 'utf8')) }));
  const exported = new Set(files.flatMap(({ ast }) => exportedNames(ast)));
  const missing = files.flatMap(({ filePath, ast }) => undeclaredNames(ast)
    .filter(({ name }) => exported.has(name))
    .map(({ name, line }) => `${path.relative(repoRoot, filePath).replaceAll('\\', '/')}:${line} ${name}`));
  assert.ok(files.length > 100, 'tests/e2e was read');
  assert.deepEqual(missing, []);
});
