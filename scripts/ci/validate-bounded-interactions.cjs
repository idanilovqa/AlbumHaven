#!/usr/bin/env node
'use strict';

// Fail-closed validator for tests/ci/bounded-interactions.json.
//
// Every discovered frontend/backend entrypoint must be registered exactly once.
// An entry proves boundedness either statically (no hazard reachable from any
// of its hot-path entrypoints) or with a deterministic runtime contract, which is rerun
// for a change to its owners or to any file hosting one of its hazards. Rejected
// hazards (direct broad work in a high-frequency handler, a dedicated surface
// routed through a generic endpoint, direct filesystem enumeration in a route,
// a route reaching a registered library-scale operation, blocking I/O on the
// ASGI event loop, a database connection opened per loop item in a route, or
// per-item I/O over the whole library state outside background-batch work)
// fail regardless of registration. There is no exemption mechanism.

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync, spawn } = require('node:child_process');
const { once } = require('node:events');
const { analyzeJavaScriptRepository, normalizeEndpoint } = require('./bounded-interaction-discovery.cjs');
const { syncRegistry } = require('./bounded-interaction-registry-sync.cjs');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const REGISTRY_PATH = 'tests/ci/bounded-interactions.json';
const WORK_CLASSES = ['constant', 'delta', 'page', 'selected-set', 'affected-set', 'background-batch'];
const TOP_LEVEL_KEYS = new Set(['schemaVersion', 'allowedWorkClasses', 'libraryScaleOperations', 'libraryStateCollections', 'librarySqlTables', 'interactions']);
const INTERACTION_KEYS = new Set([
  'id', 'action', 'entrypoints', 'owners', 'rules', 'workClass', 'proof', 'requestOwnership',
  'cardinalities', 'budgets', 'growth', 'command', 'testIdentity', 'measures', 'performanceTargets', 'rollback',
  'alreadyShown', 'forbiddenWork', 'unrelatedChange',
]);
const REQUIRED_KEYS = ['id', 'action', 'entrypoints', 'owners', 'rules', 'workClass', 'proof'];
const CONTRACT_KEYS = ['cardinalities', 'budgets', 'growth', 'command', 'testIdentity', 'rollback'];
const EXEMPTION_WORDS = ['allowlist', 'baseline', 'waiver', 'grandfathered', 'skip', 'disabled', 'exempt'];
const RULE_PATTERN = /^BI-(0[1-9]|1[0-4]|20)$/;

function normalizePath(value) {
  return String(value || '').replaceAll('\\', '/').replace(/^\.\//, '');
}

// `/*`, `/*/*`, or `*`: a pattern with no literal segment owns every endpoint.
function isBareWildcard(pattern) {
  const segments = String(pattern).split('/').filter(Boolean);
  return segments.length > 0 && segments.every(segment => /^\*+$/.test(segment));
}

function endpointMatches(endpoint, pattern) {
  const escaped = normalizeEndpoint(pattern).replace(/[.+^${}()|[\]\\]/g, '\\$&').replaceAll('*', '[^/]+');
  return new RegExp(`^${escaped}$`).test(normalizeEndpoint(endpoint));
}

function loadRegistry(root = REPO_ROOT, registryPath = REGISTRY_PATH) {
  return JSON.parse(fs.readFileSync(path.join(root, registryPath), 'utf8'));
}

async function analyzePython(root, registry, overrides) {
  const args = ['scripts/ci/bounded_interaction_discovery.py', '--root', root, '--analysis'];
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-interactions-'));
  try {
    const registryFile = path.join(scratch, 'registry.json');
    fs.writeFileSync(registryFile, JSON.stringify(registry));
    args.push('--registry', registryFile);
    if (overrides && Object.keys(overrides).length) {
      const overridesFile = path.join(scratch, 'overrides.json');
      fs.writeFileSync(overridesFile, JSON.stringify(overrides));
      args.push('--overrides', overridesFile);
    }
    const child = spawn(process.env.PYTHON || 'python', args, { cwd: REPO_ROOT, windowsHide: true });
    const stdout = [];
    const stderr = [];
    child.stdout.on('data', chunk => stdout.push(chunk));
    child.stderr.on('data', chunk => stderr.push(chunk));
    const [status, signal] = await once(child, 'close');
    if (status !== 0) throw new Error(`python discovery failed (${signal || status}): ${Buffer.concat(stderr)}`);
    return JSON.parse(Buffer.concat(stdout).toString('utf8'));
  } finally {
    fs.rmSync(scratch, { recursive: true, force: true });
  }
}

// Discovery for both languages. Python runs in a child process while the
// JavaScript inventory is built. Replacement sources keyed by repository path
// let the guard's seeded-defect suite inject defects without touching files.
async function discoverRepository({ root = REPO_ROOT, registry, jsOverrides = {}, pyOverrides = {} } = {}) {
  const python = analyzePython(root, registry, pyOverrides);
  const js = analyzeJavaScriptRepository(root, jsOverrides);
  const py = await python;
  return {
    entrypoints: [...js.entrypoints, ...py.entrypoints],
    hazards: [...js.hazards, ...py.hazards],
    sqlText: py.sqlText,
    reached: { ...js.reached, ...py.reached },
  };
}

function findExemptionKeys(value, trail = '$', found = []) {
  if (Array.isArray(value)) {
    value.forEach((item, index) => findExemptionKeys(item, `${trail}[${index}]`, found));
  } else if (value && typeof value === 'object') {
    for (const [key, child] of Object.entries(value)) {
      if (EXEMPTION_WORDS.some(word => key.toLowerCase().includes(word))) found.push(`${trail}.${key}`);
      findExemptionKeys(child, `${trail}.${key}`, found);
    }
  }
  return found;
}

function commandTestFiles(command) {
  return String(command || '').split(/\s+/)
    .map(token => normalizePath(token.split('::')[0]))
    .filter(token => /^tests\/.+\.(js|cjs|py)$/.test(token));
}

const escapeRegExp = text => String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const JS_TEST_DECLARATION = /(?<![\w.$])(?:test|it|require\(\s*['"]node:test['"]\s*\))\(\s*(?:'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)"|`((?:[^`\\]|\\.)*)`)/g;

// A test identity names one real test: `def <name>(` in Python, or the exact
// name of a `test(...)`/`it(...)` declaration in JavaScript, where each hole of
// a template-literal name (a test declared in a loop) matches one expansion. A
// substring of a longer name, a comment, or a string elsewhere does not count.
function declaresTest(source, file, name) {
  if (file.endsWith('.py')) return new RegExp(`^[ \\t]*(?:async[ \\t]+)?def[ \\t]+${escapeRegExp(name)}[ \\t]*\\(`, 'm').test(source);
  for (const [, single, double, template] of source.matchAll(JS_TEST_DECLARATION)) {
    if (template === undefined ? (single ?? double) === name : new RegExp(`^${
      template.split(/\$\{[^}]*\}/).map(escapeRegExp).join('.+')
    }$`).test(name)) return true;
  }
  return false;
}

function validateSchema(registry, { fileExists, readFile }) {
  const errors = [];
  if (registry?.schemaVersion !== 1) errors.push('schemaVersion must be 1');
  for (const key of Object.keys(registry || {})) if (!TOP_LEVEL_KEYS.has(key)) errors.push(`unknown top-level key ${key}`);
  if (JSON.stringify(registry?.allowedWorkClasses) !== JSON.stringify(WORK_CLASSES)) {
    errors.push(`allowedWorkClasses must be exactly ${WORK_CLASSES.join(', ')}`);
  }
  for (const trail of findExemptionKeys(registry)) errors.push(`exemption field is not allowed: ${trail}`);
  for (const [index, operation] of (registry?.libraryScaleOperations || []).entries()) {
    const match = /^py:([^#]+)#(.+)$/.exec(String(operation?.operation || ''));
    if (!match) errors.push(`libraryScaleOperations[${index}] must name py:<path>#<function>`);
    else if (!fileExists(match[1])) errors.push(`libraryScaleOperations[${index}] source ${match[1]} does not exist`);
    if (!String(operation?.reason || '').trim()) errors.push(`libraryScaleOperations[${index}] must give a reason`);
  }
  for (const [index, item] of (registry?.librarySqlTables || []).entries()) {
    if (!/^[a-z_][a-z0-9_]*$/.test(String(item?.table || ''))) errors.push(`librarySqlTables[${index}] must name a table`);
    if (!String(item?.reason || '').trim()) errors.push(`librarySqlTables[${index}] must give a reason`);
  }
  for (const [index, item] of (registry?.libraryStateCollections || []).entries()) {
    if (!/^\w+$/.test(String(item?.collection || ''))) errors.push(`libraryStateCollections[${index}] must name a library_state key`);
    if (!String(item?.reason || '').trim()) errors.push(`libraryStateCollections[${index}] must give a reason`);
  }
  const ids = new Set();
  const contractIds = new Set((registry?.interactions || []).filter(entry => entry?.proof === 'contract').map(entry => entry.id));
  for (const [index, entry] of (registry?.interactions || []).entries()) {
    const label = entry?.id || `interactions[${index}]`;
    for (const key of Object.keys(entry || {})) if (!INTERACTION_KEYS.has(key)) errors.push(`${label}: unknown key ${key}`);
    for (const key of REQUIRED_KEYS) if (entry?.[key] === undefined) errors.push(`${label}: missing ${key}`);
    if (ids.has(entry?.id)) errors.push(`${label}: duplicate id`);
    ids.add(entry?.id);
    if (!WORK_CLASSES.includes(entry?.workClass)) errors.push(`${label}: unsupported work class ${entry?.workClass}`);
    if (!Array.isArray(entry?.rules) || !entry.rules.length || entry.rules.some(rule => !RULE_PATTERN.test(rule))) {
      errors.push(`${label}: rules must be a nonempty list of BI-01..BI-14 or BI-20`);
    }
    if (!Array.isArray(entry?.entrypoints) || !entry.entrypoints.length) errors.push(`${label}: entrypoints must be nonempty`);
    if (!Array.isArray(entry?.owners) || !entry.owners.length) errors.push(`${label}: owners must be nonempty`);
    for (const owner of entry?.owners || []) {
      if (normalizePath(owner) !== owner) errors.push(`${label}: owner ${owner} must be a normalized repository path`);
      else if (!fileExists(owner)) errors.push(`${label}: owner ${owner} does not exist`);
    }
    for (const key of entry?.entrypoints || []) {
      const ownerPath = /^(?:js|py):([^#]+)#/.exec(key)?.[1];
      if (ownerPath && !(entry.owners || []).includes(ownerPath)) errors.push(`${label}: entrypoint ${key} is outside its owners`);
    }
    const forbidden = entry?.forbiddenWork;
    if (forbidden !== undefined) {
      if (!Array.isArray(forbidden) || !forbidden.length) errors.push(`${label}: forbiddenWork must be a nonempty list`);
      for (const work of Array.isArray(forbidden) ? forbidden : []) {
        // Discovery checks that the named definition exists, by its exact qualified name.
        if (work !== 'library-state-scan' && !/^py:[^#]+#.+$/.test(String(work))) {
          errors.push(`${label}: forbiddenWork ${work} must be library-state-scan or py:<path>#<qualified name>`);
        }
      }
    }
    // A view that a state it does not show can move under proves it sends nothing then (measureInteractionContract).
    if (entry?.unrelatedChange !== undefined && !(entry.unrelatedChange === true && entry.proof === 'contract' && entry.requestOwnership)) {
      errors.push(`${label}: unrelatedChange must be true on a request-capture contract`);
    }
    const ownership = entry?.requestOwnership;
    if (ownership !== undefined) {
      if (!Array.isArray(ownership.allowed) || !Array.isArray(ownership.forbidden)) {
        errors.push(`${label}: requestOwnership needs allowed and forbidden lists`);
      } else {
        for (const endpoint of [...ownership.allowed, ...ownership.forbidden]) {
          if (!String(endpoint).startsWith('/') || String(endpoint).includes('?')) errors.push(`${label}: endpoint ${endpoint} must be a path without query`);
          if (isBareWildcard(endpoint)) errors.push(`${label}: endpoint ${endpoint} is a bare wildcard; name the real endpoints`);
        }
      }
    }
    if (entry?.proof === 'static') {
      for (const key of [...CONTRACT_KEYS, 'measures']) {
        if (key !== 'rollback' && entry[key] !== undefined) errors.push(`${label}: static proof must not declare ${key}`);
      }
    } else if (entry?.proof === 'contract') {
      for (const key of CONTRACT_KEYS) if (entry[key] === undefined) errors.push(`${label}: contract proof needs ${key}`);
      const { small, production } = entry.cardinalities || {};
      if (!(Number.isInteger(small) && small > 0 && Number.isInteger(production) && production > small)) {
        errors.push(`${label}: cardinalities need positive integers with production > small`);
      }
      const budgets = entry.budgets || {};
      if (!Object.keys(budgets).length) errors.push(`${label}: budgets must be nonempty`);
      for (const [metric, value] of Object.entries(budgets)) {
        if (!(typeof value === 'number' && Number.isFinite(value) && value >= 0)) errors.push(`${label}: budget ${metric} must be a nonnegative number`);
      }
      if (!Object.hasOwn(budgets, entry.growth?.metric)) errors.push(`${label}: growth metric must be a budgeted metric`);
      if (!(Number.isFinite(entry.growth?.largeMinusSmallMax) && entry.growth.largeMinusSmallMax >= 0)) {
        errors.push(`${label}: growth.largeMinusSmallMax must be a nonnegative number`);
      }
      const testFiles = commandTestFiles(entry.command);
      if (!testFiles.length) errors.push(`${label}: command must name a test file`);
      // Only the JavaScript request-capture helper repeats an interaction under the repeated-request rule.
      if (ownership !== undefined && testFiles.some(file => !file.endsWith('.js'))) {
        errors.push(`${label}: a request-capture contract must be a JavaScript test (measureInteractionContract)`);
      }
      const missing = testFiles.filter(file => !fileExists(file));
      for (const file of missing) errors.push(`${label}: command test file ${file} does not exist`);
      if (!missing.length && testFiles.length && !testFiles.some(file => declaresTest(readFile(file), file, entry.testIdentity))) {
        errors.push(`${label}: test identity "${entry.testIdentity}" is not defined in ${testFiles.join(', ')}`);
      }
      if (entry.measures !== undefined && !(Array.isArray(entry.measures) && entry.measures.length)) {
        errors.push(`${label}: measures must be a nonempty list of registered contract ids`);
      }
      for (const id of Array.isArray(entry.measures) ? entry.measures : []) {
        if (!contractIds.has(id)) errors.push(`${label}: measures ${id}, which is not a registered contract`);
      }
    } else {
      errors.push(`${label}: proof must be "static" or "contract"`);
    }
  }
  return errors;
}

function rejection(hazard) {
  const via = hazard.via?.length ? ` via ${hazard.via.join(' > ')}` : '';
  const witness = hazard.witness ? ` (${hazard.witness})` : '';
  return `rejected ${hazard.rule} ${hazard.operation}${witness} at ${hazard.path}:${hazard.line} from ${hazard.entrypoint}${via}`;
}

function validateInventory(registry, discovery) {
  const errors = [];
  const discovered = new Map(discovery.entrypoints.map(item => [item.key, item]));
  const registeredBy = new Map();
  for (const entry of registry.interactions || []) {
    for (const key of entry.entrypoints || []) {
      if (registeredBy.has(key)) errors.push(`entrypoint ${key} is registered by both ${registeredBy.get(key).id} and ${entry.id}`);
      else registeredBy.set(key, entry);
      if (!discovered.has(key)) errors.push(`${entry.id}: stale entrypoint ${key} is no longer discovered`);
    }
  }
  for (const key of discovered.keys()) {
    if (!registeredBy.has(key)) errors.push(`unregistered entrypoint ${key}`);
  }
  // Navigation toward the view already on screen must send no request: an
  // entry owning a navigation entrypoint is a request-capture contract that
  // proves it from a freshly loaded page (`alreadyShown`, enforced by
  // measureInteractionContract), and only such an entry declares it.
  for (const entry of registry.interactions || []) {
    const navigation = (entry.entrypoints || []).filter(key => discovered.get(key)?.navigation);
    if (navigation.length && !(entry.proof === 'contract' && entry.requestOwnership && entry.alreadyShown === true)) {
      errors.push(`${entry.id}: navigation entrypoint ${navigation[0]} needs a request-capture contract with alreadyShown: `
        + 'performed from a freshly loaded page toward the view it already shows, it must send no request');
    } else if (!navigation.length && entry.alreadyShown !== undefined) {
      errors.push(`${entry.id}: alreadyShown is declared but no entrypoint navigates`);
    }
  }
  for (const hazard of discovery.hazards.filter(item => item.reject)) {
    if (hazard.operation === 'unresolved-trigger') {
      errors.push(`unresolved-trigger at ${hazard.path}:${hazard.line}: discovery cannot resolve this listener's event name; `
        + 'make it a literal, a const, a constant list, or an object literal\'s keys so the listener can be registered');
      continue;
    }
    errors.push(rejection(hazard));
  }
  // Per-item filesystem, media or database work inside a scan of the whole
  // library state is library-sized I/O. In background work (a save task's
  // finalize, a watcher, a reconciler) only background-batch entries, library-wide
  // maintenance proven by their own contract, may do it; an affected-set or
  // narrower entry must first bound the scan by what it affects. A route or
  // middleware reaching it needs a contract like any reachable hazard.
  for (const hazard of discovery.hazards.filter(item => item.scanIo && !item.reject)) {
    const entry = registeredBy.get(hazard.entrypoint);
    const kind = discovered.get(hazard.entrypoint)?.kind;
    if (entry && !['route', 'middleware'].includes(kind) && entry.workClass !== 'background-batch') {
      errors.push(`${rejection(hazard)} (work class ${entry.workClass} cannot do per-item I/O over the whole library state)`);
    }
  }
  // Only hot-path hazards demand a contract. JavaScript discovery marks
  // hazards of one-shot events, one-shot timeouts, and request owners
  // `hot: false`; a hazard without the mark (every Python route and
  // background entrypoint) is always counted.
  const hazardsByEntrypoint = new Map();
  for (const hazard of discovery.hazards.filter(item => !item.reject && item.hot !== false)) {
    if (!hazardsByEntrypoint.has(hazard.entrypoint)) hazardsByEntrypoint.set(hazard.entrypoint, []);
    hazardsByEntrypoint.get(hazard.entrypoint).push(hazard);
  }
  for (const entry of registry.interactions || []) {
    const hazards = (entry.entrypoints || []).flatMap(key => hazardsByEntrypoint.get(key) || []);
    if (entry.proof === 'static' && hazards.length) {
      const sample = hazards.slice(0, 3).map(hazard => `${hazard.operation} at ${hazard.path}:${hazard.line}`).join('; ');
      errors.push(`${entry.id}: ${hazards.length} reachable hazard(s) need a runtime contract (${sample})`);
    }
    // BI-20 (audit 2026-12-09): a request that reads library tables proves on a real database how many table
    // rows Postgres read for it, at both cardinalities; rows returned alone miss a whole-library aggregate.
    const librarySql = hazards.filter(hazard => hazard.librarySql);
    if (entry.proof === 'contract' && librarySql.length && !Number.isFinite(entry.budgets?.scanned_rows)) {
      const sample = librarySql.slice(0, 3).map(hazard => `${hazard.operation} at ${hazard.path}:${hazard.line}`).join('; ');
      errors.push(`${entry.id}: reads library tables (${sample}); its contract must budget scanned_rows`);
    } else if (entry.proof === 'contract' && librarySql.length && entry.growth?.metric !== 'scanned_rows') {
      // A fixed budget alone passes a read that grows with the library until it crosses the budget.
      errors.push(`${entry.id}: reads library tables; its contract growth must be measured on scanned_rows`);
    }
    for (const key of entry.entrypoints || []) {
      const found = discovered.get(key);
      if (found?.kind !== 'request') continue;
      for (const { target, line } of found.targets) {
        if (target == null) {
          if (entry.proof !== 'contract') errors.push(`${entry.id}: dynamic request target at ${found.path}:${line} needs a request-capture contract`);
          continue;
        }
        const ownership = entry.requestOwnership;
        if (!ownership?.allowed?.length) {
          errors.push(`${entry.id}: request ${key} needs requestOwnership.allowed`);
        } else if (!ownership.allowed.some(pattern => endpointMatches(target, pattern))) {
          errors.push(`${entry.id}: request target ${normalizeEndpoint(target)} is not an allowed endpoint`);
        } else if (ownership.forbidden.some(pattern => endpointMatches(target, pattern))) {
          errors.push(`${entry.id}: request target ${normalizeEndpoint(target)} is forbidden`);
        }
      }
    }
  }
  return errors;
}

async function validateRepository({ root = REPO_ROOT, registry = loadRegistry(root), jsOverrides, pyOverrides } = {}) {
  const fileExists = file => fs.existsSync(path.join(root, file));
  const readFile = file => fs.readFileSync(path.join(root, file), 'utf8');
  const schemaErrors = validateSchema(registry, { fileExists, readFile });
  if (schemaErrors.length) return { errors: schemaErrors, discovery: null };
  const discovery = await discoverRepository({ root, registry, jsOverrides, pyOverrides });
  return { errors: validateInventory(registry, discovery), discovery };
}

// Contracts to rerun for a change: an entry is selected when a changed path is
// one of its owners or hosts any hazard reachable from its entrypoints, so a
// helper change reruns every contract that reaches it without listing helpers.
// So does a change to SQL text that another module runs.
function interactionsForPaths(registry, changedPaths, discovery) {
  return entriesForPaths(registry, changedPaths, discovery).filter(entry => entry.proof === 'contract').map(entry => entry.id);
}

function entriesForPaths(registry, changedPaths, discovery = { hazards: [] }) {
  const changed = new Set((changedPaths || []).map(normalizePath));
  const reached = new Set(discovery.hazards.filter(hazard => changed.has(hazard.path)).map(hazard => hazard.entrypoint));
  for (const file of changed) for (const key of discovery.sqlText?.[file]?.entrypoints || []) reached.add(key);
  return (registry.interactions || []).filter(entry => (
    entry.owners.some(owner => changed.has(owner)) || entry.entrypoints.some(key => reached.has(key))
  ));
}

// The paths a --changed-paths file lists, one per line. A line git does not know (tracked, new, or deleted on this
// branch or in the worktree) refuses the file: read as paths, a source file selects nothing and proves nothing.
function readChangedPaths(file, root = REPO_ROOT) {
  if (!file) throw new Error('--changed-paths needs a file listing the changed paths, one per line');
  const git = (...args) => execFileSync('git', args, { cwd: root, encoding: 'utf8', maxBuffer: 1 << 28, stdio: ['ignore', 'pipe', 'pipe'] }).split('\0');
  let base = 'HEAD';
  // A clone without main's history (a shallow checkout) knows only the worktree's own deletions.
  try { base = git('merge-base', 'HEAD', 'origin/main')[0].trim(); } catch { /* base stays HEAD */ }
  const known = new Set([
    ...git('ls-files', '-z', '--cached', '--others', '--exclude-standard'),
    ...git('diff', '-z', '--name-only', '--no-renames', '--diff-filter=D', base),
  ]);
  const paths = [];
  fs.readFileSync(file, 'utf8').split(/\r?\n/).forEach((line, index) => {
    const changed = normalizePath(line.trim());
    if (!changed) return;
    if (!known.has(changed)) {
      throw new Error(`${file} must list the changed paths, one per line: line ${index + 1} is not a path git knows: ${changed.slice(0, 120)}`);
    }
    paths.push(changed);
  });
  if (!paths.length) throw new Error(`${file} names no path: it must list the changed paths, one per line`);
  return paths;
}

// What a run with these paths proves: per path the contracts it selected, or why it selected none.
function describeSelection(registry, changedPaths, discovery) {
  const selected = interactionsForPaths(registry, changedPaths, discovery);
  const lines = changedPaths.map((changed) => {
    const contracts = interactionsForPaths(registry, [changed], discovery);
    const ids = entriesForPaths(registry, [changed], discovery).map(entry => entry.id);
    const reason = ids.length ? `has registry entries, all proven statically (${ids.join(', ')})` : 'no registry entry';
    const runners = discovery.sqlText?.[normalizePath(changed)]?.runners || [];
    return `${changed}: ${contracts.join(', ') || reason}${runners.length ? `; its SQL text is run by ${runners.join(', ')}` : ''}`;
  });
  const changedSet = new Set(changedPaths.map(normalizePath));
  const left = (registry.interactions || []).filter(entry => entry.proof === 'contract' && !selected.includes(entry.id)
    && entry.entrypoints.some(key => discovery.reached?.[key]?.some(file => changedSet.has(file)))).map(entry => entry.id);
  if (left.length) {
    lines.push(`NOT RUN: ${left.length} more ${left.length === 1 ? 'contract reaches' : 'contracts reach'} a changed file `
      + `without a measured operation in it or its SQL text, so this run does not cover ${left.length === 1 ? 'it' : 'them'}: ${left.join(', ')}`);
  }
  lines.push('SQL text kept in a class attribute, or returned by a method, is not followed to the modules that run it; nor is a JavaScript callback stored for later.');
  return [`changed paths read: ${changedPaths.length}; contracts selected: ${selected.length}`, ...lines, ''].join('\n');
}

async function main(argv = process.argv.slice(2)) {
  const registry = loadRegistry();
  if (argv.includes('--sync')) {
    const discovery = await discoverRepository({ registry });
    const synced = syncRegistry(registry, discovery.entrypoints);
    fs.writeFileSync(path.join(REPO_ROOT, REGISTRY_PATH), `${JSON.stringify(synced.registry, null, 2)}\n`);
    for (const key of synced.added) process.stdout.write(`registered ${key}\n`);
    for (const key of synced.removed) process.stdout.write(`removed stale ${key}\n`);
    process.stdout.write('review the registered entries, then validate without --sync\n');
    return 0;
  }
  if (argv.includes('--changed-paths')) {
    const changed = readChangedPaths(argv[argv.indexOf('--changed-paths') + 1]);
    const discovery = await discoverRepository({ registry });
    process.stdout.write(describeSelection(registry, changed, discovery));
    return 0;
  }
  const { errors, discovery } = await validateRepository({ registry });
  if (argv.includes('--list') && discovery) {
    for (const item of discovery.entrypoints) process.stdout.write(`${JSON.stringify(item)}\n`);
  }
  for (const error of [...errors].sort()) process.stderr.write(`${error}\n`);
  if (errors.length) {
    process.stderr.write(`bounded interaction validation failed with ${errors.length} error(s)\n`);
    return 1;
  }
  process.stdout.write(`bounded interaction registry valid: ${discovery.entrypoints.length} entrypoints, ${registry.interactions.length} interactions\n`);
  return 0;
}

if (require.main === module) {
  main().then(code => { process.exitCode = code; }, (error) => {
    process.stderr.write(`${error.stack || error}\n`);
    process.exitCode = 1;
  });
}

module.exports = {
  WORK_CLASSES,
  describeSelection,
  discoverRepository,
  endpointMatches,
  interactionsForPaths,
  isBareWildcard,
  loadRegistry,
  normalizeEndpoint,
  readChangedPaths,
  validateInventory,
  validateRepository,
  validateSchema,
};
