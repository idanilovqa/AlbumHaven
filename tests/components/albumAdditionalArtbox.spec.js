const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

async function mountCoverColumn(page, { saved = false, links = false } = {}) {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.setContent(`<!doctype html><html><body style="margin:0;background:#101a29;color:#eef3fa">
    <div class="track-modal-body" style="display:grid;grid-template-columns:288px 1fr;height:420px;padding:16px">
      <div class="track-modal-cover" id="track-modal-cover"></div><main></main>
    </div></body></html>`);
  for (const file of ['button-component.css', 'runtime/album-artbox-and-gallery-card.css', 'runtime/track-modal-and-lightbox.css', 'runtime/album-details-components.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  }
  await page.addScriptTag({ content: 'function escapeHtml(v){return String(v ?? "").replaceAll("\\"","&quot;");} var state={modalReleases:[],modalReleaseIndex:0,coverLookup:{modal:{}}};' });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/button-component.js') });
  for (const file of ['album-artbox.js', 'album-details-components.js', 'album-additional-artbox.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', file) });
  }
  await page.evaluate(({ saved, links }) => {
    const album = { key: 'neal-morse::testimony', name: 'Testimony', cover_path: 'cover.jpg',
      additional_artworks: saved ? [{ slot: 1, source_kind: 'local', cover_path: 'back.jpg' }] : [] };
    window.buildAlbumDisplayCoverUrl = () => 'data:image/gif;base64,R0lGODlhAQABAAAAACw=';
    window.albumHasDisplayCover = () => true;
    state.modalReleases = [album];
    const cover = document.getElementById('track-modal-cover');
    cover.innerHTML = `<div class="track-modal-cover-shell">${buildAlbumArtboxHtml({ state: 'ready', label: 'Album cover', coverHtml: '<span style="display:block;width:100%;height:100%;background:#345"></span>' })}</div>`;
    if (!saved) albumAdditionalArtboxState.pendingAlbumKey = album.key;
    renderAlbumAdditionalArtbox(cover, album);
    if (links) cover.insertAdjacentHTML('beforeend', buildAlbumServiceLinksHtml([{ provider: 'discogs', url: 'https://www.discogs.com/release/663181' }, { provider: 'musicbrainz', url: 'https://musicbrainz.org/release/11111111-2222-4333-8444-555555555555' }]));
  }, { saved, links });
}

for (const scenario of [{ saved: false, links: false }, { saved: true, links: true }]) {
  test(`two artboxes stay square and the cover column scrolls to reveal the second (${scenario.saved ? 'saved art with links' : 'new Add art box'})`, async ({ page }) => {
    await mountCoverColumn(page, scenario);
    const coverColumn = page.locator('#track-modal-cover');
    const column = await coverColumn.boundingBox();
    const shells = page.locator('#track-modal-cover .track-modal-cover-shell');
    await expect(shells).toHaveCount(2);
    const [first, second] = await Promise.all([shells.nth(0).boundingBox(), shells.nth(1).boundingBox()]);
    for (const box of [first, second]) {
      expect(Math.abs(box.width - box.height)).toBeLessThan(2);
    }
    expect(first.y + first.height).toBeLessThanOrEqual(column.y + column.height + 1);
    expect(second.y).toBeGreaterThanOrEqual(first.y + first.height);
    // UI-14 (owner): the second artbox keeps the full single-cover size; the cover column scrolls to it.
    expect(Math.abs(second.width - first.width)).toBeLessThan(2);
    const scroll = await coverColumn.evaluate((node) => ({
      overflowY: getComputedStyle(node).overflowY,
      maxScrollTop: node.scrollHeight - node.clientHeight,
    }));
    expect(scroll.overflowY).toBe('auto');
    expect(scroll.maxScrollTop).toBeGreaterThan(0);
    await coverColumn.hover();
    await page.mouse.wheel(0, scroll.maxScrollTop + 100);
    await expect.poll(() => coverColumn.evaluate((node) => node.scrollTop)).toBe(scroll.maxScrollTop);
    const revealed = await shells.nth(1).boundingBox();
    expect(Math.abs(revealed.width - revealed.height)).toBeLessThan(2);
    expect(Math.abs(revealed.width - first.width)).toBeLessThan(2);
    expect(revealed.y).toBeGreaterThanOrEqual(column.y - 1);
    expect(revealed.y + revealed.height).toBeLessThanOrEqual(column.y + column.height + 1);
    if (scenario.saved) {
      const links = page.locator('.album-details-service-links');
      await expect(links.locator('a')).toHaveText(['Discogs', 'MusicBrainz']);
      const linkBoxes = await links.locator('a').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().top));
      expect(Math.abs(linkBoxes[0] - linkBoxes[1])).toBeLessThan(2);
      const linksBox = await links.boundingBox();
      expect(linksBox.x).toBeCloseTo(first.x, 0);
      expect(linksBox.y + linksBox.height).toBeLessThanOrEqual(column.y + column.height + 1);
      await expect(links.locator('a').first()).toHaveCSS('text-decoration-line', 'none');
      await links.locator('a').first().hover();
      await expect(links.locator('a').first()).toHaveCSS('text-decoration-line', 'underline');
    } else {
      const add = page.getByRole('button', { name: 'Add art' });
      await expect(add).toBeVisible();
      await expect(add.locator('.album-artbox__add-plus')).toHaveText('+');
      await expect(add.locator('.album-artbox__add-plus')).toHaveCSS('border-top-width', '0px');
    }
  });
}

test('the second-artbox quick-search spinner stays centered without moving its trigger', async ({ page }) => {
  await page.setContent(`<!doctype html><html><body style="margin:0">
    <button class="action-button track-modal-cover-tool is-fast-fetch" style="width:34px;height:34px"
      data-additional-artbox-quick-search="1" type="button">
      <span class="action-button__content"><span class="action-button__icon">Q</span></span>
    </button>
  </body></html>`);
  for (const file of [
    'runtime/base-layout.css',
    'runtime/track-modal-and-lightbox.css',
    'button-component.css',
  ]) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  }
  const button = page.locator('[data-additional-artbox-quick-search]');
  const before = await button.boundingBox();

  await button.evaluate((element) => element.setAttribute('aria-busy', 'true'));

  const after = await button.boundingBox();
  expect(after).toEqual(before);
  const spinner = await button.evaluate((element) => {
    const animation = element.getAnimations({ subtree: true })
      .find((candidate) => candidate.effect?.pseudoElement === '::before');
    animation.pause();
    animation.currentTime = 200;
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element, '::before');
    const matrix = new DOMMatrixReadOnly(style.transform);
    return {
      left: Number.parseFloat(style.left),
      top: Number.parseFloat(style.top),
      transform: style.transform,
      translateX: matrix.e,
      translateY: matrix.f,
      halfWidth: element.clientWidth / 2,
      halfHeight: element.clientHeight / 2,
    };
  });
  expect(spinner.left).toBeCloseTo(spinner.halfWidth, 1);
  expect(spinner.top).toBeCloseTo(spinner.halfHeight, 1);
  expect(spinner.transform).not.toBe('none');
  expect(spinner.translateX).toBeCloseTo(-7, 1);
  expect(spinner.translateY).toBeCloseTo(-7, 1);
});

// Owner 2026-12-11: the second artbox holds up to three covers and shows them as the album cover does, in the same
// stack, browsing only its own covers.
test('a second artbox with three covers shows its own stack beside the album cover stack', async ({ page }) => {
  await mountCoverColumn(page, { saved: true });
  await page.evaluate(() => {
    const album = state.modalReleases[0];
    album.additional_artworks = ['back.jpg', 'booklet.jpg', 'cd.jpg']
      .map((name, index) => ({ slot: 1, position: index + 1, source_kind: 'local', cover_ref: `ref:${name}` }));
    const cover = document.getElementById('track-modal-cover');
    cover.querySelector('.track-modal-cover-shell').innerHTML = buildAlbumDetailsCoverStackHtml({
      frontHtml: buildAlbumArtboxHtml({ state: 'ready', label: 'Album cover', coverHtml: '<span style="display:block;width:100%;height:100%;background:#345"></span>' }),
      slots: [1, 2].map((index) => ({ selection_id: `s${index}`, image_url: `/cover?selection_id=s${index}` })),
      albumName: album.name,
    });
    renderAlbumAdditionalArtbox(cover, album);
  });
  const first = page.locator('#track-modal-cover .album-details-cover-stack[data-album-details-artbox="0"]');
  const second = page.locator('.track-modal-additional-artbox .album-details-cover-stack[data-album-details-artbox="1"]');
  await expect(first).toHaveAttribute('data-album-details-cover-count', '2');
  await expect(second).toHaveAttribute('data-album-details-cover-count', '3');
  await expect(second).toHaveAttribute('data-album-details-cover-active-index', '0');
  await expect(second.locator('.album-details-cover-stack__rear')).toHaveCount(2);
  await expect(second.getByRole('button', { name: 'Show cover 2 of 3 for Testimony' })).toBeVisible();
  await expect(second.getByRole('button', { name: 'Show cover 3 of 3 for Testimony' })).toBeVisible();
  await expect(second.getByRole('button', { name: 'Show next selected cover' })).toHaveCount(1);
  const shells = page.locator('#track-modal-cover .track-modal-cover-shell');
  const [firstBox, secondBox] = await Promise.all([shells.nth(0).boundingBox(), shells.nth(1).boundingBox()]);
  expect(Math.abs(secondBox.width - secondBox.height)).toBeLessThan(2);
  expect(Math.abs(secondBox.width - firstBox.width)).toBeLessThan(2);
});

for (const width of [288, 140]) {
  test(`badges of other sites stay inside a ${width}px cover column, a long name cut short, and the cover square`, async ({ page }) => {
    await mountCoverColumn(page, { links: true });
    await page.evaluate(columnWidth => {
      const cover = document.getElementById('track-modal-cover');
      cover.parentElement.style.gridTemplateColumns = `${columnWidth}px 1fr`;
      cover.querySelector('.track-modal-additional-artbox')?.remove();
      cover.querySelector('.album-details-service-links').outerHTML = buildAlbumServiceLinksHtml([
        { provider: 'discogs', url: 'https://www.discogs.com/release/1' },
        { provider: 'musicbrainz', url: 'https://musicbrainz.org/release/11111111-1111-4111-8111-111111111111' },
        { provider: 'web', url: 'https://metal-archives.com/a', name: 'Metal Archives', icon: '/static/images/icons/metalarchives-favicon-16.png' },
        { provider: 'web', url: 'https://tapes.example/a', name: 'The Complete International Register of Privately Pressed Tapes' },
      ]);
    }, width);
    const column = await page.locator('#track-modal-cover').boundingBox();
    // Discogs and MusicBrainz are the shared service links; a page of another site is the album's own badge.
    const links = page.locator('.album-details-service-links > a');
    await expect(links).toHaveCount(4);
    await expect(page.locator('.album-details-service-links > a.ui-external-link')).toHaveText(['Discogs', 'MusicBrainz']);
    for (const box of await links.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()))) {
      expect(box.left).toBeGreaterThanOrEqual(column.x - 1);
      expect(box.right).toBeLessThanOrEqual(column.x + column.width + 1);
      expect(box.height).toBeLessThan(30);
    }
    const label = links.last().locator('.album-details-service-link__label');
    expect(await label.evaluate(node => node.scrollWidth > node.clientWidth)).toBe(true);
    await expect(links.last()).toHaveAttribute('title', /^The Complete International Register/);
    const shell = await page.locator('.track-modal-cover-shell').boundingBox();
    expect(Math.abs(shell.width - shell.height)).toBeLessThan(2);
    if (width === 288) expect((await links.last().boundingBox()).y + 10).toBeLessThan(column.y + column.height);
  });
}

for (const phone of [false, true]) {
  test(`release link icons are 16px whatever their picture's size, and the covers fill their artboxes on ${phone ? 'the phone' : 'the web'}`, async ({ page }) => {
    await mountCoverColumn(page, { links: true });
    await page.addStyleTag({ path: path.join(staticRoot, 'css/mobile-layout.css') });
    if (phone) await page.setViewportSize({ width: 390, height: 844 });
    await page.evaluate(async (phone) => {
      if (phone) document.querySelector('.track-modal-body').parentElement.classList.add('is-mobile-page');
      const cover = document.getElementById('track-modal-cover');
      const picture = (width, height) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}"/>`)}`;
      const front = `<span class="track-modal-cover-visual"><img src="${picture(300, 200)}" alt=""></span>`;
      const slots = [1, 2, 3].map((id) => ({ selectionId: String(id), imageUrl: `/cover-${id}.jpg`, previewUrl: picture(200, 300) }));
      cover.querySelector('.track-modal-cover-shell').innerHTML = buildAlbumDetailsCoverStackHtml({
        frontHtml: buildAlbumArtboxHtml({ state: 'ready', label: 'Album cover', coverHtml: front }), slots, activeIndex: 0, albumName: 'Testimony' });
      cover.querySelector('.track-modal-additional-artbox .album-artbox').outerHTML = buildAlbumArtboxHtml({ state: 'ready', label: 'Second cover', coverHtml: front });
      cover.querySelector('.album-details-service-links').outerHTML = buildAlbumServiceLinksHtml([
        { provider: 'musicbrainz', url: 'https://musicbrainz.org/release/11111111-1111-4111-8111-111111111111' },
        ...[144, 64, 32].map((size) => ({ provider: 'web', url: `https://site${size}.example/a`, name: `Site ${size}`, icon: '/static/images/icons/musicbrainz-favicon-32.png' })),
      ]);
      cover.querySelectorAll('.album-details-service-link--web img').forEach((icon, index) => { icon.src = picture([144, 64, 32][index], [144, 64, 32][index]); });
      await Promise.all([...cover.querySelectorAll('.album-details-service-link--web img, .track-modal-cover-shell img')].map((image) => image.decode()));
    }, phone);
    const sizes = (selector) => page.locator(selector).evaluateAll((nodes) => nodes.map((node) => [node.offsetWidth, node.offsetHeight]));
    expect(await sizes('.album-details-service-links :is(.ui-external-link__icon, .album-details-service-link__icon)')).toEqual(Array(4).fill([16, 16]));
    for (const label of await page.locator('.album-details-service-link--web .album-details-service-link__label').all()) {
      expect((await label.boundingBox()).width).toBeGreaterThan(30);
    }
    const covers = await page.locator('.track-modal-cover-shell img').evaluateAll((nodes) => nodes.map((node) => [
      node.offsetWidth, node.offsetHeight, node.parentElement.clientWidth, node.parentElement.clientHeight]));
    expect(covers).toHaveLength(4);
    for (const [width, height, boxWidth, boxHeight] of covers) {
      expect(width).toBeGreaterThan(200);
      expect([width, height]).toEqual([boxWidth, boxHeight]);
      expect(Math.abs(width - height)).toBeLessThan(2);
    }
  });
}

// The release pages under the cover are the shared external service link, so its one rule shows the Discogs
// record in white on every dark theme (the default included) and as drawn on a light one.
for (const [appearance, filter] of [[null, 'invert(1)'], ['dark', 'invert(1)'], ['light', 'none']]) {
  test(`the Discogs mark under the cover is ${filter === 'none' ? 'left dark' : 'turned white'} with ${appearance || 'no'} appearance mode set`, async ({ page }) => {
    await mountCoverColumn(page, { saved: true, links: true });
    await page.evaluate((mode) => {
      if (mode) document.documentElement.setAttribute('data-appearance-mode', mode);
    }, appearance);
    const links = page.locator('#track-modal-cover .album-details-service-links');
    const discogs = links.locator('a.ui-external-link--discogs');
    await expect(discogs).toHaveText('Discogs');
    await expect(discogs).toHaveAttribute('href', 'https://www.discogs.com/release/663181');
    const mark = discogs.locator('.ui-external-link__icon');
    await expect(mark).toBeVisible();
    await expect(mark).toHaveCSS('filter', filter);
    await expect(mark).toHaveCSS('background-image', /discogs-favicon-32\.png/);
    expect(await mark.evaluate((node) => { const r = node.getBoundingClientRect(); return [r.width, r.height]; })).toEqual([16, 16]);
    // Only the Discogs record is turned: the MusicBrainz mark keeps its colours, and the name is never inverted.
    await expect(links.locator('a.ui-external-link--musicbrainz .ui-external-link__icon')).toHaveCSS('filter', 'none');
    await expect(discogs.locator('.ui-external-link__text')).toHaveCSS('filter', 'none');
  });
}
