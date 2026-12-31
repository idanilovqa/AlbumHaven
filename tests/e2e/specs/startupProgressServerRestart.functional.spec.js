// FTC-GALLERY-STARTUP-009 (owner 2026-12-09: "Why is message unable to load library and reload button is
// still there on the load? How many times I have to ask you to remove them?"). During a normal load only
// the progress bar shows. A load while the server restarts may say "Can't connect to the server" with Retry
// (owner 2026-12-22) instead of the bar (or the device copy may finish it at once), and resumes by itself once the server is back.
// No frame ever shows "Unable to load the library" or a Reload button; after the restart the gallery
// works: an artist picked in the tree shows its albums with covers. The case stops and starts its own
// app process.
import { expect, test } from '../support/baseFixtures.js';
import { StartupProgress } from '../poms/startupProgress.js';
import { LIBRARY_PATH, primeCopy } from '../helpers/instantReturnHelpers.js';

// The device copy answers the page while the server is down, as on the owner's browser.
test.use({ serviceWorkers: 'allow' });

const BROKEN_MESSAGE = /Unable to load the library/i;
const APPROVED_OUTAGE_TITLE = "Can't connect to the server";
// The server stays down this long after the load starts, then starts again.
const SERVER_DOWN_MS = 4000;
const RESTARTED_LOAD_TIMEOUT_MS = 180_000;
// After the restart this artist (seven albums in the functional fixture) is picked in the tree; its albums
// must render with decoded covers served by the restarted server.
const RESTARTED_ARTIST = 'Album Rating Contract';
const RESTARTED_ARTIST_COVERS = 3;

function expectOnlyTheBarOrAnOutage(samples) {
  expect(samples.filter((sample) => sample.overlayVisible).length, 'the startup screen was sampled').toBeGreaterThan(0);
  expectNoBrokenFrame(samples);
}

// Every sampled frame of the startup screen: never the broken text or Reload, only the approved outage
// words with their Retry, and never a message beside the bar. A load the device copy answers may show no frame at all.
function expectNoBrokenFrame(samples) {
  const shown = samples.filter((sample) => sample.overlayVisible);
  expect(shown.filter((sample) => BROKEN_MESSAGE.test(sample.failureMessage)), 'no frame says the load broke').toEqual([]);
  expect(shown.filter((sample) => sample.reloadVisible), 'no frame offers Reload').toEqual([]);
  expect(
    shown.filter((sample) => sample.failureMessage && !(sample.failureTitle === APPROVED_OUTAGE_TITLE && sample.retryVisible)),
    "any message is the approved Can't connect to the server, with Retry",
  ).toEqual([]);
  expect(shown.filter((sample) => sample.failureMessage && sample.barVisible), 'a message never shows beside the bar')
    .toEqual([]);
}

test('FTC-GALLERY-STARTUP-009 a normal load and a load across a server restart show only the bar, never Reload or a broken library', {
  tag: '@area:gallery-search',
}, async ({ page, galleryActions, navigationPanelActions, managedAppLifecycle, stepLogger }, testInfo) => {
  test.setTimeout(6 * 60 * 1000);
  const startupProgress = new StartupProgress(page);

  await stepLogger.step('A normal load shows only the progress bar, then the gallery', async () => {
    const sampling = startupProgress.sampleUntilAppReleasesOverlay();
    await galleryActions.goto(LIBRARY_PATH);
    const samples = await sampling;
    await testInfo.attach('normal-load-frames.json', { body: JSON.stringify(samples, null, 1), contentType: 'application/json' });
    expectOnlyTheBarOrAnOutage(samples);
    expect(samples.filter((sample) => sample.failureMessage), 'a normal load shows no message at all').toEqual([]);
    await galleryActions.waitForGalleryReady();
    await primeCopy(page, galleryActions);
  });

  await stepLogger.step('A load while the server is down, which then starts again, resumes by itself', async () => {
    await managedAppLifecycle.stop();
    // Frames are sampled from the reload until the restarted server has served a picked artist's covers,
    // so the outcome never depends on catching the bar, which the device copy may finish at once.
    const restartedAndBrowsed = (async () => {
      try {
        await page.reload({ waitUntil: 'commit' });
        await page.waitForTimeout(SERVER_DOWN_MS);
      } finally {
        await managedAppLifecycle.restart();
      }
      await galleryActions.waitForGalleryReady({ timeout: RESTARTED_LOAD_TIMEOUT_MS });
      await navigationPanelActions.selectSidebarArtistByName(RESTARTED_ARTIST, { timeout: RESTARTED_LOAD_TIMEOUT_MS });
      await galleryActions.waitForSelectedArtistGallery(RESTARTED_ARTIST, {
        timeout: RESTARTED_LOAD_TIMEOUT_MS, requireExclusiveView: true,
      });
      await galleryActions.waitForVisibleGalleryCoversLoaded({
        minimumCount: RESTARTED_ARTIST_COVERS, timeout: RESTARTED_LOAD_TIMEOUT_MS,
      });
    })();
    const samples = await startupProgress.sampleWhile(restartedAndBrowsed);
    await testInfo.attach('server-restart-load-frames.json', { body: JSON.stringify(samples, null, 1), contentType: 'application/json' });
    expectNoBrokenFrame(samples);
    await expect(startupProgress.overlay).toBeHidden();
    await expect(page.getByRole('button', { name: 'Reload' })).toBeHidden();
    await expect(page.getByText(BROKEN_MESSAGE)).toBeHidden();
  });
});
