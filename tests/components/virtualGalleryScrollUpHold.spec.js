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
async function openGallery(page) {
  await page.setViewportSize({ width: 1000, height: 700 });
  await page.route(`${ORIGIN}/**`, (route) => route.fulfill({ status: 404, body: '' }));
  await page.route(`${ORIGIN}/`, (route) => route.fulfill({ contentType: 'text/html', body: `<!doctype html><html><head><style>body{margin:0;font-family:Arial,sans-serif}</style></head><body>
    <div id="albums-scroll" style="height:600px;width:700px;overflow:auto;overflow-anchor:none"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div></body></html>` }));
  await page.goto(`${ORIGIN}/`);
  for (const file of STYLES) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  for (const file of ['button-component.js', 'runtime-bundle.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
}

async function scrollUpPastATallerRow(page, taller) {
  await openGallery(page);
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

// Holding the card must not leave the gallery drawn away from its place. The gallery shifts its content by a
// "visual phase" for what the browser rounds off a scroll position; anything more is content off its layout.
async function phaseAfter(page, { firstTallAlbum, stepsUp }) {
  await openGallery(page);
  return page.evaluate(async ({ firstTallAlbum, stepsUp, long }) => {
    const frames = (count) => new Promise((resolve) => {
      const next = (left) => (left ? requestAnimationFrame(() => next(left - 1)) : resolve());
      next(count);
    });
    const albums = Array.from({ length: 90 }, (_, index) => ({
      key: `album-${String(index).padStart(3, '0')}`, name: index >= firstTallAlbum ? long : `Album ${index}`,
      album_artist: 'Example Band', year: '1994', track_count_preview: 9, total_duration_display: '36m 12s',
    }));
    virtualGrid.setGroups([], [], [{ artist: 'Example Band', albums }], { showArtistSectionHeaders: false });
    await frames(4);
    const scroll = virtualGrid.scrollEl;
    // One jump to the end, as the End key or the scroll bar makes: the cards drawn before it are left far above.
    scroll.scrollTop = scroll.scrollHeight;
    await frames(6);
    // At rest the gallery measures the rows at the end; the ones above them are still estimates.
    await new Promise((resolve) => setTimeout(resolve, 300));
    for (let step = 0; step < stepsUp; step += 1) {
      scroll.scrollTop -= 4;
      scroll.dispatchEvent(new Event('scroll'));
      await frames(3);
    }
    await new Promise((resolve) => setTimeout(resolve, 400));
    await frames(4);
    const view = scroll.getBoundingClientRect();
    const shift = getComputedStyle(document.getElementById('artist-groups')).translate.split(/\s+/)[1];
    return {
      phase: shift ? Number.parseFloat(shift) : 0,
      cardsInView: [...document.querySelectorAll('.album-card')].filter((card) => {
        const box = card.getBoundingClientRect();
        return box.bottom > view.top && box.top < view.bottom;
      }).length,
    };
  }, { firstTallAlbum, stepsUp, long: LONG });
}

test('a jump to the end of a gallery whose rows are taller than estimated leaves it drawn in its place', async ({ page }) => {
  const { phase, cardsInView } = await phaseAfter(page, { firstTallAlbum: 0, stepsUp: 0 });
  expect(Math.abs(phase), `the gallery is drawn ${phase} px away from its place`).toBeLessThanOrEqual(1);
  expect(cardsInView).toBeGreaterThan(0);
});

test('small steps up from the end past rows first drawn above the view leave no more than the rounding', async ({ page }) => {
  const { phase, cardsInView } = await phaseAfter(page, { firstTallAlbum: 70, stepsUp: 60 });
  expect(Math.abs(phase), `the gallery is drawn ${phase} px away from its place`).toBeLessThanOrEqual(1);
  expect(cardsInView).toBeGreaterThan(0);
});
