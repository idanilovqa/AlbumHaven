import { expect, test } from '../support/baseFixtures.js';
import { seedMusicBrainzCorrections } from '../helpers/musicbrainzCorrectionsFixture.js';
import { functionCosts } from '../helpers/functionCosts.js';
import { runIsolatedSetupStatement } from '../helpers/postgresProjectionFixture.js';
import { holdBar, readHeadingClick, readPull, watchList, watchSection } from '../helpers/scrollbarDrag.js';

// Big jumps in a large Edits Queue: its scroll bar held and pulled to the middle, the end and back, in Grouped and in
// Flat, and the same pulls in the Problematic Files list, whose list this is. The queue is a full library's (14,200
// albums with about 90,000 changes): the case runs in a job of its own, and the next one restores the database.
const QUEUE_READS = /^\/api\/musicbrainz\/corrections\/(?:edits(?:\/|$)|flat$)/u;
const PULLS = [['middle', 0.5], ['end', 1], ['top', 0], ['end again', 1], ['middle again', 0.5]];
const HELD_STILL_MS = 6000;
const HEADING_ANSWER_MS = 100;
const LONG_TITLE = Array.from({ length: 6 }, () => 'the long way round the quiet harbour').join(', ');

test.use({
  // The scroll bar must be there to be held.
  launchOptions: async ({ launchOptions }, use) => use({ ...launchOptions, ignoreDefaultArgs: ['--hide-scrollbars'] }),
});

test('FTC-MBID-061 the scroll bar of a large Edits Queue held and pulled to the middle, the end and back shows rows at once, in Grouped and in Flat: no empty area stays, and nothing moves while it is held still; a click on a heading, at the top and deep in the queue, opens or closes it in the next frame', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  galleryActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  testArtifacts,
  utilityEditsQueueActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(900_000);
  await managedAppLifecycle.stop();
  try {
    await seedMusicBrainzCorrections({ listedAlbums: 0 });
    // Rows of several heights, as a real library's: every fifth album has song titles that take more than one line.
    await runIsolatedSetupStatement(`update library.local_album_musicbrainz_correction_rows
      set proposed_value = proposed_value || ' (${LONG_TITLE})'
      where album_key like 's4-correction::%' and field = 'title' and track_number in (3, 12)
        and substr(album_key, 16)::int % 5 = 0`);
  } finally {
    await managedAppLifecycle.restart();
  }
  const tab = utilityEditsQueueActions.utilityEditsQueueTab;
  const measured = [];
  const headings = [];
  const costs = [];
  const reads = [];
  page.on('requestfinished', (request) => {
    const { pathname, search } = new URL(request.url());
    const timing = request.timing();
    if (QUEUE_READS.test(pathname)) reads.push({ url: pathname + search, ms: Math.round(timing.responseEnd - timing.requestStart) });
  });

  // Each pull is held still for a while, then the next one begins; then several follow each other without a stop.
  const pullThrough = async (view, scroller, row, controls = null) => {
    const watch = await watchList(page, { scroller, row, controls });
    const bar = await holdBar(page, scroller);
    try {
      const pull = async (name, shares, hold) => {
        reads.length = 0;
        await watch.take();
        for (const share of shares) await bar.pullTo(share);
        const { now, frames, tasks } = await watch.take();
        await page.waitForTimeout(hold);
        const rest = await watch.take();
        measured.push({ view, pull: name, ...readPull({ frames: [...frames, ...rest.frames], tasks: [...tasks, ...rest.tasks] }, now),
          reads: reads.length, slowestReadMs: Math.max(0, ...reads.map(({ ms }) => ms)) });
      };
      for (const [name, share] of PULLS) await pull(name, [share], HELD_STILL_MS);
      await pull('several at once', [1, 0.3, 1, 0, 0.6], HELD_STILL_MS);
    } finally {
      await bar.release();
      await watch.stop();
    }
  };

  // Closes and opens a kind by its heading, twice.
  const clickHeading = async (place, section) => {
    const heading = section.locator(':scope > summary');
    if (place === 'top') await utilityEditsQueueActions.wheelToEnd(-1);
    else await utilityEditsQueueActions.wheelUntilOnScreen(heading);
    const watch = await watchSection(page, { section, row: tab.selectors.row });
    try {
      for (let click = 0; click < 4; click += 1) {
        await page.waitForTimeout(1500);
        await watch.take();
        await heading.click();
        await page.waitForTimeout(1500);
        headings.push({ place, ...readHeadingClick(await watch.take()) });
      }
    } finally {
      await watch.stop();
    }
  };

  try {
    await stepLogger.step('Problematic Files, for comparison: the bar pulled through its list', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady();
      await pullThrough('Problematic Files', utilityProblematicFilesActions.utilityProblematicFilesTab.sidebarList, '[data-problematic-album-key]');
    });
    await stepLogger.step('The Edits Queue in Grouped', async () => {
      await utilityTabBarActions.openTab('edits-queue');
      await utilityEditsQueueActions.expectLoaded();
      await utilityEditsQueueActions.waitForFirstChanges();
      await pullThrough('Grouped', tab.scrollArea, tab.selectors.row, tab.controls);
    });
    await stepLogger.step('A heading clicked deep in the queue, under the long kinds the pulls have read on, and the first one', async () => {
      await clickHeading('deep', tab.kindGroups.last());
      costs.push({ run: 'four clicks on the first heading', ...await functionCosts(page, () => clickHeading('top', tab.kindGroups.first())) });
      headings.length -= 4;
      await clickHeading('top', tab.kindGroups.first());
      costs.push({ run: 'pulls in Grouped', ...await functionCosts(page, () => pullThrough('profile', tab.scrollArea, tab.selectors.row, tab.controls)) });
      measured.length -= PULLS.length + 1;
    });
    await stepLogger.step('The Edits Queue in Flat, read in its stored order', async () => {
      await expect.poll(() => runIsolatedSetupStatement(`select
        (select count(*) from library.local_album_musicbrainz_correction_groups where flat_artist is null and section in ('applied', 'review'))
        || ' without names, ' || (select count(*) from library.musicbrainz_correction_refresh_runs
          where reason = 'flat-order' and completed_at is not null) || ' fill complete'`),
      { message: 'the stored order is complete', timeout: 240_000, intervals: [5000] }).toBe('0 without names, 1 fill complete');
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('edits-queue');
      await utilityEditsQueueActions.expectLoaded();
      await tab.viewButton('Flat').click();
      await expect(tab.viewButton('Flat')).toHaveAttribute('aria-pressed', 'true');
      await utilityEditsQueueActions.waitForFirstChanges();
      await pullThrough('Flat', tab.scrollArea, tab.selectors.row, tab.controls);
    });
  } finally {
    testArtifacts.queueJsonAttachment('scroll-bar-pulls.json', measured);
    testArtifacts.queueJsonAttachment('heading-clicks.json', headings);
    console.log(`[function-costs] ${JSON.stringify(costs)}`);
    console.log(`[heading-clicks] ${JSON.stringify(headings)}`);
    console.log(`[scroll-bar-pulls] ${JSON.stringify(measured)}`);
  }

  const queue = measured.filter(({ view }) => view !== 'Problematic Files');
  expect(queue).toHaveLength(2 * (PULLS.length + 1));
  const comparison = Math.max(...measured.filter(({ view }) => view === 'Problematic Files').map(({ rowsMs }) => rowsMs ?? Infinity));
  for (const { view, pull, ...seen } of queue) {
    const place = `${view}, ${pull}`;
    expect.soft(seen.rowsMs, `${place}: rows are shown`).not.toBeNull();
    expect.soft(seen.rowsMs, `${place}: as fast as in Problematic Files`).toBeLessThanOrEqual(Math.max(200, comparison));
    expect.soft(seen.emptyAtEnd, `${place}: no empty area stays`).toBe(0);
    expect.soft(seen.contentGrewPx, `${place}: the bar does not move while it is held still`).toBeLessThanOrEqual(1);
    expect.soft(seen.scrollMovedPx, `${place}: the list does not scroll while the bar is held still`).toBeLessThanOrEqual(1);
    expect.soft(seen.firstRowMovedPx, `${place}: the rows do not move while the bar is held still`).toBeLessThanOrEqual(1);
    expect.soft(seen.firstRows, `${place}: the first row stays the first`).toBe(1);
  }
  expect(headings.map(({ place, opened }) => `${place} ${opened ? 'opened' : 'closed'}`)).toEqual(
    ['deep', 'top'].flatMap((place) => [`${place} closed`, `${place} opened`, `${place} closed`, `${place} opened`]));
  for (const [index, { place, opened, ...seen }] of headings.entries()) {
    const click = `${place} heading, click ${index % 4 + 1} (${opened ? 'open' : 'close'})`;
    expect.soft(seen.framesBefore, `${click}: answered in the next frame`).toBeLessThanOrEqual(1);
    expect.soft(seen.answeredMs, `${click}: answered at once`).toBeLessThanOrEqual(HEADING_ANSWER_MS);
    if (opened) expect.soft(seen.rowsMs, `${click}: its rows are there`).not.toBeNull();
  }
});
