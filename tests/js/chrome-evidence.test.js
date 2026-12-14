const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const {
  chromeEvidenceArgs,
  chromeEvidenceDir,
  extractBrowserProcess,
  isBrowserClosedFailure,
  listCrashDumps,
  markerLine,
  readLogTail,
  removeEvidenceDir,
  tailLines,
} = require('../e2e/helpers/chromeEvidence.cjs');

const CLOSED = { message: 'page.screenshot: Target page, context or browser has been closed\n<launched> pid=6756\n<process did exit: exitCode=3221225477, signal=null>' };

test('a closed browser, context or page is recognised from the error text or the disconnected event', () => {
  assert.equal(isBrowserClosedFailure([CLOSED]), true);
  assert.equal(isBrowserClosedFailure([{ stack: 'Error: browserContext.newPage: Target closed' }]), true);
  assert.equal(isBrowserClosedFailure([{ message: 'Page crashed' }]), true);
  assert.equal(isBrowserClosedFailure([{ message: 'expect(locator).toBeVisible failed' }]), false);
  assert.equal(isBrowserClosedFailure([], false), false);
  assert.equal(isBrowserClosedFailure([{ message: 'timeout' }], true), true);
  assert.equal(isBrowserClosedFailure(undefined), false);
});

test('the browser pid and exit record are read from Playwright error text', () => {
  assert.deepEqual(extractBrowserProcess([CLOSED]), { pid: 6756, exit: 'exitCode=3221225477, signal=null' });
  assert.deepEqual(extractBrowserProcess([{ message: 'nothing here' }]), { pid: null, exit: null });
  assert.deepEqual(extractBrowserProcess(undefined), { pid: null, exit: null });
});

test('the log tail keeps the last lines and reports an unreadable log instead of throwing', () => {
  assert.equal(tailLines('a\nb\r\nc\nd', 2), 'c\nd');
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-evidence-test-'));
  try {
    const log = path.join(dir, 'chrome.log');
    fs.writeFileSync(log, Array.from({ length: 300 }, (_, index) => `line ${index}`).join('\n'));
    assert.equal(readLogTail(log, 3), 'line 297\nline 298\nline 299');
    assert.match(readLogTail(path.join(dir, 'missing.log')), /^unreadable: /);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('launch arguments log into the worker folder and the folder is per process', () => {
  const dir = chromeEvidenceDir(77, path.join(os.tmpdir(), 'x'));
  assert.equal(path.basename(dir), 'album-haven-chrome-evidence-77');
  const args = chromeEvidenceArgs(dir);
  assert.ok(args.includes('--enable-logging'));
  assert.ok(args.includes(`--log-file=${path.join(dir, 'chrome.log')}`));
  assert.ok(args.includes(`--crash-dumps-dir=${path.join(dir, 'crash-dumps')}`));
});

test('crash dumps are listed newest first, bounded, and only those written since the test began', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-evidence-test-'));
  try {
    const nested = path.join(dir, 'reports');
    fs.mkdirSync(nested);
    const write = (file, bytes, mtimeSeconds) => {
      fs.writeFileSync(file, Buffer.alloc(bytes));
      fs.utimesSync(file, mtimeSeconds, mtimeSeconds);
    };
    write(path.join(dir, 'old.dmp'), 1, 1000);
    write(path.join(nested, 'a.dmp'), 10, 5000);
    write(path.join(nested, 'b.dmp'), 6 * 1024 * 1024, 6000);
    write(path.join(dir, 'c.dmp'), 10, 7000);
    write(path.join(dir, 'd.dmp'), 10, 8000);
    const dumps = listCrashDumps(dir, 2000 * 1000);
    assert.deepEqual(dumps.map((dump) => path.basename(dump.path)), ['d.dmp', 'c.dmp', 'b.dmp']);
    assert.deepEqual(dumps.map((dump) => dump.attachable), [true, true, false]);
    assert.deepEqual(listCrashDumps(path.join(dir, 'nope'), 0), []);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('the marker line is one greppable line', () => {
  const line = markerLine({ test: 'a > b', browserExit: 'exitCode=1, signal=null' });
  assert.match(line, /^\[chrome-crash-evidence\] \{/);
  assert.equal(line.includes('\n'), false);
});

test('removing the evidence folder reports a locked file instead of throwing', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-evidence-test-'));
  fs.writeFileSync(path.join(dir, 'chrome.log'), 'x');
  const warnings = [];
  assert.equal(removeEvidenceDir(dir, (line) => warnings.push(line)), true);
  assert.equal(fs.existsSync(dir), false);
  assert.deepEqual(warnings, []);
  const originalRm = fs.rmSync;
  fs.rmSync = () => { throw Object.assign(new Error('busy'), { code: 'EBUSY' }); };
  try {
    assert.equal(removeEvidenceDir(dir, (line) => warnings.push(line)), false);
  } finally {
    fs.rmSync = originalRm;
  }
  assert.match(warnings[0], /EBUSY/);
});
