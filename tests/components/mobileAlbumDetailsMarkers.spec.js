const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

// INT-040 (owner, 12-14): Compact and Large cover pin the source badges inside the art's top-left corner
// (Compact smaller and never expanding); Centered cover keeps them beside the art and a tap expands one over the
// art to its right. Every badge looks like the Gallery's: the source color outlines it and draws its glyph.
for (const width of [320, 390]) for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
  test(`mobile ${layout} places Gallery-style source badges for its layout at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 720 });
    await page.setContent(`<style>body{margin:0}</style><main class="shell-main-surface"><header id="mobile-page-header" class="mobile-page-header"><div class="gallery-bar__context"><h1 class="gallery-bar__title">Testimony</h1></div></header>
      <section id="track-modal" class="is-mobile-page"><div class="track-modal-header"></div><div class="track-modal-body"><div id="track-modal-cover" class="track-modal-cover"><div class="track-modal-cover-shell" style="width:220px;height:220px;background:#345"></div></div><div>Tracks</div></div></section></main>`);
    await page.addStyleTag({ content: ':root { --library-source-hoard: #d6a34c; --library-source-arrivals: #58bf88; }' });
    for (const file of ['runtime/alert-components.css', 'runtime/album-details-components.css', 'runtime/track-modal-and-lightbox.css', 'mobile-layout.css']) {
      await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
    }
    await page.addScriptTag({ content: 'function escapeHtml(v){return String(v || "");} function usesMobilePageLayout(){return true;}' });
    for (const file of ['alert-components.js', 'gallery-main-components.js', 'album-details-components.js', 'mobile-navigation.js']) {
      await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
    }
    await page.evaluate((layout) => {
      document.documentElement.setAttribute('data-album-details-layout', layout);
      const album = { name: 'Testimony', album_artist: 'Neal Morse', root_provenance: { categories: ['hoard', 'new_arrivals'] } };
      document.querySelector('.track-modal-header').innerHTML = buildAlbumDetailsHeaderHtml({
        layout, album: 'Testimony', releaseType: 'ALBUM', sourceMarkersHtml: buildAlbumCoverSourceMarkersHtml(album),
      });
      syncMobileAlbumComposition(album);
    }, layout);
    const art = page.locator('#track-modal-cover .track-modal-cover-shell');
    const hoard = page.locator('.album-details-source-marker--hoard');
    const arrivals = page.locator('.album-details-source-marker--new_arrivals');
    await expect(hoard).toBeVisible();
    await expect(arrivals).toBeVisible();
    await expect(page.locator('.album-details-cover-source-markers')).toHaveCount(1);
    // Badges carry their names for assistive technology but never print them (Testimony showed "New Arrivals").
    await expect(page.getByText('New Arrivals', { exact: true })).toBeHidden();
    await expect(arrivals).toHaveAttribute('aria-label', 'New Arrivals');
    for (const [badge, color] of [[hoard, 'rgb(214, 163, 76)'], [arrivals, 'rgb(88, 191, 136)']]) {
      await expect(badge).toHaveCSS('border-top-color', color);
      await expect(badge).toHaveCSS('color', color);
      expect(await badge.evaluate((node) => getComputedStyle(node).backgroundColor)).not.toBe(color);
    }
    // Owner (sandbox2, 11-25): the glyph sits centered in its badge and is drawn like the Gallery's source glyph.
    for (const badge of [hoard, arrivals]) {
      const geometry = await badge.evaluate((node) => {
        const outer = node.getBoundingClientRect();
        const glyph = node.querySelector('svg').getBoundingClientRect();
        const style = getComputedStyle(node.querySelector('svg'));
        return {
          dx: (glyph.left + glyph.width / 2) - (outer.left + outer.width / 2),
          dy: (glyph.top + glyph.height / 2) - (outer.top + outer.height / 2),
          fill: style.fill, cap: style.strokeLinecap, join: style.strokeLinejoin,
        };
      });
      expect(Math.abs(geometry.dx)).toBeLessThanOrEqual(0.5);
      expect(Math.abs(geometry.dy)).toBeLessThanOrEqual(0.5);
      expect([geometry.fill, geometry.cap, geometry.join]).toEqual(['none', 'round', 'round']);
    }
    const artBox = await art.boundingBox();
    const [hoardBox, arrivalsBox] = await Promise.all([hoard.boundingBox(), arrivals.boundingBox()]);
    if (layout === 'editorial_canvas') {
      expect(hoardBox.x + hoardBox.width).toBeLessThanOrEqual(artBox.x + 1);
      const collapsed = hoardBox.width;
      await hoard.click();
      await expect.poll(async () => (await hoard.boundingBox()).width).toBeGreaterThan(collapsed + 20);
      const expanded = await hoard.boundingBox();
      expect(expanded.x).toBeGreaterThanOrEqual(hoardBox.x - 1);
      expect(expanded.x + expanded.width).toBeGreaterThan(artBox.x + 10);
      const onTop = await page.evaluate(([x, y]) => Boolean(document.elementFromPoint(x, y)?.closest('.album-details-source-marker--hoard')),
        [expanded.x + expanded.width - 6, expanded.y + expanded.height / 2]);
      expect(onTop).toBe(true);
      return;
    }
    const size = layout === 'stacked_bar' ? 22 : 28;
    for (const box of [hoardBox, arrivalsBox]) {
      expect(Math.round(box.width)).toBe(size);
      expect(box.y - artBox.y).toBeGreaterThanOrEqual(4);
      expect(box.y - artBox.y).toBeLessThanOrEqual(10);
    }
    expect(hoardBox.x - artBox.x).toBeGreaterThanOrEqual(4);
    expect(hoardBox.x - artBox.x).toBeLessThanOrEqual(10);
    expect(arrivalsBox.x).toBeGreaterThan(hoardBox.x + hoardBox.width);
    await hoard.click();
    if (layout === 'stacked_bar') expect((await hoard.boundingBox()).width).toBeLessThanOrEqual(size + 1);
  });
}

for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) test(`${layout} shows source labels beside the album type`, async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.setContent('<html><body><main></main></body></html>');
  await page.addStyleTag({ content: ':root { --library-source-hoard: #d6a34c; --library-source-arrivals: #58bf88; }' });
  await page.addStyleTag({ path: path.join(staticRoot, 'css/runtime/alert-components.css') });
  await page.addStyleTag({ path: path.join(staticRoot, 'css/runtime/album-details-components.css') });
  await page.addScriptTag({ content: 'function escapeHtml(value) { return String(value || ""); }' });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/alert-components.js') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/gallery-main-components.js') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/album-details-components.js') });
  await page.evaluate((layout) => {
    document.querySelector('main').innerHTML = buildAlbumDetailsHeaderHtml({
      layout, album: 'G_d’s Pee AT STATE’S END!', releaseType: 'ALBUM',
      sourceMarkersHtml: buildAlbumCoverSourceMarkersHtml({root_provenance: {categories: ['hoard', 'new_arrivals']}}),
      actionsHtml: '<button type="button" data-test-action style="width:32px;height:32px">x</button>',
    });
  }, layout);
  // INT-040 (owner): Edit Tags, Open folder and X sit at the top of the header in every layout; Editorial Canvas
  // centered them beside its tall title, a little lower than elsewhere.
  const header = await page.locator('.album-details-header').boundingBox();
  const action = await page.locator('[data-test-action]').boundingBox();
  if (layout !== 'classic_bar') expect(Math.abs(action.y - header.y)).toBeLessThanOrEqual(1);
  const type = page.locator('.album-details-header__release-type');
  const hoard = page.locator('.album-details-source-marker--hoard');
  const arrivals = page.locator('.album-details-source-marker--new_arrivals');
  await expect(hoard).toHaveText('Hoard');
  await expect(arrivals).toHaveText('New Arrivals');
  // Each source is a compact alert whose edge is that source's library color, not plain text.
  const edge = locator => locator.evaluate(element => getComputedStyle(element).getPropertyValue('--alert-edge').trim());
  expect(await edge(hoard)).toBe('#d6a34c');
  expect(await edge(arrivals)).toBe('#58bf88');
  await expect(hoard).toHaveAttribute('tabindex', '0');
  const collapsed = await hoard.boundingBox();
  await hoard.hover();
  await expect.poll(async () => (await hoard.boundingBox()).width).toBeGreaterThan(collapsed.width + 20);
  await page.mouse.move(0, 0);
  await expect.poll(async () => (await hoard.boundingBox()).width).toBeLessThanOrEqual(collapsed.width + 1);
  const boxes = await Promise.all([type, hoard, arrivals].map(locator => locator.boundingBox()));
  for (const box of boxes) expect(box).not.toBeNull();
  expect(boxes[1].x).toBeGreaterThanOrEqual(boxes[0].x + boxes[0].width);
  expect(boxes[2].x).toBeGreaterThanOrEqual(boxes[1].x + boxes[1].width);
  expect(Math.abs((boxes[1].y + boxes[1].height / 2) - (boxes[0].y + boxes[0].height / 2))).toBeLessThanOrEqual(1);
  expect(boxes[2].x + boxes[2].width).toBeLessThanOrEqual(390);
});

test('Album Details keeps the Gallery header offset and tightens its identity lines', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.setContent(`<!doctype html>
    <html><body>
      <div class="shell-layout">
        <main class="shell-main-surface" data-gallery-surface>
          <header class="gallery-bar" data-gallery-bar-instance="gallery"></header>
        </main>
        <main class="shell-main-surface has-mobile-page" data-album-surface>
          <header id="mobile-page-header" class="gallery-bar mobile-page-header" data-gallery-bar-layout="mobile-primary">
            <button data-mobile-back></button>
            <div class="gallery-bar__context">
              <h1 id="mobile-page-title" class="gallery-bar__title">Album</h1>
              <p id="mobile-page-summary" class="gallery-bar__summary">Artist</p>
            </div>
          </header>
          <div id="mobile-page-outlet" data-mobile-page-kind="album"></div>
          <div class="mobile-album-identity">
            <div class="album-details-header">
              <h3 class="album-details-header__primary">Album</h3>
              <div class="album-details-header__secondary">Artist</div>
            </div>
          </div>
        </main>
      </div>
    </body></html>`);
  await page.addStyleTag({ path: path.join(staticRoot, 'css/runtime/album-details-components.css') });
  await page.addStyleTag({ path: path.join(staticRoot, 'css/mobile-layout.css') });

  const styles = await page.evaluate(() => ({
    galleryTop: getComputedStyle(document.querySelector('[data-gallery-surface]')).paddingTop,
    albumTop: getComputedStyle(document.querySelector('[data-album-surface]')).paddingTop,
    headerTitleMinHeight: getComputedStyle(document.querySelector('#mobile-page-title')).minHeight,
    headerIdentityGap: getComputedStyle(document.querySelector('#mobile-page-summary')).marginTop,
    identityGap: getComputedStyle(document.querySelector('.album-details-header__secondary')).marginTop,
  }));

  expect(styles.albumTop).toBe(styles.galleryTop);
  expect(styles.headerTitleMinHeight, 'the shared title line, not the 40px of a control').toBe('22px');
  expect(Number.parseFloat(styles.headerIdentityGap)).toBeLessThanOrEqual(3);
  expect(Number.parseFloat(styles.identityGap)).toBeLessThanOrEqual(3);
});

// A phone hides the Album Details header, so a remote album's one library action stands under its cover there.
for (const layout of ['classic_bar', 'stacked_bar', 'editorial_canvas']) {
  test(`mobile ${layout} keeps a remote album's library button on screen, above its tracks`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 720 });
    await page.setContent(`<style>body{margin:0}</style><main class="shell-main-surface"><header id="mobile-page-header" class="mobile-page-header"><div class="gallery-bar__context"><h1 class="gallery-bar__title">Salt</h1></div></header>
      <section id="track-modal" class="is-mobile-page"><div class="track-modal-header"></div><div class="track-modal-body"><div id="track-modal-cover" class="track-modal-cover"><div class="track-modal-cover-shell" style="width:220px;height:220px;background:#345"></div></div><div id="tracks">Tracks</div></div></section></main>`);
    for (const file of ['button-component.css', 'runtime/album-details-components.css', 'runtime/track-modal-and-lightbox.css', 'mobile-layout.css']) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
    await page.addScriptTag({ content: 'function escapeHtml(v){return String(v || "");} function usesMobilePageLayout(){return true;}' });
    for (const file of ['alert-components.js', 'gallery-main-components.js', 'album-details-components.js', 'mobile-navigation.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
    const draw = (id, action = '') => page.evaluate(([layoutName, key, actionsHtml]) => {
      document.documentElement.setAttribute('data-album-details-layout', layoutName);
      document.querySelector('.track-modal-header').innerHTML = buildAlbumDetailsHeaderHtml({ layout: layoutName, album: 'Salt', releaseType: 'ALBUM', sourceMarkersHtml: '', actionsHtml });
      syncMobileAlbumComposition({ key, name: 'Salt', album_artist: 'Gypsum Quay' });
    }, [layout, id, action]);
    await draw('home-release:7', '<button type="button" class="ui-button ui-button--small album-details-release-library" data-release-library="7">Add to Library</button>');
    const button = page.getByRole('button', { name: 'Add to Library' });
    await expect(button).toHaveCount(1);
    await expect(button).toBeVisible();
    const [box, cover, tracks] = await Promise.all([button, page.locator('#track-modal-cover'), page.locator('#tracks')].map(node => node.boundingBox()));
    expect(box.y, 'under the cover').toBeGreaterThanOrEqual(cover.y + cover.height);
    expect(box.y + box.height, 'above the tracks').toBeLessThanOrEqual(tracks.y);
    // The next album is a local one: the button goes with the album it belonged to.
    await draw('local-album');
    await expect(page.locator('.album-details-release-library')).toHaveCount(0);
  });
}
