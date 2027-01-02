// Home's header and Recent, drawn by the app's own scripts and stylesheets in the page's order: the shared dropdown fills
// its row in a stylesheet that loads after Home's, so only the real order shows the width a user sees.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { expandTemplate } = require('./templateSource.js');

const root = path.resolve(__dirname, '../../music_app');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const stylesheets = [...expandTemplate('index.html').matchAll(/<link rel="stylesheet" href="[^"]*?(css\/[\w./-]+\.css)/g)].map(link => link[1]);
const RUNTIME = ['alert-components.js', 'album-artbox.js', 'in-page-tabs.js', 'gallery-main-components.js', 'gallery-main-state.js',
  'trigger-anchor.js', 'gallery-main-interactions.js', 'gallery-card-component.js', 'release-countdown.js', 'virtual-artist-grid.js',
  'player-and-waveform.js', 'search-input.js', 'extended-dropdown.js', 'home-releases.js', 'home-reviews.js', 'release-sites.js', 'mobile-home.js'];
const album = (number, seconds) => ({ key: `local::${number}`, name: `Album ${number}`, album_artist: 'Gypsum Quay', year: 1993,
  preview_only: true, track_count_preview: 35, total_duration_seconds: seconds, play_count: 20, rating: number % 2 ? 10 : null });

const RECENT = [album(1, 7565), album(2, 2714), album(3, 4259)].map((item, index) => ({ ...item, play_seconds: 3900 - index * 600, last_played_at: '2026-12-3' + index + 'T10:00:00+00:00' }));
function recentAlbums(asked) {
  const albums = RECENT.filter(item => item.name.toLowerCase().includes((asked.get('q') || '').toLowerCase()));
  return { ok: true, albums: (asked.get('order') === 'last') !== (asked.get('turned') === '1') ? [...albums].reverse() : albums, album_count: albums.length, artist_count: albums.length && 1 };
}

async function openHome(page, { width, name = 'Listener' }) {
  await page.setViewportSize({ width, height: 844 });
  await page.route('http://home.test/home/shop-editions', route => route.fulfill({ json: { ok: true, albums: [
    { artist: 'Gypsum Quay', title: 'Salt', release_id: 7, date: '2027-01-20', image_url: '/gone.jpg', preorder: true, editions: [{ format: 'LP', name: 'LP', shops: [{ shop: 'Burning Shed', url: 'https://example.test/a', price: '22.99', currency: 'EUR', price_usd: '24.36' }] }] },
    { artist: 'Gypsum Quay', title: 'Lime', date: '2027-01-21', image_url: '', preorder: true, editions: [{ format: 'CD', name: 'CD', shops: [{ shop: 'Just For Kicks', url: 'https://example.test/b' }] }] },
  ] } }));
  await page.route('http://home.test/gone.jpg', route => route.fulfill({ status: 502, body: '' }));
  await page.route(/home\.test\/home\/reviews/, async (route) => {
    const asked = new URL(route.request().url()).searchParams;
    const review = (id, more) => ({ id, site: 'Louder', url: `https://example.test/${id}`, artist: 'Gypsum Quay', title: `Review ${id}`, verdict: '', score: null, date: '2026-12-20', image_url: '', release_id: id, album_key: '', release_date: '', added: false, ...more });
    route.fulfill({ json: { ok: true, more: false, sites: (await page.evaluate(() => window.sitesOff === true)) ? [] : [{ key: 'feed:Louder', name: 'Louder' }], years: [2026, 2025],
      reviews: asked.get('year') === '2025' ? [review(3)] : asked.get('sort') === 'lowest' ? [review(2, { verdict: '4 / 5', score: 80 })] : [review(1, { verdict: 'Strongly recommended', score: 95 }), review(2, { verdict: '4 / 5', score: 80, release_date: '2126-01-02' })] } });
  });
  await page.route(/home\.test\/(?!gone|home\/shop|home\/reviews)/, route => (route.request().url().includes('/home/recent-albums')
    ? route.fulfill({ json: recentAlbums(new URL(route.request().url()).searchParams) })
    : route.fulfill({ contentType: 'text/html', body: `<!doctype html><html data-appearance-mode="dark"><body>
      <main id="shell-main-surface" class="shell-main-surface"><header class="gallery-bar" data-gallery-bar data-gallery-bar-instance="gallery" data-gallery-bar-layout="mobile-primary">
        <button type="button" class="action-button action-button--bare mobile-bar-action" id="mobile-library-button" aria-label="Open library navigation"></button>
        <div class="gallery-bar__context"><div class="gallery-bar__title"><span data-gallery-context-name></span><span data-gallery-context-metadata hidden></span></div><span class="gallery-bar__summary" data-gallery-context-summary></span></div>
        <div class="gallery-bar__actions"></div></header>
        <section id="mobile-home" class="mobile-home" data-account-name="${name}" hidden></section></main>
      </body></html>` })));
  await page.goto('http://home.test/');
  for (const file of stylesheets) await page.addStyleTag({ content: read(`static/${file}`) });
  await page.addScriptTag({ content: `
    var state = { gallery: { mainState: { view: 'cards' } }, view: { query: '', selected_artist: '' }, ui: {} };
    function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;'); }
    function usesMobilePageLayout() { return innerWidth <= 900; }
    function albumHasDisplayCover() { return false; }
    function getSurfaceFramedAlbumCardKey() { return ''; }
    function showMobileGalleryPinchHint() {}
    window.AlbumHavenCapabilities = { allows: () => true };` });
  await page.addScriptTag({ content: read('static/js/button-component.js') });
  for (const file of RUNTIME) await page.addScriptTag({ content: read(`static/js/runtime/${file}`) });
  await page.evaluate(() => syncMobileHome());
  await expect(page.locator('#mobile-home .album-card')).toHaveCount(3);
}

for (const width of [1660, 390, 320]) {
  test(`Home's Recent period is a small dropdown in the header at ${width} px`, async ({ page }) => {
    await openHome(page, { width, name: 'The Improbable Orchestra of the Seventeen Quiet Harbours and Their Friends' });
    const control = page.locator('[data-extended-dropdown="home-recent-period"]');
    const field = page.getByRole('button', { name: 'Recent period' });
    await expect(field).toHaveText('Last 7 days');
    const box = await control.boundingBox();
    const bar = await page.locator('[data-gallery-bar]').boundingBox();
    // On web the name stands with its counts under it, and both together beside the tabs (owner, 2027-01-01).
    const name = await page.locator('[data-gallery-context-name]').boundingBox();
    const counts = await page.locator('.gallery-bar__summary-count').boundingBox();
    const title = width > 900 ? { ...name, height: counts.y + counts.height - name.y } : name;
    const tabs = await page.getByRole('tablist', { name: 'Home sections' }).boundingBox();
    expect(box.width, 'no wider than its words').toBeLessThanOrEqual(142);
    expect(box.x + box.width).toBeCloseTo(bar.x + bar.width, 0);
    expect(box.y, 'inside the header').toBeGreaterThanOrEqual(bar.y - 0.5);
    // One line on web: the name, the tabs, the period. On a phone the tabs fill a row of their own, under the name line.
    if (width > 900) expect(Math.abs((title.y + title.height / 2) - (tabs.y + tabs.height / 2)), 'the tabs on the name line').toBeLessThanOrEqual(6);
    const [beside, line] = width > 900 ? [tabs, 'the tabs'] : [title, 'the name'];
    expect(beside.x + beside.width, `beside ${line}`).toBeLessThanOrEqual(box.x);
    expect(Math.abs((beside.y + beside.height / 2) - (box.y + box.height / 2)), `on the line of ${line}`).toBeLessThanOrEqual(6);
    await expect(page.locator('#mobile-home').getByText(/Top (tracks|albums|artists)|Nothing to show yet/i)).toHaveCount(0);

    // A real press and release: the menu opens on the press, and the release must not close it.
    await field.click();
    const menu = page.getByRole('menu', { name: 'Recent period' });
    await page.waitForTimeout(300);
    await expect(menu).toBeVisible();
    await expect(menu.getByRole('menuitemradio')).toHaveText(['Last 7 days', 'Last month', 'Last 6 months', 'Last year']);
    const panel = await menu.boundingBox();
    expect(Math.abs(panel.x + panel.width - box.x - box.width), 'the menu hangs from the dropdown').toBeLessThanOrEqual(1);
    expect(Math.abs(panel.y - box.y - box.height)).toBeLessThanOrEqual(2);
    expect(panel.x).toBeGreaterThanOrEqual(0);
    await menu.getByRole('menuitemradio', { name: 'Last month' }).click();
    await expect(menu).toBeHidden();
    await expect(field).toHaveText('Last month');

    await page.getByRole('tab', { name: 'Upcoming releases' }).click();
    await expect(control).toBeHidden();
    await page.getByRole('tab', { name: 'Recent', exact: true }).click();
    await expect(control).toBeVisible();
  });
}

// A press on the drawing: without its words, the middle of an order is its arrow.
const ON_DRAWING = { position: { x: 14, y: 16 } };
const choose = async (page, dropdown, choice) => {
  await page.getByRole('button', { name: dropdown }).click(ON_DRAWING);
  await page.getByRole('menu', { name: dropdown }).getByRole('menuitemradio', { name: choice }).click();
};
for (const width of [1660, 1100, 390]) {
  test(`Shop editions keeps its filters and order in the header on one line, without their words where they do not fit, at ${width} px`, async ({ page }) => {
    await openHome(page, { width });
    await page.getByRole('tab', { name: 'Shop editions' }).click();
    const dropdowns = page.locator('[data-home-controls="shops"] .extended-dropdown');
    await expect(dropdowns).toHaveCount(3);
    await expect(page.getByRole('button', { name: 'Recent period' })).toBeHidden();
    const bar = await page.locator('[data-gallery-bar]').boundingBox();
    const tabs = await page.getByRole('tablist', { name: 'Home sections' }).boundingBox();
    const boxes = await dropdowns.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect()).map(({ x, y, right, bottom }) => ({ x, y, right, bottom })));
    for (let at = 1; at < 3; at += 1) expect(Math.abs(boxes[at].y - boxes[0].y), 'one line').toBeLessThanOrEqual(1);
    expect(boxes[2].right, 'nothing is cut').toBeLessThanOrEqual(width);
    expect(boxes[2].bottom, 'inside the header').toBeLessThanOrEqual(bar.y + bar.height + 0.5);
    if (width > 900) expect(boxes[0].x, 'to the right of the tabs').toBeGreaterThanOrEqual(tabs.x + tabs.width - 1);
    else expect(boxes[0].y, 'under the tabs').toBeGreaterThanOrEqual(tabs.y + tabs.height);
    const words = dropdowns.locator('.extended-dropdown__words');
    if (width === 1660) await expect(words).toHaveText(['All formats', 'Any availability', 'Release date']);
    await expect(words.last(), 'the order gives up its words first').toBeVisible({ visible: width === 1660 });
    await expect(dropdowns.locator('.extended-dropdown__icon')).toHaveCount(3);

    await choose(page, 'Format', 'Vinyl');
    await expect(page.getByRole('button', { name: 'Format: Vinyl' })).toBeVisible();
    await expect(page.locator('[data-extended-dropdown="home-shop-format"]')).toHaveClass(/is-set/);
    await expect(page.locator('.home-shop-album')).toHaveCount(1);
    await expect(page.locator('.home-shop-tag')).toHaveAttribute('title', 'Open at Burning Shed, which asks €22.99');
    await expect(page.locator('.home-shop-tag')).toHaveText(['≈ $24.36Burning Shed']);
    const album = await page.locator('.home-shop-album').boundingBox();
    const host = await page.locator('#mobile-home').boundingBox();
    expect(album.width).toBeLessThanOrEqual(880);
    expect(Math.abs((album.x + album.width / 2) - (host.x + host.width / 2)), 'centred').toBeLessThanOrEqual(8);
    // A picture its shop no longer gives shows our own art, never the browser's broken image.
    await expect(page.locator('.home-shop-album img')).toHaveCount(0);
    await expect(page.locator('.home-shop-album__cover .album-artbox svg')).toBeVisible();
  });
}

test('a Recent card shows its length in hours from one hour on, and its plays under a separator', async ({ page }) => {
  await openHome(page, { width: 1660 });
  await expect(page.locator('#mobile-home .album-length')).toHaveText(['2h 6m', '45:14', '1h 10m']);
  const card = page.locator('#mobile-home .album-card').first();
  const length = await card.locator('.album-length').boundingBox();
  const line = await card.locator('.home-card-separator').boundingBox();
  const plays = await card.locator('.home-recent-plays').boundingBox();
  await expect(card.locator('.home-recent-plays')).toHaveText('20 plays');
  expect(line.y).toBeGreaterThan(length.y + length.height);
  expect(line.y - plays.y).toBeLessThanOrEqual(5);
  // At the card's bottom, so the plays of a row's cards stand on one line whatever their titles take.
  const cardBox = await card.boundingBox();
  expect(cardBox.y + cardBox.height - plays.y - plays.height).toBeLessThanOrEqual(14);
  expect(plays.height).toBeGreaterThan(line.height + 12);
});

for (const width of [1660, 1100, 390]) {
  test(`Reviews keeps its search, site, year and order in the header at ${width} px, and shows only the site's own rating`, async ({ page }) => {
    await openHome(page, { width });
    await page.getByRole('tab', { name: 'Reviews' }).click();
    const controls = page.locator('[data-home-controls="reviews"]');
    const search = page.getByRole('searchbox', { name: 'Search reviews' });
    const year = page.getByRole('button', { name: 'Review year' });
    await expect(page.locator('.home-review-card')).toHaveCount(2);
    const bar = await page.locator('[data-gallery-bar]').boundingBox();
    const tabs = await page.getByRole('tablist', { name: 'Home sections' }).boundingBox();
    const searchBox = await controls.locator('.home-section-search').boundingBox();
    const yearBox = await controls.locator('.extended-dropdown').nth(1).boundingBox();
    expect(searchBox.width, 'empty, only its looking glass').toBeCloseTo(34, 0);
    const sort = page.getByRole('button', { name: 'Sort reviews' });
    await expect(sort).toHaveAccessibleName('Sort reviews: Review date, newest first');
    const last = await controls.locator('.extended-dropdown').last().boundingBox();
    expect(last.x + last.width, 'nothing is cut').toBeLessThanOrEqual(width);
    expect(Math.abs((searchBox.y + searchBox.height / 2) - (yearBox.y + yearBox.height / 2)), 'one line').toBeLessThanOrEqual(2);
    expect(yearBox.y + yearBox.height, 'inside the header').toBeLessThanOrEqual(bar.y + bar.height + 0.5);
    if (width === 1660) expect(searchBox.x, 'to the right of the tabs').toBeGreaterThanOrEqual(tabs.x + tabs.width);
    await expect(page.locator('.home-review-card').first().locator('.home-review-verdict')).toHaveText('Strongly recommended');
    await expect(page.locator('#mobile-home'), 'the common scale is never shown').not.toContainText(/\/ ?100|\b95\b/);
    await expect(page.locator('.home-review-card .release-countdown')).toHaveCount(1);
    await expect(page.locator('.home-review-link').first()).toHaveAttribute('href', 'https://example.test/1');
    // The rating belongs to the album's own lines; only the source stands under the separator.
    const foot = page.locator('.home-review-card').first().locator('.home-review-foot');
    await expect(foot).toHaveText('Louder');
    const rating = await page.locator('.home-review-verdict').first().boundingBox();
    expect(rating.y + rating.height, 'the rating above the separator').toBeLessThanOrEqual((await foot.boundingBox()).y);

    await choose(page, 'Review year', '2025');
    await expect(year).toHaveAccessibleName('Review year: 2025');
    await expect(page.locator('.home-review-card h3')).toHaveText(['Review 3']);
    // One press opens the field with the cursor in it; what is typed keeps it open; the next press writes on at its end.
    await search.click();
    await expect(search).toBeFocused();
    await expect.poll(async () => Math.round((await controls.locator('.home-section-search').boundingBox()).width)).toBeGreaterThanOrEqual(width > 1600 ? 210 : 140);
    await page.keyboard.type('Review');
    await sort.focus();
    expect((await controls.locator('.home-section-search').boundingBox()).width, 'stays open').toBeGreaterThanOrEqual(width > 1600 ? 209 : 140);
    await search.click({ position: { x: 14, y: 12 } });
    expect(await search.evaluate(node => [node.selectionStart, node.selectionEnd])).toEqual([6, 6]);
    await search.fill('');
    await sort.focus();
    await expect.poll(async () => Math.round((await controls.locator('.home-section-search').boundingBox()).width)).toBe(34);
    await choose(page, 'Review year', 'All years');
    // An order that can be turned round leaves the list open, with one arrow in its row and one in the bar.
    await choose(page, 'Sort reviews', 'Rated');
    const menu = page.getByRole('menu', { name: 'Sort reviews' });
    await expect(menu).toBeVisible();
    await expect(menu.getByRole('button')).toHaveCount(1);
    await expect(sort).toHaveAccessibleName('Sort reviews: Rated, highest first');
    await menu.getByRole('button', { name: 'Turn round: lowest first' }).click();
    await expect(menu).toBeVisible();
    await expect(sort).toHaveAccessibleName('Sort reviews: Rated, lowest first');
    await expect(page.locator('.home-review-card h3')).toHaveText(['Review 2']);
    await page.evaluate(() => closeGalleryMainSurface(true, { immediate: true }));
    await expect(menu).toBeHidden();
    // The bar's arrow turns the order without opening the list, and only its own square changes under the pointer.
    const turn = controls.getByRole('button', { name: 'Turn round' });
    const look = node => node.evaluate(element => [getComputedStyle(element).backgroundColor, getComputedStyle(element).borderTopColor]);
    await page.mouse.move(5, 800);
    await expect.poll(() => look(sort).then(colors => colors[1])).toBe('rgba(0, 0, 0, 0)');
    const [still, before] = [await look(sort), await look(turn)];
    await turn.hover();
    if (width > 900) expect((await look(turn))[0]).not.toBe(before[0]);
    expect(await look(sort)).toEqual(still);
    await turn.click();
    await expect(sort).toHaveAccessibleName('Sort reviews: Rated, highest first');
    await expect(menu).toBeHidden();
  });
}

// Every list of Home's header opens under its own trigger and at least as wide, on every tab (owner, 2026-12-30).
for (const width of [1660, 390]) {
  test(`every dropdown opens under its own trigger at ${width} px, and closes with its tab`, async ({ page }) => {
    await openHome(page, { width });
    for (const [tab, labels] of [['Recent', ['Sort albums', 'Recent period']], ['Shop editions', ['Format', 'Availability', 'Sort shop editions']], ['Reviews', ['Review site', 'Review year', 'Sort reviews']]]) {
      await page.getByRole('tab', { name: tab }).click();
      for (const label of labels) {
        const field = page.getByRole('button', { name: label });
        await field.click(ON_DRAWING);
        await expect(page.locator('.gallery-anchored-menu:not([hidden])')).toHaveCount(1);
        const menu = page.getByRole('menu', { name: label });
        await expect(menu).toBeVisible();
        const [fieldBox, menuBox] = [await field.boundingBox(), await menu.boundingBox()];
        expect(Math.min(Math.abs(menuBox.x - fieldBox.x), Math.abs(menuBox.x + menuBox.width - fieldBox.x - fieldBox.width)), `${label} stands at its trigger`).toBeLessThanOrEqual(2);
        expect(menuBox.width, `${label} is as wide as its trigger`).toBeGreaterThanOrEqual(fieldBox.width - 1);
        expect(Math.abs(menuBox.y - fieldBox.y - fieldBox.height), `${label} hangs from its trigger`).toBeLessThanOrEqual(2);
        expect(menuBox.x).toBeGreaterThanOrEqual(0);
        expect(menuBox.x + menuBox.width).toBeLessThanOrEqual(width);
        await page.evaluate(() => closeGalleryMainSurface(false, { immediate: true }));
      }
    }
    await page.getByRole('button', { name: 'Sort reviews' }).click(ON_DRAWING);
    await expect(page.getByRole('menu', { name: 'Sort reviews' })).toBeVisible();
    await page.evaluate(() => showHomeSection('new'));
    await expect(page.locator('.gallery-anchored-menu:not([hidden])')).toHaveCount(0);
  });

  test(`Shop editions has a search that stays in view at ${width} px`, async ({ page }) => {
    await openHome(page, { width });
    await page.getByRole('tab', { name: 'Shop editions' }).click();
    const search = page.getByRole('searchbox', { name: 'Search shop editions' });
    await search.fill('lime');
    await expect(page.locator('.home-shop-album__title')).toHaveText(['Lime']);
    await search.fill('');
    await expect(page.locator('.home-shop-album')).toHaveCount(2);
    await page.evaluate(() => {
      const host = document.getElementById('mobile-home');
      host.style.cssText = 'flex: none; height: 300px';
      document.querySelector('.home-shop-list').style.paddingBottom = '900px';
      host.scrollTop = 500;
    });
    const [host, field] = [await page.locator('#mobile-home').boundingBox(), await search.boundingBox()];
    expect(field.y).toBeGreaterThanOrEqual(host.y - 1);
    expect(field.y - host.y, 'at the top, whatever is scrolled').toBeLessThanOrEqual(20);
  });
}

// Recent's order, search and counts (owner, 2027-01-01).
for (const width of [1660, 390]) {
  test(`Recent is sorted by a button beside its period, searched in the header and counted under the name at ${width} px`, async ({ page }) => {
    await openHome(page, { width });
    const sort = page.getByRole('button', { name: 'Sort albums' });
    const names = page.locator('#mobile-home .album-card h3');
    const summary = page.locator('[data-gallery-context-summary]');
    await expect(names).toHaveText(['Album 1', 'Album 2', 'Album 3']);
    await expect(summary).toHaveText('1 artist • 3 albums');
    const [button, period, title, counted, tabs, search] = await Promise.all([sort, page.locator('[data-extended-dropdown="home-recent-period"]'), page.locator('[data-gallery-context-name]'), summary,
      page.getByRole('tablist', { name: 'Home sections' }), page.getByRole('searchbox', { name: 'Search recent albums' })].map(part => part.boundingBox()));
    expect(button.x + button.width, 'left of the period').toBeLessThanOrEqual(period.x);
    expect(Math.abs(button.y + button.height / 2 - period.y - period.height / 2), 'on one line').toBeLessThanOrEqual(3);
    expect(counted.y, 'under the name').toBeGreaterThanOrEqual(title.y + title.height - 4);
    expect(search.x + search.width).toBeLessThanOrEqual(width);
    if (width > 900) {
      const line = await page.locator('.gallery-bar__home-tabs').evaluate((node) => { const style = getComputedStyle(node, '::before'); return { width: style.width, x: node.getBoundingClientRect().x + parseFloat(style.left) }; });
      expect(line.width, 'a line between the name and the tabs').toBe('1px');
      expect(line.x).toBeGreaterThan(title.x + title.width);
      expect(line.x).toBeLessThan(tabs.x);
    }
    // A header button has no outline until the pointer is on it.
    const outline = () => sort.evaluate(node => getComputedStyle(node).borderTopColor);
    await expect.poll(outline).toBe('rgba(0, 0, 0, 0)');
    await sort.hover(ON_DRAWING);
    if (width > 900) await expect.poll(outline).not.toBe('rgba(0, 0, 0, 0)');

    await sort.click(ON_DRAWING);
    const menu = page.getByRole('menu', { name: 'Sort albums' });
    await expect(menu.getByRole('menuitemradio')).toHaveText(['Plays', 'Last played', 'Time spent', 'Artist', 'Album year']);
    await expect(menu.getByRole('menuitemradio', { name: 'Plays' })).toHaveAttribute('aria-checked', 'true');
    await menu.getByRole('menuitemradio', { name: 'Last played' }).click();
    await expect(names).toHaveText(['Album 3', 'Album 2', 'Album 1']);
    await menu.getByRole('button', { name: 'Turn round: longest ago first' }).click();
    await expect(names).toHaveText(['Album 1', 'Album 2', 'Album 3']);
    await menu.getByRole('menuitemradio', { name: 'Time spent' }).click();
    await expect(sort).toHaveAccessibleName('Sort albums: Time spent, most first');
    await expect(page.locator('.home-recent-plays').first()).toHaveText('20 plays1h 5m');
    await page.evaluate(() => closeGalleryMainSurface(true, { immediate: true }));

    await page.getByRole('searchbox', { name: 'Search recent albums' }).fill('album 2');
    await expect(names).toHaveText(['Album 2']);
    await expect(summary).toHaveText('1 artist • 1 album');
  });
}

test('a shop edition offers its album page only where there is one', async ({ page }) => {
  await openHome(page, { width: 1660 });
  await page.getByRole('tab', { name: 'Shop editions' }).click();
  await expect(page.locator('.home-shop-album')).toHaveCount(2);
  const open = page.getByRole('button', { name: 'Album page' });
  await expect(open).toHaveCount(1);
});

test('a card name too long for its card wraps by whole words, never one letter alone', async ({ page }) => {
  await openHome(page, { width: 1660 });
  await page.getByRole('tab', { name: 'Reviews' }).click();
  const card = page.locator('.home-review-card').first();
  await expect(card).toBeVisible();
  // As in the owner's picture: the line is a little narrower than the name.
  const lines = await card.evaluate((element) => {
    const heading = element.querySelector('h3');
    const text = heading.querySelector('[data-gallery-metadata-text]') || heading;
    text.innerHTML = galleryCardTitleHtml('Uncomfortable/Unlovable');
    const whole = document.createRange();
    whole.selectNodeContents(text);
    heading.style.cssText = 'display: block; box-sizing: content-box; padding: 0; white-space: nowrap; width: max-content;';
    heading.style.cssText = `display: block; box-sizing: content-box; padding: 0; width: ${Math.ceil(whole.getBoundingClientRect().width) - 10}px;`;
    const byTop = new Map();
    const walker = document.createTreeWalker(text, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      for (let index = 0; index < node.length; index += 1) {
        const range = document.createRange();
        range.setStart(node, index); range.setEnd(node, index + 1);
        const top = Math.round(range.getBoundingClientRect().top);
        byTop.set(top, (byTop.get(top) || '') + node.data[index]);
      }
    }
    return [...byTop.values()];
  });
  expect(lines).toEqual(['Uncomfortable/', 'Unlovable']);
});

test('an older year of reviews is asked for from the year list, is read in the background, and opens from its notification', async ({ page }) => {
  await openHome(page, { width: 1660 });
  const server = { asked: [], completeFrom: 2025, calls: [] };
  await page.route(/home\.test\/home\/review-years/, (route) => {
    const request = route.request(), method = request.method();
    server.calls.push(`${method} ${new URL(request.url()).pathname}${method === 'POST' ? ` ${request.postData()}` : ''}`);
    if (method === 'POST') server.asked = [{ year: request.postDataJSON().year, sites: 8, sites_read: 3, ready: false }];
    if (method === 'DELETE') server.asked = [];
    route.fulfill({ json: { ok: true, years: server.asked, first: 2000, complete_from: server.completeFrom } });
  });
  await page.evaluate(() => {
    document.body.insertAdjacentHTML('beforeend', '<aside style="position:fixed;right:12px;bottom:12px;width:340px"><div class="cover-lookup-drawer-attention" id="released-albums-notice" hidden></div></aside>');
    window.showToast = (text) => { window.toast = text; };
  });
  await page.addScriptTag({ content: read('static/js/runtime/released-albums-notice.js') });
  await page.evaluate(() => startReleasedAlbumsNotice());
  await page.getByRole('tab', { name: 'Reviews' }).click();
  await expect(page.locator('.home-review-card')).toHaveCount(2);

  await choose(page, 'Review year', 'An older year');
  const older = page.getByRole('region', { name: 'Reviews of an older year' });
  // The newest year that can be asked for, with its neighbours beside it; there is none later.
  await expect(older.locator('strong')).toHaveText('2024');
  await expect(older.locator('.home-review-older__beside')).toHaveText(['2023', '']);
  await expect(older.getByRole('button', { name: 'A later year' })).toBeDisabled();
  await expect(page.locator('.home-review-card')).toHaveCount(0);
  await older.getByRole('button', { name: 'An earlier year' }).click();
  await expect(older.locator('strong')).toHaveText('2023');
  await expect(older.locator('.home-review-older__beside')).toHaveText(['2022', '2024']);
  // The year stands large in the middle of its row, and the button says what it does.
  const [year, find, row] = [await older.locator('strong').boundingBox(), await older.getByRole('button', { name: 'Find reviews of 2023' }).boundingBox(), await older.locator('.home-review-older__year').boundingBox()];
  expect(Math.abs((year.x + year.width / 2) - (row.x + row.width / 2))).toBeLessThanOrEqual(2);
  expect(find.y).toBeGreaterThan(year.y + year.height);
  expect(find.width).toBeLessThan(260);

  await older.getByRole('button', { name: 'Find reviews of 2023' }).click();
  await expect(older.getByRole('status')).toContainText('3 of 8 have reached 2023');
  await expect(older.getByRole('button', { name: /Find reviews/ })).toHaveCount(0);
  expect(server.calls).toContain('POST /home/review-years {"year":2023}');
  const notice = page.locator('#released-albums-notice');
  await expect(notice.getByRole('button', { name: 'Reviews of 2023: Reading: 3 of 8 sites' })).toBeVisible();

  // The sites are read: the panel and the card say so, and the card opens Reviews on that year.
  server.asked = [{ year: 2023, sites: 8, sites_read: 8, ready: true }];
  server.completeFrom = 2023;
  await page.route(/home\.test\/home\/reviews/, (route) => {
    const asked = new URL(route.request().url()).searchParams;
    const review = id => ({ id, site: 'Louder', url: `https://example.test/${id}`, artist: 'Gypsum Quay', title: `Review ${id}`, verdict: '', score: null, date: `${id === 9 ? 2023 : 2026}-05-20`, image_url: '', release_id: id, album_key: '', release_date: '', added: false, more_sites: 0, genres: [] });
    route.fulfill({ json: { ok: true, more: false, sites: [{ key: 'feed:Louder', name: 'Louder' }], years: [2026, 2025, 2023], reviews: asked.get('year') === '2023' ? [review(9)] : [review(1)] } });
  });
  await page.evaluate(() => refreshReviewYearsNotice());
  await expect(older.getByRole('status')).toHaveText('The reviews of 2023 are here.');
  await notice.getByRole('button', { name: 'Reviews of 2023: Reviews found' }).click();
  await expect(page.getByRole('button', { name: 'Review year: 2023' })).toBeVisible();
  await expect(page.locator('.home-review-card h3')).toHaveText(['Review 9']);
  await expect(older).toHaveCount(0);

  await notice.getByRole('button', { name: 'Dismiss notification' }).click();
  await expect(notice).toBeHidden();
  expect(server.calls.at(-1)).toBe('DELETE /home/review-years/2023');
});

test('a site switched off in Settings is no longer the chosen filter', async ({ page }) => {
  await openHome(page, { width: 1660 });
  await page.getByRole('tab', { name: 'Reviews' }).click();
  await expect(page.locator('.home-review-card')).toHaveCount(2);
  await choose(page, 'Review site', 'Louder');
  await expect(page.getByRole('button', { name: 'Review site: Louder' })).toBeVisible();
  await page.evaluate(() => { window.sitesOff = true; refreshHomeAfterSiteChange(); });
  await expect(page.getByRole('button', { name: 'Review site: All sites' })).toBeVisible();
  await expect(page.locator('.home-review-card')).toHaveCount(2);
});
