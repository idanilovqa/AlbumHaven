const { test, expect } = require('./sdk');

// The artist info panel follows its own "i" while the gallery scrolls: it moves
// from a divider "i" to the gallery header "i" when that artist becomes the
// header context, back to the divider when the artist leaves the header, and
// closes once no "i" of its artist is on screen. Drives the production scroll
// owner (initGalleryMain) and header context renderer on real builder markup.
const ARTISTS = ['Alpha Fixture Band', 'Beta Single Release', 'Gamma Rating Set', 'Delta Signal Guest',
  'Epsilon Signal Lead', 'Zeta Fixture'];
// Album counts shaped like the functional fixture's first artists: a one-album section sits between two multi-row
// sections.
const ALBUM_COUNTS = [10, 1, 8, 13, 12, 9];
const BIOGRAPHY = 'Fixture artist biography sentence that fills the summary. '.repeat(12).trim();

// The library page's own shell, gallery and scroll owner over six artists.
async function mountGallery(mount, { width = 1440, height = 900 } = {}) {
  const { page } = await mount('ArtistInfoOverlay', {
    fixture: 'ArtistInfoOverlay/gallery', modules: ['js/runtime/virtual-artist-grid.js'], viewport: { width, height },
    backend: (b) => {
      b.get('/api/account/appearance/selection-accent').json({});
      b.get('/home-data').hold();
      b.get('/album-details').hold();
    },
  });
  await page.evaluate(({ artists, counts, biography }) => {
    const groups = artists.map((artist, artistIndex) => ({
      artist, artist_summary: biography,
      albums: Array.from({ length: counts[artistIndex] }, (_, index) => ({
        key: `${artist}-${index}`, name: `${artist} ${index}`, album_artist: artist, year: '2001', track_count: 1, root_provenance: { categories: ['main'] },
      })),
    }));
    Object.assign(state.view, { selected_artist: '', query: '', artist_groups: groups, primary_artist_groups: groups, family_artist_groups: [],
      artist_count: groups.length, album_count: counts.reduce((sum, count) => sum + count, 0) });
    document.getElementById('library-loader').hidden = true;
    document.getElementById('albums-scroll').hidden = false;
    renderArtistGroups();
    initGalleryMain();
    document.addEventListener('click', event => handleGalleryMainClick(event));
  }, { artists: ARTISTS, counts: ALBUM_COUNTS, biography: BIOGRAPHY });
  return page;
}

async function scrollGallery(page, top) {
  await page.locator('#albums-scroll').evaluate((scroll, value) => { scroll.scrollTop = value; }, top);
  // One frame for the scroll owner, one for layout to settle.
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

const sectionTop = (page, index) => page.evaluate(i => virtualGrid.sections[i].top, index);

async function readPanel(page) {
  return page.evaluate(() => {
    const panel = document.querySelector('[data-artist-info-overlay]');
    const open = !panel.hidden && panel.getAttribute('aria-hidden') !== 'true';
    const anchor = document.querySelector('[data-artist-info-trigger].trigger-anchor-open');
    const anchorBounds = anchor?.getBoundingClientRect();
    const panelBounds = panel.getBoundingClientRect();
    return {
      open,
      header: document.querySelector('[data-gallery-context-name]').textContent,
      panelArtist: panel.querySelector('h2')?.textContent || '',
      anchorArtist: anchor?.dataset.artist || null,
      anchorInHeader: Boolean(anchor?.closest('[data-gallery-bar-instance="gallery"]')),
      // The panel hangs from its trigger: its top meets the trigger's bottom edge.
      joined: Boolean(anchorBounds) && Math.abs(panelBounds.top - (anchorBounds.bottom - 1)) <= 1.5,
      anchorVisible: Boolean(anchorBounds) && anchorBounds.bottom > 0 && anchorBounds.top < innerHeight - 60,
    };
  });
}

async function openFromDivider(page, artist) {
  await page.locator(`.family-artist-header[data-scroll-artist="${artist}"] [data-artist-info-trigger]`).click();
  await expect.poll(async () => (await readPanel(page)).open).toBe(true);
}

test('the panel follows its divider "i", then re-anchors to the header "i" when its artist becomes the header', async ({ mount }) => {
  const page = await mountGallery(mount);
  const second = await sectionTop(page, 1);
  await scrollGallery(page, second - 500);
  await openFromDivider(page, ARTISTS[1]);
  let panel = await readPanel(page);
  expect(panel).toMatchObject({ panelArtist: ARTISTS[1], anchorArtist: ARTISTS[1], anchorInHeader: false, joined: true });
  // The divider moves up but stays below the header: the panel moves with it.
  await scrollGallery(page, second - 340);
  panel = await readPanel(page);
  expect(panel).toMatchObject({ open: true, anchorArtist: ARTISTS[1], anchorInHeader: false, joined: true });
  // The divider's label passes the header: the header now names the artist and owns the panel.
  await scrollGallery(page, second + 60);
  panel = await readPanel(page);
  expect(panel).toMatchObject({ open: true, header: ARTISTS[1], anchorArtist: ARTISTS[1], anchorInHeader: true, joined: true });
});

test('the panel returns from the header "i" to the divider "i" when its artist moves back below the header', async ({ mount }) => {
  const page = await mountGallery(mount);
  await scrollGallery(page, await sectionTop(page, 1) + 60);
  await expect.poll(async () => (await readPanel(page)).header).toBe(ARTISTS[1]);
  await page.locator('[data-gallery-bar-instance="gallery"] [data-artist-info-trigger]').click();
  await expect.poll(async () => (await readPanel(page)).anchorInHeader).toBe(true);
  await scrollGallery(page, await sectionTop(page, 1) - 200);
  const panel = await readPanel(page);
  expect(panel).toMatchObject({ open: true, header: ARTISTS[0], panelArtist: ARTISTS[1],
    anchorArtist: ARTISTS[1], anchorInHeader: false, joined: true });
});

test('the panel closes once the header moves on to the next artist', async ({ mount }) => {
  const page = await mountGallery(mount);
  await scrollGallery(page, await sectionTop(page, 1) + 60);
  await page.locator('[data-gallery-bar-instance="gallery"] [data-artist-info-trigger]').click();
  await expect.poll(async () => (await readPanel(page)).open).toBe(true);
  const [second, third] = [await sectionTop(page, 1), await sectionTop(page, 2)];
  for (const top of [second + 160, second + 320, third + 60]) {
    await scrollGallery(page, top);
    const panel = await readPanel(page);
    // While the header names the artist and some of its albums remain, the panel stays on the header "i".
    const albumsInView = await page.evaluate(artist => {
      const scroll = document.getElementById('albums-scroll');
      const section = scroll.querySelector(`[data-scroll-artist="${CSS.escape(artist)}"]`)?.closest('.artist-section');
      return Boolean(section) && section.getBoundingClientRect().bottom > scroll.getBoundingClientRect().top;
    }, ARTISTS[1]);
    if (panel.header === ARTISTS[1] && albumsInView) {
      expect(panel, `still ${ARTISTS[1]} at ${top}`).toMatchObject({ open: true, anchorInHeader: true, joined: true });
    } else {
      expect(panel, `header moved to ${panel.header} at ${top}`).toMatchObject({ open: false });
    }
  }
  const panel = await readPanel(page);
  expect(panel.header).toBe(ARTISTS[2]);
  expect(panel.open).toBe(false);
});

test('the panel closes when its divider "i" leaves the bottom of the gallery', async ({ mount }) => {
  const page = await mountGallery(mount);
  await scrollGallery(page, await sectionTop(page, 2) - 300);
  await openFromDivider(page, ARTISTS[2]);
  await scrollGallery(page, 0);
  const panel = await readPanel(page);
  expect(panel.anchorVisible).toBe(false);
  expect(panel.open).toBe(false);
});

for (const [start, wheel] of [[1, 120], [0, 900]]) {
test(`wheel steps of ${wheel} px never leave the panel on an artist the gallery has moved past`, async ({ mount }) => {
  const page = await mountGallery(mount);
  await scrollGallery(page, 40);
  await openFromDivider(page, ARTISTS[start]);
  await page.mouse.move(1100, 650);
  for (let step = 0; step < (wheel > 200 ? 6 : 24); step += 1) {
    await page.mouse.wheel(0, wheel);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const panel = await readPanel(page);
    const passed = await page.evaluate(() => {
      const scroll = document.getElementById('albums-scroll');
      const top = scroll.getBoundingClientRect().top;
      return [...scroll.querySelectorAll('[data-scroll-artist] .artist-name')]
        .filter(label => label.getBoundingClientRect().bottom <= top)
        .map(label => label.closest('[data-scroll-artist]').dataset.scrollArtist).at(-1) || null;
    });
    if (passed) expect(panel.header, `header follows the gallery at step ${step}`).toBe(passed);
    if (panel.open) {
      expect(panel, `open panel stays on its own visible "i" at step ${step}`)
        .toMatchObject({ anchorArtist: panel.panelArtist, joined: true, anchorVisible: true });
    }
  }
  expect((await readPanel(page)).open).toBe(false);
});
}

test('at 1200x500 the opened panel fits above the player once its reveal scroll settles', async ({ mount }) => {
  const page = await mountGallery(mount, { width: 1200, height: 500 });
  await scrollGallery(page, 40);
  await openFromDivider(page, ARTISTS[1]);
  // The reveal scroll's own scroll event and two more frames must leave the fit in place.
  await page.evaluate(() => new Promise(resolve => setTimeout(() => requestAnimationFrame(() => requestAnimationFrame(resolve)), 100)));
  const geometry = await page.evaluate(() => ({
    panelBottom: document.querySelector('[data-artist-info-overlay]').getBoundingClientRect().bottom,
    playerTop: document.querySelector('[data-shell-slot="bottom_player"]').getBoundingClientRect().top,
  }));
  expect(geometry.panelBottom, 'panel bottom stays above the player').toBeLessThanOrEqual(geometry.playerTop + 1);
  expect(await readPanel(page)).toMatchObject({ open: true, anchorArtist: ARTISTS[1], joined: true });
});

test('at 1200x500 the panel the header "i" takes over still fits above the player', async ({ mount }) => {
  const page = await mountGallery(mount, { width: 1200, height: 500 });
  await scrollGallery(page, 40);
  await openFromDivider(page, ARTISTS[1]);
  // The artist's label passes under the header, which then owns the panel; more scrolling keeps it there.
  const second = await sectionTop(page, 1);
  for (const top of [second + 60, second + 120]) await scrollGallery(page, top);
  await page.evaluate(() => new Promise(resolve => setTimeout(() => requestAnimationFrame(() => requestAnimationFrame(resolve)), 100)));
  const panel = await readPanel(page);
  expect(panel).toMatchObject({ open: true, header: ARTISTS[1], anchorInHeader: true, joined: true });
  const geometry = await page.evaluate(() => ({
    panelBottom: document.querySelector('[data-artist-info-overlay]').getBoundingClientRect().bottom,
    playerTop: document.querySelector('[data-shell-slot="bottom_player"]').getBoundingClientRect().top,
  }));
  expect(geometry.panelBottom, 'panel bottom stays above the player').toBeLessThanOrEqual(geometry.playerTop + 1);
});

test('the header-owned panel closes once its artist\'s albums have left the gallery, while the next label is still partly visible', async ({ mount }) => {
  const page = await mountGallery(mount);
  await scrollGallery(page, await sectionTop(page, 1) - 200);
  await expect.poll(async () => (await readPanel(page)).header).toBe(ARTISTS[0]);
  await page.locator('[data-gallery-bar-instance="gallery"] [data-artist-info-trigger]').click();
  await expect.poll(async () => (await readPanel(page)).anchorInHeader).toBe(true);
  // The next artist's label straddles the top edge: its upper half is hidden, so the
  // header still names the earlier artist (approved label rule), whose albums are all gone.
  const labelTop = await page.evaluate(artist => {
    const scroll = document.getElementById('albums-scroll');
    const label = scroll.querySelector(`[data-scroll-artist="${CSS.escape(artist)}"] .artist-name`);
    return label.getBoundingClientRect().top - scroll.getBoundingClientRect().top + scroll.scrollTop;
  }, ARTISTS[1]);
  await scrollGallery(page, Math.round(labelTop) + 6);
  const state = await page.evaluate(artist => {
    const scroll = document.getElementById('albums-scroll');
    const section = scroll.querySelector(`[data-scroll-artist="${CSS.escape(artist)}"]`).closest('.artist-section');
    return { previousBottom: section.getBoundingClientRect().bottom, viewportTop: scroll.getBoundingClientRect().top };
  }, ARTISTS[0]);
  expect(state.previousBottom, 'the earlier artist has no albums left in view').toBeLessThanOrEqual(state.viewportTop);
  const panel = await readPanel(page);
  expect(panel.header).toBe(ARTISTS[0]);
  expect(panel.open, 'the panel closes with its artist').toBe(false);
});
