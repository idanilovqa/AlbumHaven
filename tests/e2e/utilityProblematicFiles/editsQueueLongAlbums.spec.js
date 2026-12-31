import fs from 'node:fs';
import { seedLongAlbumCorrections } from '../helpers/musicbrainzLongAlbumCorrectionsFixture.js';
import { expect, test } from '../support/performanceFixtures.js';
import { startClock, stopClock } from '../helpers/clockScope.js';
import { lookAtTheRestyling } from '../helpers/editsQueueRestyle.js';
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
    testInfo.setTimeout(2400000);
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
      // The reads of the round before are not this opening's.
      requests.splice(0);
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
    const decide = async (id, name) => {
      const counted = queueRead();
      await rowButton(id, name).click();
      await counted;
    };

    // Run-only: the measured part runs in rounds, with the cure and without it in turns.
    const session = await page.context().newCDPSession(page);
    await session.send('Performance.enable');
    const counts = async () => Object.fromEntries((await session.send('Performance.getMetrics')).metrics
      .filter(({ name }) => /^(LayoutCount|RecalcStyleCount|LayoutDuration|RecalcStyleDuration|ScriptDuration|TaskDuration)$/.test(name))
      .map(({ name, value }) => [name, name.endsWith('Count') ? value : Math.round(value * 1000)]));
    const since = (from, to) => Object.fromEntries(Object.entries(to).map(([name, value]) => [name, value - from[name]]));
    const print = (label, value) => console.log(`[edits-queue-timing] ${label} ${JSON.stringify(value)}`);
    let round = 0;
    const measureAll = async (code) => {
    round += 1;
    // Rows of its own each round, from a second kind before the first runs out of rows on the screen.
    const waitingKind = round > 7 ? 'suite_part' : 'track_title';
    // An undone change that needed approval is listed only by the filter; one that was applied by itself always is.
    const { applied, waiting } = await stepLogger.step('Undo a change of each sort and list them again beside the applied and approved ones', async () => {
      const [undone, approved] = (await firstRowIds(waitingKind, 2 * (round > 7 ? round - 7 : round))).slice(-2);
      await decide(approved, 'Approve');
      await decide(undone, 'Undo');
      await expect(tab.rowById(undone), 'an undone change that needed approval leaves the queue').toHaveCount(0);
      const [automatic] = (await firstRowIds('case', round)).slice(-1);
      await decide(automatic, 'Undo');
      await expect(rowButton(automatic, 'Redo')).toBeEnabled();
      await utilityEditsQueueActions.openFilter();
      for (const state of ['Undone', 'Applied', 'To be written']) await utilityEditsQueueActions.pickFilter(state);
      await utilityEditsQueueActions.closeFilter();
      return { applied: automatic, waiting: undone };
    });
    await utilityEditsQueueActions.expectOpenKindsFilledIn({ maxMounted: 200, belowScreenMs: 60000 });

    // Scrolling to a row reads the pages of the kinds it passes: they are the scroll's, and have ended before a click is timed.
    const scrollReadsEnded = async () => {
      let known = -1;
      await expect.poll(() => {
        const quiet = !reads.open.size && reads.started === known;
        known = reads.started;
        return quiet;
      }, { message: 'the pages read by scrolling have arrived', intervals: [300], timeout: 30000 }).toBe(true);
    };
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
      print(`${code}, round ${round}, redo ${kind}`, { ms: Math.round(measured.durationMs), longestTaskMs: measured.maxLongTaskMs, requests: requests.length, longFrames: measured.longFrames });
      expect(requests.filter((line) => line.startsWith(`${QUEUE_PATHNAME}?`) && !line.includes('collapsed=')),
        'the row takes its place without the queue being read again').toEqual([]);
      return measured;
    });
    const redone = [['a change applied by itself', await redo('case', applied)], ['a change that needed approval', await redo(waitingKind, waiting)]];

    const from = await counts();
    const reopened = await stepLogger.step('Close Settings and open it on the Edits Queue again', async () => {
      const listed = queueRead();
      return measureInteractionToPaint(page, async () => {
        await settingsModalAppBarActions.closeSettings();
        await settingsModalAppBarActions.openSettings();
        await utilityTabBarActions.openTab('edits-queue');
      }, () => utilityEditsQueueActions.waitForFirstChanges(), { settle: async () => { await (await listed).finished(); } });
    });

    print(`${code}, round ${round}, reopen`, { ms: Math.round(reopened.durationMs), longestTaskMs: reopened.maxLongTaskMs,
      longTasks: reopened.longTasks, longFrames: reopened.longFrames, page: since(from, await counts()) });
    return { redone, reopened };
    };
    const { redone, reopened } = await measureAll('with the cure');

    const bundle = 'music_app/static/js/runtime-bundle.js';
    const own = fs.readFileSync(bundle);
    const load = async (code) => {
      await session.send('Emulation.setCPUThrottlingRate', { rate: 1 });
      fs.writeFileSync(bundle, code.startsWith('with the cure') ? own : fs.readFileSync('tests/py/edits_queue_before/bundle.js'));
      await open(`Load the page ${code}`);
      // parity-check: allow-read-only-measurement-evaluate -- run-only, says which code the page runs
      const runs = await page.evaluate(() => (String(window.ProblematicFilesVirtualList.create).includes('seenPlace') ? 'with the cure' : 'without the cure'));
      if (!code.startsWith(runs)) throw new Error('the page runs the other code');
    };
    const reopen = async () => {
      await settingsModalAppBarActions.closeSettings();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('edits-queue');
      await utilityEditsQueueActions.waitForFirstChanges();
    };
    // Back on the queue from another Settings tab it is drawn anew; opened again with Settings it is still there.
    const visits = {
      'back from another tab': [() => utilityTabBarActions.openTab('problematic-files'), () => utilityTabBarActions.openTab('edits-queue')],
      'Settings opened again': [() => settingsModalAppBarActions.closeSettings(), async () => {
        await settingsModalAppBarActions.openSettings();
        await utilityTabBarActions.openTab('edits-queue');
      }],
    };
    // A round that ends early says why and stops no other. The last six run on a processor slowed four times.
    // The code without the cure is there twice under two names: what differs between those two is chance. Each comes
    // first, second and last equally often.
    const turns = ['without the cure', 'with the cure', 'without the cure, once more'];
    const orders = [[0, 1, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0], [0, 2, 1], [1, 0, 2]].map((order) => order.map((index) => turns[index]));
    for (const [code, slower] of [...orders.slice(0, 3).flat().map((turn) => [turn, 1]), ...orders.flat().map((turn) => [turn, 4])]) {
      round += 1;
      const name = `${code}${slower > 1 ? `, processor ${slower} times slower` : ''}, round ${round}`;
      try {
        await load(code);
        for (const [visit, [leave, come]] of Object.entries(visits).slice(0, slower > 1 ? 1 : 2)) {
          await session.send('Emulation.setCPUThrottlingRate', { rate: slower });
          await leave();
          await page.waitForTimeout(1000);
          const from = await counts();
          const measured = await measureInteractionToPaint(page, come, () => utilityEditsQueueActions.waitForFirstChanges());
          // parity-check: allow-read-only-measurement-evaluate -- run-only, how many rows are mounted
          const rows = await page.evaluate(() => document.querySelectorAll('[data-edits-queue-row]').length);
          print(`${name}, ${visit}`, { ms: Math.round(measured.durationMs), longestTaskMs: measured.maxLongTaskMs,
            longFrames: measured.longFrames, page: since(from, await counts()), rows });
          await page.waitForTimeout(1000);
        }
      } catch (error) {
        print(`${name}, ended early`, error.message.slice(0, 600));
      }
    }
    await session.send('Emulation.setCPUThrottlingRate', { rate: 1 });
    try {
      for (const code of [...turns, ...turns]) {
        await load(code);
        await session.send('Emulation.setCPUThrottlingRate', { rate: 4 });
        const [leave, come] = visits['back from another tab'];
        await lookAtTheRestyling({ page, print: (label, value) => print(`${code}, slowed: ${label}`, value), leave,
          come: async () => { await come(); await utilityEditsQueueActions.waitForFirstChanges(); } });
      }
    } catch (error) {
      print('restyled, ended early', error.message.slice(0, 600));
    }
    fs.writeFileSync(bundle, own);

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
    const checks = JSON.parse(fs.readFileSync('tests/py/edits_queue_before/unexpected.json', 'utf8'));
    expect(checks, 'every check printed before ended as expected').toEqual([]);
  });
});
