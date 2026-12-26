const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const path = require('node:path');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const STYLES = ['runtime/base-layout.css', 'runtime/non-album-and-player.css', 'runtime/album-artbox-and-gallery-card.css', 'gallery-main.css', 'button-component.css'];
const ORIGIN = 'http://gallery-scroll-hold.test';
const STEP = 120;
// Longer than two title lines on these cards, so with an edition it stands on three lines.
const LONG = 'Lanterns Over the Northern Gate and the Slow Cold Sea Beyond the Last Harbour Lights of Winter';

// The gallery's own grid and cards from the runtime bundle: 90 albums in two columns, one row of them taller than the
// height the gallery estimates for a row it has not drawn yet. From the bottom, scrolling up in steps draws that row
// above the view for the first time.
async function scrollUpPastATallerRow(page, taller) {
  await page.setViewportSize({ width: 1000, height: 700 });
  await page.route(`${ORIGIN}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(`${ORIGIN}/`, (route) => route.fulfill({ contentType: 'text/html', body: `<!doctype html><html><head><style>body{margin:0;font-family:Arial,sans-serif}</style></head><body>
    <div id="albums-scroll" style="height:600px;width:700px;overflow:auto;overflow-anchor:none"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div></body></html>` }));
  await page.goto(`${ORIGIN}/`);
  for (const file of STYLES) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  for (const file of ['button-component.js', 'runtime-bundle.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  return page.evaluate(async ({ taller, step, long }) => {
    const frames = (count) => new Promise((resolve) => {
      const next = (left) => (left ? requestAnimationFrame(() => next(left - 1)) : resolve());
      next(count);
    });
    const TALL = 70;
    const albums = Array.from({ length: 90 }, (_, index) => ({
      key: `album-${String(index).padStart(3, '0')}`,
      name: index === TALL && taller !== 'none' ? long : `Album ${index}`,
      card_edition: index === TALL && taller === 'edition' ? 'Anniversary Edition' : '',
      album_artist: 'Example Band', year: '1994', track_count_preview: 9, total_duration_display: '36m 12s',
    }));
    virtualGrid.setGroups([], [], [{ artist: 'Example Band', albums }], { showArtistSectionHeaders: false });
    await frames(4);
    const scroll = virtualGrid.scrollEl;
    const viewTop = () => scroll.getBoundingClientRect().top;
    const card = (key) => document.querySelector(`.album-card[data-gallery-card-key="${key}"]`);
    const rowHeight = (key) => card(key)?.closest('.album-row').getBoundingClientRect().height ?? null;
    scroll.scrollTop = scroll.scrollHeight;
    await frames(4);
    const tallKey = albums[TALL].key;
    const drawnAtBottom = Boolean(card(tallKey));
    // Each step: the first card in view, and how far it moved on screen. A scroll up by the step moves it down by
    // the step and nothing else.
    const beyondTheScroll = [];
    let rows = null;
    // On past the row for six more steps: the gallery measures it once the scroll rests.
    for (let count = 0, past = 0; count < 60 && past < 6; count += 1, past += rows ? 1 : 0) {
      const held = [...document.querySelectorAll('.album-card[data-gallery-card-key]')].find((element) => element.getBoundingClientRect().bottom - viewTop() >= 1);
      const heldKey = held.getAttribute('data-gallery-card-key');
      const before = held.getBoundingClientRect().top;
      scroll.scrollTop -= step;
      scroll.dispatchEvent(new Event('scroll'));
      await frames(4);
      beyondTheScroll.push(Math.round((card(heldKey).getBoundingClientRect().top - before - step) * 100) / 100);
      if (!rows && card(tallKey)) rows = { taller: rowHeight(tallKey), tallerBottom: card(tallKey).closest('.album-row').getBoundingClientRect().bottom - viewTop(), other: rowHeight(heldKey), edition: card(tallKey).querySelector('.album-title-button').dataset.galleryEditionLine || '' };
    }
    return { drawnAtBottom, rows, beyondTheScroll };
  }, { taller, step: STEP, long: LONG });
}

for (const [taller, title, extraLines] of [
  ['title', 'a row with a two-line title', 1],
  ['edition', 'a row whose card has its edition on a third line', 2],
]) {
  test(`scrolling up to ${title} first drawn above the view moves the held card by the scroll alone`, async ({ page }) => {
    const { drawnAtBottom, rows, beyondTheScroll } = await scrollUpPastATallerRow(page, taller);
    expect(drawnAtBottom, 'the taller row is not drawn while the gallery is at its bottom').toBe(false);
    expect(rows, 'the taller row was drawn on the way up').not.toBeNull();
    expect(rows.tallerBottom, 'it was first drawn above the view').toBeLessThanOrEqual(0);
    // It is taller than the others by its extra title lines, so the gallery's estimate for it was short.
    expect(rows.taller - rows.other).toBeGreaterThan(15 * extraLines);
    if (taller === 'edition') expect(rows.edition).toBe('below');
    const jump = beyondTheScroll.reduce((worst, moved) => (Math.abs(moved) > Math.abs(worst) ? moved : worst), 0);
    expect(Math.abs(jump), `the held card jumped ${jump} px beyond the scroll (steps: ${beyondTheScroll.join(', ')})`).toBeLessThanOrEqual(1);
  });
}

test('scrolling up through rows of one height moves the held card by the scroll alone', async ({ page }) => {
  const { rows, beyondTheScroll } = await scrollUpPastATallerRow(page, 'none');
  expect(rows.taller).toBe(rows.other);
  expect(beyondTheScroll.every((moved) => Math.abs(moved) <= 1), `steps: ${beyondTheScroll.join(', ')}`).toBe(true);
});
