// FTC-GALLERY-STARTUP-009 (owner 2026-12-09: "Why is message unable to load library and reload button is
// still there on the load? How many times I have to ask you to remove them?"). During a normal load only
// the progress bar shows. A load while the server restarts is answered by the device copy, which may
// finish at once or say Offline or Server unavailable instead of the bar, and the page talks to the server
// again by itself once it is back. No frame ever shows "Unable to load the library" or a Reload button,
// and the gallery appears. The case stops and starts its own app process.
import { expect, test } from '../support/baseFixtures.js';
import { StartupProgress } from '../poms/startupProgress.js';
import { LIBRARY_PATH, primeCopy } from '../helpers/instantReturnHelpers.js';

// The device copy answers the page while the server is down, as on the owner's browser.
test.use({ serviceWorkers: 'allow' });

const BROKEN_MESSAGE = /Unable to load the library/i;
const APPROVED_OUTAGE_MESSAGE = /^(?:Server unavailable\.|You're offline\.)/;
// The server stays down this long after the load starts, then starts again.
const SERVER_DOWN_MS = 4000;
const RESTARTED_LOAD_TIMEOUT_MS = 180_000;

function expectOnlyTheBarOrAnOutage(samples) {
  expect(samples.at(-1), 'the loaded document showed the startup screen, then released it finished')
    .toMatchObject({ startupShown: true, overlayVisible: false, percent: 100 });
  const shown = samples.filter((sample) => sample.overlayVisible);
  expect(shown.filter((sample) => BROKEN_MESSAGE.test(sample.failureMessage)), 'no frame says the load broke').toEqual([]);
  expect(shown.filter((sample) => sample.reloadVisible), 'no frame offers Reload').toEqual([]);
  expect(
    shown.filter((sample) => sample.failureMessage && !APPROVED_OUTAGE_MESSAGE.test(sample.failureMessage)),
    'any message is the approved Offline or Server unavailable wording',
  ).toEqual([]);
  expect(shown.filter((sample) => sample.failureMessage && sample.barVisible), 'a message never shows beside the bar')
    .toEqual([]);
}

test('FTC-GALLERY-STARTUP-009 a normal load and a load across a server restart show only the bar, never Reload or a broken library', {
  tag: '@area:gallery-search',
}, async ({ page, galleryActions, managedAppLifecycle, stepLogger }, testInfo) => {
  test.setTimeout(6 * 60 * 1000);
  const startupProgress = new StartupProgress(page);

  await stepLogger.step('A normal load shows only the progress bar, then the gallery', async () => {
    const sampling = startupProgress.sampleUntilAppReleasesOverlay();
    await galleryActions.goto(LIBRARY_PATH);
    const samples = await sampling;
    await testInfo.attach('normal-load-frames.json', { body: JSON.stringify(samples, null, 1), contentType: 'application/json' });
    expect(samples.filter((sample) => sample.overlayVisible).length, 'the startup screen was sampled').toBeGreaterThan(0);
    expectOnlyTheBarOrAnOutage(samples);
    expect(samples.filter((sample) => sample.failureMessage), 'a normal load shows no message at all').toEqual([]);
    await galleryActions.waitForGalleryReady();
    await primeCopy(page, galleryActions);
  });

  await stepLogger.step('A load while the server is down, which then starts again, resumes by itself', async () => {
    // The device copy answers this load while the server is down and may finish it before the first
    // sample runs, so the earlier load's finished overlay must not count as this load's release.
    const earlierDocumentId = await startupProgress.currentDocumentId();
    await managedAppLifecycle.stop();
    let restarted = null;
    try {
      const sampling = startupProgress.sampleUntilAppReleasesOverlay({
        timeout: RESTARTED_LOAD_TIMEOUT_MS,
        earlierDocumentId,
      });
      await page.reload({ waitUntil: 'commit' });
      await page.waitForTimeout(SERVER_DOWN_MS);
      restarted = managedAppLifecycle.restart();
      const samples = await sampling;
      await testInfo.attach('server-restart-load-frames.json', { body: JSON.stringify(samples, null, 1), contentType: 'application/json' });
      expectOnlyTheBarOrAnOutage(samples);
    } finally {
      await (restarted || managedAppLifecycle.restart());
    }
    // The page resumes by itself: it talks to the restarted server again without a reload.
    const origin = new URL(page.url()).origin;
    await page.waitForResponse(
      (response) => response.url().startsWith(origin) && response.ok() && !response.fromServiceWorker(),
      { timeout: RESTARTED_LOAD_TIMEOUT_MS },
    );
    await galleryActions.waitForGalleryReady({ timeout: RESTARTED_LOAD_TIMEOUT_MS });
    await expect(page.getByRole('button', { name: 'Reload' })).toBeHidden();
    await expect(page.getByText(BROKEN_MESSAGE)).toBeHidden();
  });
});
