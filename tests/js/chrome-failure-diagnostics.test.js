'use strict';

const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { EventEmitter } = require('node:events');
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

test('a shared browser that goes away in a test is reported once, and one that stays is not', async () => {
  const { watchForLostBrowser } = await import('../e2e/helpers/chromeFailureDiagnostics.js');
  const attached = [];
  const testInfo = { attach: async (name, { body }) => attached.push([name, String(body)]) };
  const browser = Object.assign(new EventEmitter(), { isConnected: () => true });

  await watchForLostBrowser(browser).attachIfLost(testInfo);
  assert.deepEqual(attached, []);
  assert.equal(browser.listenerCount('disconnected'), 0, 'a passing test leaves no listener on the shared browser');

  const report = watchForLostBrowser(browser);
  browser.emit('disconnected');
  await report.attachIfLost(testInfo);
  assert.equal(attached.length, 1);
  assert.equal(attached[0][0], 'chrome-lost.txt');
  assert.match(attached[0][1], /^Chrome went away: \d{4}-.*\n--- browser processes ---\n/u);

  // Lost between two tests: the next one says so.
  await watchForLostBrowser(Object.assign(new EventEmitter(), { isConnected: () => false })).attachIfLost(testInfo);
  assert.match(attached[1][1], /^Chrome went away: before the test/u);
});
