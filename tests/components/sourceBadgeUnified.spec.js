const { test, expect } = require('./sdk');

// Owner (round 12): the Gallery card's source badge is the Album Details badge — same size, same roundness, same
// border and glyph size — on desktop and on a phone. Both come from the shared SmallAlert component.
const viewports = [
  { name: 'desktop', width: 1280, height: 800, mobile: false },
  { name: 'phone', width: 375, height: 812, mobile: true },
];

async function mountBoth(mount, { width, height, mobile }) {
  const { page, root } = await mount('GalleryCard', { theme: 'black', viewport: { width, height } });
  await root.evaluate((element, phone) => {
    document.documentElement.setAttribute('data-library-source-icons', 'true');
    element.innerHTML = `<main class="album-row mobile-home-grid" style="display:grid;grid-template-columns:240px;padding:20px"></main>
      <section id="track-modal" style="position:static" class="${phone ? 'is-mobile-page' : ''}"><div id="track-modal-cover" class="track-modal-cover">
        <div class="track-modal-cover-shell" style="position:relative;width:240px;height:240px;background:#345"></div>
      </div></section>`;
  }, mobile);
  await page.evaluate(() => {
    document.querySelector('main').innerHTML = buildGalleryCardHtml({
      identity: 'card', renderKey: 'card', albumKey: 'album', title: 'Album', artist: 'Artist', year: '2026',
      trackCount: 2, lengthDisplay: '4m', displayMode: 'cards', sourceCategories: ['hoard', 'new_arrivals'],
      artboxHtml: '<span class="album-artbox album-artbox--ready" style="display:block;width:240px;height:240px">Art</span>',
    });
    document.querySelector('.track-modal-cover-shell').insertAdjacentHTML('beforeend',
      buildAlbumCoverSourceMarkersHtml({ root_provenance: { categories: ['hoard', 'new_arrivals'] } }));
  });
  return page;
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
    test(`the Gallery card ${category} badge matches the Album Details badge on ${viewport.name}`, async ({ mount }) => {
      const page = await mountBoth(mount, viewport);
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

test('the Gallery card badges stay out of the Tab order and open the album', async ({ mount }) => {
  const page = await mountBoth(mount, viewports[0]);
  const markers = page.locator('.album-card .gallery-source-action');
  await expect(markers).toHaveCount(4);
  for (const marker of await markers.all()) {
    await expect(marker).toHaveAttribute('tabindex', '-1');
    await expect(marker).toHaveAttribute('data-open-tracklist', '1');
    await expect(marker).toHaveAttribute('data-album-key', 'album');
  }
});
