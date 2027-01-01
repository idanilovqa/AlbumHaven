const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { openLibrary, letGalleryScroll, fileRef, manyAlbums } = require('./savedListsPage.js');

const tree = page => page.locator('#sidebar-list');
const dialog = page => page.locator('#app-form-modal');
const songTitles = page => page.locator('#non-album-modal [data-track-row-path]');
// Rows get their real height as they come into view, so the end is reached by scrolling on, as a person does.
const scrollToEverySong = page => expect(async () => {
  await songTitles(page).last().scrollIntoViewIfNeeded();
  await expect(songTitles(page)).toHaveCount(130, { timeout: 500 });
}).toPass({ timeout: 8000 });

const entryRow = (page, title) => dialog(page).locator('.navigation-tree-item--wide')
  .filter({ has: page.getByText(title, { exact: true }) });

test('a playlist opens from the side bar with every song, and Edit renames it and takes songs out', async ({ page }) => {
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await expect(page.locator('#library-navigation-heading')).toHaveText('Playlists');
  await tree(page).getByText('Late night').click();
  await expect(songTitles(page)).toHaveCount(100);
  await expect(songTitles(page).first()).toContainText('Song 1');
  await expect(page.locator('#non-album-modal .gallery-bar__summary')).toHaveText('130 songs • 7 hours 13 minutes', { useInnerText: true });
  await scrollToEverySong(page);
  await expect(songTitles(page).last()).toContainText('Song 130');

  await page.getByRole('button', { name: 'Edit Playlist' }).click();
  // Typing goes on from the end of the name.
  await expect(dialog(page).getByLabel('Name')).toBeFocused();
  await page.keyboard.type('s');
  await expect(dialog(page).getByLabel('Name')).toHaveValue('Late nights');
  // A click on a song in the list leaves it there; its X takes it out.
  await entryRow(page, 'Song 3').click();
  await dialog(page).getByRole('button', { name: 'Remove Song 2', exact: true }).click();
  await dialog(page).getByRole('button', { name: 'Save' }).click();
  await expect(dialog(page)).toBeHidden();
  expect(writes).toEqual([
    ['PATCH', '/playlists/p1', { title: 'Late nights' }],
    ['DELETE', '/playlists/p1/items', { track_ids: [2] }],
  ]);
  await expect(tree(page)).toContainText('Late nights');
});

test('a rename redraws the name in the header and the side bar, and reads no songs or albums again', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page);
  const rename = async (kind, title) => {
    await page.getByRole('button', { name: `Edit ${kind}` }).click();
    await dialog(page).getByLabel('Name').fill(title);
    const before = writes.reads.length;
    await dialog(page).getByRole('button', { name: 'Save' }).click();
    await expect(dialog(page)).toBeHidden();
    await expect(tree(page)).toContainText(title);
    return writes.reads.slice(before);
  };
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await tree(page).getByText('Best of 2024').click();
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('Best of 2024');
  await expect(page.locator('[data-gallery-context-summary]')).toHaveText('2 albums 1 hour 30 minutes', { useInnerText: true });
  expect(await rename('Album Top', 'Best of all')).toEqual(['/album-tops']);
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('Best of all');
  // The live feed's own word of the same rename reads no albums either; one of new albums does.
  const live = (ref) => page.evaluate(which => refreshSavedLists('album-tops', new Set([which])), ref);
  let before = writes.reads.length;
  await live('t1');
  expect(writes.reads.slice(before)).toEqual(['/album-tops']);
  writes.lists['album-tops'][0].changed = '2';
  before = writes.reads.length;
  await live('t1');
  await expect.poll(() => writes.reads.slice(before)).toEqual(['/album-tops', '/view-data']);

  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await expect(songTitles(page)).toHaveCount(100);
  expect(await rename('Playlist', 'Early morning')).toEqual(['/playlists']);
  await expect(page.locator('#non-album-modal')).toContainText('Early morning');
  await expect(songTitles(page)).toHaveCount(100);
});

test('an Album Top is made from the library search and opens as a gallery of its own', async ({ page }) => {
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await page.getByRole('button', { name: 'New Album Top' }).click();
  await expect(dialog(page).getByRole('button', { name: 'Create' })).toBeDisabled();
  await dialog(page).getByLabel('Name').fill('Sunday');
  await dialog(page).locator('input[type="search"]').fill('orch');
  // The rows of the shared navigation tree: a click anywhere on one adds its album; only its X takes it out.
  const row = title => entryRow(page, title);
  await expect(row('Harvest')).toContainText('The Long Field • 2001 • “Orchard Lane”');
  await expect(row('Orchard')).toHaveCSS('cursor', 'pointer');
  await expect(row('Orchard')).toHaveAccessibleName(/Orchard.*Add$/);
  await row('Orchard').click({ position: { x: 90, y: 20 } });
  await expect(row('Orchard')).toHaveClass(/is-selected/);
  // The highlight alone says that it is added.
  await expect(row('Orchard').locator('.action-button__icon')).toHaveCount(0);
  const count = dialog(page).locator('[data-saved-list-count]');
  await expect(count).toHaveText('1 album added');
  await row('Harvest').click();
  await expect(count).toHaveText('2 albums added');
  await row('Harvest').click();
  await expect(count).toHaveText('2 albums added');
  const remove = title => dialog(page).getByRole('button', { name: `Remove ${title}`, exact: true });
  await remove('Harvest').click();
  await expect(row('Harvest')).not.toHaveClass(/is-selected/);
  // The count leads to what is in the top so far.
  await count.getByRole('button', { name: '1 album added' }).click();
  await expect(dialog(page).locator('input[type="search"]')).toHaveValue('');
  await expect(dialog(page).locator('.utility-list-item-title')).toHaveText(['Orchard']);
  await row('Orchard').click();
  await expect(dialog(page).locator('.utility-list-item-title')).toHaveText(['Orchard']);
  const clear = 'rgba(0, 0, 0, 0)';
  await page.mouse.move(0, 0);
  await expect(remove('Orchard')).toHaveCSS('border-color', clear);
  await expect(remove('Orchard')).not.toHaveCSS('border-radius', '50%');
  await remove('Orchard').hover();
  await expect(remove('Orchard')).not.toHaveCSS('border-color', clear);
  await dialog(page).getByRole('button', { name: 'Create' }).click();
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('Sunday');
  await expect(page.locator('[data-gallery-context-summary]')).toHaveText('2 albums');
  await expect(page.locator('#artist-groups')).toContainText('Hearth');
  expect(new URL(page.url()).searchParams.get('album_top')).toBe('made');
  expect(writes).toEqual([
    ['POST', '/album-tops', { title: 'Sunday', order: 'original', show_positions: true, positions_on_cover: false, shade_positions: true, group_artists: false, load_new_albums: false }],
    ['POST', '/album-tops/made/items', { album_ids: [7] }],
  ]);

  await page.getByRole('button', { name: 'Edit Album Top' }).click();
  const red = 'rgb(239, 83, 80)';
  await expect(dialog(page).getByRole('button', { name: 'Delete' })).toHaveCSS('background-color', red);
  await expect(dialog(page).getByRole('button', { name: 'Save' })).not.toHaveCSS('background-color', red);
  await dialog(page).getByRole('button', { name: 'Delete' }).click();
  await expect(dialog(page)).toContainText('Delete Sunday?');
  await page.mouse.move(0, 0);
  await expect(dialog(page).getByRole('button', { name: 'Delete' })).toHaveCSS('background-color', red);
  // The live feed tells of the deletion before the window closes.
  await page.evaluate(() => {
    const change = changeSavedList;
    window.changeSavedList = async (...args) => {
      const answer = await change(...args);
      await refreshSavedLists('album-tops', new Set(['made']));
      return answer;
    };
  });
  const galleries = () => writes.reads.filter(name => name === '/view-data').length;
  const before = galleries();
  await dialog(page).getByRole('button', { name: 'Delete' }).click();
  // Its neighbour opens and is the selected one; the deleted top is not read again.
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('Best of 2024');
  await expect(tree(page).locator('.is-selected')).toContainText('Best of 2024');
  await expect(tree(page)).not.toContainText('Sunday');
  expect(writes.at(-1).slice(0, 2)).toEqual(['DELETE', '/album-tops/made']);
  expect(galleries()).toBe(before + 1);
  // Without another top nothing is selected, and the side bar stays with the Album Tops.
  writes.lists['album-tops'] = [];
  await page.evaluate(() => refreshSavedLists('album-tops', new Set(['t1'])));
  await expect(page.locator('#non-album-modal')).toContainText('Nothing is selected');
  await expect.poll(galleries).toBe(before + 2);
  await expect(page.locator('#library-navigation-heading')).toHaveText('Album Tops');
  await expect(tree(page)).toContainText('No Album Tops yet');
});

const playlistFile = name => ({ name, mimeType: 'application/octet-stream', buffer: Buffer.from('x') });

test('a bar shows how far the reading of playlist files is, and closing the window ends the reading', async ({ page }) => {
  await openLibrary(page);
  // The server's lines are sent by hand, one at a time.
  await page.evaluate(() => {
    const send = window.fetch;
    window.readings = [];
    window.fetch = (input, init) => {
      if (!String(input).includes('/analyze')) return send(input, init);
      const reading = {};
      const body = new ReadableStream({ start(controller) {
        reading.say = line => controller.enqueue(new TextEncoder().encode(line));
      }, cancel() { reading.ended = true; } });
      window.readings.push(reading);
      return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'application/x-ndjson' } }));
    };
  });
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await page.getByRole('button', { name: 'New Playlist' }).click();
  await page.locator('[data-saved-list-files]').setInputFiles(['one.fpl', 'two.fpl'].map(playlistFile));
  const bar = dialog(page).getByRole('progressbar');
  const at = async (percent, name) => {
    await expect(bar).toHaveAttribute('aria-valuenow', String(percent));
    await expect(dialog(page).locator('.saved-list-progress')).toHaveText(`Reading ${name}…${percent}%`);
    await expect.poll(async () => Math.round(100 * (await bar.locator('div').boundingBox()).width / (await bar.boundingBox()).width))
      .toBeGreaterThanOrEqual(percent - 1);
  };
  const say = (index, line) => page.evaluate(([which, text]) => window.readings[which].say(text), [index, line]);
  await at(0, 'one.fpl');
  await say(0, '{"progress": 40}\n{"prog');
  await at(20, 'one.fpl');
  await say(0, 'ress": 90}\n');
  await at(45, 'one.fpl');
  await say(0, '{"ok": false, "error": "No."}\n');
  await at(50, 'two.fpl');
  await say(1, '{"progress": 60}\n');
  await at(80, 'two.fpl');
  await expect(dialog(page).getByRole('button', { name: 'Import' })).toBeDisabled();
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();
  await expect(dialog(page)).toBeHidden();
  expect(await page.evaluate(() => window.readings.map(reading => Boolean(reading.ended)))).toEqual([true, true]);
});

test('playlist files show what was found, take the chosen kind and open once imported', async ({ page }) => {
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await page.getByRole('button', { name: 'New Album Top' }).click();
  await page.locator('[data-saved-list-files]').setInputFiles(['top.fpl', 'road.m3u', 'broken.pls', 'damaged.wpl'].map(playlistFile));
  const rows = dialog(page).locator('.saved-list-import');
  await expect(rows).toHaveCount(4);
  await expect(rows.nth(0)).toContainText('31 albums will be imported2 repeats removed');
  await expect(rows.nth(1)).toContainText('96 songs will be imported2 repeats removed');
  await expect(rows.nth(2)).toContainText('This file is not a playlist.');
  await expect(rows.nth(3)).toContainText('This playlist file is damaged.');
  await expect(dialog(page).getByRole('progressbar')).toBeHidden();
  await expect(rows.nth(1), 'only a likely Album Top is suggested').not.toContainText('Suggested');

  // Either choice, once taken, looks the same: green. The suggestion stays whichever is taken.
  const choice = name => rows.nth(0).getByRole('button', { name, exact: true });
  const look = button => button.evaluate(node => [getComputedStyle(node).backgroundColor, getComputedStyle(node).color]);
  const suggestion = rows.nth(0).getByText('Suggested: whole albums');
  await expect(suggestion).toBeVisible();
  await expect(choice('Album Top')).toHaveAttribute('aria-pressed', 'true');
  const [taken, left] = [await look(choice('Album Top')), await look(choice('Playlist'))];
  expect(taken).not.toEqual(left);
  await choice('Playlist').click();
  await page.mouse.move(0, 0);
  expect([await look(choice('Playlist')), await look(choice('Album Top'))]).toEqual([taken, left]);
  await expect(suggestion).toBeVisible();
  await choice('Album Top').click();

  // Several files show no songs or albums of their own.
  await expect(dialog(page).locator('[data-saved-list-entries]')).toHaveCount(0);
  expect(writes.reads.filter(path => path.includes('/entries'))).toEqual([]);

  // Missing songs are counted in a heading that looks like the one above it, and unfolds at a click.
  const notFound = rows.nth(0).locator('summary').last();
  await expect(notFound).toHaveText('4 songs not found');
  await expect(notFound).toHaveCSS('cursor', 'pointer');
  const sizes = await rows.nth(0).locator('.saved-list-import__result b').evaluateAll(numbers => numbers.map(number => getComputedStyle(number).fontSize));
  expect(sizes).toHaveLength(2);
  expect(sizes[0]).toBe(sizes[1]);
  await expect(rows.nth(0).locator('details').last().locator('li').first()).toBeHidden();
  await notFound.click();
  await expect(rows.nth(0).locator('details').last().locator('li')).toHaveText(['Nobody - Unknown', 'and 3 more']);
  await expect(notFound.locator('.saved-list-import__fold')).toHaveCSS('transform', /matrix\(0, 1, -1, 0/);

  // Work already done is not lost to Escape or to a click beside the window.
  await page.keyboard.press('Escape');
  await page.mouse.click(3, 3);
  await expect(rows).toHaveCount(4);
  await expect(dialog(page)).toBeVisible();
  await rows.nth(1).getByRole('button', { name: 'Album Top' }).click();
  await expect(rows.nth(1)).toContainText('31 albums will be imported2 repeats removed · 3 songs without an album left out');
  await dialog(page).getByRole('button', { name: 'Import' }).click();
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('road');
  expect(writes.map(([, , body]) => body)).toEqual([
    { ref: 'top.fpl', kind: 'album_top', title: 'top', order: 'original' },
    { ref: 'road.m3u', kind: 'album_top', title: 'road', order: 'original' },
  ]);
  await expect(tree(page)).toContainText('road');
});

test('a list that was imported or chosen stays open, whatever page was open before it', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await openLibrary(page);
  await page.evaluate(() => window.addEventListener('popstate', () => { window.backSteps = (window.backSteps || 0) + 1; handleMobilePagePopState(); }));
  // The Back step that once closed the page before landed a moment after the new list had been asked for.
  const staysOpen = async (heading, title) => {
    const name = page.locator(heading === 'Playlists' ? '#non-album-modal-title' : '[data-gallery-context-name]');
    await expect(name).toHaveText(title);
    await page.waitForTimeout(400);
    await expect(name).toHaveText(title);
    await expect(page.locator('#non-album-modal')).toBeVisible({ visible: heading === 'Playlists' });
    await expect(page.locator('#library-navigation-heading')).toHaveText(heading);
    expect(await page.evaluate(() => window.backSteps || 0)).toBe(0);
  };
  const importFile = async (name) => {
    await page.locator('[data-new-saved-list]').click();
    await page.locator('[data-saved-list-files]').setInputFiles([playlistFile(name)]);
    await dialog(page).getByRole('button', { name: 'Import' }).click();
  };
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await staysOpen('Playlists', 'Late night');
  // Looked at on the way from a playlist to an Album Top, the side bar never turns to the artists.
  await page.evaluate(() => {
    window.headings = [];
    const heading = document.getElementById('library-navigation-heading');
    new MutationObserver(() => window.headings.push(heading.textContent)).observe(heading, { childList: true, characterData: true, subtree: true });
  });
  await importFile('top.fpl');
  await staysOpen('Album Tops', 'top');
  expect(await page.evaluate(() => window.headings)).not.toContain('Artists');
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await importFile('road.m3u');
  await staysOpen('Playlists', 'road');
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await tree(page).getByText('Best of 2024').click();
  await staysOpen('Album Tops', 'Best of 2024');
});

test('a playlist song names its artist under the title and its cover opens full size', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  const first = songTitles(page).first();
  await expect(first.locator('.album-track-table__secondary')).toContainText('Orlo');
  await expect(first.locator('.album-track-table__secondary-album')).toBeHidden();
  await expect(first.locator('[data-cdt-column="album"]')).toHaveText('Static Bloom • 1998');
  await first.getByRole('button', { name: 'Enlarge Cover of Static Bloom' }).click();
  await expect(page.locator('#image-lightbox')).toBeVisible();
});

test('the full-size art of a song: a spinner under the preview, no blink the second time, no blue outlines', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await openLibrary(page);
  const picture = (size, color) => ({ contentType: 'image/svg+xml', body: `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}"><rect width="100%" height="100%" fill="${color}"/></svg>` });
  let arrive;
  const arrived = new Promise((resolve) => { arrive = resolve; });
  await page.route('**/art-small', (route) => route.fulfill(picture(120, 'gray')));
  await page.route('**/art-full', async (route) => { await arrived; await route.fulfill(picture(600, 'green')); });
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  // The viewer's own styles, and the size base-layout.css gives a spinner.
  await page.addStyleTag({ path: 'music_app/static/css/runtime/track-modal-and-lightbox.css' });
  await page.addStyleTag({ content: '.ui-spinner--compact { width: 24px; height: 24px; }' });
  const art = songTitles(page).first().getByRole('button', { name: 'Enlarge Cover of Static Bloom' });
  await art.evaluate((button) => { button.dataset.coverSrc = '/art-full'; button.querySelector('img').src = '/art-small'; return button.querySelector('img').decode(); });
  const viewer = page.locator('#image-lightbox');
  const shown = viewer.locator('.image-lightbox-image');
  // Its own box has no height, so that the picture does not move.
  const waiting = viewer.locator('.image-lightbox-waiting > .ui-spinner');
  await art.click();
  await expect(shown).toHaveAttribute('src', /art-small/);
  await expect(waiting).toBeVisible();
  await expect(viewer.locator('.image-lightbox-waiting')).toHaveCSS('opacity', '1');
  const [preview, spinner] = [await shown.boundingBox(), await waiting.boundingBox()];
  expect(spinner.y, 'the spinner is under the preview, never over it').toBeGreaterThanOrEqual(preview.y + preview.height);
  await expect(viewer.locator('.image-lightbox-close')).not.toBeFocused();
  arrive();
  await expect(shown).toHaveAttribute('src', /art-full/);
  await expect(waiting).toBeHidden();
  await page.keyboard.press('Escape');
  await expect(viewer).toBeHidden();
  await expect(art).toBeFocused();
  await expect(art).toHaveCSS('outline-style', 'none');
  // Opened again, every picture the viewer shows is the full size.
  await page.evaluate(() => {
    window.shownArt = [];
    new MutationObserver((changes) => changes.forEach(({ target }) => { if (target.getAttribute('src')) window.shownArt.push(target.getAttribute('src')); }))
      .observe(document.getElementById('image-lightbox-image'), { attributes: true, attributeFilter: ['src'] });
  });
  await art.click();
  await expect(shown).toBeVisible();
  expect(await page.evaluate(() => window.shownArt)).toEqual(['/art-full']);
});

test('a double click on the small art of a song plays it and opens nothing', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  const first = songTitles(page).first();
  await page.evaluate(() => {
    window.pressed = []; window.opened = 0;
    document.addEventListener('click', (event) => { const play = event.target.closest('.play-track-button'); if (play) window.pressed.push(play.dataset.trackTitle); }, true);
    new MutationObserver(() => { if (!document.getElementById('image-lightbox').hidden) window.opened += 1; })
      .observe(document.getElementById('image-lightbox'), { attributes: true, attributeFilter: ['hidden'] });
  });
  await first.getByRole('button', { name: 'Enlarge Cover of Static Bloom' }).dblclick();
  await page.waitForTimeout(500);
  expect(await page.evaluate(() => [window.pressed.length, window.opened])).toEqual([1, 0]);
});

test('selected songs are removed from the open playlist by the right-click menu, and the page stays where it is', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await expect(songTitles(page)).toHaveCount(100);
  const title = row => songTitles(page).nth(row).locator('.album-track-table__title');
  for (const row of [40, 41]) await title(row).click({ modifiers: ['ControlOrMeta'] });
  const before = writes.reads.length;
  const place = await title(42).evaluate(element => element.getBoundingClientRect().top);
  await title(41).click({ button: 'right' });
  await rightClickMenu(page).getByText('Remove from Playlist').click();
  await expect(rightClickMenu(page)).toBeHidden();
  await expect(songTitles(page)).toHaveCount(98);
  await expect(title(40)).toContainText('Song 43');
  await expect(songTitles(page).nth(40).locator('.album-track-table__number')).toHaveText('41');
  await expect(page.locator('#non-album-modal .gallery-bar__summary')).toHaveText('128 songs 7 hours 6 minutes', { useInnerText: true });
  await expect(tree(page).locator('[data-open-saved-list="p1"]')).toContainText('128');
  expect(writes).toEqual([['DELETE', '/playlists/p1/items', { track_ids: [41, 42].map(fileRef) }]]);
  // The live feed's own word of it reads no songs again either.
  await page.evaluate(() => refreshSavedLists('playlists', new Set(['p1'])));
  expect(writes.reads.slice(before).filter(name => name.endsWith('/songs'))).toEqual([]);
  expect(Math.abs(await title(40).evaluate(element => element.getBoundingClientRect().top) - place)).toBeLessThan(120);
});

test('selected songs dragged onto a playlist in the side bar are added to it', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page);
  writes.lists.playlists.push({ ref: 'p2', title: 'Road trip', count: 4 });
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await expect(songTitles(page)).toHaveCount(100);
  const title = row => songTitles(page).nth(row).locator('.album-track-table__title');
  for (const row of [1, 2]) await title(row).click({ modifiers: ['ControlOrMeta'] });
  const from = await title(2).boundingBox();
  const middle = async (locator) => {
    const box = await locator.boundingBox();
    return [box.x + box.width / 2, box.y + box.height / 2];
  };
  const list = name => tree(page).getByText(name);
  const pick = async () => {
    await page.mouse.move(from.x + 20, from.y + 6);
    await page.mouse.down();
    await page.mouse.move(from.x + 40, from.y + 8);
  };
  const label = page.locator('.carried-songs');
  const selected = page.locator('#non-album-modal .album-track-table__row--selected');
  await pick();
  await expect(label).toHaveText('2 songs');
  // The open playlist takes nothing of its own; the other one shows that it will.
  await page.mouse.move(...await middle(list('Late night')), { steps: 4 });
  await expect(tree(page).locator('.is-drop-target')).toHaveCount(0);
  await page.mouse.move(...await middle(list('Road trip')), { steps: 4 });
  await expect(tree(page).locator('.is-drop-target')).toContainText('Road trip');
  await page.keyboard.press('Escape');
  await page.mouse.up();
  await expect(label).toHaveCount(0);
  expect(writes).toEqual([]);
  await pick();
  await page.mouse.move(...await middle(list('Road trip')), { steps: 4 });
  await page.mouse.up();
  await expect(tree(page).locator('[data-open-saved-list="p2"]')).toContainText('6');
  await expect(label).toHaveCount(0);
  expect(writes).toEqual([['POST', '/playlists/p2/items', { track_ids: [2, 3].map(fileRef) }]]);
  await expect(page.locator('#non-album-modal')).toContainText('Late night');
  // Up or down, a drag that starts beside the text still changes the selection (one on the text selects text).
  await expect(selected).toHaveCount(2);
  const corner = async (row) => { const box = await songTitles(page).nth(row).boundingBox(); return [box.x + box.width - 3, box.y + 2]; };
  await page.mouse.move(...await corner(2));
  await page.mouse.down();
  await page.mouse.move(...await corner(1), { steps: 4 });
  await page.mouse.up();
  await expect(selected).toHaveCount(0);
});

test('a deleted playlist gives way to another playlist, and the last one to a page with nothing selected', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page);
  writes.lists.playlists.push({ ref: 'p2', title: 'Road trip', count: 4 });
  // An Album Top was open before; it must not come back.
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await tree(page).getByText('Best of 2024').click();
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('Best of 2024');
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  const list = page.locator('#non-album-modal');
  const remove = async () => {
    await page.getByRole('button', { name: 'Edit Playlist' }).click();
    for (const asked of ['Edit Playlist', 'Delete ']) {
      await expect(dialog(page)).toContainText(asked);
      await dialog(page).getByRole('button', { name: 'Delete' }).click();
    }
    await expect(dialog(page)).toBeHidden();
  };
  await remove();
  await expect(list).toContainText('Road trip');
  await expect(tree(page).locator('.is-selected')).toContainText('Road trip');
  expect(writes.reads.filter(url => url === '/playlists/p2/songs')).toHaveLength(1);
  await remove();
  await expect(list).toContainText('Nothing is selected');
  await expect(page.getByRole('button', { name: 'Edit Playlist' })).toHaveCount(0);
  await expect(page.locator('#library-navigation-heading')).toHaveText('Playlists');
  await expect(tree(page)).toContainText('No Playlists yet');
});

test('a deletion whose answer was lost is done when Delete is pressed again', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page);
  writes.lists.playlists.push({ ref: 'p2', title: 'Road trip', count: 4 });
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await page.getByRole('button', { name: 'Edit Playlist' }).click();
  await dialog(page).getByRole('button', { name: 'Delete' }).click();
  await expect(dialog(page)).toContainText('Delete Late night?');
  // The server deletes it, and the connection breaks before the page hears of it.
  await page.route('**/playlists/p1', (route) => {
    writes.lists.playlists = writes.lists.playlists.filter(({ ref }) => ref !== 'p1');
    return route.abort();
  }, { times: 1 });
  await dialog(page).getByRole('button', { name: 'Delete' }).click();
  await expect(dialog(page).locator('#app-form-error')).not.toBeEmpty();
  await page.route('**/playlists/p1', route => route.fulfill({ status: 404, contentType: 'application/json', body: '{"ok":false,"error":"Not found."}' }), { times: 1 });
  await dialog(page).getByRole('button', { name: 'Delete' }).click();
  await expect(dialog(page)).toBeHidden();
  await expect(page.locator('#non-album-modal')).toContainText('Road trip');
});

test('the notice that settings have not synced can be closed and stays closed until they are saved', async ({ page }) => {
  await openLibrary(page);
  const say = text => page.evaluate(words => showPreferenceSyncNotice(words), text);
  const notice = page.locator('#mobile-preference-status');
  await say('Not synced.');
  await expect(notice).toBeVisible();
  await notice.getByRole('button', { name: 'Close' }).click();
  await expect(notice).toBeHidden();
  await say('Not synced.');
  await expect(notice).toBeHidden();
  await say('');
  await say('Not synced.');
  await expect(notice).toBeVisible();
});

test('the songs of a single imported file are open at once', async ({ page }) => {
  await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await page.getByRole('button', { name: 'New Playlist' }).click();
  await page.locator('[data-saved-list-files]').setInputFiles([playlistFile('road.m3u')]);
  const listed = dialog(page).locator('[data-saved-list-entries]');
  const summary = dialog(page).locator('[data-playlist-import-summary]');
  await expect(entryRow(page, 'Song 1')).toBeVisible();
  await expect(entryRow(page, 'Song 2')).toBeVisible();
  await expect(summary).toHaveText('96 songs will be imported2 repeats removed');
  await expect(dialog(page)).toContainText('and 94 more');
  await expect(dialog(page).getByText('Import as')).toHaveCount(0);
});

test('the arrow keys move an album of an import on and on', async ({ page }) => {
  await openLibrary(page);
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await page.getByRole('button', { name: 'New Album Top' }).click();
  await page.locator('[data-saved-list-files]').setInputFiles([playlistFile('top.fpl')]);
  const listed = dialog(page).locator('[data-saved-list-entries]');
  const handle = listed.locator('[data-move-album="21"]');
  await handle.focus();
  for (const place of ['2', '3', '3']) {
    await page.keyboard.press('ArrowDown');
    await expect(handle.locator('[data-album-number]')).toHaveText(place);
    await expect(handle).toBeFocused();
  }
});

test('a single imported Album Top is changed before the import like one made by hand', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await page.getByRole('button', { name: 'New Album Top' }).click();
  await page.locator('[data-saved-list-files]').setInputFiles([playlistFile('top.fpl')]);
  const listed = dialog(page).locator('[data-saved-list-entries]');
  const summary = dialog(page).locator('[data-playlist-import-summary]');
  const titles = () => listed.evaluate(tree => [...tree.querySelectorAll('[data-saved-list-entry]')].map(row => ['Dawn', 'Ashes', 'Meadow', 'Orchard', 'Harvest'].find(title => row.textContent.includes(title))));
  await expect.poll(titles).toEqual(['Dawn', 'Ashes', 'Meadow']);
  // The switch stands to the right of the name, its note under it; the order comes right under both.
  const box = locator => locator.boundingBox();
  const [name, kind, note, order] = [await box(dialog(page).locator('[data-playlist-import-title]')), await box(dialog(page).locator('.ui-text-switch').first()),
    await box(dialog(page).getByText('Suggested: whole albums')), await box(dialog(page).locator('[data-playlist-import-order]'))];
  expect(kind.x).toBeGreaterThanOrEqual(name.x + name.width);
  expect(note.y).toBeGreaterThanOrEqual(kind.y + kind.height);
  expect(order.y).toBeGreaterThanOrEqual(name.y + name.height);

  await dialog(page).locator('[data-album-top-order-choice="year"]').click();
  await expect.poll(titles).toEqual(['Ashes', 'Meadow', 'Dawn']);
  await dialog(page).getByRole('button', { name: 'Remove Ashes', exact: true }).click();
  await expect(summary).toContainText('30 albums will be imported');
  await dialog(page).getByRole('combobox').fill('orchard');
  await entryRow(page, 'Orchard').click();
  await expect(summary).toContainText('31 albums will be imported');
  await dialog(page).getByRole('combobox').fill('');
  await expect.poll(titles).toEqual(['Orchard', 'Meadow', 'Dawn']);

  // Moved by hand, then added to and taken from again.
  const grip = dialog(page).getByRole('button', { name: 'Move Dawn', exact: true });
  await grip.scrollIntoViewIfNeeded();
  const [from, to] = [await box(grip), await box(entryRow(page, 'Orchard'))];
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2);
  await page.mouse.down();
  await page.mouse.move(from.x + 8, from.y - 10, { steps: 3 });
  await page.mouse.move(from.x + 8, to.y + 4, { steps: 8 });
  await page.waitForTimeout(250);
  await page.mouse.up();
  await expect.poll(titles).toEqual(['Dawn', 'Orchard', 'Meadow']);
  await dialog(page).getByRole('button', { name: 'Remove Orchard', exact: true }).click();
  await expect.poll(titles).toEqual(['Dawn', 'Meadow']);
  await dialog(page).getByRole('combobox').fill('orchard');
  await entryRow(page, 'Harvest').click();
  await dialog(page).getByRole('button', { name: 'Import', exact: true }).click();
  await expect.poll(() => writes.at(-1)).toEqual(['POST', '/utilities/imports/local-playlists/import',
    { ref: 'top.fpl', kind: 'album_top', title: 'top', album_ids: [21, 23, 8], added: [8], dropped: [22] }]);
});

test('the list of the Edit window is never wider than the window, and its scroll bar shows only while it scrolls', async ({ page }) => {
  await page.setViewportSize({ width: 460, height: 620 });
  const writes = await openLibrary(page);
  const long = 'Sagan om den otroliga resan genom de sju skogarna och tillbaka igen, inspelad i ett stycke'.replaceAll(' ', '\u00a0');
  writes.lists['album-tops'][0].title = 'Best of 2024';
  await page.evaluate((title) => { void openSavedListDialog('album-tops', null, Array.from({ length: 30 }, (_, index) => ({ id: index + 1, title: index % 2 ? title : `Album ${index + 1}`, artist: title, year: 1980 }))); }, long);
  const list = dialog(page).locator('[data-saved-list-entries]');
  const form = dialog(page).locator('#app-form-content');
  // The window is the one scroller (owner 2027-01-01): the list in it has no scroll bar of its own.
  const fit = box => box.evaluate(node => [node.scrollWidth - node.clientWidth, getComputedStyle(node).overflowX]);
  expect(await fit(list)).toEqual([0, 'visible']);
  expect(await fit(form)).toEqual([0, 'hidden']);
  // Every album has its X, inside the window.
  const removes = list.locator('[data-saved-list-remove]');
  await expect(removes).toHaveCount(30);
  const edge = await list.boundingBox();
  for (const index of [0, 1]) {
    const cross = await removes.nth(index).boundingBox();
    expect(cross.x + cross.width).toBeLessThanOrEqual(edge.x + edge.width);
    await expect(removes.nth(index).locator('svg')).toHaveCSS('visibility', 'visible');
  }
  const bar = () => form.evaluate(node => getComputedStyle(node).scrollbarColor);
  const hidden = await bar();
  expect(hidden).toMatch(/^rgba\(0, 0, 0, 0\) rgba\(0, 0, 0, 0\)$/);
  await form.evaluate(node => { node.scrollTop = 200; });
  await expect.poll(bar).not.toBe(hidden);
  await expect.poll(bar).toBe(hidden);
});

test('All artists is not marked in the Artists tree while an Album Top is open', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await openLibrary(page);
  const allArtists = tree(page).locator('[data-sidebar-all-artists]');
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await tree(page).getByText('Best of 2024').click();
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('Best of 2024');
  await page.getByRole('button', { name: 'Artists', exact: true }).click();
  await expect(allArtists).toBeVisible();
  await expect(allArtists).not.toHaveClass(/is-selected/);
  // Chosen, it is.
  await allArtists.click();
  await expect(allArtists).toHaveClass(/is-selected/);
});

test('holding a song selects it while the button is still down, also beside songs already selected', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await expect(songTitles(page)).toHaveCount(100);
  for (const index of [1, 4]) {
    const row = songTitles(page).nth(index);
    await row.locator('.album-track-table__title').hover();
    await page.mouse.down();
    await expect(row).toHaveClass(/album-track-table__row--selected/);
    await page.mouse.up();
    await expect(row).toHaveClass(/album-track-table__row--selected/);
  }
  await expect(page.locator('#non-album-modal .album-track-table__row--selected')).toHaveCount(2);
});

const rightClickMenu = page => page.locator('.album-card-context-menu:visible').first();
const secondLayer = page => page.locator('.send-to-list__menu:visible');

test('songs are sent to a playlist from the right-click menu, and the open playlist is not read again', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page);
  writes.lists.playlists.push({ ref: 'p2', title: 'Road trip', count: 4 }, { ref: 'p3', title: 'Holds them all', count: 9 });
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await expect(songTitles(page)).toHaveCount(100);
  const first = songTitles(page).first();
  await expect(first.locator('[data-cdt-column="album"]')).toHaveText('Static Bloom • 1998');
  await expect(first.locator('.album-track-table__secondary-album')).toBeHidden();

  for (const row of [1, 2, 3]) {
    await songTitles(page).nth(row).locator('.album-track-table__title').click({ modifiers: ['ControlOrMeta'] });
  }
  await songTitles(page).nth(2).locator('.album-track-table__title').click({ button: 'right' });
  // The event of a scroll made before the click arrives late and closes nothing; a scroll made since does.
  await page.evaluate(() => document.dispatchEvent(new Event('scroll')));
  await expect(rightClickMenu(page)).toBeVisible();
  await page.evaluate(() => {
    const list = document.createElement('div');
    document.body.append(list);
    list.dispatchEvent(new Event('scroll'));
    list.remove();
  });
  await expect(rightClickMenu(page)).toHaveCount(0);
  await songTitles(page).nth(2).locator('.album-track-table__title').click({ button: 'right' });
  await rightClickMenu(page).getByText('Send to Playlist').hover();
  await expect(secondLayer(page).getByRole('menuitem')).toHaveText(['New Playlist…', 'Late night', 'Road trip', 'Holds them all']);
  const layers = [await rightClickMenu(page).boundingBox(), await secondLayer(page).boundingBox()];
  expect(Math.abs(layers[1].x - (layers[0].x + layers[0].width))).toBeLessThanOrEqual(2);
  const readsBefore = writes.reads.length;
  await secondLayer(page).getByText('Road trip').click();
  await expect(rightClickMenu(page)).toBeHidden();
  await expect(tree(page).locator('[data-open-saved-list="p2"]')).toContainText('7');
  expect(writes.at(-1)).toEqual(['POST', '/playlists/p2/items', { track_ids: [2, 3, 4].map(fileRef) }]);
  expect(writes.reads.slice(readsBefore), 'only the names and counts are read again').toEqual(['/playlists']);

  await songTitles(page).nth(8).locator('.album-track-table__title').click({ button: 'right' });
  await rightClickMenu(page).getByText('Send to Playlist').click();
  await secondLayer(page).getByText('New Playlist…').click();
  await dialog(page).getByRole('button', { name: 'Remove Song 9', exact: true }).click();
  await expect(entryRow(page, 'Song 9')).toHaveCount(0);
  await dialog(page).getByRole('button', { name: 'Cancel' }).click();
  await songTitles(page).nth(8).locator('.album-track-table__title').click({ button: 'right' });
  await rightClickMenu(page).getByText('Send to Playlist').click();
  await secondLayer(page).getByText('New Playlist…').click();
  await dialog(page).getByLabel('Name').fill('Fresh');
  await dialog(page).getByRole('button', { name: 'Create' }).click();
  await expect(dialog(page)).toBeHidden();
  expect(writes.slice(-2)).toEqual([
    ['POST', '/playlists', { title: 'Fresh' }], ['POST', '/playlists/made/items', { track_ids: [fileRef(9)] }],
  ]);
});

test('a narrow playlist table gives each song three lines: title, album and year, artist', async ({ page }) => {
  await page.setViewportSize({ width: 760, height: 800 });
  await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  const first = songTitles(page).first();
  const [album, artist] = [first.locator('.album-track-table__secondary-album'), first.locator('.album-track-table__secondary').getByText('Orlo', { exact: true })];
  await expect(album).toHaveText('Static Bloom • 1998', { useInnerText: true });
  await expect(first.locator('.album-track-table__secondary-mark')).toBeHidden();
  const [top, middle, bottom] = [await first.locator('.album-track-table__title').boundingBox(), await album.boundingBox(), await artist.boundingBox()];
  expect(middle.y).toBeGreaterThan(top.y + 10);
  expect(bottom.y).toBeGreaterThanOrEqual(middle.y + middle.height - 1);
  const row = await first.boundingBox();
  expect(bottom.y + bottom.height, 'all three lines fit in the row').toBeLessThanOrEqual(row.y + row.height);
  await expect(first.locator('[data-cdt-column="album"]')).toBeHidden();
  // On a phone the narrow Plays column leaves the line under the title its room, and still holds a big number.
  await page.setViewportSize({ width: 430, height: 800 });
  const plays = first.locator('[data-cdt-column="plays"]');
  await plays.evaluate((cell) => { cell.innerHTML = '<span class="album-track-table__plays">1,234</span>'; });
  const fits = (locator) => locator.evaluate((box) => box.scrollWidth <= box.clientWidth);
  expect(await fits(plays)).toBe(true);
  const line = first.locator('.album-track-table__secondary');
  await line.locator(':scope > span').evaluate((text) => { text.textContent = 'Opeth • My Arms, Your Hearse • 1998'; });
  expect(await fits(line)).toBe(true);
});

test('an album is sent to an Album Top from its card, and the second layer stays on screen', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page);
  for (let index = 0; index < 40; index += 1) writes.lists['album-tops'].push({ ref: `t${index + 2}`, title: `Top ${index + 2}`, count: 1 });
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await tree(page).getByText('Best of 2024').click();
  const card = page.locator('.album-card').filter({ hasText: 'Hearth' });
  await card.click({ button: 'right' });
  // Opened at the right edge, the second layer turns to the left.
  await page.evaluate(() => { document.getElementById('album-card-context-menu').style.left = `${innerWidth - 200}px`; });
  await rightClickMenu(page).getByText('Send to Album Top').hover();
  await expect(secondLayer(page).getByRole('menuitem')).toHaveCount(42);
  const box = await secondLayer(page).boundingBox();
  expect(box.x).toBeGreaterThanOrEqual(0);
  expect(box.x + box.width).toBeLessThanOrEqual(1280);
  expect(box.y + box.height).toBeLessThanOrEqual(800);
  await secondLayer(page).getByText('Top 41').scrollIntoViewIfNeeded();
  await expect(secondLayer(page), 'scrolling the lists keeps the menu open').toBeVisible();
  await secondLayer(page).getByText('Top 41').click();
  await expect.poll(() => writes.at(-1)).toEqual(['POST', '/album-tops/t41/items', { album_ids: [2] }]);
});

test('a song on the album page is sent to a playlist from its row', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page);
  await page.evaluate((trackId) => {
    const modal = document.getElementById('track-modal');
    modal.hidden = false;
    modal.innerHTML = buildAlbumTrackTableHtml({ groups: [{ tracks: [{ path: 'a', trackId, title: 'Tide', artist: 'Fern' }, { path: 'b', title: 'Not in the library' }] }] });
  }, fileRef(31));
  // A row that names no song of the library has nothing to send.
  await page.locator('#track-modal [data-track-row-path="b"] .album-track-table__title').click({ button: 'right' });
  await expect(rightClickMenu(page)).toHaveCount(0);
  await page.locator('#track-modal [data-track-row-path="a"] .album-track-table__title').click({ button: 'right' });
  await rightClickMenu(page).getByText('Send to Playlist').hover();
  await secondLayer(page).getByText('Late night').click();
  await expect.poll(() => writes.at(-1)).toEqual(['POST', '/playlists/p1/items', { track_ids: [fileRef(31)] }]);
});

// The player without its sound: a pressed song becomes the current one at once.
const playSilently = page => page.evaluate(() => {
  attachPlayerEvents();
  let paused = false;
  window.getPlayerPlaybackSnapshot = () => ({ src: state.player.current?.src || '', paused, ended: false, currentTime: 5, duration: 200 });
  window.playTrackFromPayload = async (track) => { paused = false; setCurrentPlayerTrack(track); return true; };
  window.pausePlayer = () => { paused = true; updatePlayerUi(); };
});
const marks = page => page.locator('#shell-navigation-rail .playing-mark');
const back = page => page.locator('#player-saved-list');
const inside = (page, inner, outer) => page.evaluate(([one, other]) => {
  const [a, b] = [one, other].map(selector => document.querySelector(selector)?.getBoundingClientRect());
  return Boolean(a && b && a.height && a.top >= b.top - 1 && a.bottom <= b.bottom + 1);
}, [inner, outer]);

test('a playing playlist is marked in the side bar, and the player goes back to it at the playing song', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page);
  await playSilently(page);
  await expect(back(page)).toBeHidden();
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await scrollToEverySong(page);
  await songTitles(page).nth(119).locator('.play-track-button').click();

  // On the list's row and on its section's button, nowhere else.
  await expect(marks(page)).toHaveCount(2);
  await expect(tree(page).getByRole('img', { name: 'Playing' })).toBeVisible();
  await expect(page.locator('[data-library-navigation-mode="playlists"] .playing-mark')).toBeVisible();
  await expect(back(page)).toHaveAttribute('title', 'Back to Late night');
  await expect(back(page).locator('svg')).toHaveAttribute('data-icon', 'playlists');
  const animated = () => marks(page).first().locator('i').first().evaluate(bar => getComputedStyle(bar).animationName);
  expect(await animated()).toBe('playing-mark');
  await page.evaluate(() => pausePlayer());
  expect(await animated()).toBe('none');

  // From somewhere else, one read brings the song that is on the second page.
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await tree(page).getByText('Best of 2024').click();
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('Best of 2024');
  await expect(tree(page).locator('.playing-mark')).toHaveCount(0);
  const before = writes.reads.length;
  await back(page).click();
  await expect(songTitles(page)).toHaveCount(130);
  await expect(page.locator('#library-navigation-heading')).toHaveText('Playlists');
  await expect(page.locator('#non-album-modal-title')).toHaveText('Late night');
  await expect.poll(() => inside(page, '[data-track-row-path="song-120"]', '.non-album-modal-table-wrap')).toBe(true);
  expect(writes.reads.slice(before)).toEqual(['/playlists/p1/songs']);
});

test('a playing Album Top is marked, and the player and the marked list go to the playing album', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const writes = await openLibrary(page, { albumsOfTop: manyAlbums });
  await letGalleryScroll(page);
  await playSilently(page);
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await tree(page).getByText('Best of 2024').click();
  await expect(page.locator('.album-card').first()).toBeVisible();
  // Album 30's details are open over the top, and its second song is pressed.
  await page.evaluate(() => {
    const tracks = [1, 2].map(number => ({ path: `a30-${number}`, title: `Song ${number}`, artist: 'Artist 1', album: 'Album 30', duration_seconds: 200 }));
    state.modalReleases = [{ ...flattenVisibleAlbums().find(album => album.album_id === 30), tracks }];
    state.modalReleaseIndex = 0;
    const modal = document.getElementById('track-modal');
    modal.hidden = false;
    modal.querySelector('.track-modal-list, #track-modal-list').innerHTML = buildAlbumTrackTableHtml({ groups: [{ tracks }] });
    attachSharedPlayer();
    activateSharedTrackButton(modal.querySelectorAll('.play-track-button')[0]);
  });
  await expect(tree(page).locator('.playing-mark')).toHaveCount(1);
  // Owner, 12-31: the mark and the row's count stand on one line, beside the covers.
  const middles = await tree(page).locator('.playing-mark').evaluate(mark => [mark, mark.nextElementSibling, mark.parentElement]
    .map(part => { const box = part.getBoundingClientRect(); return box.top + box.height / 2; }));
  expect(Math.max(...middles) - Math.min(...middles)).toBeLessThanOrEqual(1);
  await expect(back(page)).toHaveAttribute('title', 'Back to Best of 2024');
  // The album's next song still comes from the top.
  await page.evaluate(() => setCurrentPlayerTrack(getNextQueuedTrack()));
  await expect(page.locator('#player-title')).toContainText('Song 2');
  await expect(tree(page).locator('.playing-mark')).toHaveCount(1);

  const atAlbum = () => inside(page, '.album-card:has([data-album-key="a30"])', '#albums-scroll');
  expect(await atAlbum()).toBe(false);
  await back(page).click();
  await expect(page.locator('#track-modal')).toBeHidden();
  await expect.poll(atAlbum).toBe(true);
  // Owner, 12-31: with the album on screen nothing is read again and nothing moves.
  await expect(page.locator('html')).not.toHaveAttribute('data-returning-to-place');
  const standing = () => page.evaluate(() => document.getElementById('albums-scroll').scrollTop);
  const [stood, read] = [await standing(), writes.reads.length];
  await back(page).click();
  await page.waitForTimeout(300);
  expect([await standing(), writes.reads.length]).toEqual([stood, read]);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  await expect(page.locator('#non-album-modal')).toBeVisible();
  // Its button also says "Playing" now.
  await page.locator('[data-library-navigation-mode="album-tops"]').click();
  await tree(page).getByText('Best of 2024').click();
  await expect(page.locator('#non-album-modal')).toBeHidden();
  await expect.poll(atAlbum).toBe(true);

  // A deleted list is nothing to go back to; neither is music from an album or another tab.
  await page.evaluate(() => { savedLists.lists['album-tops'] = []; updatePlayerUi(); });
  await expect(back(page)).toBeHidden();
  await expect(marks(page)).toHaveCount(0);
});

test('the listen time stands beside the buttons with its clock, short where the words do not fit, and after the count on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  const summary = page.locator('#non-album-modal .gallery-bar__summary');
  const header = page.locator('#non-album-modal .gallery-bar__context');
  const box = async (part) => page.locator(`#non-album-modal ${part}`).first().boundingBox();
  await expect(summary).toHaveText('130 songs 7 hours 13 minutes', { useInnerText: true });
  const [title, count, clock, time, edit] = [await box('.gallery-bar__title'), await box('.gallery-bar__summary > span'),
    await box('.listen-time__clock'), await box('.listen-time'), await box('[data-edit-saved-list]')];
  expect(count.y, 'the count is under the title').toBeGreaterThanOrEqual(title.y + title.height - 1);
  expect(clock.x).toBeGreaterThan(count.x + count.width);
  expect(time.x).toBeGreaterThanOrEqual(clock.x + clock.width);
  expect(edit.x, 'the time stands left of the buttons').toBeGreaterThanOrEqual(time.x + time.width);
  expect(Math.abs(clock.y + clock.height / 2 - edit.y - edit.height / 2)).toBeLessThanOrEqual(2);
  // The ring is whole: a part of it would read as how much had been listened to.
  await expect(page.locator('#non-album-modal .listen-time__clock circle')).toHaveCount(1);
  await expect(page.locator('#non-album-modal .listen-time__clock [stroke-dasharray]')).toHaveCount(0);
  // From a day on it also says how many days.
  await summary.evaluate((line) => { line.innerHTML = savedListSummaryHtml('playlists', 1596, 200000); });
  await expect(summary).toHaveText('1,596 songs 55 hours 33 minutes 2 days and 7 hours without a break', { useInnerText: true });
  await header.evaluate((line) => { line.style.width = '400px'; });
  await expect(summary).toHaveText('1,596 songs 55h 33m', { useInnerText: true });
  await header.evaluate((line) => { line.style.width = ''; });
  expect(await page.evaluate(() => [3660, 60, 45, 7200, 0].map((seconds) => {
    const line = document.createElement('p');
    line.innerHTML = listenTimeHtml(seconds);
    return line.querySelector('.listen-time__words')?.textContent || '';
  }))).toEqual(['1 hour 1 minute', '1 minute', '45 seconds', '2 hours', '']);
  expect(await page.evaluate(() => [86400, 90000, 86399].map((seconds) => {
    const line = document.createElement('p');
    line.innerHTML = listenTimeHtml(seconds);
    return line.querySelector('.listen-time__days')?.textContent || '';
  }))).toEqual(['1 day without a break', '1 day and 1 hour without a break', '']);
  // A phone's line has the room of the title between the menu and four buttons: every letter shows.
  await page.setViewportSize({ width: 390, height: 780 });
  const line = page.locator('[data-gallery-context-summary]');
  await line.evaluate((node) => { node.innerHTML = savedListSummaryHtml('album-tops', 236, 987660); node.style.width = '148px'; });
  await expect(line).toHaveText('236 albums 274h 21m', { useInnerText: true });
  expect(await line.locator('.listen-time').evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
});

for (const width of [1280, 390]) {
  test(`a playlist skips the songs out of sight and keeps their height, at ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await openLibrary(page);
    await page.getByRole('button', { name: 'Playlists', exact: true }).click();
    await page.locator('#sidebar-list').getByText('Late night').click();
    const rows = page.locator('#non-album-modal [data-track-row-path]');
    await expect(rows.nth(90)).toBeAttached();
    const measure = () => rows.nth(90).evaluate(row => ({ height: row.getBoundingClientRect().height,
      skipped: !row.firstElementChild.checkVisibility({ contentVisibilityAuto: true }) }));
    const unseen = await measure();
    expect(unseen.skipped).toBe(true);
    await page.addStyleTag({ content: '[data-track-row-path] { content-visibility: visible !important; }' });
    const drawn = await measure();
    expect(drawn.skipped).toBe(false);
    expect(Math.abs(drawn.height - unseen.height)).toBeLessThanOrEqual(0.5);
  });
}
