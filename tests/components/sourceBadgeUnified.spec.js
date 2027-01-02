const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

// Owner (round 12): the Gallery card's source badge is the Album Details badge — same size, same roundness, same
// border and glyph size. Both come from the shared SmallAlert component. On a phone both are the bare glyph
// (D2 rows 38/39): the Album Details marker stays the card's marker there too.
const viewports = [
  { name: 'desktop', width: 1280, height: 800, mobile: false },
  { name: 'phone', width: 390, height: 844, mobile: true },
];

async function mountBoth(page, { width, height, mobile }) {
  await page.setViewportSize({ width, height });
  await page.setContent(`<!doctype html><html data-appearance-mode="dark" data-library-source-icons="true">
    <body style="margin:20px;--panel:#203040;--text:#fff;--muted:#888;--border:#64748b">
    <main class="album-row mobile-home-grid" style="display:grid;grid-template-columns:240px"></main>
    <section id="track-modal" class="${mobile ? 'is-mobile-page' : ''}"><div id="track-modal-cover" class="track-modal-cover">
      <div class="track-modal-cover-shell" style="position:relative;width:240px;height:240px;background:#345"></div>
    </div></section></body></html>`);
  await page.addStyleTag({ content: ':root { --library-source-hoard: #d6a34c; --library-source-arrivals: #58bf88; }' });
  const styles = ['runtime/alert-components.css', 'runtime/album-details-components.css', 'runtime/track-modal-and-lightbox.css',
    'runtime/non-album-and-player.css', 'runtime/album-artbox-and-gallery-card.css', 'gallery-main.css', 'button-component.css'];
  for (const file of mobile ? [...styles, 'mobile-layout.css'] : styles) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  }
  await page.addScriptTag({ content: `function escapeHtml(v){return String(v ?? "");} function usesMobilePageLayout(){return ${mobile};}` });
  for (const file of ['alert-components.js', 'gallery-main-components.js', 'gallery-card-component.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
  }
  await page.evaluate(() => {
    document.querySelector('main').innerHTML = buildGalleryCardHtml({
      identity: 'card', renderKey: 'card', albumKey: 'album', title: 'Album', artist: 'Artist', year: '2026',
      trackCount: 2, lengthDisplay: '4m', displayMode: 'cards', sourceCategories: ['hoard', 'new_arrivals'],
      artboxHtml: '<span class="album-artbox album-artbox--ready" style="display:block;width:240px;height:240px">Art</span>',
    });
    document.querySelector('.track-modal-cover-shell').insertAdjacentHTML('beforeend',
      buildAlbumCoverSourceMarkersHtml({ root_provenance: { categories: ['hoard', 'new_arrivals'] } }));
  });
}

function badgeGeometry(locator) {
  return locator.evaluate((node) => {
    const style = getComputedStyle(node);
    const box = node.getBoundingClientRect();
    const glyph = node.querySelector('svg').getBoundingClientRect();
    return {
      width: Math.round(box.width * 10) / 10,
      height: Math.round(box.height * 10) / 10,
      radius: style.borderTopLeftRadius,
      border: style.borderTopWidth,
      glyph: [Math.round(glyph.width * 10) / 10, Math.round(glyph.height * 10) / 10],
      stroke: getComputedStyle(node.querySelector('svg')).strokeWidth,
    };
  });
}

for (const viewport of viewports) {
  for (const category of ['hoard', 'new_arrivals']) {
    test(`the Gallery card ${category} badge matches the Album Details badge on ${viewport.name}`, async ({ page }) => {
      await mountBoth(page, viewport);
      const gallery = page.locator(`.album-card .gallery-source-action--${category}:visible`).first();
      const details = page.locator(`.album-details-source-marker--${category}`);
      // Desktop shows the card's markers while the card is hovered; a phone always shows them.
      if (!viewport.mobile) await page.hover('.album-card .album-card__artbox-trigger', { position: { x: 200, y: 200 } });
      await expect(gallery).toBeVisible();
      await expect(details).toBeVisible();
      await page.waitForTimeout(300);
      expect(await badgeGeometry(gallery)).toEqual(await badgeGeometry(details));
      // Both are the same SmallAlert in the same source tone and presentation.
      const classes = (locator) => locator.evaluate((node) => [...node.classList].filter((name) => name.startsWith('small-alert')).sort());
      expect(await classes(gallery)).toEqual(await classes(details));
      expect(await classes(gallery)).toContain(`small-alert--tone-${category}`);
    });
  }
}

// One marker per source, on the cover only: the card's text holds no copy of them.
test('the Gallery card badges stay out of the Tab order and open the album', async ({ page }) => {
  await mountBoth(page, viewports[0]);
  const markers = page.locator('.album-card .gallery-source-action');
  await expect(markers).toHaveCount(2);
  for (const marker of await markers.all()) {
    await expect(marker).toHaveAttribute('tabindex', '-1');
    await expect(marker).toHaveAttribute('data-open-tracklist', '1');
    await expect(marker).toHaveAttribute('data-album-key', 'album');
  }
});
