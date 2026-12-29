#!/usr/bin/env node
'use strict';

// The local bounded-interaction gate: validate the full inventory, then run
// the deterministic contracts of the selected interactions, serially, one
// stage at a time. With --changed-paths <file listing the changed paths, one
// per line> only contracts whose owners or reachable hazards changed are run
// (the validator still checks every entrypoint). No browser suites and no
// complete pytest run.
//
// A contract that did not run is not evidence: Python contracts run by the
// exact node ids their commands name, and a stage fails when any selected test
// was skipped, marked todo, or (Python) not collected. A contract that ran is
// evidence only for what it measured: every measurement against the checked-in
// registry records its id and measuring test, and the run fails unless each
// selected entry's own test measured the entry's id (or every id it `measures`).
//
// --node-only runs just the JavaScript contract stage with the same skip, todo,
// and evidence checks. CI uses it in the portable JavaScript job, where the
// inventory is validated separately and Python contracts run in the Python job.
// --python-evidence <file> runs nothing: it checks that every Python contract
// was measured by its own test in a pytest run that recorded its evidence to
// <file>. CI uses it after the full Python suite.
// --node-evidence <directory> also runs nothing: it applies the --node-only
// checks to the reports `run-node-tests.cjs --reports=<directory>` wrote, so
// the complete Node suite need not run its contracts a second time.

// The hosted gate names, in BOUNDED_INTERACTION_TAKEN_OVER, the file of the Python contract tests a PR Gates run
// already proved on the same commit (scripts/ci/heavy-gate-proof.cjs accept). Those are left out of pytest, and the
// final check reads their recorded measurements beside the ones made here. The static validation, the guard's own
// tests and the JavaScript contracts always run. A run without that file takes nothing over.

const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const {
  describeSelection, discoverRepository, interactionsForPaths, loadRegistry, readChangedPaths,
} = require('./ci/validate-bounded-interactions.cjs');
const { evidenceLines, fileOf, isPython, junitTestcases, measurementErrors, pytestIdentity, testSelections } = require('./ci/bounded-interaction-evidence.cjs');
const { EVIDENCE_FILE } = require('./ci/run-node-tests.cjs');

const REPO_ROOT = path.resolve(__dirname, '..');
const EVIDENCE_ENV = 'BOUNDED_INTERACTION_EVIDENCE';
// A folder that keeps the stages' JUnit files after the run. The hosted gate names one its results artifact
// uploads, so each contract test's time in the gate can be read from that artifact.
const REPORTS_ENV = 'BOUNDED_INTERACTION_REPORTS';
const TAKEN_OVER_ENV = 'BOUNDED_INTERACTION_TAKEN_OVER';
const EVIDENCE_PRELOAD = 'tests/js/helpers/bounded-interaction-evidence.js';
const GUARD_SELF_TESTS = [
  'tests/js/bounded-interaction-discovery.test.js',
  'tests/js/bounded-interaction-registry.test.js',
  'tests/js/bounded-interaction-counter.test.js',
  'tests/js/bounded-interaction-seeded-defects.test.js',
  'tests/js/run-bounded-interactions.test.js',
  'tests/py/test_bounded_interaction_discovery.py',
  'tests/py/test_bounded_interaction_counter.py',
];
const GUARD_OWNERS = /^(scripts\/ci\/(bounded[-_]interaction|validate-bounded-interactions)|scripts\/run-bounded-interactions\.cjs|tests\/ci\/bounded-interactions\.json|tests\/(js|py)\/(helpers\/)?(test_|run-)?bounded[-_]interaction)/;

function selectedEntries(registry, changedPaths, discovery) {
  const ids = changedPaths
    ? new Set(interactionsForPaths(registry, changedPaths, discovery))
    : null;
  return registry.interactions.filter(entry => entry.proof === 'contract' && (!ids || ids.has(entry.id)));
}

function selectedTests(entries, changedPaths) {
  const selections = entries.flatMap(entry => testSelections(entry.command));
  const guardChanged = !changedPaths || changedPaths.some(file => GUARD_OWNERS.test(file.replaceAll('\\', '/')));
  const all = new Set([...(guardChanged ? GUARD_SELF_TESTS : []), ...selections]);
  // A whole file already covers its node ids.
  return [...all].filter(selection => !selection.includes('::') || !all.has(fileOf(selection))).sort();
}

// The Python selections still to run: a taken-over test is left out, and a whole file becomes its other tests.
function remainingPython(selections, { tests, files }) {
  const taken = new Set(tests.map(({ test }) => test));
  return selections.flatMap(selection => (GUARD_SELF_TESTS.includes(selection)
    ? [selection] : (files[selection] || [selection]).filter(test => !taken.has(test))));
}

// The taken-over test that measures an entry, if there is one.
const provenBy = (entry, { tests }) => tests.find(({ test }) => pytestIdentity(test).name === entry.testIdentity
  && testSelections(entry.command).some(selection => selection === test || selection === fileOf(test)));

// The measurements a taken-over test made of these entries; a line of any other test proves nothing here.
function takenOverEvidence(entries, takenOver) {
  const names = new Set(entries.filter(entry => provenBy(entry, takenOver)).map(entry => entry.testIdentity));
  return takenOver.evidence.filter(line => names.has(line.test));
}

// Where the gate's evidence comes from: how many contracts each side measured, and each taken-over one by name.
function provenanceLines(entries, takenOver) {
  const proven = entries.map(entry => [entry, provenBy(entry, takenOver)]).filter(([, owner]) => owner);
  return [
    `${entries.length - proven.length} of ${entries.length} contracts measured here; ${proven.length} proven only by PR Gates run ${takenOver.run}, `
      + 'in its layout of three test workers a job:',
    ...proven.map(([entry, owner]) => `  taken over from run ${takenOver.run}, ${owner.jobs.join(' and ')}: ${entry.id} (${owner.test})`),
  ];
}

const evidencePath = reportDir => path.join(reportDir, EVIDENCE_FILE);

// The measurements this run recorded, and those a PR Gates run recorded for the tests it took over, read the same way.
function evidenceErrors(entries, file, takenOver = []) {
  let lines = [];
  try {
    lines = evidenceLines(fs.readFileSync(file, 'utf8'));
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
  }
  return measurementErrors(entries, [...lines, ...takenOver]);
}

function readReport(report) {
  try {
    return junitTestcases(fs.readFileSync(report, 'utf8'));
  } catch {
    return null;
  }
}

const skippedNodeTest = test => `node test "${test.name}" was ${test.skipped === 'todo' ? 'marked todo' : 'skipped'}`;

// Node test runs: every selected test must actually run.
function nodeReportErrors(report) {
  const cases = readReport(report);
  if (!cases) return [`node test report ${report} was not written`];
  if (!cases.length) return ['node test run reported no tests'];
  return cases.filter(test => test.skipped).map(skippedNodeTest);
}

// A finished run of the complete Node suite: every selected file ran, none of its
// tests was skipped, and each entry's own test is in a file the entry's command names.
function nodeSuiteErrors(reportDir, files, entries) {
  const reports = fs.existsSync(reportDir)
    ? fs.readdirSync(reportDir).filter(name => /^node-tests-.*\.xml$/.test(name)).map(name => path.join(reportDir, name)) : [];
  if (!reports.length) return [`no Node suite report in ${reportDir}`];
  const cases = reports.flatMap(report => readReport(report) || []);
  const ran = new Set(cases.map(test => JSON.stringify([test.classname, test.name])));
  return [
    ...files.filter(file => !cases.some(test => test.classname === file)).map(file => `${file} did not run`),
    ...cases.filter(test => test.skipped && files.includes(test.classname)).map(skippedNodeTest),
    ...entries.filter(entry => !testSelections(entry.command).some(file => ran.has(JSON.stringify([file, entry.testIdentity]))))
      .map(entry => `${entry.id}: its test "${entry.testIdentity}" did not run in the file its command names`),
  ];
}

// Pytest runs: no selected test may be skipped, and each selection (file or
// node id) must match at least one collected test case.
function pytestReportErrors(report, selections) {
  const cases = readReport(report);
  if (!cases) return [`pytest report ${report} was not written`];
  const errors = cases.filter(test => test.skipped).map(test => `pytest ${test.classname}::${test.name} was skipped`);
  for (const selection of selections) {
    const { module, classname, name } = pytestIdentity(selection);
    const collected = cases.some(test => (name === undefined
      ? test.classname === module || test.classname.startsWith(`${module}.`)
      : test.classname === classname && (test.name === name || test.name.startsWith(`${name}[`))));
    if (!collected) errors.push(`pytest selection ${selection} was not collected`);
  }
  return errors;
}

function buildCommands({
  registry, changedPaths = null, discovery, python = process.env.PYTHON || 'python', reportDir = os.tmpdir(), nodeOnly = false,
  pythonEvidence = null, nodeEvidence = null, takenOver = { tests: [], files: {}, evidence: [] },
}) {
  const entries = selectedEntries(registry, changedPaths, discovery);
  if (pythonEvidence) {
    const pythonEntries = entries.filter(entry => testSelections(entry.command).some(isPython));
    return [[null, [], () => evidenceErrors(pythonEntries, pythonEvidence)]];
  }
  const selections = selectedTests(entries, changedPaths);
  const nodeFiles = [...new Set(selections.filter(selection => !isPython(selection)).map(fileOf))];
  const pythonSelections = remainingPython(selections.filter(isPython), takenOver);
  const measuredInNode = entries.filter(entry => testSelections(entry.command).every(selection => !isPython(selection)));
  if (nodeEvidence) {
    return [[null, [], () => [
      ...nodeSuiteErrors(nodeEvidence, nodeFiles, measuredInNode),
      ...evidenceErrors(measuredInNode, evidencePath(nodeEvidence)),
    ]]];
  }
  const commands = nodeOnly ? [] : [[process.execPath, ['scripts/ci/validate-bounded-interactions.cjs']]];
  if (nodeFiles.length) {
    const report = path.join(reportDir, 'bounded-interactions-node.xml');
    commands.push([process.execPath, [
      '--test', '--test-concurrency=1', '--require', `./${EVIDENCE_PRELOAD}`,
      '--test-reporter=spec', '--test-reporter-destination=stdout',
      '--test-reporter=junit', `--test-reporter-destination=${report}`,
      ...nodeFiles,
    ], () => nodeReportErrors(report)]);
  }
  if (pythonSelections.length && !nodeOnly) {
    const report = path.join(reportDir, 'bounded-interactions-pytest.xml');
    commands.push([python, ['-m', 'pytest', '-q', '-rs', `--junitxml=${report}`, ...pythonSelections],
      () => pytestReportErrors(report, pythonSelections)]);
  }
  // A check-only final stage: every selected contract measured its entry.
  const measured = nodeOnly ? measuredInNode : entries;
  if (measured.length) commands.push([null, [], () => evidenceErrors(measured, evidencePath(reportDir), takenOverEvidence(measured, takenOver))]);
  return commands;
}

function keepReports(reportDir, destination) {
  if (!destination) return;
  fs.mkdirSync(destination, { recursive: true });
  for (const name of fs.readdirSync(reportDir).filter(file => /^bounded-interactions-(?:node|pytest)\.xml$/.test(file))) {
    fs.copyFileSync(path.join(reportDir, name), path.join(destination, name));
  }
}

function runCommands(commands, spawn = spawnSync) {
  for (const [command, args, check] of commands) {
    if (command !== null) {
      process.stdout.write(`\n> ${[path.basename(command), ...args].join(' ')}\n`);
      const result = spawn(command, args, { cwd: REPO_ROOT, stdio: 'inherit', windowsHide: true });
      if (result.error) throw result.error;
      if (result.signal) throw new Error(`${path.basename(command)} stopped by ${result.signal}`);
      if (result.status !== 0) return result.status;
    }
    const errors = check ? check() : [];
    if (errors.length) {
      const reason = command === null ? 'contracts did not measure their entries' : 'stage did not run every selected test';
      process.stderr.write(`${errors.join('\n')}\nbounded interaction ${reason}\n`);
      return 1;
    }
  }
  return 0;
}

async function main(argv = process.argv.slice(2)) {
  const changedIndex = argv.indexOf('--changed-paths');
  const changedPaths = changedIndex >= 0 ? readChangedPaths(argv[changedIndex + 1]) : null;
  const evidenceIndex = argv.indexOf('--python-evidence');
  const pythonEvidence = evidenceIndex >= 0 ? path.resolve(argv[evidenceIndex + 1]) : null;
  const nodeEvidenceIndex = argv.indexOf('--node-evidence');
  const nodeEvidence = nodeEvidenceIndex >= 0 ? path.resolve(argv[nodeEvidenceIndex + 1]) : null;
  const registry = loadRegistry(REPO_ROOT);
  const discovery = changedPaths ? await discoverRepository({ registry }) : undefined;
  if (changedPaths) process.stdout.write(describeSelection(registry, changedPaths, discovery));
  const takenOver = process.env[TAKEN_OVER_ENV] ? JSON.parse(fs.readFileSync(process.env[TAKEN_OVER_ENV], 'utf8')) : undefined;
  if (takenOver) process.stdout.write(`${provenanceLines(selectedEntries(registry, changedPaths, discovery), takenOver).join('\n')}\n`);
  const reportDir = fs.mkdtempSync(path.join(os.tmpdir(), 'bounded-interactions-'));
  process.env[EVIDENCE_ENV] = evidencePath(reportDir);
  try {
    return runCommands(buildCommands({
      registry, changedPaths, discovery, reportDir, nodeOnly: argv.includes('--node-only'), pythonEvidence, nodeEvidence, takenOver,
    }));
  } finally {
    keepReports(reportDir, process.env[REPORTS_ENV]);
    fs.rmSync(reportDir, { recursive: true, force: true });
  }
}

if (require.main === module) {
  main().then((code) => { process.exitCode = code; }, (error) => {
    process.stderr.write(`${error.stack || error}\n`);
    process.exitCode = 1;
  });
}

module.exports = { buildCommands, evidenceErrors, keepReports, nodeReportErrors, provenanceLines, pytestReportErrors, runCommands };
