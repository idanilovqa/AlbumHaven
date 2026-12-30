'use strict';

const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const { inBrowserProfileFolder, installBrowserProfileFolder, places } = require('../e2e/helpers/browserProfileFolder.cjs');
const { launchOwnedChrome } = require('../e2e/helpers/ownedChromeLaunch.cjs');

const root = path.join(__dirname, '..', '..');
const NAMES = ['TEMP', 'TMP', 'GITHUB_ACTIONS', 'RUNNER_TEMP'];

// A hosted Windows runner in a gate script: the temp folder and RUNNER_TEMP on the system drive, the checkout on the
// work drive. A folder stands for the work drive.
function hostedWindows(t, changes = {}) {
  const saved = Object.fromEntries(NAMES.map((name) => [name, process.env[name]]));
  const platform = Object.getOwnPropertyDescriptor(process, 'platform');
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'browser-profile-folder-'));
  const values = { TEMP: path.join(folder, 'system'), TMP: path.join(folder, 'system'), GITHUB_ACTIONS: 'true', RUNNER_TEMP: path.join(folder, 'system', 'gate'), ...changes };
  const { checkoutDrive } = places;
  t.after(() => {
    places.checkoutDrive = checkoutDrive;
    Object.defineProperty(process, 'platform', platform);
    for (const name of NAMES) if (saved[name] === undefined) delete process.env[name]; else process.env[name] = saved[name];
    fs.rmSync(folder, { recursive: true, force: true });
  });
  fs.mkdirSync(path.join(folder, 'system'));
  places.checkoutDrive = path.join(folder, 'work', path.sep);
  Object.defineProperty(process, 'platform', { ...platform, value: 'win32' });
  for (const [name, value] of Object.entries(values)) if (value === undefined) delete process.env[name]; else process.env[name] = value;
  const system = path.join(folder, 'system');
  return { system, work: path.join(folder, 'work', path.relative(path.parse(system).root, system)) };
}

const place = () => [process.env.TEMP, process.env.TMP];

// Makes its profile folder where Playwright does, and notes the environment its Chrome gets.
function fakeBrowserType(launches) {
  const start = async (options = {}) => {
    const profile = fs.mkdtempSync(path.join(process.env.TEMP, 'playwright_chromiumdev_profile-'));
    launches.push({ profile, temp: (options.env || process.env).TEMP, options });
    return { close: async () => {} };
  };
  return { launch: start, launchServer: start, launchPersistentContext: (_userDataDir, options) => start(options) };
}

test("on a hosted Windows runner every launch puts the browser's profile on the work drive, and nothing else moves", async (t) => {
  const { system, work } = hostedWindows(t);
  const launches = [];
  const browserType = fakeBrowserType(launches);
  installBrowserProfileFolder(browserType);
  installBrowserProfileFolder(browserType);
  await browserType.launch();
  await browserType.launchServer({ headless: true });
  await browserType.launchPersistentContext('given', { headless: true });
  await browserType.launch({ env: { TEMP: 'its own' } });
  assert.deepEqual(launches.map(({ profile }) => path.dirname(profile)), [work, work, work, work]);
  assert.deepEqual(launches.map(({ temp }) => temp), [system, system, system, 'its own'], "Chrome's own temp folder stays");
  assert.equal(launches[1].options.headless, true);
  assert.deepEqual(place(), [system, system]);
});

test('launches at the same time, and one that fails, leave the temp folder as it was', async (t) => {
  const { system, work } = hostedWindows(t);
  let endFirst;
  const first = inBrowserProfileFolder(() => new Promise((resolve) => { endFirst = resolve; }));
  const second = inBrowserProfileFolder(async () => { await null; throw new Error('no browser'); });
  await assert.rejects(second, /no browser/);
  assert.deepEqual(place(), [work, work], 'the first launch still runs');
  endFirst();
  await first;
  assert.deepEqual(place(), [system, system]);
  await assert.rejects(inBrowserProfileFolder(() => { throw new Error('at once'); }), /at once/);
  assert.deepEqual(place(), [system, system]);
});

test('anywhere else the profile stays where it is', async (t) => {
  await t.test('not on a hosted runner', async (part) => {
    const { system } = hostedWindows(part, { GITHUB_ACTIONS: undefined });
    assert.deepEqual(await inBrowserProfileFolder(async () => place()), [system, system]);
  });
  await t.test("the temp folder is on the checkout's drive already", async (part) => {
    const { system } = hostedWindows(part);
    places.checkoutDrive = path.parse(system).root.toLowerCase();
    assert.deepEqual(await inBrowserProfileFolder(async () => place()), [system, system]);
  });
  await t.test('Linux', async (part) => {
    const { system } = hostedWindows(part);
    Object.defineProperty(process, 'platform', { value: 'linux', configurable: true });
    assert.deepEqual(await inBrowserProfileFolder(async () => place()), [system, system]);
  });
});

test('the close helper finds the profile on the work drive', async (t) => {
  const { work } = hostedWindows(t);
  const launches = [];
  const lookups = [];
  const browserType = fakeBrowserType(launches);
  installBrowserProfileFolder(browserType);
  const owned = await launchOwnedChrome(browserType, {}, { findHandlersFn: async (profiles) => { lookups.push(profiles); return []; } });
  await owned.close();
  assert.equal(path.dirname(launches[0].profile), work);
  assert.deepEqual(lookups, [[launches[0].profile]]);
  assert.notEqual(launches[0].temp, work, "Chrome's own temp folder stays");
});

test('every Playwright config moves the profile of the browsers its tests start', () => {
  const configs = execFileSync('git', ['ls-files', '--', 'playwright.*'], { cwd: root, encoding: 'utf8' })
    .split('\n').filter((file) => /config\.c?js$/u.test(file));
  assert.ok(configs.length >= 16, `found ${configs.length} configs`);
  const script = (config) => `process.argv = [process.execPath, 'playwright-cli', '--list'];
    require('./${config}');
    const { chromium } = require('@playwright/test');
    const { isInstalled } = require('./tests/e2e/helpers/browserProfileFolder.cjs');
    process.stdout.write('\\n' + isInstalled(chromium));`;
  for (const config of configs) {
    const result = spawnSync(process.execPath, ['-e', script(config)], {
      cwd: root, encoding: 'utf8', windowsHide: true, env: { ...process.env, ALBUM_HAVEN_PLAYWRIGHT_INVENTORY_DISCOVERY: '1' },
    });
    assert.equal(result.status, 0, `${config}: ${result.stderr}`);
    assert.equal(result.stdout.trim().split('\n').at(-1), 'true', config);
  }
});
