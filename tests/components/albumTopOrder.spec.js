const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { openLibrary, letGalleryScroll, manyAlbums } = require('./savedListsPage.js');

const dialog = page => page.locator('#app-form-modal');
const summary = page => page.locator('[data-gallery-context-summary]');
const card = (page, name) => page.locator('#artist-groups .album-card').filter({ has: page.getByRole('button', { name, exact: true }) });
const arranging = page => page.locator('.album-arrange');
const arranged = page => arranging(page).locator('.album-arrange-item b');
const orderNamed = (page, name) => dialog(page).getByRole('group', { name: 'Order' }).getByRole('button', { name });
const chosenOrder = page => dialog(page).locator('.album-top-order[aria-pressed="true"]');
const patches = writes => writes.filter(([method]) => method === 'PATCH').map(([, , body]) => body);

async function openTop(page, size = { width: 1280, height: 800 }) {
  await page.setViewportSize(size);
  const writes = await openLibrary(page, { albumsOfTop: manyAlbums });
  await letGalleryScroll(page);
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
  await expect(summary(page)).toHaveText('40 albums 1 hour 30 minutes', { useInnerText: true });
  expect(patches(writes)).toEqual([]);

  await sort.click();
  await row('Year').click();
  await expect.poll(() => patches(writes)).toEqual([{ order: 'year' }]);

  // A top that was never arranged by hand does not offer that order.
  await sort.click();
  await expect(row('By hand')).toHaveCount(0);
  await page.keyboard.press('Escape');
  // One that was keeps it through every other order, so nothing is asked and it can be taken again.
  Object.assign(writes.top, { order: 'custom', arranged: true });
  await page.locator('#sidebar-list').getByText('Best of 2024').click();
  await expect.poll(() => page.evaluate(() => state.view.album_top.order)).toBe('custom');
  await sort.click();
  await expect(row('By hand')).toHaveAttribute('aria-checked', 'true');
  await row('Artist').click();
  await expect.poll(() => patches(writes).at(-1)).toEqual({ order: 'artist' });
  await expect(dialog(page)).toBeHidden();
  await sort.click();
  await row('By hand').click();
  await expect.poll(() => patches(writes).at(-1)).toEqual({ order: 'custom' });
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
  // The place it came from is marked, over the album that stands there meanwhile.
  await expect(page.locator('.is-carry-origin')).toHaveCount(1);
  await expect(arranged(page).nth(2)).toHaveText('Album 2');
  await expect(page.locator('.album-arrange-item').nth(2)).toHaveClass(/is-carry-origin/);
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
  // As a hold leaves it: the small gallery open, nothing moved.
  await page.evaluate(async () => { const { ref } = shownAlbumTop(); openAlbumTopArranging(ref, (await readAlbumTopAlbums(ref)).albums).showActions(); });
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
  // Edit is the first button of the header.
  await expect(page.locator('.gallery-bar__actions > button').first()).toHaveAccessibleName('Edit Album Top');
  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  // Every album of the top, whatever part of the gallery has been read.
  const numbers = dialog(page).locator('[data-move-album]');
  await expect(numbers).toHaveCount(40);
  // The order of a top that exists is chosen from its gallery's sort menu, not here (owner 2027-01-01).
  await expect(dialog(page).locator('.album-top-order')).toHaveCount(0);
  await numbers.nth(2).scrollIntoViewIfNeeded();
  const from = await centre(numbers.nth(2));
  const to = await centre(numbers.nth(0));
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(to.x, to.y, { steps: 5 });
  await expect(dialog(page).locator('.utility-list-item-title').first()).toHaveText('Album 3');
  await page.mouse.up();
  await dialog(page).getByRole('switch', { name: 'Show position numbers in the gallery' }).click();
  // Turning the loading on adds what the top's artists released since, to be seen before Save; off takes it out.
  const loading = dialog(page).getByRole('switch', { name: /Automatically load new albums/ });
  await loading.click();
  await expect(dialog(page).getByText('Newest album')).toBeVisible();
  await expect(numbers).toHaveCount(41);
  // Only what the switch brought in is marked, left of its X.
  const marks = dialog(page).locator('.saved-list-entry__auto');
  await expect(marks).toHaveCount(1);
  await expect(marks).toHaveText('Added automatically');
  const newest = dialog(page).locator('.saved-list-entry', { hasText: 'Newest album' });
  const [mark, cross] = await Promise.all([newest.locator('.saved-list-entry__auto'), newest.locator('[data-saved-list-remove]')].map(item => item.boundingBox()));
  expect(mark.x + mark.width).toBeLessThanOrEqual(cross.x);
  await loading.click();
  await expect(numbers).toHaveCount(40);
  await loading.click();
  await dialog(page).getByRole('button', { name: 'Save' }).click();
  await expect(dialog(page)).toBeHidden();
  expect(writes.find(([method, path]) => method === 'POST' && path.endsWith('/items'))[2]).toEqual({ album_ids: [99] });
  const [settings, moved] = patches(writes);
  expect(settings).toEqual({ show_positions: false, load_new_albums: true });
  expect(moved.album_ids.slice(0, 4)).toEqual([3, 1, 2, 4]);
  await expect(card(page, 'Album 3')).toBeVisible();
  await expect(page.locator('#artist-groups .album-position')).toHaveCount(0);

  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  await expect(dialog(page).getByRole('button', { name: 'Reorder' })).toHaveCount(0);
  await expect(dialog(page).locator('.saved-list-entry__auto'), 'a saved album is an album like the others').toHaveCount(0);
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();

  // A new top has its order to choose, and no numbers yet whose look could be set.
  await page.getByRole('button', { name: 'New Album Top' }).click();
  await expect(chosenOrder(page)).toHaveAccessibleName('Original order');
  await expect(dialog(page).getByRole('switch', { name: 'Show position numbers in the gallery' })).toBeVisible();
  await expect(dialog(page).getByRole('switch', { name: 'Put the numbers on the covers' })).toHaveCount(0);
  await expect(dialog(page).getByRole('switch', { name: /Dark shade behind the numbers/ })).toHaveCount(0);
});

test('an imported relisten is suggested by year, and only an Album Top has an order', async ({ page }) => {
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await page.getByRole('button', { name: 'New Album Top' }).click();
  await page.locator('[data-saved-list-files]').setInputFiles([{ name: 'top relisten.fpl', mimeType: 'application/octet-stream', buffer: Buffer.from('a') }]);
  await expect(chosenOrder(page)).toHaveAccessibleName('Year');
  await expect(orderNamed(page, 'By hand')).toBeHidden();
  await expect(dialog(page)).toContainText('Suggested: relisten by year');
  await dialog(page).getByRole('button', { name: 'Playlist', exact: true }).click();
  await expect(chosenOrder(page)).toBeHidden();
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
    // A phone's side bar is a drawer: the gallery has the whole width, and the fifth album is not at its edge.
    await page.evaluate(() => { document.getElementById('shell-navigation-rail').style.display = 'none'; });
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

test('sorted by artist, the albums can stand under their artists; the switch is only in Edit', async ({ page }) => {
  const writes = await openTop(page);
  const headers = page.locator('#artist-groups .family-artist-header');
  const group = dialog(page).getByRole('switch', { name: 'Group albums by artist' });
  await expect(headers).toHaveCount(0);
  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  await expect(group).toBeHidden();
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();
  // The order of a made top is set by its sort button; Edit then offers the grouping.
  await page.locator('[data-album-top-sort]').click();
  await page.locator('#album-top-sort-menu').getByText('Artist').click();
  await expect.poll(() => patches(writes).at(-1)).toEqual({ order: 'artist' });
  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  await group.click();
  await dialog(page).getByRole('button', { name: 'Save' }).click();
  await expect.poll(() => patches(writes).at(-1)).toEqual({ group_artists: true });
  await expect(headers.first().locator('.artist-name')).toHaveText('Artist 0');
  await expect(headers.first()).toContainText('6 albums');
  await expect(page.locator('[data-gallery-context-name]'), 'the header still names the top').toHaveText('Best of 2024');

  await page.locator('[data-album-top-sort]').click();
  await expect(page.locator('#album-top-sort-menu')).not.toContainText('Group');
  await page.locator('#album-top-sort-menu').getByText('Year').click();
  await expect(headers).toHaveCount(0);
});

test('the numbers can stand on the bottom left corner of the covers', async ({ page }) => {
  const writes = await openTop(page);
  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  const onCovers = dialog(page).getByRole('switch', { name: 'Put the numbers on the covers' });
  const numbers = dialog(page).getByRole('switch', { name: 'Show position numbers in the gallery' });
  await numbers.click();
  await expect(onCovers, 'without numbers there is nothing to put there').toBeHidden();
  await expect(dialog(page).getByRole('switch').last(), 'a line parts the settings').toHaveCSS('border-top-width', '1px');
  await numbers.click();
  // The shade belongs to numbers that stand on the covers.
  const shaded = dialog(page).getByRole('switch', { name: /Dark shade behind the numbers/ });
  await expect(shaded).toBeHidden();
  await onCovers.click();
  await expect(shaded).toBeVisible();
  await dialog(page).getByRole('button', { name: 'Save' }).click();
  await expect.poll(() => patches(writes).at(-1)).toEqual({ positions_on_cover: true });
  const number = card(page, 'Album 1').locator('.album-position');
  await expect(card(page, 'Album 1').locator('.album-card__artbox-trigger > .album-position')).toHaveText('1');
  await expect(number).toHaveCount(1);
  const [cover, place] = await Promise.all([card(page, 'Album 1').locator('.album-card__artbox-trigger'), number].map(item => item.boundingBox()));
  expect(Math.abs(cover.y + cover.height - place.y - place.height)).toBeLessThan(2);
  expect(Math.abs(cover.x - place.x)).toBeLessThan(2);

  // Only the digits, outlined, instead of the dark shade.
  const shade = () => number.evaluate(item => [getComputedStyle(item).backgroundImage === 'none', parseFloat(getComputedStyle(item).webkitTextStrokeWidth) > 0]);
  expect(await shade()).toEqual([false, false]);
  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  await dialog(page).getByRole('switch', { name: /Dark shade behind the numbers/ }).click();
  await dialog(page).getByRole('button', { name: 'Save' }).click();
  await expect.poll(() => patches(writes).at(-1)).toEqual({ shade_positions: false });
  await expect.poll(shade).toEqual([true, true]);
});

test('a row dragged in the Edit window stays under the pointer, and the list scrolls ever faster past its edge', async ({ page }) => {
  await openTop(page, { width: 1280, height: 600 });
  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  const numbers = dialog(page).locator('[data-move-album]');
  await expect(numbers).toHaveCount(40);
  await numbers.nth(0).scrollIntoViewIfNeeded();
  const from = await centre(numbers.nth(0));
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move(from.x, from.y + 30);
  const offPointer = () => page.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => {
    const row = document.querySelector('.saved-list-entry.is-carried').getBoundingClientRect();
    done(row.top + row.height / 2);
  }))));
  // Two frames later it is where the pointer is: nothing trails behind.
  expect(Math.abs(await offPointer() - from.y - 30)).toBeLessThan(3);

  // Held below the list: what is scrolled in the second stretch of time is more than in the first.
  // Held just inside the window's lower edge, where the pace still has room to grow.
  const edge = await dialog(page).locator('#app-form-content').boundingBox();
  await page.mouse.move(from.x, edge.y + edge.height - 14);
  const scrolled = await page.evaluate(() => new Promise((done) => {
    // The window is the one scroller of its list.
    const list = document.querySelector('#app-form-content');
    const start = performance.now();
    const tops = [list.scrollTop];
    const read = () => {
      if (performance.now() - start >= tops.length * 250) tops.push(list.scrollTop);
      if (tops.length > 2) done(tops); else requestAnimationFrame(read);
    };
    requestAnimationFrame(read);
  }));
  expect(scrolled[1]).toBeGreaterThan(scrolled[0]);
  expect(scrolled[2] - scrolled[1]).toBeGreaterThan(scrolled[1] - scrolled[0]);
  await page.mouse.up();
  await expect(dialog(page).locator('.utility-list-item-title').first()).toHaveText('Album 2');
});
