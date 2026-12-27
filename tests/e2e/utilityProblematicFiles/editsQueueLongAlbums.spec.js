import { seedLongAlbumCorrections } from '../helpers/musicbrainzLongAlbumCorrectionsFixture.js';
import { expect, test } from '../support/performanceFixtures.js';
import { startClock, stopClock } from '../helpers/clockScope.js';
import { performanceTestTimeout } from '../helpers/performanceTestTimeout.js';
import {
  evaluateTimingBudget, expectTimingBudgetOutcome, performanceTimingBudget, slowestTimingOutcome,
} from '../helpers/index.js';

const USABLE_BUDGET = Object.freeze(performanceTimingBudget('edits-queue-long-albums.editsQueueUsableMs'));
const QUEUE_PATHNAME = '/api/musicbrainz/corrections/edits';

test.describe('FTC-MBID-044 production-path Edits Queue of long albums', () => {
  // A page of the queue holds up to 50 albums: with 10 to 20 changes in each it is far heavier than a page of short
  // albums, whose opening FTC-UTIL-PROBLEMS-010 measures.
  test('the Edits Queue opens in time with 85,000 changes in albums of 10 to 20 songs', async ({
    editsQueueLongAlbumsLocalReport,
    galleryActions,
    page,
    settingsModalAppBarActions,
    stepLogger,
    utilityEditsQueueActions,
    utilityTabBarActions,
  }, testInfo) => {
    testInfo.setTimeout(performanceTestTimeout(240000));
    expect(process.env.PLAYWRIGHT_ISOLATED_LIBRARY_APP).toBe('1');
    const seeded = await stepLogger.step('Store 5,667 long albums\' changes in the isolated database', async () => (
      seedLongAlbumCorrections()
    ));
    expect(seeded.albums).toBe(5667);
    expect(seeded.applied, 'about 70,000 changes applied by themselves').toBeGreaterThanOrEqual(69500);
    expect(seeded.waiting, 'about 15,000 changes wait for approval').toBeGreaterThanOrEqual(14900);

    const requests = [];
    page.on('requestfinished', (request) => {
      const { pathname, search } = new URL(request.url());
      if (!pathname.startsWith(QUEUE_PATHNAME)) return;
      const timing = request.timing();
      requests.push(`${pathname}${search} ${Math.round(timing.responseEnd - timing.requestStart)} ms`);
    });
    const open = async (label) => stepLogger.step(label, async () => {
      await galleryActions.goto('/');
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      const startedAt = startClock();
      await utilityTabBarActions.openTab('edits-queue');
      await utilityEditsQueueActions.waitForFirstChanges();
      const elapsedMs = performance.now() - startedAt;
      await stopClock();
      const opening = requests.splice(0).filter((line) => line.startsWith(`${QUEUE_PATHNAME}?`));
      expect(opening, 'the queue opens in one read').toHaveLength(1);
      return { elapsedMs, read: opening[0], ...await utilityEditsQueueActions.expectOpenKindsFilledIn({ maxMounted: 200 }) };
    });
    // The first opening after the changes are stored is cold; the next, in a page loaded anew, is warm.
    const cold = await open('Open the Edits Queue cold until its first changes are on screen');
    const warm = await open('Load the page again and open the Edits Queue warm');

    const timings = [['cold', cold], ['warm', warm]]
      .map(([label, { elapsedMs }]) => [label, evaluateTimingBudget(elapsedMs, USABLE_BUDGET)]);
    for (const [label, opened] of [['cold', cold], ['warm', warm]]) {
      await editsQueueLongAlbumsLocalReport.recordTimingCheckpoint({
        key: `edits-queue-long-albums-${label}`,
        label: `Edits Queue usable, ${label}: ${opened.kinds} open kinds, ${opened.mounted} rows mounted`,
        timingMs: opened.elapsedMs,
        details: { ...seeded, read: opened.read },
      });
    }
    const slowest = slowestTimingOutcome(timings.map(([, outcome]) => outcome));
    editsQueueLongAlbumsLocalReport.setMetricsPayload({ editsQueueUsableMs: slowest.actualMs });
    editsQueueLongAlbumsLocalReport.recordTerminalTimingOutcome(USABLE_BUDGET.metricId, 'editsQueueUsableMs', slowest);
    editsQueueLongAlbumsLocalReport.recordContractCompletion();
    for (const [label, outcome] of timings) expectTimingBudgetOutcome(expect, outcome, `Edits Queue of long albums usable, ${label}`);
  });
});
