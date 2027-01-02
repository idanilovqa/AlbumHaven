import { relationJournalAlbumsLeft, seedLongAlbumCorrections } from '../helpers/musicbrainzLongAlbumCorrectionsFixture.js';
import { expect, test } from '../support/performanceFixtures.js';
import { startClock, stopClock } from '../helpers/clockScope.js';
import { performanceTestTimeout } from '../helpers/performanceTestTimeout.js';
import {
  evaluateTimingBudget, expectLongTaskBudget, expectTimingBudgetOutcome, longTaskKey, measureInteractionToPaint,
  performanceTimingBudget, slowestTimingOutcome,
} from '../helpers/index.js';

const USABLE_BUDGET = Object.freeze(performanceTimingBudget('edits-queue-long-albums.editsQueueUsableMs'));
const REDO = 'editsQueueRedoMs';
const REOPEN = 'settingsReopenMs';
const INTERACTION_BUDGETS = Object.freeze(Object.fromEntries([REDO, longTaskKey(REDO), REOPEN, longTaskKey(REOPEN)]
  .map((key) => [key, Object.freeze(performanceTimingBudget(`edits-queue-long-albums.${key}`))])));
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
    const reads = { started: 0, open: new Set() };
    const isQueueRead = (request) => new URL(request.url()).pathname.startsWith(QUEUE_PATHNAME);
    page.on('request', (request) => {
      if (!isQueueRead(request)) return;
      reads.started += 1;
      reads.open.add(request);
    });
    for (const end of ['requestfinished', 'requestfailed']) page.on(end, (request) => reads.open.delete(request));
    page.on('requestfinished', (request) => {
      const { pathname, search } = new URL(request.url());
      if (!pathname.startsWith(QUEUE_PATHNAME)) return;
      const timing = request.timing();
      requests.push(`${pathname}${search} ${Math.round(timing.responseEnd - timing.requestStart)} ms`);
    });
    const open = async (label) => stepLogger.step(label, async () => {
      await galleryActions.goto('/');
      // The page before may have asked until it was gone, and such a read may never be said to have ended. This one
      // reads the queue only once Settings opens.
      reads.open.clear();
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

    const { utilityEditsQueueTab: tab } = utilityEditsQueueActions;
    const rowButton = (id, name) => tab.rowById(id).getByRole('button', { name, exact: true });
    const queueRead = () => page.waitForResponse((response) => new URL(response.url()).pathname === QUEUE_PATHNAME, { timeout: 60000 });
    const firstRowIds = async (kind, count) => {
      await tab.kindSummary(kind).scrollIntoViewIfNeeded();
      await expect(tab.kindRows(kind).nth(count - 1)).toBeVisible();
      return Promise.all(Array.from({ length: count }, (_, index) => tab.kindRows(kind).nth(index).getAttribute('data-edits-queue-row')));
    };
    // A press leaves the page where it stands: the pressed row and its kind's heading keep their place on screen, also
    // when the kind above has rows read ahead that wait to be listed.
    const decide = async (id, name, kind) => {
      await tab.rowById(id).scrollIntoViewIfNeeded();
      const tops = async () => [(await tab.rowById(id).boundingBox())?.y, (await tab.kindSummary(kind).boundingBox())?.y];
      const before = await tops();
      const counted = queueRead();
      await rowButton(id, name).click();
      await (await counted).finished();
      const after = await tops();
      expect(after[0], `the row stays where it was after ${name}`).toBeCloseTo(before[0], 0);
      expect(after[1], `its kind's heading stays where it was after ${name}`).toBeCloseTo(before[1], 0);
    };

    // An undone change stays listed as undone where it was, with its Redo, whether it needed approval or not.
    const { applied, waiting } = await stepLogger.step('Undo a change of each sort and list them again beside the applied and approved ones', async () => {
      const [undone, approved] = await firstRowIds('track_title', 2);
      await decide(approved, 'Approve', 'track_title');
      await decide(undone, 'Undo', 'track_title');
      await expect(rowButton(undone, 'Redo'), 'an undone change that needed approval keeps its place').toBeEnabled();
      const [automatic] = await firstRowIds('case', 1);
      await decide(automatic, 'Undo', 'case');
      await expect(rowButton(automatic, 'Redo')).toBeEnabled();
      await utilityEditsQueueActions.openFilter();
      for (const state of ['Undone', 'Applied', 'To be written']) await utilityEditsQueueActions.pickFilter(state);
      await utilityEditsQueueActions.closeFilter();
      return { applied: automatic, waiting: undone };
    });
    await utilityEditsQueueActions.expectOpenKindsFilledIn({ maxMounted: 200 });

    // Scrolling to a row reads the pages of the kinds it passes: they are the scroll's, and have ended before a click is timed.
    const scrollReadsEnded = async () => {
      let known = -1;
      await expect.poll(() => {
        const quiet = !reads.open.size && reads.started === known;
        known = reads.started;
        return quiet;
      }, { message: 'the pages read by scrolling have arrived', intervals: [300], timeout: 30000 }).toBe(true);
    };
    // Storing the fixture marks its albums for the server's relation replay, which holds the server for a while: the
    // timed presses below are a user's on a server that is not working through a freshly stored library.
    await stepLogger.step('Wait until the server has replayed the stored albums\' relations', async () => {
      const journalWaitFrom = Date.now();
      const first = await relationJournalAlbumsLeft();
      await expect.poll(relationJournalAlbumsLeft, { message: 'the relation journal is replayed', intervals: [500], timeout: 180000 }).toBe(0);
      console.log(`[relation-journal] ${first} albums left to replay before the timed presses, waited ${Date.now() - journalWaitFrom} ms`);
    });
    // Redo, from the click to the row's new state; the counts read after it still counts against the freeze guard.
    const redo = async (kind, id) => stepLogger.step(`Redo a change under ${kind}`, async () => {
      await tab.kindSummary(kind).scrollIntoViewIfNeeded();
      await expect(rowButton(id, 'Redo')).toBeEnabled();
      await scrollReadsEnded();
      requests.splice(0);
      const counted = queueRead();
      const measured = await measureInteractionToPaint(page, () => rowButton(id, 'Redo').click(), async () => {
        await expect(rowButton(id, 'Redo')).toHaveCount(0);
        await expect(rowButton(id, 'Undo')).toBeEnabled();
      }, { settle: async () => { await (await counted).finished(); } });
      expect(requests.filter((line) => line.startsWith(`${QUEUE_PATHNAME}?`) && !line.includes('collapsed=')),
        'the row takes its place without the queue being read again').toEqual([]);
      return measured;
    });
    const redone = [['a change applied by itself', await redo('case', applied)], ['a change that needed approval', await redo('track_title', waiting)]];

    // Every page of a kind asked for from here on: its kind, section and the place it follows.
    const pagesAsked = [];
    page.on('request', (request) => {
      const { pathname, searchParams } = new URL(request.url());
      if (!pathname.startsWith(`${QUEUE_PATHNAME}/`) || pathname.endsWith('/filter')) return;
      pagesAsked.push(`${pathname.slice(QUEUE_PATHNAME.length + 1)} ${searchParams.get('section')} after ${searchParams.get('after') || 'nothing'}`);
    });
    const readsEnded = async () => {
      let known = -1;
      await expect.poll(() => {
        const quiet = !reads.open.size && reads.started === known;
        known = reads.started;
        return quiet;
      }, { message: 'the queue reads nothing more', intervals: [300], timeout: 30000 }).toBe(true);
    };
    // How often the loading text is put on the page from here on.
    const watchBuilt = async () => {
      // parity-check: allow-read-only-measurement-evaluate -- count what an opening puts on the page
      const held = await page.evaluateHandle(() => {
        const counted = { loading: 0 };
        const observer = new MutationObserver((records) => {
          for (const record of records) {
            for (const node of record.addedNodes) {
              if (/Loading the Edits Queue/u.test(node.textContent || '')) counted.loading += 1;
            }
          }
        });
        observer.observe(document.body, { childList: true, subtree: true });
        return { counted, observer };
      });
      // parity-check: allow-read-only-measurement-evaluate -- give what the count above holds
      return () => held.evaluate(({ counted, observer }) => {
        observer.disconnect();
        return { ...counted };
      });
    };

    const reopened = await stepLogger.step('Close Settings and open it on the Edits Queue again', async () => {
      await readsEnded();
      pagesAsked.splice(0);
      const listed = queueRead();
      const measured = await measureInteractionToPaint(page, async () => {
        await settingsModalAppBarActions.closeSettings();
        await settingsModalAppBarActions.openSettings();
        await utilityTabBarActions.openTab('edits-queue');
      }, () => utilityEditsQueueActions.waitForFirstChanges(), { settle: async () => { await (await listed).finished(); } });
      await readsEnded();
      const asked = pagesAsked.splice(0);
      console.log(`[settings-reopened] ${asked.length} pages asked for: ${asked.join(' | ') || 'none'}`);
      expect(asked.filter((read, index) => asked.indexOf(read) !== index), 'no page is asked for twice').toEqual([]);
      return measured;
    });

    await stepLogger.step('Leave the Edits Queue for another Settings tab and come back: the queue stands as it was', async () => {
      await readsEnded();
      // The rows on the page now, kept by the page: a row put back is the same row, a row built again is another.
      // parity-check: allow-read-only-measurement-evaluate -- hold the rows drawn before the tab is left
      const stood = await page.evaluateHandle((rowsSelector) => new Set(document.querySelectorAll(rowsSelector)), tab.selectors.row);
      const built = await watchBuilt();
      await utilityTabBarActions.openTab('log-history');
      await utilityTabBarActions.openTab('edits-queue');
      await utilityEditsQueueActions.waitForFirstChanges();
      await readsEnded();
      const counts = await built();
      // parity-check: allow-read-only-measurement-evaluate -- count the rows that were not there before
      const rows = await stood.evaluate((before, rowsSelector) => {
        const now = [...document.querySelectorAll(rowsSelector)];
        return { before: before.size, now: now.length, other: now.filter((row) => !before.has(row)).length };
      }, tab.selectors.row);
      console.log(`[tab-switch] ${rows.other} rows built again of ${rows.now} on the page (${rows.before} before), the loading text ${counts.loading} times`);
      expect(counts.loading, 'the loading text never shows').toBe(0);
      expect(rows.other, 'no row is built again: the rows on the page are the rows that stood there').toBe(0);
      expect(rows.now, 'as many rows are on the page').toBe(rows.before);
    });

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
    const slowest = slowestTimingOutcome(timings, USABLE_BUDGET);
    const interactions = [...redone.map(([label, measured]) => [REDO, `Redo of ${label}`, measured]),
      [REOPEN, 'Settings closed and opened again on the Edits Queue', reopened]];
    for (const [index, [key, label, measured]] of interactions.entries()) {
      await editsQueueLongAlbumsLocalReport.recordTimingCheckpoint({
        key: `${key}-${index + 1}`, label, timingMs: measured.durationMs,
        details: { longestTaskMs: measured.maxLongTaskMs, longTasks: measured.longTasks, longFrames: measured.longFrames },
      });
    }
    // Of the two changes redone, the slower one and the longer task count.
    const judged = [REDO, REOPEN].flatMap((key) => {
      const own = interactions.filter(([name]) => name === key);
      const slowestOwn = own.reduce((worst, other) => (other[2].durationMs > worst[2].durationMs ? other : worst));
      const longestOwn = own.reduce((worst, other) => (other[2].maxLongTaskMs > worst[2].maxLongTaskMs ? other : worst));
      return [[key, slowestOwn], [longTaskKey(key), longestOwn]];
    });
    editsQueueLongAlbumsLocalReport.setMetricsPayload({ editsQueueUsableMs: slowest.actualMs,
      ...Object.fromEntries(judged.map(([key, [name, , measured]]) => [key, key === name ? measured.durationMs : measured.maxLongTaskMs])) });
    for (const [key, [name, label, measured]] of judged) {
      const budget = INTERACTION_BUDGETS[key];
      editsQueueLongAlbumsLocalReport.recordTerminalTimingOutcome(budget.metricId, key, key === name
        ? expectTimingBudgetOutcome(expect.soft, evaluateTimingBudget(measured.durationMs, budget), label)
        : expectLongTaskBudget(expect.soft, measured, budget, label));
    }
    editsQueueLongAlbumsLocalReport.recordTerminalTimingOutcome(USABLE_BUDGET.metricId, 'editsQueueUsableMs', slowest);
    editsQueueLongAlbumsLocalReport.recordContractCompletion();
    for (const [label, outcome] of timings) expectTimingBudgetOutcome(expect, outcome, `Edits Queue of long albums usable, ${label}`);
  });
});
