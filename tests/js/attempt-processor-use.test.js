'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const { processorUse, readProcessorTotals, reportProcessorUse } = require('../../scripts/ci/attempt-processor-use.cjs');

const HOSTED = { env: { GITHUB_ACTIONS: 'true', PLAYWRIGHT_PYTHON: 'py' }, platform: 'win32' };

test('programs are read on a GitHub runner only, and a failed reading fails nothing', () => {
  const never = () => assert.fail('somebody\'s own programs are not read');
  assert.equal(readProcessorTotals({ env: {}, platform: 'win32', run: never }), null);
  assert.equal(readProcessorTotals({ ...HOSTED, platform: 'linux', run: never }), null);
  assert.equal(readProcessorTotals({ ...HOSTED, run: () => ({ stdout: '', error: new Error('no python') }) }), null);
  assert.deepEqual(readProcessorTotals({ ...HOSTED, run: (command) => ({ stdout: `{"4 ${command}": 7}` }) }).totals, { '4 py': 7 });
});

test('the use between two readings: by program, the largest first, the rest of the busy time apart', () => {
  const use = processorUse(
    { at: 1000, totals: { 0: 500, '4 System': 100, '8 scan.exe': 50, '9 ended.exe': 10 } },
    { at: 2000, totals: { 0: 1500, '4 System': 200, '8 scan.exe': 650, '12 scan.exe': 40, '13 late.exe': 900 } }, 4,
  );
  // 12 and 13 started in between: like the ended one, their time is not told apart.
  assert.deepEqual(use, { wallMs: 1000, processors: 4, busyMs: 3000, elsewhereMs: 2300, programs: [['scan.exe', 600], ['System', 100]] });
  assert.equal(processorUse(null, null), null);
});

test('only a red attempt or one with a time over its target leaves a record', (t) => {
  const artifactDir = fs.mkdtempSync(path.join(os.tmpdir(), 'processor-use-'));
  t.after(() => fs.rmSync(artifactDir, { recursive: true, force: true }));
  const use = { wallMs: 1000, processors: 4, busyMs: 3000, elsewhereMs: 2300, programs: [['scan.exe', 600]] };
  const lines = [];
  const report = (status, actual) => reportProcessorUse(use, {
    status, results: [{ units: 'ms', actual, targetMaximum: 100, passed: true }, { units: 'bytes', actual: 900, targetMaximum: 1, passed: true }],
    artifactDir, attemptNumber: 1, log: (line) => lines.push(line),
  });
  report(0, 100);
  assert.deepEqual([lines, fs.readdirSync(artifactDir)], [[], []]);
  report(0, 101);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(artifactDir, 'processor-use.json'), 'utf8')), use);
  assert.match(lines[0], /^\[processor-use\] attempt 1: scan\.exe 600 ms; .* 2300 ms; 4 processors for 1000 ms$/u);
  report(1, 50);
  assert.equal(lines.length, 2);
});

test('the runner reads the programs right before the attempt starts and right after it ended', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', '..', 'scripts', 'run-performance-playwright.cjs'), 'utf8');
  const before = source.indexOf('const processorsBefore = readProcessorTotals();');
  const attempt = source.indexOf('childProcess.spawnSync(process.execPath, [progressTeePath', before);
  assert.ok(before > 0 && attempt > before);
  assert.ok(source.indexOf('processorsBefore && readProcessorTotals()', attempt) > attempt);
});

test('the reading itself lists this process with its time', { skip: process.platform !== 'win32' }, () => {
  const { totals } = readProcessorTotals({ env: { ...process.env, GITHUB_ACTIONS: 'true' } });
  assert.ok(totals['0'] > 0);
  assert.ok(Object.keys(totals).some((id) => id.startsWith(`${process.pid} `) && totals[id] > 0));
});
