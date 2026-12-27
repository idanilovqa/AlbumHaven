import { expect } from '../support/performanceFixtures.js';
import { startClock, stopClock } from '../helpers/clockScope.js';

import { measureInteractionToPaint, samplePresses } from '../helpers/index.js';

// The released «Ремиксы» MP3s are real files, so the album stays in the library through a full rescan. That
// rescan marks the fixture's logical-only files missing for several minutes; the shard restores the database
// after the target, so a case ends with the scan still running.
export const QUERY = 'Ремиксы';
const ARTIST = 'ДДТ';
const ALBUM = 'Ремиксы';
// The main-thread freeze guard the synthetic-large interaction targets share.
const MAX_INTERACTION_LONG_TASK_MS = 200;
// Search latency: a search naming an artist exactly serves that artist's whole page with its
// family, duplicate warnings and Loose Tracks answer. During a scan it waited on per-search index maintenance and
// a library-wide Loose Tracks read (2.9 s); the during-scan budget applies.
const EXACT_ARTIST_QUERY = ARTIST;
// The trivial read is sampled twice. The first 100 samples (10 s) have the limits: they fall on the scan's load of
// the stored library and, as far as the load ends sooner, on the grouping into albums. The next 300 (30 s) fall on
// the rest of the grouping, the relation save and what follows it, and are reported without a limit; each sample's
// time says where it fell. The rest of the scan, minutes of marking files missing, is not sampled.
const LATER_PRESS_COUNT = 1000;

// The steps the in-process and the worker-mode target share: the same searches and the same trivial read, during
// a full rescan started from the status menu.
export function searchDuringScanSteps({ appBarActions, galleryActions, page, searchToolbarActions, stepLogger }) {
  const measurements = {};
  const timedSearch = async (key, query = QUERY) => {
    let submittedAt = 0;
    startClock();
    const measurement = await measureInteractionToPaint(
      page,
      () => searchToolbarActions.search(query, { recordSubmissionBoundary() { submittedAt = Date.now(); } }),
      // What the user sees: the album card shows under its artist. A request-quiet wait would also count the
      // scan's own gallery refreshes, which do not hide the result.
      () => galleryActions.waitForFirstAlbumVisibleUnderHeading(ARTIST, { album: ALBUM, timeout: 120000 }),
    );
    const submittedMs = Date.now() - submittedAt;
    await stopClock();
    measurements[key] = { ...measurement, query, submittedMs };
  };
  const expectScanStillRunning = async (when) => {
    // A measure only means something if the scan was still running when it ended.
    expect(await appBarActions.isScanIndicatorBusy(), `the full rescan was still running ${when}`).toBe(true);
  };

  return {
    measurements,
    timedSearch,

    async searchDuringFullRescan() {
      await stepLogger.step('Start a full rescan and search while it runs', async () => {
        await appBarActions.triggerFullRescanAndWaitForBusy();
        await timedSearch('scanSearchMs');
        await expectScanStillRunning('at the result');
      });
      await stepLogger.step('Search an artist by its exact name while the rescan runs', async () => {
        await searchToolbarActions.clearSearch({ submitWithEnter: true });
        await searchToolbarActions.waitForQuery('', { timeout: 120000 });
        await timedSearch('scanArtistSearchMs', EXACT_ARTIST_QUERY);
        await expectScanStillRunning('at the result');
      });
    },

    // After the searches, so the samples' requests take no part in the searches' own times.
    async samplePressesDuringScan() {
      let presses = null;
      let later = null;
      await stepLogger.step('Sample a trivial read while the rescan still runs', async () => {
        presses = await samplePresses(page);
        await expectScanStillRunning('after the last sample');
      });
      await stepLogger.step('Sample the trivial read further into the rescan', async () => {
        later = await samplePresses(page, { count: LATER_PRESS_COUNT });
        await expectScanStillRunning('after the last later sample');
      });
      return { ...presses, later };
    },

    async recordMeasurements(report, presses) {
      for (const [key, measurement] of Object.entries(measurements)) {
        await report.recordTimingCheckpoint({
          key,
          label: key,
          timingMs: measurement.submittedMs,
          details: {
            query: measurement.query, interactionMs: measurement.durationMs,
            maxLongTaskMs: measurement.maxLongTaskMs, longFrames: measurement.longFrames,
          },
        });
      }
      // Report checkpoints for both targets; each target also writes and judges its own rows.
      for (const [name, sampled] of [['press', presses], ['press.later', presses.later]]) {
        for (const key of ['p50Ms', 'p95Ms', 'maxMs']) {
          await report.recordTimingCheckpoint({
            key: `${name}.${key}`,
            label: `${name} ${key}`,
            timingMs: sampled[key],
            details: { count: sampled.count },
          });
        }
      }
    },

    expectNoLongMainThreadTask() {
      for (const [key, measurement] of Object.entries(measurements)) {
        expect.soft(
          measurement.maxLongTaskMs,
          `${key} produced a ${measurement.maxLongTaskMs} ms browser main-thread task. `
            + `Longest frames: ${JSON.stringify(measurement.longFrames)}`,
        ).toBeLessThanOrEqual(MAX_INTERACTION_LONG_TASK_MS);
      }
    },
  };
}
