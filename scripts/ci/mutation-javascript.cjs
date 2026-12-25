#!/usr/bin/env node
'use strict';

// Mutation testing of the JavaScript owners (P9-TESTARCH-005, first report). For information only:
// it gates nothing. Stryker changes an owner's source one small step at a time (a mutant) and runs
// the owner's Node tests against each; a mutant the tests still pass on survived, and names
// behaviour no test checks.
//   --owner=<id>     one owner of tests/ci/measurement-owners.json; without it, every owner in turn
//   --output=<dir>   receives mutation-javascript-<id>.json, .html and .md per owner
//   --summary=<file> also appends the Markdown there (GITHUB_STEP_SUMMARY)
// Stryker is installed from tests/ci/mutation (its own lock file), by the manual Mutation Testing
// workflow only: `npm ci --prefix tests/ci/mutation`.

const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const REPO_ROOT = path.resolve(__dirname, '..', '..');
const OWNERS = path.join(REPO_ROOT, 'tests', 'ci', 'measurement-owners.json');
const STRYKER = path.join(REPO_ROOT, 'tests', 'ci', 'mutation', 'node_modules', '@stryker-mutator', 'core', 'bin', 'stryker.js');
const LISTED = 40;
// Hosted runners have four cores.
const CI_CONCURRENCY = 3;
// Stryker copies the project before it mutates it (and links node_modules); the owners' tests read only these.
const COPIED = ['music_app/static', 'music_app/templates', 'tests/js', 'tests/ci', 'scripts', 'package.json'];

function ownersNamed(id, owners = JSON.parse(fs.readFileSync(OWNERS, 'utf8')).owners) {
  const chosen = id ? owners.filter(owner => owner.id === id) : owners;
  if (chosen.length === 0) throw new Error(`${id} is not an owner in ${path.basename(OWNERS)}: ${owners.map(owner => owner.id).join(', ')}`);
  for (const { javascript } of chosen) {
    for (const file of [javascript.source, ...javascript.tests]) {
      if (!fs.existsSync(path.join(REPO_ROOT, file))) throw new Error(`${file} does not exist; update ${path.basename(OWNERS)}.`);
    }
  }
  return chosen;
}

/** Ignore every path that is not on the way to, or inside, a copied one. */
function ignorePatterns(copied = COPIED) {
  const patterns = ['/*'];
  for (const entry of copied) {
    const parts = entry.split('/');
    parts.forEach((_, index) => {
      const prefix = parts.slice(0, index + 1).join('/');
      if (!patterns.includes(`!/${prefix}`)) patterns.push(`!/${prefix}`);
      if (index < parts.length - 1 && !patterns.includes(`/${prefix}/*`)) patterns.push(`/${prefix}/*`);
    });
  }
  // Parents are opened before their children are let back in.
  return patterns.sort((left, right) => left.replace(/^!/, '').split('/').length - right.replace(/^!/, '').split('/').length);
}

function strykerConfig(owner, output, concurrency) {
  const report = name => path.join(output, `mutation-javascript-${owner.id}.${name}`);
  return {
    mutate: [owner.javascript.source],
    testRunner: 'command',
    // The preload switches the mutant on inside the vm contexts the runtime tests load sources into.
    commandRunner: { command: `node --require ./scripts/ci/mutation-vm-preload.cjs --test ${owner.javascript.tests.join(' ')}` },
    coverageAnalysis: 'off',
    plugins: [],
    // That preprocessor is for TypeScript; it only warns about scripts it cannot parse.
    disableTypeChecks: false,
    reporters: ['json', 'html'],
    jsonReporter: { fileName: report('json') },
    htmlReporter: { fileName: report('html') },
    // No score fails the run.
    thresholds: { high: 80, low: 60, break: null },
    concurrency,
    timeoutMS: 60000,
    tempDirName: '.tmp/stryker',
    ignorePatterns: ignorePatterns(),
  };
}

function summarize(owner, report) {
  const mutants = Object.values(report.files).flatMap(file => file.mutants);
  const count = (...statuses) => mutants.filter(mutant => statuses.includes(mutant.status)).length;
  const killed = count('Killed', 'Timeout');
  const survived = count('Survived', 'NoCoverage');
  return {
    owner: owner.id, name: owner.name, language: 'javascript', source: owner.javascript.source, tests: owner.javascript.tests,
    note: owner.javascript.note ?? null,
    mutants: mutants.length, killed, survived, invalid: count('CompileError', 'RuntimeError'), ignored: count('Ignored'),
    'not-run': count('Pending'),
    score: killed + survived ? Number((100 * killed / (killed + survived)).toFixed(1)) : null,
    survivors: mutants.filter(mutant => ['Survived', 'NoCoverage'].includes(mutant.status))
      .map(mutant => ({ line: mutant.location.start.line, operator: mutant.mutatorName, replacement: mutant.replacement }))
      .sort((left, right) => left.line - right.line || left.operator.localeCompare(right.operator)),
  };
}

function toMarkdown(summary) {
  const lines = [
    `## Mutation testing: ${summary.name} (JavaScript)`, '',
    `\`${summary.source}\` against ${summary.tests.map(test => `\`${test}\``).join(', ')}. For information only.`, '',
    ...(summary.note ? [summary.note, ''] : []),
    '| Mutants found | Killed | Survived | Invalid | Killed of those judged |', '|---|---|---|---|---|',
    `| ${summary.mutants} | ${summary.killed} | ${summary.survived} | ${summary.invalid} | ${summary.score === null ? 'n/a' : `${summary.score}%`} |`,
  ];
  if (summary.survivors.length) {
    lines.push('', 'Surviving mutants (the tests passed with this change):', '', '| Line | Change |', '|---|---|');
    for (const mutant of summary.survivors.slice(0, LISTED)) lines.push(`| ${mutant.line} | ${mutant.operator} |`);
    if (summary.survivors.length > LISTED) lines.push('', `${summary.survivors.length - LISTED} more in the JSON report.`);
  }
  return `${lines.join('\n')}\n`;
}

function failed(owner, reason) {
  return `## Mutation testing: ${owner.name} (JavaScript)\n\nNothing was measured: ${reason}\n`;
}

function runOwner(owner, output, { concurrency = process.env.CI ? CI_CONCURRENCY : 1, spawnSyncFn = spawnSync } = {}) {
  const configFile = path.join(output, `stryker-${owner.id}.json`);
  const reportFile = path.join(output, `mutation-javascript-${owner.id}.json`);
  fs.rmSync(reportFile, { force: true });
  fs.writeFileSync(configFile, `${JSON.stringify(strykerConfig(owner, output, concurrency), null, 1)}\n`);
  const result = spawnSyncFn(process.execPath, [STRYKER, 'run', configFile], { cwd: REPO_ROOT, stdio: 'inherit', windowsHide: true });
  fs.rmSync(configFile, { force: true });
  if (!fs.existsSync(reportFile)) {
    return failed(owner, `Stryker ended with exit code ${result.status} before any mutant ran (its log is above; the owner's tests must pass on the unchanged source).`);
  }
  const summary = summarize(owner, JSON.parse(fs.readFileSync(reportFile, 'utf8')));
  // The full report repeats the source; the summary and the HTML page keep what a reader needs.
  fs.writeFileSync(reportFile, `${JSON.stringify(summary, null, 1)}\n`);
  return toMarkdown(summary);
}

module.exports = { ignorePatterns, ownersNamed, strykerConfig, summarize, toMarkdown };

if (require.main === module) {
  const options = Object.fromEntries(process.argv.slice(2).map((argument) => {
    const match = /^--(owner|output|summary)=(.+)$/.exec(argument);
    if (!match) throw new Error(`unknown argument ${argument}`);
    return [match[1], match[2]];
  }));
  if (!options.output) throw new Error('--output is required');
  if (!fs.existsSync(STRYKER)) throw new Error('Stryker is not installed: run `npm ci --prefix tests/ci/mutation`.');
  const output = path.resolve(options.output);
  fs.mkdirSync(output, { recursive: true });
  for (const owner of ownersNamed(options.owner)) {
    const markdown = runOwner(owner, output);
    fs.writeFileSync(path.join(output, `mutation-javascript-${owner.id}.md`), markdown);
    if (options.summary) fs.appendFileSync(options.summary, `${markdown}\n`);
    process.stdout.write(`${markdown}\n`);
  }
}
