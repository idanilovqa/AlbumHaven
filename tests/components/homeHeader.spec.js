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
  'player-and-waveform.js', 'search-input.js', 'home-releases.js', 'home-reviews.js', 'mobile-home.js'];
const album = (number, seconds) => ({ key: `local::${number}`, name: `Album ${number}`, album_artist: 'Gypsum Quay', year: 1993,
  preview_only: true, track_count_preview: 35, total_duration_seconds: seconds, play_count: 20, rating: number % 2 ? 10 : null });

const RECENT = [album(1, 7565), album(2, 2714), album(3, 4259)].map((item, index) => ({ ...item, play_seconds: 3900 - index * 600, last_played_at: '2026-12-3' + index + 'T10:00:00+00:00' }));
function recentAlbums(asked) {
  const albums = RECENT.filter(item => item.name.toLowerCase().includes((asked.get('q') || '').toLowerCase()));
  return { ok: true, albums: asked.get('order') === 'last' ? [...albums].reverse() : albums, album_count: albums.length, artist_count: albums.length && 1 };
}

async function openHome(page, { width, name = 'Listener' }) {
  await page.setViewportSize({ width, height: 844 });
  await page.route('http://home.test/home/shop-editions', route => route.fulfill({ json: { ok: true, albums: [
    { artist: 'Gypsum Quay', title: 'Salt', release_id: 7, date: '2027-01-20', image_url: '/gone.jpg', preorder: true, editions: [{ format: 'LP', name: 'LP', shops: [{ shop: 'Burning Shed', url: 'https://example.test/a', price: '22.99', currency: 'EUR', price_usd: '24.36' }] }] },
    { artist: 'Gypsum Quay', title: 'Lime', date: '2027-01-21', image_url: '', preorder: true, editions: [{ format: 'CD', name: 'CD', shops: [{ shop: 'Just For Kicks', url: 'https://example.test/b' }] }] },
  ] } }));
  await page.route('http://home.test/gone.jpg', route => route.fulfill({ status: 502, body: '' }));
  await page.route(/home\.test\/home\/reviews/, (route) => {
    const asked = new URL(route.request().url()).searchParams;
    const review = (id, more) => ({ id, site: 'Louder', url: `https://example.test/${id}`, artist: 'Gypsum Quay', title: `Review ${id}`, verdict: '', score: null, date: '2026-12-20', image_url: '', release_id: id, album_key: '', release_date: '', added: false, ...more });
    route.fulfill({ json: { ok: true, more: false, sites: [{ key: 'feed:Louder', name: 'Louder' }], years: [2026, 2025],
      reviews: asked.get('year') === '2025' ? [review(3)] : [review(1, { verdict: 'Strongly recommended', score: 95 }), review(2, { verdict: '4 / 5', score: 80, release_date: '2126-01-02' })] } });
  });
  await page.route(/home\.test\/(?!gone|home\/shop|home\/reviews)/, route => (route.request().url().includes('/home/recent-albums')
    ? route.fulfill({ json: recentAlbums(new URL(route.request().url()).searchParams) })
    : route.fulfill({ contentType: 'text/html', body: `<!doctype html><html data-appearance-mode="dark"><body>
      <main id="shell-main-surface" class="shell-main-surface"><header class="gallery-bar" data-gallery-bar data-gallery-bar-instance="gallery" data-gallery-bar-layout="mobile-primary">
        <button type="button" class="action-button action-button--bare mobile-bar-action" id="mobile-library-button" aria-label="Open library navigation"></button>
        <div class="gallery-bar__context"><div class="gallery-bar__title"><span data-gallery-context-name></span><span data-gallery-context-metadata hidden></span></div><span class="gallery-bar__summary" data-gallery-context-summary></span></div>
        <div class="gallery-bar__actions"></div></header>
        <section id="mobile-home" class="mobile-home" data-account-name="${name}" hidden></section></main>
      <div class="gallery-anchored-menu" id="home-recent-order-menu" data-trigger-anchor-context="content" role="menu" aria-label="Sort albums" hidden></div>
      <div class="gallery-anchored-menu" id="home-recent-period-menu" data-trigger-anchor-context="content" role="group" aria-label="Recent period" hidden></div>
      <div class="gallery-anchored-menu" id="home-shop-sort-menu" data-trigger-anchor-context="content" role="group" aria-label="Sort shop editions" hidden></div>
      ${['site', 'year', 'sort'].map(kind => `<div class="gallery-anchored-menu" id="home-review-${kind}-menu" data-trigger-anchor-context="content" role="group" aria-label="Review ${kind}" hidden></div>`).join('')}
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
    function buildAddReleaseSiteButtonHtml(id) { return '<button type="button" class="home-add-site" id="' + id + '">+</button>'; }
    window.AlbumHavenCapabilities = { allows: () => true };` });
  await page.addScriptTag({ content: read('static/js/button-component.js') });
  for (const file of RUNTIME) await page.addScriptTag({ content: read(`static/js/runtime/${file}`) });
  await page.evaluate(() => syncMobileHome());
  await expect(page.locator('#mobile-home .album-card')).toHaveCount(3);
}

for (const width of [1660, 390, 320]) {
  test(`Home's Recent period is a small dropdown in the header at ${width} px`, async ({ page }) => {
    await openHome(page, { width, name: 'The Improbable Orchestra of the Seventeen Quiet Harbours and Their Friends' });
    const control = page.locator('.gallery-bar__home-period .home-section-dropdown');
    const field = page.getByRole('combobox', { name: 'Recent period' });
    await expect(field).toHaveValue('Last 7 days');
    const box = await control.boundingBox();
    const bar = await page.locator('[data-gallery-bar]').boundingBox();
    // On web the name stands with its counts under it, and both together beside the tabs (owner, 2027-01-01).
    const name = await page.locator('[data-gallery-context-name]').boundingBox();
    const counts = await page.locator('.gallery-bar__summary-count').boundingBox();
    const title = width > 900 ? { ...name, height: counts.y + counts.height - name.y } : name;
    const tabs = await page.getByRole('tablist', { name: 'Home sections' }).boundingBox();
    expect(box.width).toBeCloseTo(142, 0);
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
    const menu = page.locator('#home-recent-period-menu');
    await page.waitForTimeout(300);
    await expect(menu).toBeVisible();
    await expect(menu.getByRole('button')).toHaveText(['Last 7 days', 'Last month', 'Last 6 months', 'Last year']);
    const panel = await menu.boundingBox();
    expect(Math.abs(panel.x + panel.width - box.x - box.width), 'the menu hangs from the dropdown').toBeLessThanOrEqual(1);
    expect(Math.abs(panel.y - box.y - box.height)).toBeLessThanOrEqual(2);
    expect(panel.x).toBeGreaterThanOrEqual(0);
    await menu.getByRole('button', { name: 'Last month' }).click();
    await expect(menu).toBeHidden();
    await expect(field).toHaveValue('Last month');

    await page.getByRole('tab', { name: 'Upcoming releases' }).click();
    await expect(control).toBeHidden();
    await page.getByRole('tab', { name: 'Recent', exact: true }).click();
    await expect(control).toBeVisible();
  });
}

for (const width of [1660, 1100, 390]) {
  test(`Shop editions keeps its sort and filters in the header, small and beside each other, at ${width} px`, async ({ page }) => {
    await openHome(page, { width });
    await page.getByRole('tab', { name: 'Shop editions' }).click();
    const sort = page.getByRole('combobox', { name: 'Sort shop editions' });
    const vinyl = page.getByRole('button', { name: 'Vinyl' });
    await expect(page.getByRole('combobox', { name: 'Recent period' })).toBeHidden();
    const bar = await page.locator('[data-gallery-bar]').boundingBox();
    const tabs = await page.getByRole('tablist', { name: 'Home sections' }).boundingBox();
    const sortBox = await page.locator('[data-home-controls="shops"] .home-section-dropdown').boundingBox();
    const pill = await vinyl.boundingBox();
    expect(sortBox.width, 'no wider than its words').toBeCloseTo(132, 0);
    const pills = await page.locator('.home-shop-controls__filters').first().locator('button').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect()).map(({ x, right }) => [x, right]));
    for (let at = 1; at < pills.length; at += 1) expect(pills[at][0] - pills[at - 1][1], 'close together').toBeLessThanOrEqual(3);
    expect(pill.width, 'a pill is as wide as its word').toBeLessThanOrEqual(80);
    expect(Math.abs((pill.y + pill.height / 2) - (sortBox.y + sortBox.height / 2)), 'one line').toBeLessThanOrEqual(2);
    expect(sortBox.y + sortBox.height, 'inside the header').toBeLessThanOrEqual(bar.y + bar.height + 0.5);
    if (width === 1660) expect(sortBox.x, 'to the right of the tabs').toBeGreaterThanOrEqual(tabs.x + tabs.width);
    else expect(sortBox.y, 'under the tabs').toBeGreaterThanOrEqual(tabs.y + tabs.height);

    await vinyl.click();
    await expect(vinyl).toHaveAttribute('aria-pressed', 'true');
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
    const year = page.getByRole('combobox', { name: 'Review year' });
    await expect(page.locator('.home-review-card')).toHaveCount(2);
    const bar = await page.locator('[data-gallery-bar]').boundingBox();
    const tabs = await page.getByRole('tablist', { name: 'Home sections' }).boundingBox();
    const searchBox = await controls.locator('.home-section-search').boundingBox();
    const yearBox = await controls.locator('.home-section-dropdown').nth(1).boundingBox();
    expect(searchBox.width, 'empty, only its looking glass').toBeCloseTo(34, 0);
    // A site's whole name fits beside the arrow; a year needs less; the order is one small button (owner, 2027-01-01).
    const site = controls.locator('.home-section-dropdown').first();
    expect((await site.boundingBox()).width).toBeCloseTo(216, 0);
    expect(yearBox.width).toBeCloseTo(118, 0);
    const sort = page.getByRole('button', { name: 'Sort reviews: Newest first' });
    expect((await sort.boundingBox()).width).toBeLessThanOrEqual(56);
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

    await year.click();
    await page.locator('#home-review-year-menu').getByRole('button', { name: '2025' }).click();
    await expect(year).toHaveValue('2025');
    await expect(page.locator('.home-review-card h3')).toHaveText(['Review 3']);
    // One press opens the field with the cursor in it; what is typed keeps it open; the next press writes on at its end.
    await search.click();
    await expect(search).toBeFocused();
    await expect.poll(async () => Math.round((await controls.locator('.home-section-search').boundingBox()).width)).toBe(210);
    await page.keyboard.type('Review');
    await sort.focus();
    expect((await controls.locator('.home-section-search').boundingBox()).width).toBeCloseTo(210, 0);
    await search.click({ position: { x: 14, y: 12 } });
    expect(await search.evaluate(node => [node.selectionStart, node.selectionEnd])).toEqual([6, 6]);
    await search.fill('');
    await sort.focus();
    await expect.poll(async () => Math.round((await controls.locator('.home-section-search').boundingBox()).width)).toBe(34);
    await sort.click();
    await page.locator('#home-review-sort-menu').getByRole('menuitemradio', { name: 'Highest rated' }).click();
    await expect(page.getByRole('button', { name: 'Sort reviews: Highest rated' })).toBeVisible();
  });
}

// Every list of Home's header opens under its own field and as wide, on every tab (owner, 2026-12-30).
for (const width of [1660, 390]) {
  test(`every dropdown opens under its own field at ${width} px, and closes with its tab`, async ({ page }) => {
    await openHome(page, { width });
    for (const [tab, labels] of [['Recent', ['Recent period']], ['Shop editions', ['Sort shop editions']], ['Reviews', ['Review site', 'Review year']]]) {
      await page.getByRole('tab', { name: tab }).click();
      for (const label of labels) {
        const field = page.getByRole('combobox', { name: label });
        await field.click();
        const menu = page.locator('.gallery-anchored-menu:not([hidden])');
        await expect(menu).toHaveCount(1);
        const [fieldBox, menuBox] = [await field.boundingBox(), await menu.boundingBox()];
        expect(Math.abs(menuBox.x - fieldBox.x), `${label} starts with its field`).toBeLessThanOrEqual(2);
        expect(Math.abs(menuBox.width - fieldBox.width), `${label} is as wide as its field`).toBeLessThanOrEqual(2);
        expect(Math.abs(menuBox.y - fieldBox.y - fieldBox.height), `${label} hangs from its field`).toBeLessThanOrEqual(2);
        await page.evaluate(() => closeGalleryMainSurface(false, { immediate: true }));
      }
    }
    await page.getByRole('button', { name: 'Sort reviews' }).click();
    await expect(page.locator('#home-review-sort-menu')).toBeVisible();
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
    const [button, period, title, counted, tabs, search] = await Promise.all([sort, page.locator('.gallery-bar__home-period .home-section-dropdown'), page.locator('[data-gallery-context-name]'), summary,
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
    await sort.hover();
    if (width > 900) await expect.poll(outline).not.toBe('rgba(0, 0, 0, 0)');

    await sort.click();
    const menu = page.locator('#home-recent-order-menu');
    await expect(menu.getByRole('menuitemradio')).toHaveText(['Most played', 'Last played', 'Time spent', 'Artist', 'Album year']);
    await expect(menu.getByRole('menuitemradio', { name: 'Most played' })).toHaveAttribute('aria-checked', 'true');
    await menu.getByRole('menuitemradio', { name: 'Last played' }).click();
    await expect(menu).toBeHidden();
    await expect(names).toHaveText(['Album 3', 'Album 2', 'Album 1']);
    await sort.click();
    await menu.getByRole('menuitemradio', { name: 'Time spent' }).click();
    await expect(page.locator('.home-recent-plays').first()).toHaveText('20 plays1h 5m');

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
