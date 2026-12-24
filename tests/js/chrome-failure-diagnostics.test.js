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

// A minidump with an exception stream and one module: what Chrome's crash handler writes, in its smallest form.
function syntheticMinidump({ code, address, base, size, name }) {
  const nameBytes = Buffer.from(name, 'utf16le');
  const header = 32;
  const directory = header;
  const exception = directory + 2 * 12;
  const exceptionBytes = 168;
  const modules = exception + exceptionBytes;
  const moduleName = modules + 4 + 108;
  const bytes = Buffer.alloc(moduleName + 4 + nameBytes.length);
  bytes.writeUInt32LE(0x504d444d, 0);
  bytes.writeUInt32LE(2, 8);
  bytes.writeUInt32LE(directory, 12);
  bytes.writeUInt32LE(6, directory);
  bytes.writeUInt32LE(exceptionBytes, directory + 4);
  bytes.writeUInt32LE(exception, directory + 8);
  bytes.writeUInt32LE(4, directory + 12);
  bytes.writeUInt32LE(4 + 108, directory + 16);
  bytes.writeUInt32LE(modules, directory + 20);
  bytes.writeUInt32LE(code, exception + 8);
  bytes.writeBigUInt64LE(address, exception + 24);
  bytes.writeUInt32LE(1, modules);
  bytes.writeBigUInt64LE(base, modules + 4);
  bytes.writeUInt32LE(size, modules + 12);
  bytes.writeUInt32LE(moduleName, modules + 24);
  bytes.writeUInt32LE((151 << 16) | 0, modules + 36);
  bytes.writeUInt32LE((7922 << 16) | 138, modules + 40);
  bytes.writeUInt32LE(nameBytes.length, moduleName);
  nameBytes.copy(bytes, moduleName + 4);
  return bytes;
}

test('a crash dump is reduced to its exception, module and offset, and the dump itself is deleted', (t) => {
  const { summarizeAndRemoveDumps, summarizeMinidump } = require('../e2e/helpers/minidumpSummary.cjs');
  const dump = syntheticMinidump({
    code: 0xC0000005, address: 0x7ffa12345678n, base: 0x7ffa10000000n, size: 0x4000000,
    name: 'C:\\hostedtoolcache\\windows\\setup-chrome\\chrome\\151.0.7922.138\\x64\\chrome.dll',
  });
  assert.deepEqual(summarizeMinidump(dump), {
    exception: '0xC0000005', module: 'chrome.dll', moduleVersion: '151.0.7922.138', offset: '0x2345678',
  });
  assert.deepEqual(summarizeMinidump(Buffer.from('not a dump at all, just some bytes')), { error: 'not a minidump' });

  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'chrome-dumps-'));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  fs.mkdirSync(path.join(directory, 'reports'));
  fs.writeFileSync(path.join(directory, 'reports', 'crash.dmp'), dump);
  fs.writeFileSync(path.join(directory, 'settings.dat'), 'crashpad settings');
  assert.deepEqual(summarizeAndRemoveDumps(directory).map((summary) => summary.offset), ['0x2345678']);
  assert.equal(fs.existsSync(path.join(directory, 'reports', 'crash.dmp')), false);
  assert.deepEqual(summarizeAndRemoveDumps(path.join(directory, 'missing')), []);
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
