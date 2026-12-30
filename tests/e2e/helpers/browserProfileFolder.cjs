'use strict';

// Where a browser that a test starts keeps its temporary profile. On a hosted Windows runner the temp folder lies on
// the system drive. There the first page of a fresh browser came 0.4 to 0.7 s late in 3 of 60 starts, nearly all of it
// before Chrome connected, and in none of 60 with the profile on the drive of the checkout. Every config loads this
// file, so every browser that a test starts there does so the same way; anywhere else the profile stays in the temp
// folder.
// The drive is read from the checkout itself: the gate scripts give RUNNER_TEMP a folder of their own, which can lie
// on the system drive again.
//
// Playwright has no option for the place: it makes the folder under os.tmpdir() while it launches, together with its
// folder for unfinished traces and downloads. So the temp folder is another one for the length of a launch, and the
// browser itself still gets the usual one. Whatever else this process starts during a launch would get the other one.
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const INSTALLED = Symbol.for('album-haven.browser-profile-folder');
const NAMES = ['TEMP', 'TMP'];
const places = { checkoutDrive: path.parse(__dirname).root };
let launching = 0;
let usual = {};

// The temp folder's own path on the checkout's drive, so test runs side by side keep folders of their own. Empty where
// nothing moves.
function workDriveFolder() {
  if (process.platform !== 'win32' || process.env.GITHUB_ACTIONS !== 'true') return '';
  const temp = path.resolve(os.tmpdir());
  const { root } = path.parse(temp);
  if (root.toLowerCase() === places.checkoutDrive.toLowerCase()) return '';
  return path.join(places.checkoutDrive, path.relative(root, temp));
}

function setTempFolder(values) {
  for (const name of NAMES) {
    if (values[name] === undefined) delete process.env[name];
    else process.env[name] = values[name];
  }
}

// Launches can overlap: the first one changes the folder and the last one puts it back.
async function inBrowserProfileFolder(launch) {
  const folder = launching === 0 ? workDriveFolder() : process.env.TEMP;
  if (!folder) return launch();
  if (launching === 0) {
    fs.mkdirSync(folder, { recursive: true });
    usual = Object.fromEntries(NAMES.map((name) => [name, process.env[name]]));
    setTempFolder({ TEMP: folder, TMP: folder });
  }
  launching += 1;
  try {
    return await launch();
  } finally {
    launching -= 1;
    if (launching === 0) setTempFolder(usual);
  }
}

function launchOptionsWithUsualTemp(options = {}) {
  return options.env || launching === 0 ? options : { ...options, env: { ...process.env, ...usual } };
}

const isInstalled = (browserType) => browserType[INSTALLED] === true;

function installBrowserProfileFolder(browserType = require('@playwright/test').chromium) {
  if (isInstalled(browserType)) return;
  // The options are the last argument of each.
  for (const [method, optionsAt] of [['launch', 0], ['launchServer', 0], ['launchPersistentContext', 1]]) {
    const original = browserType[method].bind(browserType);
    browserType[method] = (...args) => inBrowserProfileFolder(() => {
      const given = [...args];
      given[optionsAt] = launchOptionsWithUsualTemp(given[optionsAt]);
      return original(...given);
    });
  }
  browserType[INSTALLED] = true;
}

module.exports = { inBrowserProfileFolder, installBrowserProfileFolder, isInstalled, places };
