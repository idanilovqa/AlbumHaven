// Component manifest: what production loads for each UI component, and the global dependencies
// between the runtime modules. Read by scripts/build-runtime-bundle.cjs (bundle order) and by the
// component test SDK (what a component mount loads). tests/js/runtime/component-manifest.test.js
// fails on a missing file, an undeclared global read, or a dependency section that is out of date.
//
//   node scripts/component-manifest.cjs           report problems (exit 1 on any)
//   node scripts/component-manifest.cjs --write   rewrite the derived `modules` and each component's `css` and `reads`

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const acorn = require('acorn');

const repoRoot = path.join(__dirname, '..');
const staticRoot = path.join(repoRoot, 'music_app', 'static');
const templatesRoot = path.join(repoRoot, 'music_app', 'templates');
const manifestPath = path.join(staticRoot, 'js', 'component-manifest.json');

// Names the language or the browser provides. A free read of any other name must be provided by a
// manifest module or declared under `host`. The language names come from a fresh V8 context, so no
// Node-only global (Buffer, process) passes as a browser one.
const BROWSER_GLOBALS = new Set([
  ...vm.runInNewContext('Object.getOwnPropertyNames(globalThis)'),
  'arguments', 'queueMicrotask', 'structuredClone', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval',
  'console', 'atob', 'btoa', 'fetch', 'crypto', 'performance',
  // window and document
  'window', 'self', 'document', 'navigator', 'location', 'history', 'screen', 'visualViewport',
  'localStorage', 'sessionStorage', 'indexedDB', 'caches', 'origin', 'isSecureContext',
  'requestAnimationFrame', 'cancelAnimationFrame', 'requestIdleCallback', 'cancelIdleCallback',
  'getComputedStyle', 'matchMedia', 'getSelection', 'scrollTo', 'scrollBy', 'scrollX', 'scrollY',
  'pageXOffset', 'pageYOffset', 'innerWidth', 'innerHeight', 'outerWidth', 'outerHeight', 'devicePixelRatio',
  'alert', 'confirm', 'prompt', 'open', 'close', 'focus', 'blur', 'print', 'postMessage', 'opener', 'parent', 'top',
  'addEventListener', 'removeEventListener', 'dispatchEvent', 'name', 'status', 'frames', 'length',
  'AudioContext', 'webkitAudioContext', 'CSS', 'navigation', 'chrome', 'trustedTypes', 'speechSynthesis',
  'Image', 'Audio', 'Node', 'Element', 'Document', 'DOMParser', 'DOMMatrixReadOnly', 'FileReader', 'Worker',
  'ResizeObserver', 'IntersectionObserver', 'MutationObserver', 'AudioWorkletNode', 'AudioDecoder', 'EncodedAudioChunk', 'createImageBitmap',
  'Event', 'CustomEvent', 'AbortController', 'AbortSignal', 'URL', 'URLSearchParams', 'Headers', 'Request', 'Response',
  'Blob', 'FormData', 'ReadableStream', 'TextEncoder', 'TextDecoder', 'WebSocket', 'EventSource', 'BroadcastChannel', 'MessageChannel',
  // CommonJS probes (`typeof module !== 'undefined' && module.exports`) so Node tests can require a module.
  'module', 'require',
]);
const BROWSER_GLOBAL_PATTERN = /^(HTML|SVG)\w*Element$/;
const isBrowserGlobal = (name) => BROWSER_GLOBALS.has(name) || BROWSER_GLOBAL_PATTERN.test(name);

const readStatic = (file) => fs.readFileSync(path.join(staticRoot, file), 'utf8');

function loadManifest() {
  return JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
}

// ---- Static analysis of one classic script ----

class Scope {
  constructor(parent, isFunction) {
    this.parent = parent;
    this.isFunction = isFunction;
    this.names = new Set();
    // Parameters bound to the global object, as in `(function (scope) { ... })(window)`.
    this.globalAliases = new Set();
    // `const api = { a, b }` object literals, so `Object.assign(scope, api)` exports a and b.
    this.objectLiterals = new Map();
  }

  has(name) {
    for (let scope = this; scope; scope = scope.parent) if (scope.names.has(name)) return true;
    return false;
  }

  isGlobalObject(name) {
    for (let scope = this; scope; scope = scope.parent) {
      if (scope.globalAliases.has(name)) return true;
      if (scope.names.has(name)) return false;
    }
    return GLOBAL_OBJECTS.has(name);
  }

  objectLiteral(name) {
    for (let scope = this; scope; scope = scope.parent) {
      if (scope.objectLiterals.has(name)) return scope.objectLiterals.get(name);
      if (scope.names.has(name)) return null;
    }
    return null;
  }

  functionScope() {
    let scope = this;
    while (!scope.isFunction) scope = scope.parent;
    return scope;
  }
}

function patternNames(pattern, out = []) {
  if (!pattern) return out;
  switch (pattern.type) {
    case 'Identifier': out.push(pattern.name); break;
    case 'ObjectPattern':
      for (const property of pattern.properties) patternNames(property.type === 'RestElement' ? property.argument : property.value, out);
      break;
    case 'ArrayPattern': for (const element of pattern.elements) patternNames(element, out); break;
    case 'RestElement': patternNames(pattern.argument, out); break;
    case 'AssignmentPattern': patternNames(pattern.left, out); break;
    default: break;
  }
  return out;
}

// Hoist declarations of a block (and `var`/function declarations of nested blocks into a function scope).
function declare(statements, scope) {
  const functionScope = scope.functionScope();
  const visitVar = (node) => {
    if (!node || typeof node.type !== 'string') return;
    if (node.type === 'VariableDeclaration' && node.kind === 'var') {
      for (const declaration of node.declarations) for (const name of patternNames(declaration.id)) functionScope.names.add(name);
    }
    if (/Function/.test(node.type) || node.type === 'ClassBody') return;
    for (const key of Object.keys(node)) {
      const value = node[key];
      if (Array.isArray(value)) value.forEach(visitVar);
      else if (value && typeof value.type === 'string' && key !== 'id') visitVar(value);
    }
  };
  for (const statement of statements) {
    if (statement.type === 'FunctionDeclaration' || statement.type === 'ClassDeclaration') scope.names.add(statement.id.name);
    else if (statement.type === 'VariableDeclaration' && statement.kind !== 'var') {
      for (const declaration of statement.declarations) for (const name of patternNames(declaration.id)) scope.names.add(name);
    }
    visitVar(statement);
  }
}

const GLOBAL_OBJECTS = new Set(['window', 'globalThis', 'self']);

function objectKeys(objectExpression) {
  return objectExpression.properties
    .filter((property) => property.type === 'Property' && !property.computed)
    .map((property) => (property.key.type === 'Identifier' ? property.key.name : String(property.key.value)));
}

// `window`, `globalThis`, or `typeof window !== 'undefined' ? window : globalThis`.
function mentionsGlobalObject(node, scope) {
  if (!node || typeof node.type !== 'string') return false;
  if (node.type === 'Identifier') return GLOBAL_OBJECTS.has(node.name) && !scope.has(node.name);
  if (node.type === 'ConditionalExpression') return mentionsGlobalObject(node.consequent, scope) || mentionsGlobalObject(node.alternate, scope);
  if (node.type === 'LogicalExpression') return mentionsGlobalObject(node.left, scope) || mentionsGlobalObject(node.right, scope);
  return false;
}

/**
 * Returns { provides: Set, reads: Map<name, 'required'|'optional'>, windowReads: Set }.
 * provides: top-level declarations and `window.X =` assignments. reads: free identifiers, `optional`
 * when every read is a `typeof X` probe. windowReads: `window.X` reads.
 */
function analyzeSource(source) {
  const ast = acorn.parse(source, { ecmaVersion: 'latest', sourceType: 'script', allowHashBang: true, locations: false });
  const top = new Scope(null, true);
  const provides = new Set();
  const reads = new Map();
  const windowReads = new Set();
  const addRead = (name, optional) => {
    if (!optional) reads.set(name, 'required');
    else if (!reads.has(name)) reads.set(name, 'optional');
  };
  declare(ast.body, top);
  for (const name of top.names) provides.add(name);

  const visitFunction = (node, scope, globalParams = []) => {
    const inner = new Scope(scope, true);
    if (node.type === 'FunctionExpression' && node.id) inner.names.add(node.id.name);
    for (const param of node.params) for (const name of patternNames(param)) inner.names.add(name);
    globalParams.forEach((index) => { if (node.params[index]?.type === 'Identifier') inner.globalAliases.add(node.params[index].name); });
    for (const param of node.params) visitPatternDefaults(param, inner);
    if (node.body.type === 'BlockStatement') {
      declare(node.body.body, inner);
      for (const statement of node.body.body) visit(statement, inner);
    } else {
      visit(node.body, inner);
    }
  };

  const visitPatternDefaults = (pattern, scope) => {
    if (!pattern) return;
    if (pattern.type === 'AssignmentPattern') { visit(pattern.right, scope); visitPatternDefaults(pattern.left, scope); }
    else if (pattern.type === 'ObjectPattern') {
      for (const property of pattern.properties) {
        if (property.type === 'RestElement') visitPatternDefaults(property.argument, scope);
        else { if (property.computed) visit(property.key, scope); visitPatternDefaults(property.value, scope); }
      }
    } else if (pattern.type === 'ArrayPattern') pattern.elements.forEach((element) => visitPatternDefaults(element, scope));
    else if (pattern.type === 'RestElement') visitPatternDefaults(pattern.argument, scope);
    else if (pattern.type === 'MemberExpression') visit(pattern, scope);
  };

  const visitAssignmentTarget = (target, scope) => {
    if (target.type === 'Identifier') {
      if (!scope.has(target.name)) {
        // An implicit global write in sloppy mode; treat as a provide.
        provides.add(target.name);
      }
      return;
    }
    if (target.type === 'MemberExpression' && !target.computed && target.object.type === 'Identifier'
      && scope.isGlobalObject(target.object.name)) {
      provides.add(target.property.name);
      return;
    }
    if (target.type === 'MemberExpression') { visit(target, scope); return; }
    for (const name of patternNames(target)) if (!scope.has(name)) provides.add(name);
    visitPatternDefaults(target, scope);
  };

  function visit(node, scope, context = {}) {
    if (!node || typeof node.type !== 'string') return;
    switch (node.type) {
      case 'Identifier':
        if (!scope.has(node.name)) addRead(node.name, Boolean(context.typeofProbe));
        return;
      case 'FunctionDeclaration':
      case 'FunctionExpression':
      case 'ArrowFunctionExpression':
        visitFunction(node, scope);
        return;
      case 'ClassDeclaration':
      case 'ClassExpression': {
        const inner = new Scope(scope, false);
        if (node.id) inner.names.add(node.id.name);
        visit(node.superClass, inner);
        for (const member of node.body.body) {
          if (member.computed) visit(member.key, inner);
          if (member.type === 'StaticBlock') {
            const block = new Scope(inner, true);
            declare(member.body, block);
            member.body.forEach((statement) => visit(statement, block));
          } else if (member.value) {
            visit(member.value, new Scope(inner, true));
          }
        }
        return;
      }
      case 'BlockStatement':
      case 'StaticBlock': {
        const inner = new Scope(scope, false);
        declare(node.body, inner);
        node.body.forEach((statement) => visit(statement, inner));
        return;
      }
      case 'ForStatement':
      case 'ForInStatement':
      case 'ForOfStatement': {
        const inner = new Scope(scope, false);
        const head = node.init || node.left;
        if (head && head.type === 'VariableDeclaration' && head.kind !== 'var') {
          for (const declaration of head.declarations) for (const name of patternNames(declaration.id)) inner.names.add(name);
        }
        if (head && head.type === 'VariableDeclaration') {
          for (const declaration of head.declarations) { visitPatternDefaults(declaration.id, inner); visit(declaration.init, inner); }
        } else if (node.left) visitAssignmentTarget(node.left, inner);
        else visit(node.init, inner);
        visit(node.test, inner); visit(node.update, inner); visit(node.right, inner); visit(node.body, inner);
        return;
      }
      case 'SwitchStatement': {
        visit(node.discriminant, scope);
        const inner = new Scope(scope, false);
        declare(node.cases.flatMap((c) => c.consequent), inner);
        for (const switchCase of node.cases) { visit(switchCase.test, inner); switchCase.consequent.forEach((s) => visit(s, inner)); }
        return;
      }
      case 'CatchClause': {
        const inner = new Scope(scope, false);
        for (const name of patternNames(node.param)) inner.names.add(name);
        visit(node.body, inner);
        return;
      }
      case 'VariableDeclaration':
        for (const declaration of node.declarations) {
          if (declaration.id.type === 'Identifier' && declaration.init?.type === 'ObjectExpression') {
            scope.objectLiterals.set(declaration.id.name, objectKeys(declaration.init));
          }
          visitPatternDefaults(declaration.id, scope);
          visit(declaration.init, scope);
        }
        return;
      case 'CallExpression': {
        const callee = node.callee;
        if (/^(Function|ArrowFunction)Expression$/.test(callee.type)) {
          // An IIFE: a parameter that receives the global object is a global alias.
          const globalParams = node.arguments.map((argument, index) => (mentionsGlobalObject(argument, scope) ? index : -1)).filter((index) => index >= 0);
          visitFunction(callee, scope, globalParams);
          node.arguments.forEach((argument) => visit(argument, scope));
          return;
        }
        if (callee.type === 'MemberExpression' && !callee.computed && callee.object.type === 'Identifier' && callee.object.name === 'Object'
          && callee.property.name === 'assign' && node.arguments[0]?.type === 'Identifier' && scope.isGlobalObject(node.arguments[0].name)) {
          for (const source of node.arguments.slice(1)) {
            const keys = source.type === 'ObjectExpression' ? objectKeys(source) : source.type === 'Identifier' ? scope.objectLiteral(source.name) : null;
            for (const key of keys || []) provides.add(key);
          }
        }
        visit(callee, scope);
        node.arguments.forEach((argument) => visit(argument, scope));
        return;
      }
      case 'MemberExpression':
        if (!node.computed && node.object.type === 'Identifier' && scope.isGlobalObject(node.object.name)) {
          windowReads.add(node.property.name);
          return;
        }
        visit(node.object, scope, context.typeofProbe ? { typeofProbe: false } : {});
        if (node.computed) visit(node.property, scope);
        return;
      case 'Property':
        if (node.computed) visit(node.key, scope);
        visit(node.value, scope);
        return;
      case 'PropertyDefinition':
      case 'MethodDefinition':
        if (node.computed) visit(node.key, scope);
        visit(node.value, scope);
        return;
      case 'LabeledStatement': visit(node.body, scope); return;
      case 'BreakStatement':
      case 'ContinueStatement': return;
      case 'UnaryExpression':
        visit(node.argument, scope, { typeofProbe: node.operator === 'typeof' && node.argument.type === 'Identifier' });
        return;
      case 'AssignmentExpression':
        visitAssignmentTarget(node.left, scope);
        if (node.operator !== '=' && node.left.type === 'Identifier') visit(node.left, scope);
        visit(node.right, scope);
        return;
      case 'UpdateExpression':
        visit(node.argument, scope);
        return;
      case 'MetaProperty': return;
      default:
        for (const key of Object.keys(node)) {
          if (key === 'type' || key === 'start' || key === 'end') continue;
          const value = node[key];
          if (Array.isArray(value)) value.forEach((child) => visit(child, scope));
          else if (value && typeof value.type === 'string') visit(value, scope);
        }
    }
  }

  ast.body.forEach((statement) => visit(statement, top));
  for (const name of provides) reads.delete(name);
  return { provides, reads, windowReads };
}

const analysisCache = new Map();
function analyzeFile(relativePath) {
  if (!analysisCache.has(relativePath)) {
    analysisCache.set(relativePath, analyzeSource(readStatic(relativePath)));
  }
  return analysisCache.get(relativePath);
}

// ---- Graph and checks ----

function componentModules(manifest) {
  const modules = new Set();
  for (const component of Object.values(manifest.components || {})) for (const file of component.modules || []) modules.add(file);
  return modules;
}

function analyzedModules(manifest) {
  return [...new Set([...manifest.bundle.modules, ...componentModules(manifest)])];
}

/**
 * Derived `modules` section: for each module, the modules it needs and the host globals it reads. A read of a name
 * that no module, `host`, `external` or browser provides is undeclared, whether it is `X` or `window.X`.
 */
function computeModules(manifest, analyze = analyzeFile) {
  const files = analyzedModules(manifest);
  const host = manifest.host || {};
  const providers = new Map();
  for (const file of files) for (const name of analyze(file).provides) {
    if (!providers.has(name)) providers.set(name, []);
    providers.get(name).push(file);
  }
  const modules = {};
  const undeclared = [];
  for (const file of files) {
    const { reads, windowReads } = analyze(file);
    const requires = new Set();
    const hostReads = new Set();
    for (const [name, kind] of reads) {
      const owners = (providers.get(name) || []).filter((owner) => owner !== file);
      if (owners.length) owners.forEach((owner) => requires.add(owner));
      else if (Object.prototype.hasOwnProperty.call(host, name)) hostReads.add(name);
      else if (!isBrowserGlobal(name)) undeclared.push({ file, name, kind });
    }
    for (const name of windowReads) {
      const owners = (providers.get(name) || []).filter((owner) => owner !== file);
      owners.forEach((owner) => requires.add(owner));
      if (owners.length || isBrowserGlobal(name) || Object.prototype.hasOwnProperty.call(manifest.external || {}, name)) continue;
      if (Object.prototype.hasOwnProperty.call(host, name)) hostReads.add(name);
      else if (!analyze(file).provides.has(name)) undeclared.push({ file, name, kind: 'window' });
    }
    modules[file] = { requires: [...requires].sort(), hostReads: [...hostReads].sort() };
  }
  return { modules, undeclared, providers };
}

/** Modules a component loads: its declared modules and everything they need, in bundle order. */
function componentClosure(manifest, key, modules = computeModules(manifest).modules) {
  const component = manifest.components[key];
  const seen = new Set();
  const stack = [...(component.modules || [])];
  while (stack.length) {
    const file = stack.pop();
    if (seen.has(file)) continue;
    seen.add(file);
    for (const required of (modules[file] || { requires: [] }).requires) stack.push(required);
  }
  const order = analyzedModules(manifest);
  return order.filter((file) => seen.has(file));
}

let stylesheetCache = null;
function stylesheets() {
  if (!stylesheetCache) {
    stylesheetCache = [];
    const walk = (dir) => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const file = path.join(dir, entry.name);
        if (entry.isDirectory()) walk(file);
        else if (entry.name.endsWith('.css')) stylesheetCache.push({ file: path.relative(staticRoot, file).split(path.sep).join('/'), source: fs.readFileSync(file, 'utf8') });
      }
    };
    walk(path.join(staticRoot, 'css'));
    stylesheetCache.sort((a, b) => a.file.localeCompare(b.file));
  }
  return stylesheetCache;
}

const escapeRegExp = (value) => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** Every stylesheet with a rule for one of the component's root classes. */
function computeComponentCss(component, sheets = stylesheets()) {
  const patterns = (component.selectors || []).map((name) => new RegExp(`\\.${escapeRegExp(name)}(?![\\w-])`));
  return sheets.filter((sheet) => patterns.some((pattern) => pattern.test(sheet.source))).map((sheet) => sheet.file);
}

function computeComponentReads(manifest, key, modules) {
  const reads = new Set();
  for (const file of componentClosure(manifest, key, modules)) for (const name of modules[file].hostReads) reads.add(name);
  return [...reads].sort();
}

function templatePath(name) {
  const [prefix, ...rest] = name.split('/');
  return prefix === 'inline-js' ? path.join(staticRoot, 'js', 'inline', ...rest) : path.join(templatesRoot, name);
}

function readTemplateFile(name) {
  return fs.readFileSync(templatePath(name), 'utf8');
}

function templateExists(name) {
  return fs.existsSync(templatePath(name));
}

function checkManifest(manifest, {
  analyze = analyzeFile,
  exists = (file) => fs.existsSync(path.join(staticRoot, file)),
  templateFileExists = templateExists,
  readTemplate = readTemplateFile,
  readModule = readStatic,
  runtimeFiles = listRuntimeFiles(),
  sheets = stylesheets(),
} = {}) {
  const problems = [];
  const bundle = manifest.bundle.modules;
  const duplicates = bundle.filter((file, index) => bundle.indexOf(file) !== index);
  for (const file of duplicates) problems.push(`bundle lists ${file} twice`);
  for (const file of analyzedModules(manifest)) if (!exists(file)) problems.push(`missing module file ${file}`);
  for (const file of runtimeFiles) if (!bundle.includes(file)) problems.push(`runtime module ${file} is not in bundle.modules`);
  if (problems.length) return problems;

  const { modules, undeclared, providers } = computeModules(manifest, analyze);
  for (const { file, name, kind } of undeclared) {
    problems.push(`${file} reads undeclared global ${name}${{ optional: ' (typeof probe)', window: ' (window read)' }[kind] || ''}: provide it from a manifest module or declare it under host or external`);
  }
  const windowReads = new Set(Object.keys(modules).flatMap((file) => [...analyze(file).windowReads]));
  for (const name of Object.keys(manifest.external || {})) {
    if (providers.has(name)) problems.push(`external global ${name} is provided by ${providers.get(name).join(', ')}`);
    if (!windowReads.has(name)) problems.push(`external global ${name} is read by no manifest module`);
  }
  for (const [name, provider] of Object.entries(manifest.host || {})) {
    if (providers.has(name)) problems.push(`host global ${name} is also provided by ${providers.get(name).join(', ')}`);
    if (!exists(provider)) problems.push(`host global ${name}: provider ${provider} does not exist`);
    else if (!analyze(provider).provides.has(name)) problems.push(`host global ${name}: ${provider} does not provide it`);
    if (!Object.values(modules).some((entry) => entry.hostReads.includes(name))) problems.push(`host global ${name} is read by no manifest module`);
  }
  const committed = manifest.modules || {};
  for (const file of Object.keys(modules)) {
    if (JSON.stringify(committed[file]) !== JSON.stringify(modules[file])) {
      problems.push(`modules["${file}"] is out of date: run node scripts/component-manifest.cjs --write`);
    }
  }
  for (const file of Object.keys(committed)) if (!modules[file]) problems.push(`modules["${file}"] is not a manifest module`);

  for (const [key, component] of Object.entries(manifest.components || {})) {
    if (!/^[A-Z][A-Za-z]+$/.test(key)) problems.push(`component key ${key} must be the catalog key (PascalCase)`);
    for (const template of component.templates || []) if (!templateFileExists(template)) problems.push(`${key}: missing template ${template}`);
    if (!(component.modules || []).length && !(component.templates || []).length) problems.push(`${key}: declares neither a template nor a module`);
    if (!(component.selectors || []).length) problems.push(`${key}: declares no root selector`);
    const owned = [
      ...(component.templates || []).filter(templateFileExists).map(readTemplate),
      ...(component.modules || []).filter(exists).map(readModule),
    ].join('\n');
    for (const selector of component.selectors || []) {
      if (!new RegExp(`(^|[^\\w-])${escapeRegExp(selector)}(?![\\w-])`).test(owned)) problems.push(`${key}: selector ${selector} does not appear in its templates or modules`);
    }
    const css = computeComponentCss(component, sheets);
    if (JSON.stringify(component.css || []) !== JSON.stringify(css)) {
      problems.push(`${key}: css is out of date (expected ${JSON.stringify(css)}): run node scripts/component-manifest.cjs --write`);
    }
    const reads = computeComponentReads(manifest, key, modules);
    if (JSON.stringify(component.reads || []) !== JSON.stringify(reads)) {
      problems.push(`${key}: reads is out of date (expected ${JSON.stringify(reads)}): run node scripts/component-manifest.cjs --write`);
    }
  }
  return problems;
}

function listRuntimeFiles() {
  return fs.readdirSync(path.join(staticRoot, 'js', 'runtime'))
    .filter((name) => name.endsWith('.js'))
    .map((name) => `js/runtime/${name}`)
    .sort();
}

function writeDerived(manifest) {
  const { modules } = computeModules(manifest);
  const components = Object.fromEntries(Object.entries(manifest.components || {}).map(([key, component]) => [
    key, { ...component, css: computeComponentCss(component), reads: computeComponentReads(manifest, key, modules) },
  ]));
  fs.writeFileSync(manifestPath, `${JSON.stringify({ ...manifest, components, modules }, null, 2)}\n`, 'utf8');
}

if (require.main === module) {
  const manifest = loadManifest();
  if (process.argv.includes('--write')) {
    writeDerived(manifest);
    console.log(`Wrote derived sections of ${path.relative(repoRoot, manifestPath)}.`);
  }
  const problems = checkManifest(loadManifest());
  for (const problem of problems) console.error(problem);
  if (problems.length) process.exit(1);
  console.log('Component manifest is complete.');
}

module.exports = {
  analyzeSource,
  checkManifest,
  componentClosure,
  computeModules,
  loadManifest,
};
