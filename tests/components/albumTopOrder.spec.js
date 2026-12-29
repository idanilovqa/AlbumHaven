const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { openLibrary, manyAlbums } = require('./savedListsPage.js');

const dialog = page => page.locator('#app-form-modal');
const summary = page => page.locator('[data-gallery-context-summary]');
const card = (page, name) => page.locator('#artist-groups .album-card').filter({ has: page.getByRole('button', { name, exact: true }) });
const arranging = page => page.locator('.album-arrange');
const arranged = page => arranging(page).locator('.album-arrange-item b');
const patches = writes => writes.filter(([method]) => method === 'PATCH').map(([, , body]) => body);

async function openTop(page, size = { width: 1280, height: 800 }) {
  await page.setViewportSize(size);
  const writes = await openLibrary(page, { albumsOfTop: manyAlbums });
  await page.evaluate(() => {
    document.getElementById('app-shell').style.cssText = 'display:flex;height:100vh';
    const main = document.querySelector('main');
    main.id = 'shell-main-surface';
    main.style.cssText = 'position:relative;display:flex;flex-direction:column;flex:1;min-width:0';
    document.getElementById('albums-scroll').style.cssText = 'flex:1;min-height:0;overflow-y:auto';
  });
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await page.locator('#sidebar-list').getByText('Best of 2024').click();
  await expect(card(page, 'Album 1')).toBeVisible();
  return writes;
}

async function centre(locator) {
  const box = await locator.boundingBox();
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

test('the sort button orders the top and shows the rated or the unrated albums, which keep their numbers', async ({ page }) => {
  const writes = await openTop(page);
  await expect(card(page, 'Album 2').locator('.album-position')).toHaveText('2');
  const sort = page.getByRole('button', { name: 'Sort albums' });
  const row = name => page.getByRole('menu', { name: 'Sort albums' }).locator('button').filter({ hasText: new RegExp(`^${name}$`) });
  await sort.click();
  await expect(row('Original order')).toHaveAttribute('aria-checked', 'true');
  await expect(row('Year').locator('svg')).toHaveCount(0);
  await row('Rated').click();
  await expect(summary(page)).toHaveText('10 of 40 albums');
  await expect(card(page, 'Album 5').locator('.album-position')).toHaveText('5');
  await expect(card(page, 'Album 2')).toHaveCount(0);
  expect(new URL(page.url()).searchParams.get('rated')).toBe('1');
  // A second click on the filter takes it off; it was never part of the top.
  await sort.click();
  await expect(row('Rated')).toHaveAttribute('aria-checked', 'true');
  await row('Rated').click();
  await expect(summary(page)).toHaveText('40 albums • 1h 30m');
  expect(patches(writes)).toEqual([]);

  await sort.click();
  await row('Year').click();
  await expect.poll(() => patches(writes)).toEqual([{ order: 'year' }]);

  // An order arranged by hand is replaced only after a question.
  writes.top.order = 'custom';
  await page.locator('#sidebar-list').getByText('Best of 2024').click();
  await expect.poll(() => page.evaluate(() => state.view.album_top.order)).toBe('custom');
  await sort.click();
  await expect(page.getByRole('menu', { name: 'Sort albums' }).locator('[role="menuitemradio"][aria-checked="true"]')).toHaveCount(0);
  await row('Artist').click();
  await expect(dialog(page)).toContainText('This replaces the order you arranged by hand.');
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();
  expect(patches(writes)).toHaveLength(1);
  await sort.click();
  await row('Artist').click();
  await dialog(page).getByRole('button', { name: 'Sort', exact: true }).click();
  await expect(dialog(page)).toBeHidden();
  expect(patches(writes).at(-1)).toEqual({ order: 'artist' });
});

test('an album held in the gallery waits in its own place of the small gallery, then follows the pointer', async ({ page }) => {
  const writes = await openTop(page);
  const held = await centre(card(page, 'Album 3').locator('.album-card__artbox-trigger'));
  const hold = async () => {
    await page.mouse.move(held.x, held.y);
    await page.mouse.down();
    await expect(arranging(page)).toBeVisible();
  };
  // Held and let go: nothing changes, and the album does not open.
  await hold();
  await expect(page.locator('.album-arrange-item.is-carried-place')).toHaveAttribute('data-arranged-album', '3');
  await expect(page.locator('.album-arrange-actions')).toHaveCount(0);
  await expect(arranged(page)).toHaveCount(40);
  const lifted = page.locator('.album-arrange-item__cover.is-carried');
  const place = await centre(page.locator('[data-arranged-album="3"] [data-album-place]'));
  await expect.poll(async () => Math.round(Math.abs((await centre(lifted)).x - place.x))).toBeLessThan(9);
  await page.mouse.up();
  await expect(arranging(page)).toHaveCount(0);
  await expect(card(page, 'Album 3')).toBeVisible();
  await expect(page.locator('#track-modal')).toBeHidden();

  // Moved to the first place, the others make room and every number counts anew.
  await hold();
  const first = await centre(page.locator('[data-arranged-album="1"] [data-album-place]'));
  await page.mouse.move(first.x, first.y, { steps: 6 });
  await expect(arranged(page).first()).toHaveText('Album 3');
  await expect.poll(async () => Math.round(Math.abs((await centre(lifted)).y - first.y))).toBeLessThan(80);
  await page.mouse.up();
  await expect(page.locator('[data-arranged-album="1"] .album-position')).toHaveText('2');
  expect(patches(writes)).toEqual([]);
  await page.getByRole('button', { name: 'Cancel', exact: true }).click();
  await expect(arranging(page)).toHaveCount(0);
  expect(patches(writes)).toEqual([]);

  await hold();
  await page.mouse.move(first.x, first.y, { steps: 6 });
  await expect(arranged(page).first()).toHaveText('Album 3');
  await page.mouse.up();
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(arranging(page)).toHaveCount(0);
  expect(patches(writes)).toHaveLength(1);
  expect(patches(writes)[0].album_ids.slice(0, 4)).toEqual([3, 1, 2, 4]);
  expect(patches(writes)[0].album_ids).toHaveLength(40);
  await expect(card(page, 'Album 3').locator('.album-position')).toHaveText('1');
});

test('Escape puts a carried album back, and leaving the top closes the small gallery', async ({ page }) => {
  await openTop(page);
  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  await dialog(page).getByRole('button', { name: 'Reorder' }).click();
  await expect(arranging(page)).toBeVisible();
  await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeDisabled();
  const from = await centre(page.locator('[data-arranged-album="2"]'));
  const to = await centre(page.locator('[data-arranged-album="5"]'));
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(to.x, to.y, { steps: 5 });
  await expect(arranged(page).nth(4)).toHaveText('Album 2');
  await page.keyboard.press('Escape');
  await page.mouse.up();
  await expect(arranged(page).nth(1)).toHaveText('Album 2');
  // The keyboard moves an album too.
  await page.locator('[data-arranged-album="2"]').focus();
  await page.keyboard.press('ArrowRight');
  await expect(arranged(page).nth(2)).toHaveText('Album 2');
  await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeEnabled();
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await page.locator('#sidebar-list').getByText('Late night').click();
  await page.evaluate(() => { document.getElementById('albums-scroll').style.display = 'none'; });
  await expect(arranging(page)).toHaveCount(0);
});

test('the Edit window drags an album by its number, and keeps the settings of the top', async ({ page }) => {
  const writes = await openTop(page);
  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  // Every album of the top, whatever part of the gallery has been read.
  const numbers = dialog(page).locator('[data-move-album]');
  await expect(numbers).toHaveCount(40);
  const order = dialog(page).locator('[data-album-top-order-choice]');
  await expect(order).toHaveText('Original order');
  await order.click();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('menu', { name: 'Order' })).toHaveCount(0);
  await expect(dialog(page), 'Escape closes the dropdown, not the window').toBeVisible();
  const from = await centre(numbers.nth(2));
  const to = await centre(numbers.nth(0));
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(to.x, to.y, { steps: 5 });
  await expect(dialog(page).locator('.utility-list-item-title').first()).toHaveText('Album 3');
  await page.mouse.up();
  await expect(order).toHaveText('By hand');
  await dialog(page).getByRole('switch', { name: 'Show position numbers in the gallery' }).click();
  await dialog(page).getByRole('switch', { name: /Automatically load new albums/ }).click();
  await dialog(page).getByRole('button', { name: 'Save' }).click();
  await expect(dialog(page)).toBeHidden();
  const [settings, moved] = patches(writes);
  expect(settings).toEqual({ show_positions: false, load_new_albums: true });
  expect(moved.album_ids.slice(0, 4)).toEqual([3, 1, 2, 4]);
  await expect(card(page, 'Album 3')).toBeVisible();
  await expect(page.locator('#artist-groups .album-position')).toHaveCount(0);

  // A chosen order shows at once in the list.
  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  await expect(dialog(page).getByRole('button', { name: 'Reorder' })).toBeVisible();
  await order.click();
  await page.getByRole('menu', { name: 'Order' }).getByText('Year').click();
  await expect(dialog(page).locator('.utility-list-item-title').first()).toHaveText('Album 40');
  await dialog(page).getByRole('button', { name: 'Save' }).click();
  await expect.poll(() => patches(writes).at(-1)).toEqual({ order: 'year' });
});

test('an imported relisten is suggested by year, and only an Album Top has an order', async ({ page }) => {
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await page.getByRole('button', { name: 'New Album Top' }).click();
  await page.locator('[data-saved-list-files]').setInputFiles([{ name: 'top relisten.fpl', mimeType: 'application/octet-stream', buffer: Buffer.from('a') }]);
  const order = dialog(page).locator('[data-album-top-order-choice]');
  await expect(order).toHaveText('Year');
  await expect(dialog(page)).toContainText('Suggested: relisten by year');
  await dialog(page).getByRole('button', { name: 'Playlist', exact: true }).click();
  await expect(order).toBeHidden();
  await dialog(page).getByRole('button', { name: 'Album Top', exact: true }).click();
  await dialog(page).getByRole('button', { name: 'Import' }).click();
  await expect(dialog(page)).toBeHidden();
  expect(writes[0][2]).toEqual({ ref: 'top relisten.fpl', kind: 'album_top', title: 'top relisten', order: 'year' });
});

test.describe('with a finger', () => {
  test.use({ hasTouch: true });

  const finger = async (page) => {
    const touch = await page.context().newCDPSession(page);
    return (type, point) => touch.send('Input.dispatchTouchEvent', { type, touchPoints: point ? [{ x: point.x, y: point.y }] : [] });
  };

  test('on a phone a hold lifts the album and carries it to another place', async ({ page }) => {
    const writes = await openTop(page, { width: 390, height: 780 });
    await expect(page.getByRole('button', { name: 'Sort albums' })).toBeHidden();
    const touch = await finger(page);
    const held = await centre(card(page, 'Album 1').locator('.album-card__artbox-trigger'));
    await touch('touchStart', held);
    await expect(arranging(page)).toBeVisible();
    const to = await centre(page.locator('[data-arranged-album="5"] [data-album-place]'));
    for (let step = 1; step <= 5; step += 1) await touch('touchMove', { x: held.x + (to.x - held.x) * step / 5, y: held.y + (to.y - held.y) * step / 5 });
    await expect(arranged(page).nth(4)).toHaveText('Album 1');
    await touch('touchEnd');
    await page.getByRole('button', { name: 'Save', exact: true }).click();
    await expect.poll(() => patches(writes)[0]?.album_ids.slice(0, 5)).toEqual([2, 3, 4, 5, 1]);

    // The view button offers the filter there.
    await expect(arranging(page)).toHaveCount(0);
    await page.locator('[data-gallery-view-cluster] .is-active').click();
    await page.getByRole('button', { name: 'Rated', exact: true }).click();
    await expect(summary(page)).toHaveText('10 of 40 albums');
  });

  test('on a wide touch screen a hold opens the menu, and moving on lifts the album instead', async ({ page }) => {
    await openTop(page);
    const touch = await finger(page);
    const held = await centre(card(page, 'Album 1').locator('.album-card__artbox-trigger'));
    const menu = page.locator('.album-card-context-menu:visible').first();
    await touch('touchStart', held);
    await expect(menu).toBeVisible();
    await expect(arranging(page)).toHaveCount(0);
    for (let step = 1; step <= 5; step += 1) await touch('touchMove', { x: held.x + step * 6, y: held.y });
    await expect(menu).toBeHidden();
    await expect(arranging(page)).toBeVisible();
    await touch('touchEnd');
  });
});
