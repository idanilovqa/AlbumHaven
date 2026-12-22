'use strict';

const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

test('a failed test names the exit code of the Chrome that went away, and no other process', async (t) => {
  const { browserProcessLog } = await import('../e2e/helpers/chromeFailureDiagnostics.js');
  // A real process under Chrome's name, ending after the page would have seen its browser go.
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-exit-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 }));
  const chrome = path.join(directory, process.platform === 'win32' ? 'chrome.exe' : 'chrome');
  fs.copyFileSync(process.execPath, chrome);
  fs.chmodSync(chrome, 0o755);
  spawn(process.execPath, ['-e', '']);
  const child = spawn(chrome, ['-e', 'setTimeout(() => process.exit(77), 200)']);
  await new Promise((resolve) => { child.once('spawn', resolve); });
  // An ordinary failure leaves its Chrome running and never waits for it.
  assert.match(await browserProcessLog({ browserGone: false }), new RegExp(`<launched> pid=${child.pid}$`, 'u'));
  const lines = (await browserProcessLog({ browserGone: true })).split('\n');
  assert.equal(lines.length, 2, lines.join('\n'));
  assert.match(lines[0], new RegExp(`<launched> pid=${child.pid}$`, 'u'));
  assert.match(lines[1], new RegExp(`<exited> pid=${child.pid} exitCode=77 signal=null$`, 'u'));
});
