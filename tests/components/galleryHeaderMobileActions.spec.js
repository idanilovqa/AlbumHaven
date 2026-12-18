const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('@playwright/test');

// Owner (11-08): on mobile the gallery buttons (Artist Family, View, Album types) sit on the name row when the
// whole name fits there; a longer name is printed in full and the buttons move under it.
const root = path.join(__dirname, '..', '..');
// The production info glyph, from the shared icon set.
const { renderIconSvg } = require('../../music_app/static/js/button-component.js');
const source = fs.readFileSync(path.join(root, 'music_app/static/js/runtime/gallery-main-interactions.js'), 'utf8');
const start = source.indexOf('function syncGalleryBarNameFit(');
const fitSource = source.slice(start, source.indexOf('\n}', start) + 2);

const header = (name, genres) => `<main class="shell-main-surface" style="display:block">
  <header class="gallery-bar" data-gallery-bar data-gallery-bar-instance="gallery" data-gallery-bar-layout="mobile-primary" data-gallery-context-kind="artist">
    <button class="action-button mobile-bar-action" id="mobile-library-button" aria-label="Open library navigation"></button>
    <div class="gallery-bar__context"><div class="gallery-bar__title"><span data-gallery-context-name>${name}</span><button class="gallery-info-button" data-artist-info-trigger="1" aria-label="Information">${renderIconSvg('info', { className: 'gallery-info-button__glyph ui-icon--info' })}</button><span class="gallery-bar__artist-metadata" data-gallery-context-metadata><span class="gallery-bar__artist-country"><span class="ui-metadata-pill ui-metadata-pill--country">Russia</span></span></span><span class="gallery-bar__artist-divider gallery-divider__line" hidden></span><span class="gallery-bar__artist-total" hidden></span></div><span class="gallery-bar__artist-mobile-summary" data-gallery-context-mobile-summary><span class="gallery-bar__summary-count">9 albums</span><span class="gallery-bar__artist-genres"><span class="gallery-bar__artist-genre"><span class="ui-metadata-pill ui-metadata-pill--gold ui-metadata-pill--genre">${genres[0]}</span></span></span></span><span class="gallery-bar__summary" data-gallery-context-summary><span class="gallery-bar__summary-count">9 albums</span><span class="gallery-bar__artist-genres">${genres.map((genre) => `<span class="gallery-bar__artist-genre"><span class="ui-metadata-pill ui-metadata-pill--gold ui-metadata-pill--genre">${genre}</span></span>`).join('')}</span></span></div>
    <div class="gallery-bar__actions"><button class="gallery-action-button" aria-label="Artist family">F</button><button class="gallery-action-button" aria-label="View">V</button><button class="gallery-action-button" aria-label="Album types">T</button></div>
  </header></main>`;

async function mount(page, name, width = 390, genres = ['Rock', 'Pop']) {
  await page.setViewportSize({ width, height: 844 });
  await page.setContent(`<!doctype html><html><body>${header(name, genres)}</body></html>`);
  for (const file of ['base.css', 'app-chrome.css', 'button-component.css', 'gallery-main.css', 'mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ content: fitSource });
  return page.evaluate(() => {
    const bar = document.querySelector('[data-gallery-bar-instance="gallery"]');
    const name = bar.querySelector('[data-gallery-context-name]');
    const title = bar.querySelector('.gallery-bar__title');
    const info = bar.querySelector('.gallery-info-button');
    const desktopCountry = bar.querySelector('.gallery-bar__artist-metadata .gallery-bar__artist-country');
    const mobileSummary = bar.querySelector('.gallery-bar__artist-mobile-summary');
    const genres = [...mobileSummary.querySelectorAll('.gallery-bar__artist-genre')];
    const count = mobileSummary.querySelector('.gallery-bar__summary-count');
    syncGalleryBarNameFit(bar, name);
    const box = (node) => node.getBoundingClientRect();
    return {
      wrapping: bar.classList.contains('is-name-wrapping'),
      controlsBelow: bar.classList.contains('is-controls-below'),
      nameTop: box(name).top, nameBottom: box(name).bottom,
      actionsTop: box(bar.querySelector('.gallery-bar__actions')).top,
      actionsBottom: box(bar.querySelector('.gallery-bar__actions')).bottom,
      nameRight: box(name).right, actionsLeft: box(bar.querySelector('.gallery-bar__actions')).left,
      nameFull: name.scrollWidth <= name.clientWidth + 1,
      titleGridRow: getComputedStyle(title).gridRowStart,
      titleAlignment: getComputedStyle(title).alignItems,
      nameCenter: (box(name).top + box(name).bottom) / 2,
      infoCenter: (box(info).top + box(info).bottom) / 2,
      desktopCountryCenter: (box(desktopCountry).top + box(desktopCountry).bottom) / 2,
      desktopCountryDot: getComputedStyle(desktopCountry, '::before').content,
      mobileSummaryTop: box(mobileSummary).top,
      countCenter: (box(count).top + box(count).bottom) / 2,
      countryCut: desktopCountry.scrollWidth > desktopCountry.clientWidth + 1,
      countryRight: box(desktopCountry).right,
      labelOrder: [...mobileSummary.querySelectorAll('.gallery-bar__summary-count, .gallery-bar__artist-country, .gallery-bar__artist-genre')].map((node) => node.textContent.trim()),
      genreTops: genres.filter((genre) => !genre.hidden).map((genre) => box(genre).top),
      genreCenters: genres.filter((genre) => !genre.hidden).map((genre) => (box(genre).top + box(genre).bottom) / 2),
      genreRights: genres.filter((genre) => !genre.hidden).map((genre) => box(genre).right),
      visibleGenreCount: genres.filter((genre) => !genre.hidden && box(genre).width > 0).length,
      metadataBottom: box(mobileSummary).bottom,
      metadataHeight: box(mobileSummary).height,
      metadataRight: box(mobileSummary).right,
      nameLeft: box(name).left,
    };
  });
}

test('a short gallery name shares its row with the gallery buttons on mobile', async ({ page }) => {
  const layout = await mount(page, 'Yes');
  expect(layout.wrapping).toBe(false);
  expect(layout.actionsTop).toBeLessThan(layout.nameBottom);
  expect(layout.actionsLeft).toBeGreaterThanOrEqual(layout.nameRight);
  expect(layout.nameFull).toBe(true);
});

test('an artist takeover keeps the album count below the aligned artist and info button', async ({ page }) => {
  const layout = await mount(page, 'Neal Morse');
  expect(layout.titleGridRow).toBe('1');
  expect(layout.titleAlignment).toBe('center');
  expect(Math.abs(layout.infoCenter - layout.nameCenter)).toBeLessThanOrEqual(1);
  // The count's line box tucks up to 4px under the name's, as on every phone header.
  expect(layout.mobileSummaryTop).toBeGreaterThanOrEqual(layout.nameBottom - 4);
  expect(Math.abs(layout.desktopCountryCenter - layout.nameCenter)).toBeLessThanOrEqual(1);
  expect(layout.genreTops.every((top) => top >= layout.mobileSummaryTop)).toBe(true);
  expect(layout.labelOrder).toEqual(['9 albums', 'Rock']);
});

test('desktop aligns artist, info, and country without a separator dot', async ({ page }) => {
  const layout = await mount(page, 'Neal Morse', 1200);
  expect(Math.abs(layout.infoCenter - layout.nameCenter)).toBeLessThanOrEqual(1);
  expect(Math.abs(layout.desktopCountryCenter - layout.nameCenter)).toBeLessThanOrEqual(1);
  expect(layout.desktopCountryDot).toBe('none');
});

// Owner (ARTIST-HEADER-LABELS, BUGFIX-17, 2026-11-24): exactly two lines that never wrap. Line one ends with the whole
// country; line two is the count, a fat dot and only the top genre.
test('mobile keeps the country on the name line and the top genre after the count', async ({ page }) => {
  const layout = await mount(page, 'Yes', 390, ['Rock', 'Pop']);
  expect(layout.labelOrder).toEqual(['9 albums', 'Rock']);
  expect(Math.abs(layout.desktopCountryCenter - layout.nameCenter)).toBeLessThanOrEqual(1);
  expect(layout.countryCut).toBe(false);
  expect(layout.visibleGenreCount).toBe(1);
  expect(Math.abs(layout.genreCenters[0] - layout.countCenter)).toBeLessThanOrEqual(1);
  await expect(page.locator('[data-gallery-bar-instance="gallery"]')).toHaveScreenshot('gallery-header-mobile-two-lines.png', { animations: 'disabled' });
});

test('mobile never wraps the labels: a genre without room is dropped whole and the header stays two lines', async ({ page }) => {
  const layout = await mount(page, 'Yes', 320, ['Progressive rock', 'Art rock', 'Symphonic rock']);
  expect(layout.metadataHeight).toBeLessThanOrEqual(20);
  expect(layout.countryCut).toBe(false);
  expect(layout.countryRight).toBeLessThanOrEqual(layout.controlsBelow ? Infinity : layout.actionsLeft);
  expect(layout.genreRights.every((right) => right <= Math.min(layout.metadataRight, layout.controlsBelow ? layout.actionsLeft : Infinity) + 0.5)).toBe(true);
  // The controls sit on line one or beside the count on line two, top-aligned with it; never a third line.
  expect(layout.controlsBelow ? Math.abs(layout.actionsTop - layout.mobileSummaryTop) <= 4 : layout.actionsTop < layout.nameBottom).toBe(true);
  await expect(page.locator('[data-gallery-bar-instance="gallery"]')).toHaveScreenshot('gallery-header-mobile-two-lines-narrow.png', { animations: 'disabled' });
});

test('artist controls move down before a fitting artist name is ellipsized on mobile', async ({ page }) => {
  const layout = await mount(page, 'The Neal Morse Band');
  expect(layout.controlsBelow).toBe(true);
  expect(layout.wrapping).toBe(false);
  expect(layout.nameFull).toBe(true);
  expect(layout.actionsTop).toBeGreaterThanOrEqual(layout.nameBottom - 1);
  // The controls share line two with the count, top-aligned beside it; the count sits right under the name (its line
  // box tucks up to 4px under the name's) and the header stays two lines.
  expect(layout.mobileSummaryTop).toBeGreaterThanOrEqual(layout.nameBottom - 4);
  expect(Math.abs(layout.actionsTop - layout.mobileSummaryTop)).toBeLessThanOrEqual(4);
});
