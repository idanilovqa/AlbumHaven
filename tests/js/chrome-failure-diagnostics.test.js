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
// With `stack` it also lists two threads, the second of them the crashed one: the stack's words start at stackStart
// and its live part at stackPointer.
function syntheticMinidump({ code, address, base, size, name, stack, stackStart, stackPointer }) {
  const nameBytes = Buffer.from(name, 'utf16le');
  const header = 32;
  const directory = header;
  const exception = directory + (stack ? 3 : 2) * 12;
  const exceptionBytes = 168;
  const modules = exception + exceptionBytes;
  const moduleName = modules + 4 + 108;
  const threads = moduleName + 4 + nameBytes.length;
  const context = threads + 4 + 2 * 48;
  const stackWords = context + 0x4d0;
  const bytes = Buffer.alloc(stack ? stackWords + stack.length * 8 : threads);
  bytes.writeUInt32LE(0x504d444d, 0);
  bytes.writeUInt32LE(stack ? 3 : 2, 8);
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
  if (stack) {
    bytes.writeUInt32LE(3, directory + 24);
    bytes.writeUInt32LE(4 + 2 * 48, directory + 28);
    bytes.writeUInt32LE(threads, directory + 32);
    bytes.writeUInt32LE(2, threads);
    bytes.writeUInt32LE(11, threads + 4);
    const crashed = threads + 4 + 48;
    bytes.writeUInt32LE(22, crashed);
    bytes.writeBigUInt64LE(stackStart, crashed + 24);
    bytes.writeUInt32LE(stack.length * 8, crashed + 32);
    bytes.writeUInt32LE(stackWords, crashed + 36);
    bytes.writeUInt32LE(22, exception);
    bytes.writeUInt32LE(0x4d0, exception + 160);
    bytes.writeUInt32LE(context, exception + 164);
    bytes.writeBigUInt64LE(stackPointer, context + 0x98);
    stack.forEach((word, index) => bytes.writeBigUInt64LE(word, stackWords + index * 8));
  }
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

test('a crash dump names the crashing thread\'s frames by module and offset, and nothing else its stack holds', () => {
  const { summarizeMinidump } = require('../e2e/helpers/minidumpSummary.cjs');
  const secret = Buffer.from('PASSWORD').readBigUInt64LE();
  const base = 0x7ffa10000000n;
  const dump = {
    code: 0xC0000005, address: base + 0x10f61n, base, size: 0x4000000,
    name: 'D:\\private folder\\ntdll.dll',
    stackStart: 0x5000n, stackPointer: 0x5008n,
    // Below the live stack, a return address, memory that is no address, one past the module, a second return address.
    stack: [base + 0x99n, base + 0x1234n, secret, base + 0x4000000n, 0n, base + 0xabcden],
  };
  const summary = summarizeMinidump(syntheticMinidump(dump));
  assert.deepEqual(summary.stack, ['ntdll.dll+0x1234', 'ntdll.dll+0xabcde']);
  assert.equal(summary.offset, '0x10f61');
  assert.deepEqual(Object.keys(summary).sort(), ['exception', 'module', 'moduleVersion', 'offset', 'stack']);
  assert.doesNotMatch(JSON.stringify(summary), new RegExp(`private|PASSWORD|${secret}|${secret.toString(16)}`, 'u'));

  // One line of a job log: a deep stack is cut, innermost frames kept.
  const deep = summarizeMinidump(syntheticMinidump({
    ...dump, stackPointer: 0x5000n, stack: Array.from({ length: 200 }, (_, index) => base + BigInt(index)),
  }));
  assert.equal(deep.stack.length, 64);
  assert.equal(deep.stack[0], 'ntdll.dll+0x0');
});

test('an error is named by its code or class in the evidence, never by a message that can hold a path', async (t) => {
  const { summarizeAndRemoveDumps } = require('../e2e/helpers/minidumpSummary.cjs');
  const { chromeFailureDiagnosticsFixtures, crashDumpLaunchOptions, removeCrashDumps } = await import('../e2e/helpers/chromeFailureDiagnostics.js');
  const folder = crashDumpLaunchOptions().env.BREAKPAD_DUMP_LOCATION;
  t.after(removeCrashDumps);
  const evidence = async () => {
    const bodies = [];
    await chromeFailureDiagnosticsFixtures.chromeFailureDiagnostics({}, async () => {}, {
      status: 'failed', expectedStatus: 'passed', attach: async (name, { body }) => bodies.push(String(body)),
    });
    return bodies.join('\n');
  };

  // The one function every Chrome helper names an error with, the shared browser's close included.
  const { errorLabel } = require('../e2e/helpers/errorLabel.cjs');
  assert.equal(errorLabel(Object.assign(new Error('C:\\private'), { code: 'EBUSY' })), 'EBUSY');
  assert.equal(errorLabel(Object.assign(new Error('Command failed: C:\\private'), { code: 1 })), 'exit 1');
  assert.equal(errorLabel(Object.assign(new Error('Command failed: C:\\private'), { code: null, killed: true })), 'ETIMEDOUT');
  assert.equal(errorLabel(new TypeError('C:\\private')), 'TypeError');
  const warnings = [];
  let finish;
  const { closeOwnedChrome } = require('../e2e/helpers/ownedChromeLaunch.cjs');
  await closeOwnedChrome({ close: () => new Promise((resolve) => { finish = resolve; }) },
    Promise.resolve({ error: new Error('cannot start C:\\private\\powershell.exe') }),
    { graceMs: 5, warnFn: (line) => { warnings.push(line); finish(); } });
  assert.deepEqual(warnings, ['[owned-chrome-close] {"graceMs":5,"found":null,"released":[],"error":"Error"}']);

  // Codeless errors whose message names the file.
  const read = t.mock.method(fs, 'readFileSync', (file) => { throw new RangeError(`cannot read ${file}`); });
  fs.writeFileSync(path.join(folder, 'crash.dmp'), 'any');
  assert.deepEqual(summarizeAndRemoveDumps(folder), [{ error: 'unreadable: RangeError' }]);
  const unreadable = await evidence();
  assert.match(unreadable, /\nunreadable: RangeError\n/u);
  assert.equal(unreadable.includes(os.tmpdir()), false, unreadable);
  read.mock.restore();

  // A folder that cannot be listed fails neither the test's report nor names itself in it.
  t.mock.method(fs, 'readdirSync', (directory) => { throw new Error(`cannot list ${directory}`); });
  const unlisted = await evidence();
  assert.match(unlisted, /\nunavailable: Error$/u);
  assert.equal(unlisted.includes(os.tmpdir()), false, unlisted);
  t.mock.restoreAll();
});

test('the component and phone suites launch Chrome with the crash dump options of the functional suite', async () => {
  const { chromeLoggingLaunchOptions, crashDumpLaunchOptions, removeCrashDumps } = await import('../e2e/helpers/chromeFailureDiagnostics.js');
  const own = crashDumpLaunchOptions({ args: ['--kept'], ignoreDefaultArgs: ['--mute-audio'] });
  const folder = own.env.BREAKPAD_DUMP_LOCATION;
  assert.deepEqual(own.args, ['--kept']);
  assert.deepEqual(own.ignoreDefaultArgs, ['--mute-audio', '--disable-breakpad']);
  assert.equal(path.dirname(folder), os.tmpdir(), 'no dump is written where CI uploads files');
  assert.equal(fs.existsSync(folder), true);

  let functional;
  await chromeLoggingLaunchOptions[0]({ launchOptions: {} }, async (options) => { functional = options; });
  assert.equal(functional.env.BREAKPAD_DUMP_LOCATION, folder);
  assert.deepEqual(functional.ignoreDefaultArgs, ['--disable-breakpad']);
  assert.equal(fs.existsSync(folder), false, 'the folder goes with the worker');

  const base = fs.readFileSync(path.join(__dirname, '../e2e/helpers/ownedBrowserTest.cjs'), 'utf8');
  assert.match(base, /launchOwnedChrome\(playwright\[browserName\], crashDumpLaunchOptions\(launchOptions\)\)/u);
  removeCrashDumps();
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
  assert.match(attached[0][1], /\n--- crash dumps \(summary only; each dump is deleted\) ---\nnone written$/u);

  // Lost between two tests: the next one says so.
  await watchForLostBrowser(Object.assign(new EventEmitter(), { isConnected: () => false })).attachIfLost(testInfo);
  assert.match(attached[1][1], /^Chrome went away: before the test/u);
});
