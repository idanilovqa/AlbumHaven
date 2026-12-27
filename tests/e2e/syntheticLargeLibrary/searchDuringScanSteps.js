import { expect } from '../support/performanceFixtures.js';
import { startClock, stopClock } from '../helpers/clockScope.js';

import { measureInteractionToPaint, samplePresses, summarizePresses } from '../helpers/index.js';
import { watchScanLog } from '../helpers/scanLogMarks.js';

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
// What a rescan logs at the end of a step. The trivial read is sampled through the load of the stored library, the
// grouping into albums and the first 20 s of the publication, where the relations are saved and the first gallery is
// published again; each step has limits of its own, so that a slow step cannot hide in the others' many fast reads.
// Not sampled: the rest of the publication, about 50 s more, and what follows it.
const SCAN_STEP_ENDS = Object.freeze({ load: 'Scan cache read pages=', grouping: 'Library scan cache grouped' });
export const SCAN_STEPS = Object.freeze(['load', 'grouping', 'publication']);
const PUBLICATION_SAMPLING_MS = 20_000;
const MAX_PRESSES = 1000;
// Fewer reads say nothing about a step. The load is short and partly over when the two searches end: 34 to 85 reads
// fell into it on the runners measured, the fewest on the fastest; slower searches leave it fewer too.
const MIN_PRESSES = Object.freeze({ load: 10, grouping: 20, publication: 20 });

export const watchScanSteps = () => watchScanLog(SCAN_STEP_ENDS);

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
      await stepLogger.step('Sample a trivial read while the rescan still runs', async () => {
        presses = await samplePresses(page);
        await expectScanStillRunning('after the last sample');
      });
      return { press: presses };
    },

    // `marks` watched the log from before the rescan started. A read belongs to the step it was sent in.
    async samplePressesByScanStep(marks) {
      let presses = null;
      await stepLogger.step('Sample a trivial read through the steps of the rescan', async () => {
        presses = await samplePresses(page, {
          count: MAX_PRESSES,
          until: () => Date.now() >= (marks.look().grouping ?? Infinity) + PUBLICATION_SAMPLING_MS,
        });
        await expectScanStillRunning('after the last sample');
      });
      const { load, grouping } = marks.at;
      expect(grouping, 'the rescan grouped the albums while the read was sampled').toBeGreaterThan(load);
      const stepOf = (at) => (at < load ? 'load' : at < grouping ? 'grouping' : 'publication');
      const byStep = Object.fromEntries(SCAN_STEPS.map((step) => [
        step, summarizePresses(presses.timeline.filter(([at]) => stepOf(Date.parse(at)) === step)),
      ]));
      for (const step of SCAN_STEPS) {
        expect(byStep[step].count, `reads sent during the ${step}`).toBeGreaterThanOrEqual(MIN_PRESSES[step]);
      }
      return byStep;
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
      for (const [name, sampled] of Object.entries(presses)) {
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
