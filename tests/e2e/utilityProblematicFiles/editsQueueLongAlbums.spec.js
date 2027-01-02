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
    // Run-only: the four openings below take their own time.
    testInfo.setTimeout(performanceTestTimeout(480000));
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

    // Run-only, never merged: how the queue opens the first time, with Settings opened again, after another tab, and
    // after another tab once many pages were read. Printed, judged by nobody.
    const readsEnded = async () => {
      let known = -1;
      await expect.poll(() => {
        const quiet = !reads.open.size && reads.started === known;
        known = reads.started;
        return quiet;
      }, { message: 'the queue reads nothing more', intervals: [300], timeout: 30000 }).toBe(true);
    };
    const watchBuilt = async () => {
      // parity-check: allow-read-only-measurement-evaluate -- count what an opening puts on the page
      const held = await page.evaluateHandle(() => {
        const counted = { rows: 0, lists: 0, loading: 0 };
        const observer = new MutationObserver((records) => {
          for (const record of records) {
            for (const node of record.addedNodes) {
              if (/Loading the Edits Queue/u.test(node.textContent || '')) counted.loading += 1;
              if (node.nodeType !== 1) continue;
              const all = (selector) => (node.matches(selector) ? 1 : 0) + node.querySelectorAll(selector).length;
              counted.rows += all('[data-edits-queue-row]');
              counted.lists += all('[data-edits-queue-kind-group]');
            }
          }
        });
        observer.observe(document.body, { childList: true, subtree: true });
        return { counted, observer };
      });
      // parity-check: allow-read-only-measurement-evaluate -- give what the count above holds
      return () => held.evaluate(({ counted, observer }) => {
        observer.disconnect();
        return { ...counted, mounted: document.querySelectorAll('[data-edits-queue-row]').length };
      });
    };
    const opening = async (label, action) => stepLogger.step(`Four openings: ${label}`, async () => {
      await readsEnded();
      const readsBefore = reads.started;
      const built = await watchBuilt();
      const measured = await measureInteractionToPaint(page, action, () => utilityEditsQueueActions.waitForFirstChanges());
      await readsEnded();
      const counts = await built();
      const frame = measured.longFrames?.[0];
      console.log(`[four-openings] ${label}: ${Math.round(measured.durationMs)} ms to the first rows; longest task `
        + `${Math.round(measured.maxLongTaskMs)} ms of ${measured.longTaskCount}; longest frame ${frame ? `${frame.durationMs} ms `
        + `(script ${frame.scriptMs}, style and layout from ${frame.styleAndLayoutStartMs})` : 'none over 50 ms'}; `
        + `${counts.rows} rows built in ${counts.lists} kinds put on the page, ${counts.mounted} rows on the page after; `
        + `the loading text put on the page ${counts.loading} times; ${reads.started - readsBefore} reads`);
      console.log(`[reads] ${label}: ${pageReads.splice(0).join(' | ') || 'none'}`);
    });
    const { utilityEditsQueueTab: tab } = utilityEditsQueueActions;
    const rowButton = (id, name) => tab.rowById(id).getByRole('button', { name, exact: true });
    const queueRead = () => page.waitForResponse((response) => new URL(response.url()).pathname === QUEUE_PATHNAME, { timeout: 60000 });
    const firstRowIds = async (kind, count) => {
      await tab.kindSummary(kind).scrollIntoViewIfNeeded();
      await expect(tab.kindRows(kind).nth(count - 1)).toBeVisible();
      return Promise.all(Array.from({ length: count }, (_, index) => tab.kindRows(kind).nth(index).getAttribute('data-edits-queue-row')));
    };
    // Run-only: where the list stands around a press.
    const place = async (label, id) => {
      // parity-check: allow-read-only-measurement-evaluate -- read where the list stands around a press
      const seen = await page.evaluate((rowId) => {
        const rows = [...document.querySelectorAll('[data-edits-queue-row]')];
        const album = (row) => { try { return JSON.parse(row.getAttribute('data-edits-queue-row').replace(/^finished:/u, ''))[0]; } catch { return '?'; } };
        const own = rows.find((row) => row.getAttribute('data-edits-queue-row') === rowId);
        let scroller = rows[0]?.parentElement || null;
        while (scroller && !(scroller.scrollHeight > scroller.clientHeight + 1 && /auto|scroll/u.test(getComputedStyle(scroller).overflowY))) scroller = scroller.parentElement;
        const pressed = album({ getAttribute: () => rowId });
        return { scrollTop: scroller ? Math.round(scroller.scrollTop) : null, scrollHeight: scroller ? scroller.scrollHeight : null,
          drawn: rows.length, first: rows.length ? album(rows[0]) : null, last: rows.length ? album(rows[rows.length - 1]) : null,
          albumRowsDrawn: rows.filter((row) => album(row) === pressed).length,
          rowTop: own ? Math.round(own.getBoundingClientRect().top) : null,
          buttons: own ? [...own.querySelectorAll('button')].map((button) => button.textContent.trim()).join('/') : null };
      }, id);
      console.log(`[row-place] ${label}: ${JSON.stringify(seen)}`);
      // parity-check: allow-read-only-measurement-evaluate -- each kind's list around a press
      const kinds = await page.evaluate(() => {
        const state = typeof editsQueue === 'undefined' ? null : editsQueue;
        return [...document.querySelectorAll('[data-edits-queue-kind-group]')].map((group) => {
          const kind = group.getAttribute('data-edits-queue-kind-group');
          const box = group.getBoundingClientRect();
          const known = group.dataset.runOnlySeen === '1';
          group.dataset.runOnlySeen = '1';
          const pages = state ? Object.entries(state.pages || {}).filter(([key]) => key.endsWith(`:${kind}`))
            .map(([key, page]) => `${key}=${(page.rows || []).length}${page.nextAfter ? '+' : ''}`).join(',') : 'state not global';
          return `${kind}: top ${Math.round(box.top)} height ${Math.round(box.height)} drawn ${group.querySelectorAll('[data-edits-queue-row]').length}`
            + ` loaded ${pages} ${known ? 'same node' : 'NEW node'}`;
        });
      });
      console.log(`[kinds] ${label}:\n  ${kinds.join('\n  ')}`);
      console.log(`[reads] ${label}: ${pageReads.splice(0).join(' | ') || 'none'}`);
    };
    // Run-only: every read of the queue, and who in the page asked for it.
    const pageReads = [];
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (url.pathname.startsWith('/api/musicbrainz/corrections')) pageReads.push(`${request.method()} ${url.pathname.replace('/api/musicbrainz/corrections', '')}${url.search.slice(0, 160)}`);
    });
    page.on('console', (message) => { if (message.text().startsWith('[page-ask]')) console.log(message.text()); });
    // parity-check: allow-read-only-measurement-evaluate -- trace who asks for a page of the queue
    const traceAsks = () => {
      const send = window.fetch;
      window.fetch = function traced(input, ...rest) {
        const url = String(input?.url || input);
        if (url.includes('/api/musicbrainz/corrections/edits')) {
          console.log(`[page-ask] ${url.slice(0, 200)}\n${String(new Error('asked').stack).split('\n').slice(2, 14).join('\n')}`);
        }
        return send.call(this, input, ...rest);
      };
    };
    await page.evaluate(traceAsks);
    // Also in a page loaded anew (the openings load it again).
    await page.addInitScript(traceAsks);
    const decide = async (id, name, kind) => {
      await tab.rowById(id).scrollIntoViewIfNeeded();
      const tops = async () => [(await tab.rowById(id).boundingBox())?.y, (await tab.kindSummary(kind).boundingBox())?.y];
      await place(`before ${name} of ${id}`, id);
      const before = await tops();
      const counted = queueRead();
      await rowButton(id, name).click();
      await (await counted).finished();
      const after = await tops();
      await place(`after the answer to ${name}`, id);
      await readsEnded();
      await place(`settled after ${name}`, id);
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
      const startedAt = Date.now();
      const first = await relationJournalAlbumsLeft();
      await expect.poll(relationJournalAlbumsLeft, { message: 'the relation journal is replayed', intervals: [500], timeout: 180000 }).toBe(0);
      console.log(`[relation-journal] ${first} albums left to replay before the timed presses, waited ${Date.now() - startedAt} ms`);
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

    const toQueue = () => utilityTabBarActions.openTab('edits-queue');
    await galleryActions.goto('/');
    reads.open.clear();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await opening('first opening', toQueue);
    const again = async () => {
      await settingsModalAppBarActions.closeSettings();
      await settingsModalAppBarActions.openSettings();
      await toQueue();
    };
    await opening('Settings opened again', again);
    await utilityTabBarActions.openTab('log-history');
    await opening('after another tab', toQueue);
    const pagesBefore = reads.started;
    for (let turn = 0; turn < 40 && reads.started - pagesBefore < 12; turn += 1) {
      await utilityEditsQueueActions.wheelDown(3);
      await readsEnded();
    }
    console.log(`[four-openings] scrolled until ${reads.started - pagesBefore} more pages were read`);
    await utilityTabBarActions.openTab('log-history');
    await opening('after another tab, many pages read', toQueue);
    await opening('Settings opened again, many pages read', again);
    await utilityEditsQueueActions.wheelToEnd(-1);
    await readsEnded();
    requests.splice(0);

    // Run-only: the same two presses once more, after the openings.
    await stepLogger.step('After the openings: approve one waiting change of an album and undo the other', async () => {
      const [undoneLater, approvedLater] = await firstRowIds('placeholder', 2);
      await decide(approvedLater, 'Approve', 'placeholder');
      await decide(undoneLater, 'Undo', 'placeholder');
      await expect(rowButton(undoneLater, 'Redo'), 'after the openings an undone change keeps its place').toBeEnabled();
    });

    // Run-only, never merged: what a Redo and a turn of the wheel cost as the page is, and under three conditions
    // that each take one suspected cost away. Printed, judged by nobody; no condition is a cure.
    await stepLogger.step('Point 9: Redo and scrolling, as the page is and under three conditions', async () => {
      const said = (measured) => {
        const frame = measured.longFrames?.[0];
        return `${Math.round(measured.durationMs)} ms, longest task ${Math.round(measured.maxLongTaskMs)} ms, longest frame ${
          frame ? `${frame.durationMs} ms (script ${frame.scriptMs}, style and layout from ${frame.styleAndLayoutStartMs})` : 'none over 50 ms'}`;
      };
      const conditions = [['as the page is', ''],
        ['the page behind Settings not laid out', '#shell-main-surface { content-visibility: hidden !important; }'],
        ['each kind its own layout and style root', '[data-edits-queue-kind-body] { contain: layout style !important; }'],
        ['kinds off the screen not laid out', '[data-edits-queue-kind-group] { content-visibility: auto !important; contain-intrinsic-size: auto 600px !important; }']];
      const [row] = await firstRowIds('case', 1);
      for (const [label, css] of conditions) {
        const style = css ? await page.addStyleTag({ content: css }) : null;
        await tab.rowById(row).scrollIntoViewIfNeeded();
        for (let turn = 1; turn <= 3; turn += 1) {
          const undone = queueRead();
          await rowButton(row, 'Undo').click();
          await (await undone).finished();
          await expect(rowButton(row, 'Redo')).toBeEnabled();
          await readsEnded();
          const counted = queueRead();
          const measured = await measureInteractionToPaint(page, () => rowButton(row, 'Redo').click(), async () => {
            await expect(rowButton(row, 'Undo')).toBeEnabled();
          }, { settle: async () => { await (await counted).finished(); } });
          console.log(`[point-9] Redo ${turn}, ${label}: ${said(measured)}`);
          await readsEnded();
        }
        await tab.scrollArea.hover();
        for (let turn = 1; turn <= 4; turn += 1) {
          const { top } = await utilityEditsQueueActions.readScroll();
          const measured = await measureInteractionToPaint(page, () => page.mouse.wheel(0, turn % 2 ? 1500 : -1500), async () => {
            await expect.poll(async () => (await utilityEditsQueueActions.readScroll()).top).not.toBe(top);
          });
          console.log(`[point-9] wheel ${turn}, ${label}: ${said(measured)}`);
          await readsEnded();
        }
        // parity-check: allow-read-only-measurement-evaluate -- take the condition's style away again
        if (style) await style.evaluate((node) => node.remove());
      }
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
