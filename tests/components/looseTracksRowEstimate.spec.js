const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountLooseTracksShell } = require('./helpers/looseTracksShell.js');

// A Loose Tracks row the browser has not drawn yet takes an estimated height (contain-intrinsic-block-size in
// album-track-table.css). The estimate is the row's content height: the browser adds the row's own padding and
// border. Written as a whole-row height it made a two-line row 61 px until it was drawn and 45 px after, so the
// list was a third too tall, got shorter as it was scrolled, and whatever had been scrolled to moved.
const TRACKS = Array.from({ length: 120 }, (_, index) => ({
  path: `loose-${index}.flac`, filename: `loose-${index}.flac`, title: `Loose ${index}`,
  // Every second track has an artist and so a second line.
  artist: index % 2 ? 'Artist' : '', duration: '3:00',
}));
// The heights drawn rows have today (padding and border included), which the estimate must not change.
const VIEWS = [
  { name: 'desktop width', viewport: { width: 1280, height: 800 }, drawn: { oneLine: 43, twoLine: 45.34 } },
  { name: 'phone width', viewport: { width: 375, height: 812 }, drawn: { oneLine: 43, twoLine: 44.4 } },
];
const SAMPLED_ROWS = 40;

// The last rows of the list, far below anything shown: each row's height, whether it has a second line and whether
// the browser is skipping its contents; with them the height of the whole table.
async function measure(page) {
  return page.evaluate(async (sampled) => {
    for (let frame = 0; frame < 3; frame += 1) await new Promise(resolve => requestAnimationFrame(resolve));
    const rows = Array.from(document.querySelectorAll('[data-track-row-path]'));
    return {
      tableHeight: rows[0].closest('.album-track-table').getBoundingClientRect().height,
      rows: rows.slice(-sampled).map(row => ({
        path: row.dataset.trackRowPath,
        twoLine: row.classList.contains('album-track-table__row--secondary'),
        height: row.getBoundingClientRect().height,
        skipped: !row.firstElementChild.checkVisibility({ contentVisibilityAuto: true }),
      })),
    };
  }, SAMPLED_ROWS);
}

for (const view of VIEWS) {
  test(`a Loose Tracks row not drawn yet is as tall as it is once drawn, at ${view.name}`, async ({ page }) => {
    await page.setViewportSize(view.viewport);
    const errors = await mountLooseTracksShell(page, TRACKS);
    await page.evaluate(() => {
      libraryNonAlbumHydrationCache = { tracks: state.view.library_non_album_tracks, listKey: getLibraryLooseTracksListKey() };
      openNonAlbumModal({ libraryWide: true, syncNavigation: false });
    });
    await expect(page.locator('[data-track-row-path]')).toHaveCount(TRACKS.length);

    const estimated = await measure(page);
    expect(estimated.rows.filter(row => !row.skipped), 'the sampled rows have never been drawn').toEqual([]);
    await page.addStyleTag({ content: '[data-track-row-path] { content-visibility: visible !important; }' });
    const drawn = await measure(page);
    expect(drawn.rows.filter(row => row.skipped), 'every sampled row is drawn now').toEqual([]);

    for (const [kind, twoLine] of [['oneLine', false], ['twoLine', true]]) {
      const pairs = estimated.rows.map((row, index) => ({ path: row.path, twoLine: row.twoLine, estimated: row.height, drawn: drawn.rows[index].height }))
        .filter(row => row.twoLine === twoLine);
      expect(pairs.length, `${kind} rows are sampled`).toBeGreaterThan(10);
      const worst = pairs.reduce((a, b) => (Math.abs(b.estimated - b.drawn) > Math.abs(a.estimated - a.drawn) ? b : a));
      const where = `${kind} at ${view.name}: ${JSON.stringify(worst)}`;
      expect.soft(Math.abs(worst.estimated - worst.drawn), `a row's estimated height is its drawn height, ${where}`).toBeLessThanOrEqual(0.5);
      const furthest = pairs.reduce((a, b) => (Math.abs(b.drawn - view.drawn[kind]) > Math.abs(a.drawn - view.drawn[kind]) ? b : a));
      expect.soft(Math.abs(furthest.drawn - view.drawn[kind]),
        `a drawn row keeps its height of ${view.drawn[kind]} px, ${kind} at ${view.name}: ${JSON.stringify(furthest)}`).toBeLessThanOrEqual(0.5);
    }
    // Each estimate may differ from its row by a fraction of a pixel (line heights are stored in 64ths); over the
    // whole list that stays under two pixels, where it was 16 px for every two-line row.
    expect.soft(Math.abs(estimated.tableHeight - drawn.tableHeight),
      `the list keeps its height when every row is drawn: ${estimated.tableHeight} px estimated, ${drawn.tableHeight} px drawn`).toBeLessThanOrEqual(2);
    expect(errors).toEqual([]);
  });
}
