#!/usr/bin/env node
'use strict';

// The parts a heavy gate runs as on hosted runners (.github/workflows/heavy-gates.yml). A gate with a functional
// stage is split: one "checks" job for its Python, Node and component stages and its measured targets, and one job
// per lane of its functional plan, each lane alone on its runner as in the whole gate. Every other gate is one job.
// A local gate (scripts/run-regression-gate.ps1 without -Part) is never split.
//
//   matrix --gates <json array> --plans <dir> --github-output <file>
//     plans each split gate once into <dir>/<gate>/ci-plan.json and writes the jobs' matrices
//   verdict --gate <gate> --result <the parts' job result> --plan <file> --blobs <dir>
//     the gate passed: every part succeeded and every planned case ran exactly once (<dir>/<lane> holds its blobs)

const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

// The functional selection of each split gate, as `plan-ci.cjs local` takes it. The gate scripts name the same
// suite or area for a local run (tests/js/heavy-gate-parts.test.js).
const SPLIT_GATES = Object.freeze({
  search: ['--suite', 'gallery-search-visual'],
  'problematic-files': ['--area', 'problematic-files'],
  'edit-tags': ['--suite', 'metadata-mutations'],
});
// The most jobs of one gate at once: max-parallel of each lane matrix in heavy-gates.yml.
const MAX_PARALLEL = 10;
const PLANNER = path.join(__dirname, 'plan-ci.cjs');

const outputKey = (gate) => gate.replace(/-/g, '_');

// The gate's whole selection, or the one given: the cases a PR Gates run left to run (heavy-gate-proof.cjs).
function planGate(gate, out, selection = SPLIT_GATES[gate]) {
  const planned = JSON.parse(execFileSync(process.execPath, [PLANNER, 'local', ...selection, '--out', out], { encoding: 'utf8' }));
  return { sha256: planned.sha256, lanes: planned.lanes };
}

const laneMatrix = (gate, { sha256, lanes }) => lanes.map((lane) => ({ gate, part: 'lane', lane, sha256 }));

function gateMatrix(gates, directory, plan = planGate) {
  const matrix = { whole: [], split: [], ...Object.fromEntries(Object.keys(SPLIT_GATES).map((gate) => [outputKey(gate), []])) };
  for (const gate of gates) {
    // The Android gates have their own emulator jobs.
    if (gate === 'android-update' || gate === 'android-return') continue;
    if (!Object.hasOwn(SPLIT_GATES, gate)) {
      matrix.whole.push({ gate });
      continue;
    }
    matrix.split.push(gate);
    matrix[outputKey(gate)] = [{ gate, part: 'checks' }, ...laneMatrix(gate, plan(gate, path.join(directory, gate, 'ci-plan.json')))];
  }
  return matrix;
}

// The lanes this checkout's registry plans for a gate, planned once per process.
const laneCounts = new Map();
function plannedLanes(gate) {
  if (!laneCounts.has(gate)) {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'heavy-gate-plan-'));
    try {
      laneCounts.set(gate, planGate(gate, path.join(directory, 'ci-plan.json')).lanes.length);
    } finally {
      fs.rmSync(directory, { recursive: true, force: true });
    }
  }
  return laneCounts.get(gate);
}

// The runner slots a selection holds at once: a split gate its checks job and its lanes, at most MAX_PARALLEL; any
// other gate one job.
function gateJobs(gates, lanesOf = plannedLanes) {
  return gates.reduce((sum, gate) => sum + (Object.hasOwn(SPLIT_GATES, gate) ? Math.min(MAX_PARALLEL, lanesOf(gate) + 1) : 1), 0);
}

function verdict({ gate, result, plan, blobs }, verify = (args) => require('./plan-ci.cjs').main(args)) {
  if (result !== 'success') return [`${gate}: its checks and lane jobs ended as ${result}, not success`];
  const lanes = JSON.parse(fs.readFileSync(plan, 'utf8')).jobs
    .filter((entry) => entry.suite === 'functional').flatMap((entry) => entry.lanes.map((lane) => lane.name));
  const failed = verify(['local-verify', '--plan', plan, '--blobs', blobs, ...lanes.flatMap((lane) => ['--lane', lane])]);
  return failed ? [`${gate}: not every planned case ran exactly once (the lines above name them)`] : [];
}

function main(argv = process.argv.slice(2)) {
  const [command, ...rest] = argv;
  const argument = (name) => (rest.includes(name) ? rest[rest.indexOf(name) + 1] : undefined);
  if (command === 'matrix') {
    const matrix = gateMatrix(JSON.parse(argument('--gates')), argument('--plans'));
    fs.appendFileSync(argument('--github-output'), Object.entries(matrix).map(([key, value]) => `${key}=${JSON.stringify(value)}\n`).join(''), 'utf8');
    for (const gate of matrix.split) process.stdout.write(`${gate}: ${matrix[outputKey(gate)].length - 1} lanes and its checks job\n`);
    return 0;
  }
  if (command === 'verdict') {
    const gate = argument('--gate');
    const errors = verdict({ gate, result: argument('--result'), plan: argument('--plan'), blobs: argument('--blobs') });
    for (const error of errors) process.stderr.write(`::error::${error}\n`);
    if (!errors.length) process.stdout.write(`${gate} gate passed: every part succeeded and every planned case ran exactly once.\n`);
    return errors.length ? 1 : 0;
  }
  throw new Error(`Unknown command: ${command}`);
}

module.exports = { MAX_PARALLEL, SPLIT_GATES, gateJobs, gateMatrix, laneMatrix, outputKey, planGate, verdict };

if (require.main === module) process.exitCode = main();
