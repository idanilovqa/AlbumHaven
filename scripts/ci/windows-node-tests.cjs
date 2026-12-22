#!/usr/bin/env node
'use strict';

// Which Node test files the Windows job runs. The portable job runs every file on Linux; Windows
// repeats only the files whose own code, or the repository Node code they load or name, touches something
// that differs between the two systems. The rule reads the code, so a new test that starts a
// process or writes a file is selected without anyone listing it.
//
// Run this file to print the selection with the reason for each entry.

const fs = require('node:fs');
const path = require('node:path');

const WINDOWS_SIGNALS = Object.freeze({
  powershell: /powershell|pwsh|\.ps1\b/i,
  platform: /process\.platform|os\.(platform|EOL)\b|win32/,
  processes: /child_process|process\.kill|taskkill|\.(exe|cmd|bat)\b/i,
  'native paths': /path\.(sep|delimiter|win32)\b/,
  'real files': /mkdtemp|(write|append|copy)File|createWriteStream|symlink|\b(rename|unlink|rm|cp|chmod|utimes)Sync\(|fs\.watch/,
  sockets: /require\(['"](node:)?(net|tls|http|https|dgram)['"]\)/,
  browser: /require\(['"](@playwright\/test|playwright(-core)?)['"]\)/,
  postgres: /\bPG(BIN|HOST|PORT|PASSWORD)\b|psql/,
});

// Browser code runs in Chrome, never in Node, so what it mentions says nothing about Node on Windows.
const BROWSER_CODE = 'music_app/static/';
// The counters every bounded-interaction contract loads. They reach the repository scanner only to
// read the checked-in registry; the scanner's own tests load it directly and are selected by it.
const SHARED_COUNTERS = 'tests/js/helpers/bounded-interaction-counter.js';

const LOCAL_IMPORT = /(?:require(?:\.resolve)?|import)\(\s*['"](\.[^'"]+)['"]\s*\)|\bfrom\s+['"](\.[^'"]+)['"]/g;

// Many tests load their subject by a computed path (`path.join(repoRoot, 'scripts', 'x.cjs')`), so
// every script a test names counts as loaded, wherever the name is written.
const NAMED_SCRIPT = /(?:(['"`])[^'"`\n]*\1\s*,\s*)*(['"`])[^'"`\n]+\.[cm]?js\2/g;

function namedScripts(repoRoot, testFile, source) {
  return [...source.matchAll(NAMED_SCRIPT)].flatMap(([segments]) => {
    const name = [...segments.matchAll(/(['"`])([^'"`\n]*)\1/g)].map(([, , segment]) => segment).join('/');
    return [path.dirname(testFile), repoRoot].map(root => resolveImport(root, name));
  });
}

function resolveImport(directory, request) {
  const base = path.resolve(directory, request);
  return [base, `${base}.js`, `${base}.cjs`, `${base}.mjs`, path.join(base, 'index.js')]
    .find(candidate => fs.existsSync(candidate) && fs.statSync(candidate).isFile());
}

/** Selected files in the given order, each with the signals found and the first file showing each. */
function windowsNodeTests(repoRoot, testFiles) {
  const scanned = new Map();
  const scan = (file, isTest) => {
    if (!scanned.has(file)) {
      const source = fs.readFileSync(file, 'utf8');
      scanned.set(file, {
        signals: Object.keys(WINDOWS_SIGNALS).filter(name => WINDOWS_SIGNALS[name].test(source)),
        imports: [
          ...[...source.matchAll(LOCAL_IMPORT)].map(([, called, imported]) => resolveImport(path.dirname(file), called || imported)),
          ...(isTest ? namedScripts(repoRoot, file, source) : []),
        ].filter(Boolean),
      });
    }
    return scanned.get(file);
  };
  return testFiles.flatMap((testFile) => {
    const reasons = {};
    const pending = [path.join(repoRoot, testFile)];
    const visited = new Set();
    while (pending.length) {
      const file = pending.shift();
      const name = path.relative(repoRoot, file).replaceAll('\\', '/');
      if (visited.has(file) || name.startsWith(BROWSER_CODE) || name === SHARED_COUNTERS || name.endsWith('.json')) continue;
      visited.add(file);
      const { signals, imports } = scan(file, name === testFile);
      for (const signal of signals) reasons[signal] ??= name;
      pending.push(...imports);
    }
    return Object.keys(reasons).length ? [{ file: testFile, reasons }] : [];
  });
}

module.exports = { WINDOWS_SIGNALS, windowsNodeTests };

if (require.main === module) {
  const { discoverNodeTestFiles } = require('./run-node-tests.cjs');
  const repoRoot = path.resolve(__dirname, '..', '..');
  const files = discoverNodeTestFiles(repoRoot);
  const selected = windowsNodeTests(repoRoot, files);
  for (const { file, reasons } of selected) {
    process.stdout.write(`${file}: ${Object.entries(reasons).map(([signal, where]) => (where === file ? signal : `${signal} (${where})`)).join(', ')}\n`);
  }
  process.stdout.write(`${selected.length} of ${files.length} Node test files run on Windows\n`);
}
