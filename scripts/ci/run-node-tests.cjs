#!/usr/bin/env node
'use strict';

// Runs the Node test files under tests/js once.
//   --windows        only the files that depend on Windows (windows-node-tests.cjs)
//   --reports=<dir>  also write one JUnit report per stage (node-tests-*.xml) and, for
//                    `run-bounded-interactions.cjs --node-evidence`, which test measured which
//                    bounded interaction
//   --coverage=<dir> also record V8 coverage for coverage-report.cjs
// In CI the files run several at a time; a local run stays serial because the machine is shared.

const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { windowsNodeTests } = require('./windows-node-tests.cjs');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const EVIDENCE_FILE = 'bounded-interactions-evidence.jsonl';
// Hosted runners have four cores: one is left to the processes the tests start.
const CI_CONCURRENCY = 3;
// These assert an upper limit on real elapsed time, so nothing else may compete for the machine.
const WALL_CLOCK_TESTS = Object.freeze([
  'tests/js/network-relay.test.js',
  'tests/js/run-playwright.test.js',
  'tests/js/runtime/app-copy-worker.test.js',
]);

function discoverNodeTestFiles(repoRoot) {
  const visit = directory => fs.readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const entryPath = path.join(directory, entry.name);
    if (entry.isDirectory()) return visit(entryPath);
    return entry.isFile() && entry.name.endsWith('.test.js') ? [entryPath] : [];
  });
  return visit(path.join(repoRoot, 'tests', 'js'))
    .map(filePath => path.relative(repoRoot, filePath).replaceAll('\\', '/'))
    .sort();
}

/** Every file belongs to exactly one stage. */
function planStages(files, concurrency) {
  const alone = concurrency > 1 ? files.filter(file => WALL_CLOCK_TESTS.includes(file)) : [];
  return [
    { name: 'shared', concurrency, files: files.filter(file => !alone.includes(file)) },
    { name: 'alone', concurrency: 1, files: alone },
  ].filter(stage => stage.files.length);
}

function stageArguments(stage, { reportDir, coverageDir }) {
  return [
    '--test', `--test-concurrency=${stage.concurrency}`,
    ...(coverageDir ? ['--require', './scripts/ci/node-coverage-preload.cjs'] : []),
    ...(reportDir ? [
      '--require', './tests/js/helpers/bounded-interaction-evidence.js',
      '--test-reporter=spec', '--test-reporter-destination=stdout',
      '--test-reporter=./scripts/ci/node-test-reporter.cjs',
      `--test-reporter-destination=${path.join(reportDir, `node-tests-${stage.name}.xml`)}`,
    ] : []),
    ...stage.files,
  ];
}

function runNodeTests(repoRoot, {
  windows = false, reportDir = null, coverageDir = null, concurrency = process.env.CI ? CI_CONCURRENCY : 1, spawnSyncFn = spawnSync,
} = {}) {
  let files = discoverNodeTestFiles(repoRoot);
  if (windows) files = windowsNodeTests(repoRoot, files).map(({ file }) => file);
  if (files.length === 0) throw new Error('Node test discovery is empty');
  const env = { ...process.env };
  if (reportDir) {
    fs.mkdirSync(reportDir, { recursive: true });
    env.BOUNDED_INTERACTION_EVIDENCE = path.join(reportDir, EVIDENCE_FILE);
    fs.rmSync(env.BOUNDED_INTERACTION_EVIDENCE, { force: true });
  }
  if (coverageDir) env.NODE_V8_COVERAGE = coverageDir;
  let status = 0;
  // A failed stage never hides the next one's failures.
  for (const stage of planStages(files, concurrency)) {
    const result = spawnSyncFn(process.execPath, stageArguments(stage, { reportDir, coverageDir }), {
      cwd: repoRoot, env, stdio: 'inherit', windowsHide: true,
    });
    if (result.error) throw result.error;
    if (result.signal) throw new Error(`Node test process terminated by ${result.signal}`);
    status ||= Number(result.status || 0);
  }
  return status;
}

module.exports = { EVIDENCE_FILE, WALL_CLOCK_TESTS, discoverNodeTestFiles, planStages, runNodeTests };

if (require.main === module) {
  const directory = (name) => {
    const argument = process.argv.find(value => value.startsWith(`--${name}=`));
    return argument ? path.resolve(argument.slice(name.length + 3)) : null;
  };
  process.exitCode = runNodeTests(REPO_ROOT, {
    windows: process.argv.includes('--windows'),
    reportDir: directory('reports'),
    coverageDir: directory('coverage'),
  });
}
