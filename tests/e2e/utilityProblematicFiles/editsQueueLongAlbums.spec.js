import fs from 'node:fs';
import { seedLongAlbumCorrections } from '../helpers/musicbrainzLongAlbumCorrectionsFixture.js';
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
    testInfo.setTimeout(900000);
    expect(process.env.PLAYWRIGHT_ISOLATED_LIBRARY_APP).toBe('1');
    const seeded = await stepLogger.step('Store 5,667 long albums\' changes in the isolated database', async () => (
      seedLongAlbumCorrections()
    ));
    expect(seeded.albums).toBe(5667);
    expect(seeded.applied, 'about 70,000 changes applied by themselves').toBeGreaterThanOrEqual(69500);
    expect(seeded.waiting, 'about 15,000 changes wait for approval').toBeGreaterThanOrEqual(14900);

    const requests = [];
    const reads = { started: 0, ended: 0 };
    const isQueueRead = (request) => new URL(request.url()).pathname.startsWith(QUEUE_PATHNAME);
    page.on('request', (request) => { if (isQueueRead(request)) reads.started += 1; });
    for (const end of ['requestfinished', 'requestfailed']) page.on(end, (request) => { if (isQueueRead(request)) reads.ended += 1; });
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

    let round = 0;
    const measureAll = async (code) => {
    // Rows of its own each round, so a waiting change stays beside the redone one and the kind keeps its place.
    round += 1;
    // An undone change that needed approval is listed only by the filter; one that was applied by itself always is.
    const { applied, waiting } = await stepLogger.step('Undo a change of each sort and list them again beside the applied and approved ones', async () => {
      const [undone, approved] = (await firstRowIds('track_title', 2 * round)).slice(-2);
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
    await utilityEditsQueueActions.expectOpenKindsFilledIn({ maxMounted: 200 });

    // Scrolling to a row reads the pages of the kinds it passes: they are the scroll's, and have ended before a click is timed.
    const scrollReadsEnded = async () => {
      let known = -1;
      await expect.poll(() => {
        const quiet = reads.started === reads.ended && reads.started === known;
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
      const again = requests.filter((line) => line.startsWith(`${QUEUE_PATHNAME}?`) && !line.includes('collapsed='));
      console.log(`[edits-queue-timing] ${code} round ${round} redo ${kind} ${JSON.stringify({ ms: Math.round(measured.durationMs), longestTaskMs: measured.maxLongTaskMs, requests: requests.slice(), longFrames: measured.longFrames })}`);
      if (code !== 'before') expect(again, 'the row takes its place without the queue being read again').toEqual([]);
      return measured;
    });
    const redone = [['a change applied by itself', await redo('case', applied)], ['a change that needed approval', await redo('track_title', waiting)]];

    const reopened = await stepLogger.step('Close Settings and open it on the Edits Queue again', async () => {
      const listed = queueRead();
      return measureInteractionToPaint(page, async () => {
        await settingsModalAppBarActions.closeSettings();
        await settingsModalAppBarActions.openSettings();
        await utilityTabBarActions.openTab('edits-queue');
      }, () => utilityEditsQueueActions.waitForFirstChanges(), { settle: async () => { await (await listed).finished(); } });
    });

    console.log(`[edits-queue-timing] ${code} round ${round} reopen ${JSON.stringify({ ms: Math.round(reopened.durationMs), longestTaskMs: reopened.maxLongTaskMs, longFrames: reopened.longFrames })}`);
    return { redone, reopened };
    };
    const { redone, reopened } = await measureAll('both cures');
    // The three states of the page code in turn (before; the Redo cure alone; both cures), on the same server and data; the app serves the file as it stands on disk.
    // A page loaded anew has no filter. A round that ends early says why and stops no other.
    const bundle = 'music_app/static/js/runtime-bundle.js';
    const own = fs.readFileSync(bundle);
    for (const code of ['before', 'redo cure', 'both cures', 'before', 'redo cure', 'both cures']) {
      try {
        fs.writeFileSync(bundle, code === 'both cures' ? own : fs.readFileSync(`tests/py/edits_queue_before/${code === 'before' ? 'bundle' : 'redo/bundle'}.js`));
        await open(`Load the page with the code: ${code}`);
        // parity-check: allow-read-only-measurement-evaluate -- run-only, says which code the page runs
        const loaded = await page.evaluate(() => (typeof window.mountEditsQueueLists === 'function' ? 'both cures'
          : typeof window.readEditsQueueRedonePlace === 'function' ? 'redo cure' : 'before'));
        if (loaded !== code) throw new Error('the page runs the other code');
        await measureAll(code);
      } catch (error) {
        console.log(`[edits-queue-timing] ${code} round ${round} ended early: ${error.message.slice(0, 600)}`);
      }
    }
    for (const code of ['redo cure', 'both cures']) {
    fs.writeFileSync(bundle, code === 'both cures' ? own : fs.readFileSync('tests/py/edits_queue_before/redo/bundle.js'));
    await open('Load the page for the probe');
    // Which calls make the browser lay the page out while Settings opens again, and how large the page is.
    await page.evaluate(() => {
      window.layoutCalls = {};
      const timed = (name, own) => function measured(...given) {
        const from = performance.now();
        const answer = own.apply(this, given);
        const took = performance.now() - from;
        if (took >= 0.5) {
          const who = `${name}: ${new Error().stack.split('\n').slice(2, 6).map((line) => line.trim().split(' ')[1]).join(' < ')}`;
          const entry = window.layoutCalls[who] || (window.layoutCalls[who] = { calls: 0, ms: 0 });
          entry.calls += 1;
          entry.ms = Math.round((entry.ms + took) * 10) / 10;
        }
        return answer;
      };
      const wrap = (holder, names) => names.forEach((name) => {
        const own = Object.getOwnPropertyDescriptor(holder, name);
        const kinds = ['value', 'get', 'set'].filter((kind) => typeof own?.[kind] === 'function');
        kinds.forEach((kind) => { own[kind] = timed(kind === 'set' ? `${name} =` : name, own[kind]); });
        if (kinds.length) Object.defineProperty(holder, name, own);
      });
      wrap(Element.prototype, ['getBoundingClientRect', 'getClientRects', 'clientHeight', 'clientWidth', 'clientTop', 'clientLeft',
        'scrollHeight', 'scrollWidth', 'scrollTop', 'scrollLeft', 'scrollIntoView', 'scrollTo', 'innerHTML', 'insertAdjacentHTML']);
      wrap(HTMLElement.prototype, ['offsetHeight', 'offsetWidth', 'offsetTop', 'offsetLeft', 'offsetParent', 'innerText', 'focus']);
      wrap(Document.prototype, ['elementFromPoint']);
      wrap(CSSStyleDeclaration.prototype, ['getPropertyValue']);
    });
    await settingsModalAppBarActions.closeSettings();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.waitForFirstChanges();
    console.log(`[edits-queue-timing] layout, ${code} ${JSON.stringify(await page.evaluate(() => ({ calls: window.layoutCalls,
      nodes: document.querySelectorAll('*').length, settings: document.querySelectorAll('#utility-modal *').length,
      gallery: document.querySelectorAll('#albums-scroll *').length })))}`);
    }

    // What each layout costs: in the order of the drawing, then of the whole queue at once, then after one pixel changed.
    await open('Load the page to time single layouts');
    // parity-check: allow-read-only-measurement-evaluate -- run-only, times the browser's layouts
    const single = await page.evaluate(() => {
      const native = Element.prototype.getBoundingClientRect;
      const calls = [];
      Element.prototype.getBoundingClientRect = function measured() {
        const from = performance.now();
        const box = native.call(this);
        const ms = performance.now() - from;
        if (ms >= 0.3) calls.push([Math.round(ms * 10) / 10, this.closest('.compact-data-table')?.id || this.className || this.tagName,
          document.querySelectorAll('[data-edits-queue-row]').length]);
        return box;
      };
      const draw = () => { calls.length = 0; editsQueue.drawn = null; const from = performance.now(); renderUtilityEditsQueue(); return { ms: Math.round(performance.now() - from), calls: calls.slice() }; };
      const draws = [draw(), draw(), draw()];
      Element.prototype.getBoundingClientRect = native;
      const tables = document.querySelector('.edits-queue-tables');
      const parent = tables.parentElement;
      const timed = (change) => Array.from({ length: 5 }, () => {
        change();
        const from = performance.now();
        void parent.offsetHeight;
        return Math.round((performance.now() - from) * 10) / 10;
      });
      const spacers = [...tables.querySelectorAll('[data-problematic-virtual-spacer="after"]')];
      const grow = (node) => () => { node.style.height = `${node.getBoundingClientRect().height + 1}px`; };
      const body = tables.querySelector('.compact-data-table-body');
      const styleOnly = timed(() => {});
      return { draws, styleOnly,
        whole: timed(() => { tables.style.display = 'none'; void parent.offsetHeight; tables.style.display = ''; }),
        firstSpacer: timed(grow(spacers[0])), lastSpacer: timed(grow(spacers.at(-1))),
        firstListAgain: timed(() => { const rows = [...body.children]; body.replaceChildren(); void parent.offsetHeight; body.append(...rows); }),
        rows: tables.querySelectorAll('[data-edits-queue-row]').length, lists: spacers.length };
    });
    console.log(`[edits-queue-timing] single layouts ${JSON.stringify(single)}`);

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
