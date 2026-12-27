const assert = require('node:assert/strict');
const test = require('node:test');
const { pathToFileURL } = require('node:url');
const path = require('node:path');

const helper = import(pathToFileURL(path.join(__dirname, '..', 'e2e', 'helpers', 'libraryForNextCase.js')).href);

function recorder() {
  const calls = [];
  const step = (name) => async () => { calls.push(name); };
  return {
    calls,
    managedAppLifecycle: { restart: step('restart') },
    galleryActions: { goto: step('goto'), waitForGalleryReady: step('ready') },
    appBarActions: { triggerFullRescanAndWait: step('rescan'), waitForScanAndCoverRefreshIdle: step('idle') },
  };
}

test('a case with others after it restarts and rescans for them', async () => {
  const { restartForNextCase, rescanForNextCase } = await helper;
  for (const environment of [{}, { ALBUM_HAVEN_E2E_LAST_CASE: '' }, { ALBUM_HAVEN_E2E_LAST_CASE: '0' }]) {
    const { calls, managedAppLifecycle, ...actions } = recorder();
    await restartForNextCase(managedAppLifecycle, environment);
    await rescanForNextCase(actions, environment);
    assert.deepEqual(calls, ['restart', 'goto', 'ready', 'rescan', 'idle']);
  }
});

test('the last case on its library does neither', async () => {
  const { restartForNextCase, rescanForNextCase } = await helper;
  const { calls, managedAppLifecycle, ...actions } = recorder();
  await restartForNextCase(managedAppLifecycle, { ALBUM_HAVEN_E2E_LAST_CASE: '1' });
  await rescanForNextCase(actions, { ALBUM_HAVEN_E2E_LAST_CASE: '1' });
  assert.deepEqual(calls, []);
});
