import path from 'node:path';

import { expect, test } from '../support/performanceFixtures.js';
import { readyClock, startClock, stopClock } from '../helpers/clockScope.js';
import { expectTimingBudget, measureActionTime, performanceTimingBudget } from '../helpers/index.js';
import { createLibraryRootsFixture } from '../helpers/libraryRootsFixture.js';
import { authenticatedPageGet } from '../helpers/authenticatedPageRequest.js';
import { GallerySourceSwitch } from '../poms/gallerySourceSwitch.js';
import { performanceTestTimeout } from '../helpers/performanceTestTimeout.js';

const CASE_ID = 'FTC-GALLERY-SOURCES-004';
const SELECTION_READY_BUDGET = Object.freeze(performanceTimingBudget('gallery-source-switch.selectionReadyMs'));
const ROUNDS = 3;
const ARTIST = 'Roots Switch Timing Artist';
const ALBUMS = Object.freeze({ Hoard: 'Roots Switch Timing Hoard Album', 'New Arrivals': 'Roots Switch Timing Arrival Album' });
// Each round: Main Library alone, New Arrivals alone, then every source again, one switch at a time.
const SWITCHES = Object.freeze([
  ['New Arrivals', 'Main Library, Hoard'],
  ['Hoard', 'Main Library alone'],
  ['New Arrivals', 'Main Library, New Arrivals'],
  ['Main Library', 'New Arrivals alone'],
  ['Main Library', 'Main Library, New Arrivals'],
  ['Hoard', 'every source'],
]);

// Owner decision 2026-11-29 (catalog N11): on the large library each Sources switch reaches a ready gallery
// within the measured budget, and no frame shows an empty Library without the loader.
test.describe(`${CASE_ID} synthetic-large gallery Sources switch`, () => {
  test('Each Sources switch reaches a ready gallery within budget', async ({
    page, galleryActions, gallerySourceSwitchReport, libraryRootsActions, stepLogger,
  }) => {
    test.setTimeout(performanceTestTimeout(900000));
    const gallery = new GallerySourceSwitch(page);
    const samples = [];
    let saveAndIndexMs;
    let firstAddedAlbumMs;
    let lastAddedAlbumMs;
    let removedRootGoneMs;
    let firstAlbumServedMs;
    let lastAlbumServedMs;
    let before;
    const chosen = {};
    let fixture;
    try {
      await stepLogger.step('Save a Hoard and a New Arrivals root, each holding one album', async () => {
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady({ timeout: 120000 });
        await libraryRootsActions.open();
        before = await libraryRootsActions.readSettings();
        fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
        for (const [label, album] of Object.entries(ALBUMS)) {
          const root = fixture.root(`Roots E2E Switch ${label}`);
          await fixture.album({ directory: path.join(root, album), artist: ARTIST, album, year: 2020, titles: [`${label} Signal`] });
          chosen[label] = await libraryRootsActions.chooseRoot(label, path.basename(root));
        }
        // Owner, 2026-12-01: "Yes, only changed folders". Save and index reconciles only the added roots, each
        // folder publishing as it is read, with no full scan; the missing-file marks of a Full Rescan never run here.
        await readyClock();
        startClock();
        const savedAt = Date.now();
        const saved = await libraryRootsActions.saveResult();
        expect(saved.status).toBe(200);
        // Diagnostic beside the UI assertion: when each album is committed and served (no page reload).
        const served = {};
        const servedPoll = (async () => {
          while (Object.keys(served).length < Object.keys(ALBUMS).length && Date.now() - savedAt < 60000) {
            const response = await authenticatedPageGet(page, `/view-data?surface=albums&q=${encodeURIComponent(ARTIST)}`);
            const body = response.ok() ? await response.text() : '';
            for (const album of Object.values(ALBUMS)) {
              if (!(album in served) && body.includes(album)) served[album] = Date.now() - savedAt;
            }
            await new Promise((resolve) => setTimeout(resolve, 50));
          }
        })();
        const appeared = {};
        await expect.poll(async () => {
          await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(ARTIST)}`);
          await galleryActions.waitForGalleryReady({ timeout: 30000 });
          for (const album of Object.values(ALBUMS)) {
            if (!(album in appeared) && await galleryActions.galleryPage.albumCard.cardByAlbumName(album).count()) {
              appeared[album] = Date.now() - savedAt;
            }
          }
          return Object.keys(appeared).length;
        }, { timeout: 60000, intervals: [100, 250, 500] }).toBe(Object.keys(ALBUMS).length);
        firstAddedAlbumMs = Math.min(...Object.values(appeared));
        lastAddedAlbumMs = Math.max(...Object.values(appeared));
        await stopClock();
        await servedPoll;
        firstAlbumServedMs = Math.min(...Object.values(served));
        lastAlbumServedMs = Math.max(...Object.values(served));
        await libraryRootsActions.appBarActions.waitForIncrementalScanComplete({ timeout: 60000 });
        saveAndIndexMs = Date.now() - savedAt;
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady({ timeout: 60000 });
      });

      for (let round = 1; round <= ROUNDS; round += 1) {
        await stepLogger.step(`Round ${round}: time each switch to a ready gallery`, async () => {
          for (const [label, selection] of SWITCHES) {
            const observation = await gallery.observeFramesWhileEnabling(
              { 'Main Library': 'main_library', Hoard: 'hoard', 'New Arrivals': 'new_arrivals' }[label],
            );
            let frames;
            let selectionReadyMs;
            try {
              await gallery.openSources();
              selectionReadyMs = await measureActionTime(
                () => gallery.source(label).click(),
                async () => {
                  await galleryActions.waitForGalleryReady({ timeout: 60000 });
                  if (selection === 'New Arrivals alone') {
                    await galleryActions.waitForAlbumVisible(ALBUMS['New Arrivals'], { timeout: 60000 });
                  }
                },
              );
            } finally {
              frames = await observation.finish();
            }
            expect(frames.filter((frame) => !frame.loaderVisible && frame.cards === 0)).toEqual([]);
            samples.push({ round, selection, selectionReadyMs });
          }
        });
      }

      await stepLogger.step('A removed root album is gone as soon as the root is saved', async () => {
        await libraryRootsActions.open();
        await libraryRootsActions.removeRoot('Hoard', chosen.Hoard);
        await readyClock();
        startClock();
        const removedAt = Date.now();
        const saved = await libraryRootsActions.saveResult();
        expect(saved.status).toBe(200);
        await expect.poll(async () => {
          await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(ARTIST)}`);
          await galleryActions.waitForGalleryReady({ timeout: 30000 });
          return galleryActions.galleryPage.albumCard.cardByAlbumName(ALBUMS.Hoard).count();
        }, { timeout: 10000, intervals: [100, 250, 500] }).toBe(0);
        removedRootGoneMs = Date.now() - removedAt;
        await stopClock();
        await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(ALBUMS['New Arrivals']).first()).toBeVisible();
      });
    } finally {
      if (before) {
        // A failed step can leave a menu or the Sources panel open over the app bar; start the restore from the
        // gallery itself so the Settings dialog opens (FTC-GALLERY-SOURCES-004 cleanup, PR Gates 46624529079).
        await page.keyboard.press('Escape');
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady({ timeout: 60000 });
        await libraryRootsActions.restore(before);
      }
      fixture?.cleanup();
    }

    const maximumSelectionReadyMs = Math.max(...samples.map((sample) => sample.selectionReadyMs));
    gallerySourceSwitchReport.setMetricsPayload({
      samples, sampleCount: samples.length, maximumSelectionReadyMs,
      saveAndIndexMs, firstAddedAlbumMs, lastAddedAlbumMs, removedRootGoneMs, firstAlbumServedMs, lastAlbumServedMs,
    });
    gallerySourceSwitchReport.recordTerminalTimingOutcome(
      SELECTION_READY_BUDGET.metricId,
      'maximumSelectionReadyMs',
      expectTimingBudget(expect.soft, maximumSelectionReadyMs, SELECTION_READY_BUDGET, 'Slowest Sources switch'),
    );
    gallerySourceSwitchReport.recordContractCompletion();
  });
});
