#!/usr/bin/env node
'use strict';

// Flake report for one CI run (Phase 9 P9-CI-039).
//
// Reads the run's own test reports from a directory of downloaded artifacts, one
// folder per artifact named `<artifact>-<run attempt>`:
//   - JUnit XML (pytest `pytest-results.xml`, Node `node-tests-*.xml`, Playwright `mobile-*-results.xml`),
//   - Playwright blob reports (`*.zip` holding `report.jsonl`),
//   - performance results (`policy-result.json` per target, the failing step from its
//     `metrics.json`, and the failed test from Playwright's `error-context.md`).
// Every failing test is matched by exact identity against a small history file
// (tests/ci/flake-history.json) and against the run's other attempts. The report
// names each failing test already seen failing on another branch, each test that
// failed in one attempt and passed in a later one, and each test that passed on a
// retry in the same attempt: Playwright's own retry, or the functional shard runner's
// rerun from restored state (its blob is `<invocation>-retry.zip`). A performance target whose
// hard-ceiling failure passed on a later attempt is named too (P9-CI-059): that target failed,
// since its first attempt decides. The report never retries, skips or changes a test's outcome, and CI runs it without
// affecting pass/fail.
//
// `--build-history` aggregates many runs (`<artifacts>/<run id>/...` plus a run list
// from `gh run list --json databaseId,headBranch,headSha,conclusion,createdAt`)
// into the history file and a ranked inventory of recurring failures.

const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');

const HISTORY_SCHEMA_VERSION = 1;
const HISTORY_RUNS_PER_TEST = 10;
// A failure on one branch alone is usually that branch's own change; history keeps recurring ones.
const HISTORY_MIN_BRANCHES = 2;
const FAILED_STATUSES = new Set(['failed', 'timedOut', 'interrupted']);
const ANSI_PATTERN = /\u001b\[[0-9;]*m/gu;

function walkFiles(root) {
  const files = [];
  const walk = (directory) => {
    for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
      const entryPath = path.join(directory, entry.name);
      if (entry.isDirectory()) walk(entryPath);
      else if (entry.isFile()) files.push(entryPath);
    }
  };
  if (fs.existsSync(root)) walk(root);
  return files.sort();
}

// The artifact folder directly under the root names the run attempt: `<name>-<attempt>`.
function artifactOf(root, filePath) {
  const artifact = path.relative(root, filePath).split(path.sep)[0];
  const match = /-(\d+)$/u.exec(artifact);
  return { artifact, attempt: match ? Number(match[1]) : 1 };
}

// The first message line, plus Playwright's `Locator:` line when it names the element.
function errorSignature(message) {
  const lines = String(message || '')
    .replace(ANSI_PATTERN, '')
    .split(/\r?\n/u)
    .map((line) => line.trim())
    .filter(Boolean);
  const locator = lines.find((line) => line.startsWith('Locator:'));
  return [...new Set([lines[0], locator])].filter(Boolean).join(' ').slice(0, 240);
}

// Minimal reader for the stored and deflated entries Playwright writes; no dependency.
function readZipEntries(buffer) {
  const endOffset = buffer.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  if (endOffset < 0) throw new Error('not a zip archive');
  const entryCount = buffer.readUInt16LE(endOffset + 10);
  let offset = buffer.readUInt32LE(endOffset + 16);
  const entries = new Map();
  for (let index = 0; index < entryCount; index += 1) {
    if (buffer.readUInt32LE(offset) !== 0x02014b50) throw new Error('corrupt zip directory');
    const method = buffer.readUInt16LE(offset + 10);
    const compressedSize = buffer.readUInt32LE(offset + 20);
    const nameLength = buffer.readUInt16LE(offset + 28);
    const extraLength = buffer.readUInt16LE(offset + 30);
    const commentLength = buffer.readUInt16LE(offset + 32);
    const localOffset = buffer.readUInt32LE(offset + 42);
    const name = buffer.toString('utf8', offset + 46, offset + 46 + nameLength);
    const dataStart = localOffset + 30
      + buffer.readUInt16LE(localOffset + 26)
      + buffer.readUInt16LE(localOffset + 28);
    const data = buffer.subarray(dataStart, dataStart + compressedSize);
    if (method === 0) entries.set(name, data);
    else if (method === 8) entries.set(name, zlib.inflateRawSync(data));
    else throw new Error(`unsupported zip method ${method} for ${name}`);
    offset += 46 + nameLength + extraLength + commentLength;
  }
  return entries;
}

function decodeXml(text) {
  return text
    .replace(/&lt;/gu, '<')
    .replace(/&gt;/gu, '>')
    .replace(/&quot;/gu, '"')
    .replace(/&apos;/gu, "'")
    .replace(/&#(\d+);/gu, (_, code) => String.fromCodePoint(Number(code)))
    .replace(/&amp;/gu, '&');
}

function xmlAttribute(attributes, name) {
  const match = new RegExp(`\\b${name}="([^"]*)"`, 'u').exec(attributes);
  return match ? decodeXml(match[1]) : '';
}

// `classname` is a Python module, or the test file for the Node and Playwright suites; a
// Playwright identity matches the one its blob report gives.
function junitIdentity(classname, name) {
  if (/\.spec\.[cm]?js$/u.test(classname)) return `playwright: ${classname.split(/[\\/]/u).pop()} › ${name}`;
  return `${classname.endsWith('.test.js') ? 'node' : 'pytest'}: ${classname}::${name}`;
}

function junitResults(text) {
  const results = [];
  const pattern = /<testcase\b([^>]*?)(?:\/>|>([\s\S]*?)<\/testcase>)/gu;
  for (const [, attributes, body = ''] of text.matchAll(pattern)) {
    const classname = xmlAttribute(attributes, 'classname');
    const name = xmlAttribute(attributes, 'name');
    const failure = /<(failure|error)\b([^>]*?)(?:\/>|>([\s\S]*?)<\/\1>)/u.exec(body);
    let status = 'passed';
    if (failure) status = 'failed';
    else if (/<skipped\b/u.test(body)) status = 'skipped';
    results.push({
      identity: junitIdentity(classname, name),
      status,
      errorSignature: failure
        ? errorSignature(xmlAttribute(failure[2], 'message') || decodeXml(failure[3] || ''))
        : '',
    });
  }
  return results;
}

function blobResults(jsonl) {
  const titles = new Map();
  const results = [];
  // Blob v2 nests suites and tests together in `entries`; a test is an entry with a testId.
  // The file suite is named by its spec file alone, as error-context.md names it.
  const collectTests = (suite, prefix) => {
    const title = prefix.length ? suite.title : String(suite.title || '').split(/[\\/]/u).pop();
    const titlePath = title ? [...prefix, title] : prefix;
    for (const entry of suite.entries || []) {
      if (entry.testId) titles.set(entry.testId, [...titlePath, entry.title].join(' › '));
      else collectTests(entry, titlePath);
    }
  };
  for (const line of jsonl.split(/\r?\n/u)) {
    if (!line.trim()) continue;
    const event = JSON.parse(line);
    if (event.method === 'onProject') {
      for (const suite of event.params.project.suites || []) collectTests(suite, []);
    } else if (event.method === 'onTestEnd') {
      const { test, result } = event.params;
      const failed = FAILED_STATUSES.has(result.status) && result.status !== test.expectedStatus;
      results.push({
        identity: `playwright: ${titles.get(test.testId) || test.testId}`,
        status: failed ? 'failed' : result.status,
        errorSignature: failed ? errorSignature(result.errors?.[0]?.message) : '',
        retry: Number.isInteger(result.retry) ? result.retry : 0,
      });
    }
  }
  return results;
}

function failingStep(metrics) {
  const line = (metrics.stepTranscript || []).find((entry) => /^\s*\[FAIL\]/u.test(entry));
  return line ? line.replace(/^\s*\[FAIL\]\s*/u, '').replace(/\s*\(\d+ ms\)$/u, '') : '';
}

// A target whose hard-ceiling failure a later attempt did not repeat. It failed: the first attempt decides.
function isRecovered(policy) {
  return policy.recoveryUsed === true && (policy.attemptRecords || []).some((record) => record.outcome === 'passed');
}

function hardCeilingFailures(validationResults = []) {
  return validationResults
    .filter((result) => result.performanceStatus === 'hard-fail')
    .map((result) => `${result.key || result.metricId} ${Math.round(result.actual)} ms over its ${result.hardCeiling} ms hard ceiling`)
    .join('; ');
}

// One result per performance target: its final status under the target's attempt policy. A failure that a later
// attempt did not repeat carries every ceiling it broke instead of the last failing step.
// The failing test itself, when Playwright got that far, comes from its error-context.md.
function performanceResults(policyPath) {
  const policy = JSON.parse(fs.readFileSync(policyPath, 'utf8'));
  const failed = policy.finalStatus !== 'passed';
  const failures = (policy.attemptRecords || []).filter((record) => record.outcome !== 'passed');
  const lastFailure = failures.at(-1);
  const readMetrics = (record) => {
    const metricsPath = path.join(path.dirname(policyPath), record?.metricsPath || '');
    return record?.metricsPath && fs.existsSync(metricsPath) ? JSON.parse(fs.readFileSync(metricsPath, 'utf8')) : {};
  };
  const step = failed ? failingStep(readMetrics(lastFailure)) : '';
  if (isRecovered(policy)) {
    return [{
      identity: `performance: ${policy.target}`,
      status: 'failed',
      recovered: true,
      errorSignature: failures.map((record) => (
        hardCeilingFailures(readMetrics(record).rawMetrics?.benchmarkValidation?.results) || record.failureCategory
      )).join('; then '),
    }];
  }
  return [{
    identity: `performance: ${policy.target}`,
    status: failed ? 'failed' : 'passed',
    errorSignature: failed ? [step, lastFailure?.failureCategory].filter(Boolean).join(' — ') : '',
  }];
}

// Playwright's error-context.md for a failed test: `- Name: file >> describe >> title`.
function errorContextResults(text) {
  const name = /^- Name: (.+)$/mu.exec(text);
  if (!name) return [];
  const details = /# Error details\s+```\r?\n([\s\S]*?)```/u.exec(text);
  const [file, ...titles] = name[1].trim().split(' >> ');
  return [{
    identity: `playwright: ${[file.split(/[\\/]/u).pop(), ...titles].join(' › ')}`,
    status: 'failed',
    errorSignature: errorSignature(details ? details[1] : ''),
  }];
}

// A performance attempt's context sits at `<artifact>/attempt-<n>/<test>/`, beside the target's policy result.
function belongsToRecoveredTarget(contextPath) {
  const policyPath = path.join(path.dirname(contextPath), '..', '..', 'policy-result.json');
  return fs.existsSync(policyPath) && isRecovered(JSON.parse(fs.readFileSync(policyPath, 'utf8')));
}

function readResultsFile(filePath) {
  const name = path.basename(filePath);
  if (name === 'policy-result.json') return performanceResults(filePath);
  if (name === 'error-context.md') {
    const recovered = belongsToRecoveredTarget(filePath);
    return errorContextResults(fs.readFileSync(filePath, 'utf8')).map((result) => ({ ...result, recovered }));
  }
  if (name.endsWith('.xml')) {
    const text = fs.readFileSync(filePath, 'utf8');
    return /<testsuites?\b/u.test(text) ? junitResults(text) : [];
  }
  if (name.endsWith('.zip') && name !== 'trace.zip') {
    const report = readZipEntries(fs.readFileSync(filePath)).get('report.jsonl');
    // The shard runner's rerun of an invocation's failed cases is their retry.
    const rerun = name.endsWith('-retry.zip') ? 1 : 0;
    return report ? blobResults(report.toString('utf8')).map((result) => ({ ...result, retry: result.retry + rerun })) : [];
  }
  return [];
}

// Every test outcome under one run's artifact directory, tagged with artifact and attempt.
function collectRunResults(root) {
  const results = [];
  const unreadable = [];
  for (const filePath of walkFiles(root)) {
    let fileResults;
    try {
      fileResults = readResultsFile(filePath);
    } catch (error) {
      unreadable.push({ file: path.relative(root, filePath), error: error.message });
      continue;
    }
    const { artifact, attempt } = artifactOf(root, filePath);
    for (const result of fileResults) results.push({ ...result, artifact, attempt });
  }
  return { results, unreadable };
}

function loadHistory(historyPath) {
  if (!historyPath || !fs.existsSync(historyPath)) return { tests: {} };
  const history = JSON.parse(fs.readFileSync(historyPath, 'utf8'));
  if (history.schemaVersion !== HISTORY_SCHEMA_VERSION) {
    throw new Error(`unsupported flake history schema ${history.schemaVersion}`);
  }
  return history;
}

function buildReport({ results, unreadable }, history, run) {
  const latestAttempt = new Map();
  for (const result of results) {
    if (result.status === 'skipped') continue;
    const previous = latestAttempt.get(result.identity);
    if (!previous || result.attempt > previous.attempt) latestAttempt.set(result.identity, result);
  }
  const failures = new Map();
  for (const result of results) {
    if (result.status !== 'failed' || failures.has(`${result.identity}\n${result.attempt}`)) continue;
    const seen = history.tests[result.identity] || [];
    const otherBranches = seen.filter((entry) => entry.branch !== run.branch);
    const latest = latestAttempt.get(result.identity);
    failures.set(`${result.identity}\n${result.attempt}`, {
      identity: result.identity,
      artifact: result.artifact,
      attempt: result.attempt,
      errorSignature: result.errorSignature,
      passedInLaterAttempt: latest.attempt > result.attempt && latest.status === 'passed',
      // A performance hard-ceiling failure that a later attempt of its target did not repeat; the target failed.
      passedOnRecovery: result.recovered === true,
      // Flaky: it passed on a retry within this attempt (a pass that never counts: failOnFlakyTests).
      passedOnRetry: results.some((other) => (
        other.identity === result.identity && other.attempt === result.attempt
        && (other.retry || 0) > (result.retry || 0) && other.status === 'passed'
      )),
      otherBranches: [...new Set(otherBranches.map((entry) => entry.branch))].sort(),
      seenFailing: otherBranches,
    });
  }
  const failing = [...failures.values()].sort((left, right) => (
    right.otherBranches.length - left.otherBranches.length
    || left.identity.localeCompare(right.identity)
    || left.attempt - right.attempt
  ));
  return {
    schemaVersion: 1,
    run,
    testsRead: results.length,
    failing,
    unreadable,
  };
}

function markdownCell(value) {
  return String(value).replace(/\|/gu, '\\|').replace(/\r?\n/gu, ' ');
}

function toMarkdown(report) {
  const recurring = new Set(report.failing
    .filter((entry) => entry.otherBranches.length || entry.passedInLaterAttempt || entry.passedOnRetry || entry.passedOnRecovery)
    .map((entry) => entry.identity));
  const lines = ['## Flake report', ''];
  lines.push(`Run ${report.run.runId || '(local)'} on \`${report.run.branch || 'unknown'}\`: `
    + `${report.testsRead} test results read, ${report.failing.length} failing, `
    + `${recurring.size} seen failing elsewhere or passing on a rerun or retry.`);
  lines.push('', 'This report never changes the run\'s outcome. A recurring failure needs a root-cause fix, not a retry.');
  const recoveries = report.failing.filter((entry) => entry.passedOnRecovery && entry.identity.startsWith('performance: '));
  if (recoveries.length) {
    lines.push('', `**Performance hard-ceiling failures that passed on a later attempt: ${recoveries.length}.** These targets failed: the first attempt decides.`, '');
    for (const entry of recoveries) {
      lines.push(`- ${entry.identity.slice('performance: '.length)} (attempt ${entry.attempt}): ${entry.errorSignature}`);
    }
  }
  if (report.failing.length) {
    lines.push('', '| Test | Attempt | Failing on other branches | Passed in a later attempt | Passed on a retry (flaky) | Passed on a performance recovery | Error |', '|---|---|---|---|---|---|---|');
    for (const entry of report.failing) {
      const branches = entry.otherBranches.length
        ? `${entry.otherBranches.length}: ${entry.otherBranches.join(', ')}`
        : 'none';
      lines.push(`| ${markdownCell(entry.identity)} | ${entry.attempt} | ${markdownCell(branches)} | `
        + `${entry.passedInLaterAttempt ? 'yes' : 'no'} | ${entry.passedOnRetry ? 'yes' : 'no'} | ${entry.passedOnRecovery ? 'yes' : 'no'} | `
        + `${markdownCell(entry.errorSignature)} |`);
    }
  }
  if (report.unreadable.length) {
    lines.push('', 'Unreadable report files:');
    for (const entry of report.unreadable) lines.push(`- \`${entry.file}\`: ${markdownCell(entry.error)}`);
  }
  return `${lines.join('\n')}\n`;
}

// Aggregates many runs into the history file and a ranked inventory.
function buildHistory(artifactsRoot, runs) {
  const runById = new Map(runs.map((run) => [String(run.databaseId), run]));
  const passedShas = new Set(runs.filter((run) => run.conclusion === 'success').map((run) => run.headSha));
  const byTest = new Map();
  for (const runId of fs.existsSync(artifactsRoot) ? fs.readdirSync(artifactsRoot).sort() : []) {
    const run = runById.get(runId);
    if (!run) continue;
    const { results } = collectRunResults(path.join(artifactsRoot, runId));
    for (const result of results) {
      if (result.status !== 'failed') continue;
      if (!byTest.has(result.identity)) byTest.set(result.identity, new Map());
      const seen = byTest.get(result.identity);
      if (seen.has(runId)) continue;
      seen.set(runId, {
        runId: Number(runId),
        branch: run.headBranch,
        date: String(run.createdAt || '').slice(0, 10),
        headSha: run.headSha,
        errorSignature: result.errorSignature,
      });
    }
  }
  const inventory = [...byTest].map(([identity, seen]) => {
    const failures = [...seen.values()];
    return {
      identity,
      failures: failures.length,
      branches: new Set(failures.map((entry) => entry.branch)).size,
      laterPassedUnchanged: failures.filter((entry) => passedShas.has(entry.headSha)).length,
      runs: failures,
    };
  }).sort((left, right) => (
    right.branches - left.branches
    || right.laterPassedUnchanged - left.laterPassedUnchanged
    || right.failures - left.failures
    || left.identity.localeCompare(right.identity)
  ));
  const tests = {};
  for (const entry of inventory.filter(({ branches }) => branches >= HISTORY_MIN_BRANCHES)) {
    tests[entry.identity] = entry.runs
      .sort((left, right) => right.runId - left.runId)
      .slice(0, HISTORY_RUNS_PER_TEST)
      .map(({ runId, branch, date }) => ({ runId, branch, date }));
  }
  return { history: { schemaVersion: HISTORY_SCHEMA_VERSION, tests }, inventory };
}

// One line per test keeps the checked-in history small and its diffs readable.
function formatHistory(history) {
  const lines = Object.entries(history.tests)
    .map(([identity, runs]) => `    ${JSON.stringify(identity)}: ${JSON.stringify(runs)}`);
  return `{\n  "schemaVersion": ${history.schemaVersion},\n  "tests": {\n${lines.join(',\n')}\n  }\n}\n`;
}

function parseArguments(argv) {
  const options = {};
  for (const argument of argv) {
    const match = /^--([a-z-]+)(?:=(.*))?$/u.exec(argument);
    if (!match) throw new Error(`unexpected argument ${argument}`);
    options[match[1]] = match[2] === undefined ? true : match[2];
  }
  return options;
}

function writeFile(filePath, text) {
  fs.mkdirSync(path.dirname(path.resolve(filePath)), { recursive: true });
  fs.writeFileSync(filePath, text);
}

function main(argv) {
  const options = parseArguments(argv);
  if (options['build-history']) {
    const runs = JSON.parse(fs.readFileSync(options.runs, 'utf8'));
    const { history, inventory } = buildHistory(options.artifacts, runs);
    writeFile(options.history, formatHistory(history));
    if (options.inventory) writeFile(options.inventory, `${JSON.stringify(inventory, null, 2)}\n`);
    return;
  }
  const report = buildReport(
    collectRunResults(options.artifacts),
    loadHistory(options.history),
    { runId: options['run-id'] || '', branch: options.branch || '' },
  );
  writeFile(path.join(options.output, 'flake-report.json'), `${JSON.stringify(report, null, 2)}\n`);
  const markdown = toMarkdown(report);
  writeFile(path.join(options.output, 'flake-report.md'), markdown);
  if (options.summary) fs.appendFileSync(options.summary, markdown);
}

if (require.main === module) main(process.argv.slice(2));

module.exports = {
  buildHistory,
  buildReport,
  collectRunResults,
  hardCeilingFailures,
  readZipEntries,
  toMarkdown,
};
