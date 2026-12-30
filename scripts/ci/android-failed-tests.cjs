'use strict';
// Names the failed tests of an Android instrumentation run in the log: every test case with a failure or an
// error in the JUnit results (TEST-*.xml) under a folder, its class, name and message, and the first lines of
// its stack. The Gradle output names only the task that failed.
//
//   node scripts/ci/android-failed-tests.cjs <reports folder> [label]
//
// Always exits 0: it reports, it does not judge.
const fs = require('node:fs');
const path = require('node:path');

const STACK_LINES = 12;

function resultFiles(directory) {
  if (!fs.existsSync(directory)) return [];
  return fs.readdirSync(directory, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile() && /^TEST-.*\.xml$/.test(entry.name))
    .map((entry) => path.join(entry.parentPath ?? entry.path, entry.name))
    .sort();
}

const unescapeXml = (text) => text
  .replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&apos;/g, "'")
  .replace(/&#(\d+);/g, (_, code) => String.fromCodePoint(Number(code)))
  .replace(/&#x([0-9a-fA-F]+);/g, (_, code) => String.fromCodePoint(parseInt(code, 16)))
  .replace(/&amp;/g, '&');

const attribute = (tag, name) => {
  const found = new RegExp(`\\s${name}="([^"]*)"`).exec(tag);
  return found ? unescapeXml(found[1]) : '';
};

function failedTests(xml) {
  const failed = [];
  for (const testCase of xml.matchAll(/<testcase\b([^>]*?)(?:\/>|>([\s\S]*?)<\/testcase>)/g)) {
    const problem = /<(failure|error)\b([^>]*?)(?:\/>|>([\s\S]*?)<\/\1>)/.exec(testCase[2] || '');
    if (!problem) continue;
    const body = unescapeXml((problem[3] || '').replace(/^<!\[CDATA\[|\]\]>$/g, '')).split(/\r?\n/).map((line) => line.trimEnd());
    const lines = body.filter((line) => line.trim());
    failed.push({
      test: `${attribute(testCase[1], 'classname')}#${attribute(testCase[1], 'name')}`,
      message: (attribute(problem[2], 'message') || lines[0] || problem[1]).split(/\r?\n/)[0],
      stack: lines.slice(0, STACK_LINES),
    });
  }
  return failed;
}

function report(directory, label = '') {
  const prefix = label ? `${label}: ` : '';
  const files = resultFiles(directory);
  const failed = files.flatMap((file) => failedTests(fs.readFileSync(file, 'utf8')));
  // One test fails once per flavor's result file at most; the same line twice says nothing more.
  const seen = new Set();
  const lines = [];
  for (const entry of failed) {
    const line = `::error::${prefix}${entry.test}: ${entry.message}`;
    if (seen.has(line)) continue;
    seen.add(line);
    lines.push(line, ...entry.stack.map((stackLine) => `    ${stackLine}`));
  }
  if (lines.length === 0) {
    lines.push(files.length === 0
      ? `::error::${prefix}no test results were written: the run ended before any test reported`
      : `::error::${prefix}no test in ${files.length} result file(s) failed: the failure is outside the tests (see the step's output)`);
  }
  return lines;
}

if (require.main === module) {
  const [directory, label] = process.argv.slice(2);
  if (!directory) {
    console.error('usage: android-failed-tests.cjs <reports folder> [label]');
    process.exit(2);
  }
  console.log(report(directory, label).join('\n'));
}

module.exports = { failedTests, report, resultFiles };
