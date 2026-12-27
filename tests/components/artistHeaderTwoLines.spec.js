const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Owner (ARTIST-HEADER-LABELS, BUGFIX-17, 2026-11-24): the phone artist header is exactly two lines. Line one: the
// name, the "i" and the country, centred on one line, the country never cut. Line two: the album count directly
// under the name, a fat dot and only the top genre, the genre never cut. Controls move to line two before the
// name is ellipsized. Owner (2026-12-01): "no fat dots between genre labels": desktop keeps one fat dot between the
// count and the first shown genre and spaces the genres without dots.
const root = path.join(__dirname, '..', '..');
const runtime = path.join(root, 'music_app/static/js/runtime');
const read = (file) => fs.readFileSync(path.join(runtime, file), 'utf8');
const slice = (source, name) => {
  const start = source.indexOf(`function ${name}(`);
  return source.slice(start, source.indexOf('\n}', start) + 2);
};
const interactions = read('gallery-main-interactions.js');
const SCRIPTS = [
  // The page's own state owner, filled from an artist page's bootstrap view, as renderGalleryMainContext reads it.
  "window.appBootstrap = { getInitialView: () => ({ query: '', selected_artist: '' }) };",
  read('core-state-and-helpers.js'),
  slice(read('markup-format-helpers.js'), 'escapeHtml'),
  fs.readFileSync(path.join(__dirname, '../../music_app/static/js/button-component.js'), 'utf8'),
  read('gallery-main-components.js'),
  slice(interactions, 'renderGalleryMainContext'),
  slice(interactions, 'syncGalleryBarNameFit'),
  'function positionGalleryFamilyPanel() {}',
];
const STYLES = ['appearance-backgrounds.css', 'button-component.css', 'runtime/base-layout.css', 'runtime/utilities.css',
  'runtime/non-album-and-player.css', 'app-chrome.css', 'gallery-main.css', 'mobile-layout.css'];
const ARTISTS = {
  short: { artist: 'Mastodon', albumCount: 9, artist_musicbrainz: { country: 'US', genres: ['Progressive Metal', 'sludge metal', 'stoner metal'] } },
  long: { artist: 'Godspeed You! Black Emperor', albumCount: 12, artist_musicbrainz: { country: 'CA', genres: ['Post-Rock', 'drone', 'experimental'] } },
};
const desktopArtist = (genres) => ({ artist: 'Talk Talk', albumCount: 7, artist_musicbrainz: { country: 'GB', genres } });
const DESKTOP_ARTISTS = {
  ranked: desktopArtist(['art rock', 'pop', 'pop rock']),
  crowded: desktopArtist(Array.from({ length: 24 }, (_, index) => `genre number ${index + 1}`)),
  oversized: desktopArtist(['an extremely long genre label '.repeat(12).trim(), 'pop']),
  none: desktopArtist([]),
};

// Every fat dot rendered in a header line, named by the element that draws it.
function headerDots(line) {
  const rendered = (node) => {
    for (let element = node; element; element = element.parentElement) {
      if (element.hidden || getComputedStyle(element).display === 'none') return false;
    }
    return true;
  };
  return [line, ...line.querySelectorAll('*')].filter(rendered).flatMap((node) => ['::before', '::after']
    .filter((pseudo) => getComputedStyle(node, pseudo).content === '"\u2022"')
    .map((pseudo) => `${node.className}${pseudo}`));
}

// The Gallery instance of partials/gallery-bar.html, filled the way the artist page fills it.
async function mount(page, width, profile) {
  await page.setViewportSize({ width, height: 700 });
  await page.setContent(`<!doctype html><html data-client-profile="${profile}"><body><div class="shell-layout"><main id="shell-main-surface" class="shell-main-surface"></main></div></body></html>`);
  for (const file of STYLES) await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  for (const content of [...SCRIPTS, `window.headerDots = ${headerDots};`]) await page.addScriptTag({ content });
}

async function header(page, { width, buttons, artist, addLater = 0 }) {
  await mount(page, width, 'mobile');
  return page.evaluate(async ({ context, buttons: total, addLater: extra }) => {
    const frames = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    document.getElementById('shell-main-surface').innerHTML = `<header class="gallery-bar" data-gallery-bar data-gallery-bar-instance="gallery" data-gallery-bar-layout="mobile-primary" aria-label="Gallery controls">
      <button type="button" class="button ui-button ui-button--icon ui-button--medium action-button action-button--bare mobile-bar-action" id="mobile-library-button" aria-label="Open library navigation"><span class="ui-button__content action-button__content"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg></span></button>
      ${buildGalleryBarHtml({ contextKind: 'artist', ...context })}</header>`;
    const bar = document.querySelector('[data-gallery-bar]');
    const actions = bar.querySelector('.gallery-bar__actions');
    const button = '<button class="gallery-action-button" type="button" aria-label="Action">A</button>';
    actions.innerHTML = button.repeat(total);
    renderGalleryMainContext(bar, { kind: 'artist', ...context });
    await frames();
    for (let index = 0; index < extra; index += 1) actions.insertAdjacentHTML('beforeend', button);
    await frames();

    const shown = (node) => Boolean(node && !node.closest('[hidden]') && node.getClientRects().length
      && getComputedStyle(node).display !== 'none');
    const box = (node) => {
      const rect = node.getBoundingClientRect();
      return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom, centre: (rect.top + rect.bottom) / 2 };
    };
    const name = bar.querySelector('[data-gallery-context-name]');
    const title = bar.querySelector('.gallery-bar__title');
    const line = bar.querySelector('[data-gallery-context-mobile-summary]');
    const country = [...bar.querySelectorAll('.ui-metadata-pill--country')].filter(shown);
    const genres = [...line.querySelectorAll('.gallery-bar__artist-genre')];
    const genre = genres[0];
    const count = line.querySelector('.gallery-bar__summary-count');
    const buttonsShown = [...actions.children].filter(shown).map(box);
    const actionsLeft = Math.min(...buttonsShown.map((item) => item.left));
    const dots = headerDots(line);
    // The top genre's own width and the room its dot and gaps take, measured whole even when the fit dropped it.
    const genreHidden = genre?.hidden;
    if (genre) genre.hidden = false;
    const genreWidth = genre ? genre.getBoundingClientRect().width : 0;
    const genreLead = genre ? genre.getBoundingClientRect().left - count.getBoundingClientRect().right : 0;
    if (genre) genre.hidden = genreHidden;
    const textNodes = [name, bar.querySelector('.gallery-info-button__glyph'), ...country, count, ...(shown(genre) ? [genre] : [])];
    return {
      name: { ...box(name), clipped: name.scrollWidth > name.clientWidth + 1, rects: name.getClientRects().length, text: name.textContent },
      info: shown(bar.querySelector('[data-artist-info-trigger]')) ? box(bar.querySelector('.gallery-info-button__glyph')) : null,
      title: box(title),
      country: country.map((pill) => ({ ...box(pill), text: pill.textContent, cut: pill.scrollWidth > pill.clientWidth + 1
        || pill.getBoundingClientRect().right > pill.parentElement.getBoundingClientRect().right + 0.5 })),
      line: { ...box(line), labels: [...line.querySelectorAll('.ui-metadata-pill')].map((pill) => pill.textContent) },
      count: { ...box(count), text: count.textContent },
      genre: genre ? { ...box(genre), shown: shown(genre), text: genre.textContent, width: genreWidth, lead: genreLead } : null,
      dots,
      genreCount: genres.length,
      buttons: buttonsShown,
      actionsLeft,
      lineCentres: [...new Set(textNodes.map((node) => Math.round(box(node).centre)))],
      barRight: box(bar).right,
    };
  }, { context: ARTISTS[artist], buttons, addLater });
}

function expectTwoLines(seen, artist) {
  const context = ARTISTS[artist];
  // Line one: the name, the "i" and the whole country, on one centre line.
  expect(seen.name.rects, 'artist name stays on one line').toBe(1);
  expect(seen.info, 'the "i" is shown').not.toBeNull();
  expect(seen.country.map((pill) => pill.text), 'the country shows once, on line one').toEqual([
    new Intl.DisplayNames(['en'], { type: 'region' }).of(context.artist_musicbrainz.country),
  ]);
  const [country] = seen.country;
  expect(country.cut, 'the country is never cut').toBe(false);
  for (const item of [seen.info, country]) expect(Math.abs(item.centre - seen.name.centre)).toBeLessThanOrEqual(1);
  // Line two: the count directly under the name's start, a fat dot and only the top genre.
  expect(seen.line.labels, 'line two carries only the top genre').toEqual([context.artist_musicbrainz.genres[0]]);
  expect(seen.genreCount).toBe(1);
  expect(seen.count.text).toBe(`${context.albumCount} albums`);
  expect(Math.abs(seen.count.left - seen.name.left), 'the count starts under the name').toBeLessThanOrEqual(1);
  expect(seen.count.top, 'the count sits under the name').toBeGreaterThanOrEqual(seen.name.bottom - 4);
  expect(seen.lineCentres.length, 'exactly two text lines').toBe(2);

  const controlsOnLineOne = seen.buttons.every((button) => button.top < seen.name.bottom);
  // Controls moved to line two sit beside the count, top-aligned with it (not centred on it), below the name.
  const controlsOnLineTwo = seen.buttons.every((button) => Math.abs(button.top - seen.count.top) <= 4
    && button.top >= seen.name.bottom - 4);
  expect(controlsOnLineOne || controlsOnLineTwo, 'controls share line one or line two, never a third line').toBe(true);
  if (controlsOnLineOne) {
    expect(seen.name.clipped, 'the name is not ellipsized while controls could move to line two').toBe(false);
    expect(country.right, 'the country stops before the controls').toBeLessThanOrEqual(seen.actionsLeft);
  }
  // The count is never cut; the genre shows whenever line two has room for it, and is never cut.
  const lineTwoRight = controlsOnLineTwo ? seen.actionsLeft : seen.line.right;
  expect(seen.count.right, 'the count is never cut').toBeLessThanOrEqual(Math.min(seen.line.right, lineTwoRight) + 0.5);
  const room = lineTwoRight - seen.count.right - seen.genre.lead >= seen.genre.width;
  if (room) expect(seen.genre.shown, 'the top genre shows where there is room').toBe(true);
  // One fat dot separates the count and the shown genre; a dropped genre leaves no stray dot.
  expect(seen.dots, 'one fat dot, before the shown genre only')
    .toEqual(seen.genre.shown ? ['gallery-bar__artist-genres::before'] : []);
  if (seen.genre.shown) {
    expect(Math.abs(seen.genre.centre - seen.count.centre)).toBeLessThanOrEqual(1);
    expect(seen.genre.right, 'the top genre is never cut').toBeLessThanOrEqual(Math.min(seen.line.right, lineTwoRight) + 0.5);
  }
  return { controlsOnLineOne, controlsOnLineTwo };
}

for (const width of [320, 360, 390, 412, 430, 600]) {
  for (const buttons of [2, 3, 4]) {
    test(`phone artist header is two lines beside ${buttons} buttons at ${width}px`, async ({ page }) => {
      for (const artist of Object.keys(ARTISTS)) {
        await test.step(artist, async () => expectTwoLines(await header(page, { width, buttons, artist }), artist));
      }
    });
  }
}

test('a long artist name moves the controls to line two before it is ellipsized', async ({ page }) => {
  const seen = await header(page, { width: 390, buttons: 3, artist: 'long' });
  expect(expectTwoLines(seen, 'long').controlsOnLineTwo).toBe(true);
  expect(seen.name.right, 'the name runs past where the controls were').toBeGreaterThan(seen.actionsLeft);
});

test('a button that appears later refits the two lines', async ({ page }) => {
  expectTwoLines(await header(page, { width: 390, buttons: 1, artist: 'short', addLater: 3 }), 'short');
});

// Desktop line two: the count, one fat dot, then the ranked genres spaced by a small gap with no dot between them.
// A genre that does not fit before the buttons is dropped whole, never cut, and leaves no stray dot or gap.
async function desktopSummary(page, { width, artist }) {
  await mount(page, width, 'desktop');
  return page.evaluate(async (context) => {
    const frames = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const surface = document.getElementById('shell-main-surface');
    surface.innerHTML = `<header class="gallery-bar" data-gallery-bar data-gallery-bar-instance="gallery" aria-label="Gallery controls">${buildGalleryBarHtml({ contextKind: 'artist', ...context })}</header>`;
    const bar = surface.querySelector('[data-gallery-bar]');
    const actions = bar.querySelector('.gallery-bar__actions');
    actions.innerHTML = '<button class="gallery-action-button" type="button" aria-label="Action">A</button>'.repeat(3);
    renderGalleryMainContext(bar, { kind: 'artist', ...context });
    await frames();
    const line = bar.querySelector('[data-gallery-context-summary]');
    const group = line.querySelector('.gallery-bar__artist-genres');
    const count = line.querySelector('.gallery-bar__summary-count').getBoundingClientRect();
    const limit = Math.min(group.getBoundingClientRect().right,
      ...[...actions.children].map((button) => button.getBoundingClientRect().left));
    const genres = [...group.querySelectorAll('.gallery-bar__artist-genre')];
    const visible = genres.filter((genre) => !genre.hidden && getComputedStyle(genre).display !== 'none');
    const boxes = visible.map((genre) => genre.getBoundingClientRect());
    return {
      dots: headerDots(line),
      total: genres.length,
      shown: visible.map((genre) => genre.textContent),
      gaps: boxes.slice(1).map((item, index) => item.left - boxes[index].right),
      lead: boxes.length ? boxes[0].left - count.right : null,
      groupWidth: group.getBoundingClientRect().width,
      cut: visible.filter((genre, index) => boxes[index].right > limit + 0.5 || genre.scrollWidth > genre.clientWidth + 1)
        .map((genre) => genre.textContent),
    };
  }, DESKTOP_ARTISTS[artist]);
}

test('desktop artist line two has one fat dot before the genres and none between them', async ({ page }) => {
  const seen = await desktopSummary(page, { width: 1280, artist: 'ranked' });
  expect(seen.shown).toEqual(['art rock', 'pop', 'pop rock']);
  expect(seen.dots, 'exactly one fat dot, before the first genre').toEqual(['gallery-bar__artist-genres::before']);
  for (const gap of seen.gaps) expect(Math.abs(gap - 6), 'genres are spaced by a small gap').toBeLessThanOrEqual(0.5);
  expect(seen.lead, 'the dot and its spacing sit between the count and the first genre').toBeGreaterThan(12);
  expect(seen.cut).toEqual([]);
});

test('desktop genres that do not fit are dropped whole and keep one fat dot', async ({ page }) => {
  const seen = await desktopSummary(page, { width: 1024, artist: 'crowded' });
  expect(seen.shown.length, 'some genres show').toBeGreaterThan(1);
  expect(seen.shown.length, 'the genres that do not fit are dropped').toBeLessThan(seen.total);
  expect(seen.dots).toEqual(['gallery-bar__artist-genres::before']);
  for (const gap of seen.gaps) expect(Math.abs(gap - 6)).toBeLessThanOrEqual(0.5);
  expect(seen.cut, 'genres end before the buttons and are never cut').toEqual([]);
});

for (const artist of ['oversized', 'none']) {
  test(`a desktop artist line with no shown genre (${artist}) has no stray dot or gap`, async ({ page }) => {
    const seen = await desktopSummary(page, { width: 1024, artist });
    expect(seen.shown).toEqual([]);
    expect(seen.dots).toEqual([]);
    expect(seen.groupWidth, 'the empty genres group takes no room').toBe(0);
  });
}
