import path from 'node:path';

import { expect, test } from '../support/performanceFixtures.js';
import { expectTimingBudget, measureActionTime, performanceTimingBudget } from '../helpers/index.js';
import { createLibraryRootsFixture } from '../helpers/libraryRootsFixture.js';
import { GallerySourceSwitch } from '../poms/gallerySourceSwitch.js';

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
    test.setTimeout(900000);
    const gallery = new GallerySourceSwitch(page);
    const samples = [];
    let saveAndIndexMs;
    let galleryReflectsRootsMs;
    let missingMarksVisibleMs;
    let before;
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
          await libraryRootsActions.chooseRoot(label, path.basename(root));
        }
        // Owner, 2026-12-01: nothing the user sees waits for the scan's missing-file marks, which follow it in
        // the background. Save and index returns, its scan finishes and the gallery shows the new roots promptly.
        const savedAt = Date.now();
        await libraryRootsActions.saveAndIndex({ timeout: 60000 });
        saveAndIndexMs = Date.now() - savedAt;
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady({ timeout: 60000 });
        galleryReflectsRootsMs = Date.now() - savedAt;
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

      await stepLogger.step('Files absent from disk show as missing once their marks land', async () => {
        // The synthetic library's database-only files are absent from disk: the full rescan's deferred marks
        // flag their albums missing shortly after the scan, never before Save and index returned.
        const startedAt = Date.now();
        await expect.poll(async () => {
          await galleryActions.goto('/?surface=albums');
          await galleryActions.waitForGalleryReady({ timeout: 60000 });
          return page.locator('[data-album-artbox-state="missing"]').count();
        }, { timeout: 600000, intervals: [5000, 15000, 30000] }).toBeGreaterThan(0);
        missingMarksVisibleMs = Date.now() - startedAt;
      });
    } finally {
      if (before) await libraryRootsActions.restore(before);
      fixture?.cleanup();
    }

    const maximumSelectionReadyMs = Math.max(...samples.map((sample) => sample.selectionReadyMs));
    gallerySourceSwitchReport.setMetricsPayload({
      samples, sampleCount: samples.length, maximumSelectionReadyMs,
      saveAndIndexMs, galleryReflectsRootsMs, missingMarksVisibleMs,
    });
    gallerySourceSwitchReport.recordTerminalTimingOutcome(
      SELECTION_READY_BUDGET.metricId,
      'maximumSelectionReadyMs',
      expectTimingBudget(expect.soft, maximumSelectionReadyMs, SELECTION_READY_BUDGET, 'Slowest Sources switch'),
    );
    gallerySourceSwitchReport.recordContractCompletion();
  });
});
