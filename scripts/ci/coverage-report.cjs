#!/usr/bin/env node
'use strict';

// Coverage report without a threshold (P9-TESTARCH-004): it shows which application files the unit
// and component tests never reach and never fails a build.
//   --node=<dir>        what `run-node-tests.cjs --coverage=<dir>` wrote
//   --components=<dir>  what the component suite wrote with COMPONENT_COVERAGE_DIR=<dir>
//   --python=<file>     coverage.py's `coverage json` output
//   --output=<dir>      receives coverage-report.md and coverage-report.json
//   --summary=<file>    also appends the Markdown there (GITHUB_STEP_SUMMARY)

const fs = require('node:fs');
const path = require('node:path');
const { CoverageMerger, applicationSources } = require('./v8-coverage.cjs');

const LISTED_FILES = 25;

const percent = (covered, total) => (total ? `${(100 * covered / total).toFixed(1)}%` : 'n/a');

function totals(files) {
  const sum = key => files.reduce((total, file) => total + file[key], 0);
  return { files: files.length, loaded: files.filter(file => file.loaded).length, lines: sum('lines'), coveredLines: sum('coveredLines') };
}

function javaScriptFiles(sources, { node, components }) {
  const merger = new CoverageMerger(sources);
  if (node) merger.addNodeDirectory(node);
  if (components) merger.addComponentDirectory(components);
  return merger.summary();
}

function pythonFiles(report) {
  return Object.entries(report.files).map(([file, { summary }]) => ({
    file: file.replaceAll('\\', '/'),
    lines: summary.num_statements,
    coveredLines: summary.covered_lines,
    loaded: summary.covered_lines > 0,
  }));
}

function buildReport({ node, components, python }, sources = applicationSources()) {
  const suites = [];
  if (node) suites.push({ name: 'Node unit tests', files: javaScriptFiles(sources, { node }) });
  if (components) suites.push({ name: 'Component tests', files: javaScriptFiles(sources, { components }) });
  if (node && components) suites.push({ name: 'Node and component tests', files: javaScriptFiles(sources, { node, components }) });
  if (python) suites.push({ name: 'Python tests', files: pythonFiles(JSON.parse(fs.readFileSync(python, 'utf8'))) });
  return suites.map(suite => ({ ...suite, totals: totals(suite.files) }));
}

function toMarkdown(suites) {
  const lines = ['## Test coverage', '', 'For information only: no threshold applies.', '',
    '| Suite | Files | Files reached | Lines covered |', '|---|---|---|---|'];
  for (const { name, totals: { files, loaded, lines: count, coveredLines } } of suites) {
    lines.push(`| ${name} | ${files} | ${loaded} | ${percent(coveredLines, count)} (${coveredLines} of ${count}) |`);
  }
  // The combined JavaScript suite replaces its two parts in the lists.
  const listed = suites.filter(({ name }) => name === 'Python tests' || name === suites.findLast(suite => suite.name !== 'Python tests')?.name);
  for (const { name, files } of listed) {
    const missing = files.filter(file => file.lines > file.coveredLines)
      .sort((left, right) => (right.lines - right.coveredLines) - (left.lines - left.coveredLines) || left.file.localeCompare(right.file));
    lines.push('', `### ${name}: most uncovered lines`, '', '| File | Uncovered lines | Covered |', '|---|---|---|');
    for (const file of missing.slice(0, LISTED_FILES)) {
      lines.push(`| ${file.file} | ${file.lines - file.coveredLines} | ${file.loaded ? percent(file.coveredLines, file.lines) : 'never loaded'} |`);
    }
    const unreached = missing.filter(file => !file.loaded).map(file => file.file).sort();
    if (unreached.length) lines.push('', `Never loaded by these tests (${unreached.length}): ${unreached.join(', ')}`);
  }
  return `${lines.join('\n')}\n`;
}

module.exports = { buildReport, toMarkdown };

if (require.main === module) {
  const options = Object.fromEntries(process.argv.slice(2).map((argument) => {
    const match = /^--(node|components|python|output|summary)=(.+)$/.exec(argument);
    if (!match) throw new Error(`unknown argument ${argument}`);
    return [match[1], match[2]];
  }));
  if (!options.output) throw new Error('--output is required');
  const suites = buildReport(options);
  const markdown = toMarkdown(suites);
  fs.mkdirSync(options.output, { recursive: true });
  fs.writeFileSync(path.join(options.output, 'coverage-report.md'), markdown);
  fs.writeFileSync(path.join(options.output, 'coverage-report.json'), `${JSON.stringify(suites, null, 1)}\n`);
  if (options.summary) fs.appendFileSync(options.summary, markdown);
  process.stdout.write(markdown);
}
