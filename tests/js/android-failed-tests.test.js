'use strict';
// A failed Android instrumentation run names its failed tests in the log (scripts/ci/android-failed-tests.cjs):
// the Gradle output names only the task.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const { failedTests, report } = require('../../scripts/ci/android-failed-tests.cjs');

const RESULTS = `<?xml version='1.0' encoding='UTF-8' ?>
<testsuite name="org.example.shell.ReturnCases" tests="3" failures="1" errors="0" skipped="0">
  <properties />
  <testcase name="staysQuiet" classname="org.example.shell.ReturnCases" time="4.1" />
  <testcase name="returnsToTheSong" classname="org.example.shell.ReturnCases" time="61.9">
    <failure>java.lang.AssertionError: the song &lt;Second&gt; never played &amp; the page stayed empty
	at org.example.shell.ReturnCases.returnsToTheSong(ReturnCases.kt:88)
	at java.lang.reflect.Method.invoke(Native Method)
</failure>
  </testcase>
  <testcase name="crashes" classname="org.example.shell.ReturnCases" time="0.2">
    <error message="Process crashed." />
  </testcase>
</testsuite>
`;

function folder(t, files) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'android-failed-tests-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  for (const [name, text] of Object.entries(files)) {
    fs.mkdirSync(path.dirname(path.join(directory, name)), { recursive: true });
    fs.writeFileSync(path.join(directory, name), text);
  }
  return directory;
}

test('a failed and a crashed test are named with their class, message and first stack lines', () => {
  assert.deepEqual(failedTests(RESULTS), [
    {
      test: 'org.example.shell.ReturnCases#returnsToTheSong',
      message: 'java.lang.AssertionError: the song <Second> never played & the page stayed empty',
      stack: [
        'java.lang.AssertionError: the song <Second> never played & the page stayed empty',
        '\tat org.example.shell.ReturnCases.returnsToTheSong(ReturnCases.kt:88)',
        '\tat java.lang.reflect.Method.invoke(Native Method)',
      ],
    },
    { test: 'org.example.shell.ReturnCases#crashes', message: 'Process crashed.', stack: [] },
  ]);
});

test('the report reads every result file under the folder and says each failed test once', (t) => {
  const directory = folder(t, {
    'ReturnCases/androidTest-results/connected/debug/flavors/stable/TEST-one.xml': RESULTS,
    'ReturnCases/androidTest-results/connected/debug/flavors/stable/TEST-two.xml': RESULTS,
    'ReturnCases/androidTest-results/connected/debug/flavors/stable/notes.xml': '<testsuite><testcase name="x" classname="y"><failure>ignored</failure></testcase></testsuite>',
  });
  const lines = report(directory, 'repetition 2 of 10');
  assert.deepEqual(lines.filter((line) => line.startsWith('::error::')), [
    '::error::repetition 2 of 10: org.example.shell.ReturnCases#returnsToTheSong: java.lang.AssertionError: the song <Second> never played & the page stayed empty',
    '::error::repetition 2 of 10: org.example.shell.ReturnCases#crashes: Process crashed.',
  ]);
  assert.ok(lines.includes('    \tat org.example.shell.ReturnCases.returnsToTheSong(ReturnCases.kt:88)'));
});

test('a run that wrote no results, or whose tests all passed, says so instead of nothing', (t) => {
  assert.deepEqual(report(path.join(os.tmpdir(), 'android-failed-tests-absent'), 'repetition 1 of 3'), [
    '::error::repetition 1 of 3: no test results were written: the run ended before any test reported',
  ]);
  const passed = folder(t, { 'TEST-passed.xml': '<testsuite><testcase name="a" classname="b" /></testsuite>' });
  assert.deepEqual(report(passed), [
    "::error::no test in 1 result file(s) failed: the failure is outside the tests (see the step's output)",
  ]);
});
