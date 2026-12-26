const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const { spawn } = require('node:child_process');
const path = require('node:path');

const { closeOwnedChrome, launchOwnedChrome } = require('../e2e/helpers/ownedChromeLaunch.cjs');

const HANDLER = { pid: 41, type: 'crashpad-handler', started: '1', parentPid: 40, parentStarted: '0' };

function fakeBrowser(closeAfter) {
  const browser = { closeCalls: 0 };
  browser.close = () => {
    browser.closeCalls += 1;
    return closeAfter;
  };
  return browser;
}

function pendingClose() {
  let finish;
  const closing = new Promise((resolve) => { finish = resolve; });
  return { closing, finish };
}

const tick = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// A process that was killed closes its pipes before it is gone: until its parent, or init for an orphan, collects
// it, Linux still answers for its id (state Z). It has ended either way.
function hasEnded(pid) {
  try {
    process.kill(pid, 0);
    if (process.platform !== 'linux') return false;
    const stat = fs.readFileSync(`/proc/${pid}/stat`, 'utf8');
    return stat.slice(stat.lastIndexOf(')') + 2).startsWith('Z');
  } catch (error) {
    if (error.code === 'ESRCH' || error.code === 'ENOENT') return true;
    throw error;
  }
}

async function waitForEnd(pid, limitMs = 5000) {
  const deadline = Date.now() + limitMs;
  while (!hasEnded(pid)) {
    if (Date.now() >= deadline) throw new Error(`process ${pid} is still running after ${limitMs} ms`);
    await tick(10);
  }
}

test('a close that finishes within the grace period releases and reports nothing', async () => {
  const warnings = [];
  await closeOwnedChrome(fakeBrowser(Promise.resolve()), Promise.resolve({ found: [HANDLER] }), {
    graceMs: 1000, releaseFn: () => assert.fail('nothing to release'), warnFn: (line) => warnings.push(line),
  });
  assert.deepEqual(warnings, []);
});

test('a slow close releases its own launch handlers, reports it, then still waits for close', async () => {
  const { closing, finish } = pendingClose();
  const browser = fakeBrowser(closing);
  const released = [];
  const warnings = [];
  let settled = false;
  const result = closeOwnedChrome(browser, Promise.resolve({ found: [HANDLER] }), {
    graceMs: 5,
    releaseFn: async (handlers) => { released.push(...handlers); return { browserAlive: false, stopped: HANDLER.pid }; },
    warnFn: (line) => warnings.push(line),
  }).then(() => { settled = true; });
  await tick(30);
  assert.deepEqual(released[0], HANDLER);
  assert.deepEqual(warnings.slice(0, 1), ['[owned-chrome-close] {"graceMs":5,"found":1,"browserAlive":false,"released":["crashpad-handler 41 (parent 40)"]}']);
  assert.equal(settled, false, 'close is still awaited after the release');
  finish();
  await result;
  assert.equal(browser.closeCalls, 1);
});

test('a release that times out is reported and does not fail the close', async () => {
  const { closing, finish } = pendingClose();
  const warnings = [];
  const result = closeOwnedChrome(fakeBrowser(closing), Promise.resolve({ found: [HANDLER] }), {
    graceMs: 200,
    releaseFn: async () => {
      throw Object.assign(new Error('spawn powershell.exe ETIMEDOUT'), { code: 'ETIMEDOUT' });
    },
    warnFn: (line) => warnings.push(line),
  });
  await tick(300);
  finish('closed');
  assert.equal(await result, 'closed');
  assert.equal(warnings.length, 1);
  assert.deepEqual(JSON.parse(warnings[0].replace('[owned-chrome-close] ', '')).error,
    'ETIMEDOUT');
});

test('a failed handler lookup skips the release, is reported, and does not fail the close', async () => {
  const { closing, finish } = pendingClose();
  const warnings = [];
  // The shape execFile gives a query it killed at its timeout.
  const lookupError = Object.assign(new Error('Command failed: powershell.exe -Command $markers\n$records'), {
    code: null, killed: true, signal: 'SIGTERM',
  });
  const result = closeOwnedChrome(fakeBrowser(closing), Promise.resolve({ error: lookupError }), {
    graceMs: 200, releaseFn: () => assert.fail('nothing was found'), warnFn: (line) => warnings.push(line),
  });
  await tick(300);
  finish();
  await result;
  assert.deepEqual(JSON.parse(warnings[0].replace('[owned-chrome-close] ', '')), {
    graceMs: 200,
    found: null,
    released: [],
    error: 'ETIMEDOUT',
  });
});

test('a slow close with no handler found releases nothing', async () => {
  const { closing, finish } = pendingClose();
  const warnings = [];
  const result = closeOwnedChrome(fakeBrowser(closing), Promise.resolve({ found: [] }), {
    graceMs: 200, releaseFn: () => assert.fail('nothing was found'), warnFn: (line) => warnings.push(line),
  });
  await tick(300);
  finish();
  await result;
  assert.deepEqual(warnings, ['[owned-chrome-close] {"graceMs":200,"found":0,"released":[]}']);
});

test('a close that fails is reported, not swallowed', async () => {
  await assert.rejects(
    closeOwnedChrome(fakeBrowser(Promise.reject(new Error('closed twice'))), Promise.resolve({ found: [] }), {
      graceMs: 1000, releaseFn: () => assert.fail('nothing to release'),
    }),
    /closed twice/,
  );
});

test('launch looks up handlers only on Windows for the profile folders its own launch created', async (t) => {
  const tmpdir = fs.mkdtempSync(path.join(os.tmpdir(), 'owned-chrome-launch-'));
  t.after(() => fs.rmSync(tmpdir, { recursive: true, force: true }));
  fs.mkdirSync(path.join(tmpdir, 'playwright_chromiumdev_profile-older'));
  const originalTmpdir = os.tmpdir;
  os.tmpdir = () => tmpdir;
  t.after(() => { os.tmpdir = originalTmpdir; });
  const mine = path.join(tmpdir, 'playwright_chromiumdev_profile-mine');
  for (const [platform, expectedLookups] of [['win32', [[mine]]], ['linux', []]]) {
    fs.rmSync(mine, { recursive: true, force: true });
    const browser = fakeBrowser(Promise.resolve());
    const lookups = [];
    const browserType = {
      async launch(options) {
        assert.deepEqual(options, { headless: true });
        fs.mkdirSync(mine);
        fs.mkdirSync(path.join(tmpdir, `playwright-artifacts-${platform}`));
        return browser;
      },
    };
    const owned = await launchOwnedChrome(browserType, { headless: true }, {
      platform, findHandlersFn: async (profiles) => { lookups.push(profiles); return []; },
    });
    assert.equal(owned.browser, browser);
    assert.deepEqual(lookups, expectedLookups);
    await owned.close();
    assert.equal(browser.closeCalls, 1);
  }
});

test('a slow close looks again when its first round could not end the survivor', async () => {
  const { closing, finish } = pendingClose();
  const warnings = [];
  const asked = [];
  let browserAlive = true;
  await closeOwnedChrome(fakeBrowser(closing), Promise.resolve({ found: [HANDLER] }), {
    graceMs: 5,
    lookUp: async (browserPids) => { asked.push(browserPids); browserAlive = false; return { found: [HANDLER] }; },
    releaseFn: async () => {
      if (browserAlive) return { browserAlive: true, stopped: [] };
      finish();
      return { browserAlive: false, stopped: [HANDLER.pid] };
    },
    warnFn: (line) => warnings.push(JSON.parse(line.replace('[owned-chrome-close] ', ''))),
  });
  assert.deepEqual(asked[0], [HANDLER.parentPid]);
  assert.deepEqual(warnings.map(({ browserAlive: alive, released }) => [alive, released]), [
    [true, []], [false, ['crashpad-handler 41 (parent 40)']],
  ]);
});

test('a close that never finishes fails at its limit and names what is still running', async () => {
  await assert.rejects(
    closeOwnedChrome(fakeBrowser(new Promise(() => {})), Promise.resolve({ found: [HANDLER] }), {
      graceMs: 5, limitMs: 30, releaseFn: async () => ({ browserAlive: true, stopped: [] }), warnFn() {},
    }),
    /did not close within 30 ms; still running: crashpad-handler 41 \(parent 40\)/,
  );
});

test('a close that never finishes says what it waits for in the browser process', async () => {
  const child = (fields) => ({ pid: 40, exitCode: null, signalCode: null, stdio: [null, { closed: true }, { closed: false }], ...fields });
  for (const [browserProcess, expected] of [
    [child(), 'browser 40 has not exited'],
    [child({ exitCode: 0 }), 'browser 40 exited with 0, pipes still open: 2'],
    [child({ signalCode: 'SIGKILL', stdio: [null, { closed: true }] }), 'browser 40 exited with SIGKILL, its pipes are closed, its profile folder is being removed'],
    [undefined, 'the browser process is not known'],
  ]) {
    await assert.rejects(
      closeOwnedChrome(fakeBrowser(new Promise(() => {})), Promise.resolve({ found: [] }), {
        browserProcess, graceMs: 5, limitMs: 10, warnFn() {},
      }),
      (error) => error.message === `Chrome did not close within 10 ms; still running: nothing found; ${expected}`,
    );
  }
});

// The real fault, with real processes: the browser exits, its crash reporter keeps the browser's output pipes
// open, and the close waits for those pipes. On Windows the real process queries find and end the survivor.
// Its command line names the profile as Chrome's does: in the dump folder's place, or, with the dumps moved
// (crashDumpLaunchOptions), only as the profile itself.
for (const [where, profileArgument] of [
  ['in its dump folder', (profile) => `--database=${path.join(profile, 'Crashpad')}`],
  ['as the profile only', (profile) => `--user-data-dir=${profile}`],
]) test(`a grandchild that keeps the pipes open, naming its profile ${where}, is named and ended within the limit`, async (t) => {
  const tmpdir = fs.mkdtempSync(path.join(os.tmpdir(), 'owned-chrome-pipes-'));
  t.after(() => fs.rmSync(tmpdir, { recursive: true, force: true }));
  const originalTmpdir = os.tmpdir;
  os.tmpdir = () => tmpdir;
  t.after(() => { os.tmpdir = originalTmpdir; });
  const profile = path.join(tmpdir, `playwright_chromiumdev_profile-${path.basename(tmpdir).slice(-6)}`);
  const survivor = ['-e', 'setTimeout(() => {}, 120000)', '--', '--type=crashpad-handler', profileArgument(profile)];
  // Starts the survivor on its own pipes, reports its id, and exits when told to close.
  const parent = `const child = require('node:child_process').spawn(process.execPath, ${JSON.stringify(survivor)}, { stdio: 'inherit', detached: true });
    console.log(child.pid); process.stdin.on('data', () => process.exit(0));`;
  let survivorPid;
  let browserPid;
  let exited = false;
  const browserType = {
    async launch() {
      fs.mkdirSync(profile);
      const child = spawn(process.execPath, ['-e', parent, '--', `--user-data-dir=${profile}`], { stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true });
      browserPid = child.pid;
      child.on('exit', () => { exited = true; });
      survivorPid = Number(await new Promise((resolve) => child.stdout.once('data', resolve)));
      return { close: () => new Promise((resolve) => { child.on('close', resolve); child.stdin.write('close'); }) };
    },
  };
  t.after(() => { try { process.kill(survivorPid); } catch (_gone) { /* the close ended it */ } });
  const processes = process.platform === 'win32' ? {} : {
    platform: 'win32',
    findHandlersFn: async () => [{ pid: survivorPid, type: 'crashpad-handler', parentPid: browserPid }],
    releaseFn: async (found) => {
      if (!exited) return { browserAlive: true, stopped: [] };
      for (const { pid } of found) process.kill(pid);
      return { browserAlive: false, stopped: found.map(({ pid }) => pid) };
    },
  };
  const lines = [];
  const owned = await launchOwnedChrome(browserType, {}, { graceMs: 500, warnFn: (line) => lines.push(line), ...processes });
  await owned.close();
  assert.equal(exited, true);
  assert.match(lines.join('\n'), new RegExp(`crashpad-handler ${survivorPid} \\(parent ${browserPid}\\)`));
  assert.match(lines.join('\n'), new RegExp(`browser ${browserPid} exited with 0, pipes still open: 1`));
  await waitForEnd(survivorPid);
});

test('the wait for a process to end fails at its limit while the process runs', async (t) => {
  const running = spawn(process.execPath, ['-e', 'setTimeout(() => {}, 120000)'], { stdio: 'ignore', windowsHide: true });
  t.after(() => running.kill());
  await new Promise((resolve) => { running.once('spawn', resolve); });
  await assert.rejects(waitForEnd(running.pid, 100), /is still running after 100 ms/);
  running.kill();
  await waitForEnd(running.pid);
});

test('every component and phone spec takes its browser from the shared base', () => {
  const root = path.join(__dirname, '..');
  const files = ['components', 'e2e/mobile-layout', 'e2e/mobile-feedback', 'e2e/fixtures', 'e2e/support']
    .flatMap((folder) => fs.readdirSync(path.join(root, folder), { recursive: true }).map((name) => path.join(root, folder, name)))
    .filter((file) => /\.(c|m)?js$/.test(file) && /components|mobile/i.test(path.relative(root, file)));
  const direct = files.filter((file) => /\btest\b[^;\n]*(from|require\()\s*['"]@playwright\/test['"]/.test(fs.readFileSync(file, 'utf8')))
    .map((file) => path.relative(root, file));
  assert.ok(files.length > 100);
  assert.deepEqual(direct, []);
});
