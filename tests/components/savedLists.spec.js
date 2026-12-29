const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Playlists and Album Tops on the page's real runtime modules, dialogs and Loose Tracks page; the server's answers
// are made up here.
const root = path.resolve(__dirname, '../..');
const read = file => fs.readFileSync(path.join(root, 'music_app', file), 'utf8');
const stripJinja = markup => markup.replace(/{%[^]*?%}|{{[^]*?}}/g, '');
const modals = stripJinja(read('templates/partials/primary-modals.html') + read('templates/partials/app-form-modal.html')
  + read('templates/partials/overlay-shells.html'));
const searchField = stripJinja(read('templates/partials/search-input.html').match(/{% macro search_input\([^]*?-%}([^]*?){%- endmacro %}/)[1])
  .replace('type="search" name="" id=""', 'type="search" id="saved-list-search"').replaceAll('type=""', 'type="button"');
const runtimeModules = JSON.parse(read('static/js/component-manifest.json')).bundle.modules.filter(file => !file.endsWith('/bootstrap-init.js'));
// bootstrap-init.js starts the whole page, so only its own right-click menu listeners are taken from it.
const bootstrap = read('static/js/runtime/bootstrap-init.js');
const menuListeners = bootstrap.slice(bootstrap.indexOf("document.addEventListener('contextmenu'"), bootstrap.indexOf('function reconcileLoopEditSessionExpiry'))
  + bootstrap.match(/^window\.addEventListener\('scroll', hideAlbumCardContextMenuOnScroll, true\);/m)[0];
const treeItem = read('templates/components/navigation-tree-item.html');
const mode = (label, key) => `<button data-library-navigation-mode="${key}" aria-pressed="false">${label}</button>`;
const pageHtml = `<!doctype html><html><body><div id="app-shell">
  <aside id="shell-navigation-rail"><div class="sidebar-top shell-navigation-rail-header"><h2 id="library-navigation-heading">Artists</h2>
    <span class="library-navigation-header-action" id="library-navigation-header-action"></span></div>
    <nav class="library-navigation-mode-rail">${mode('Artists', 'artists')}${mode('Playlists', 'playlists')}${mode('Album Tops', 'album-tops')}</nav>
    <div id="sidebar-list" class="navigation-tree" data-navigation-tree="artists"></div></aside>
  <script id="navigation-tree-item-template" type="text/plain">${treeItem}</script>
  <template id="saved-list-search-field">${searchField}</template><form id="search-form"></form>
  <main><div data-gallery-bar-instance="gallery"><strong data-gallery-context-name></strong><span data-gallery-context-summary></span>
    <div class="gallery-bar__actions"></div></div>
    <div id="albums-scroll"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div></main>
  </div>${modals}</body></html>`;

// As the server sends them: `song_id` is the library's own, `track_id` its file's reference.
const fileRef = (number) => `SongFile${String(number).padStart(14, '0')}`;
const songs = Array.from({ length: 130 }, (_, index) => ({
  song_id: index + 1, track_id: fileRef(index + 1), path: `song-${index + 1}`, title: `Song ${index + 1}`, artist: 'Orlo', album: 'Static Bloom', year: 1998, year_label: '1998', cover_ref: 'cover-1',
  duration_seconds: 200, exception_type: 'Custom Collection',
}));
const albums = ['Dawn', 'Hearth'].map((name, index) => ({
  album_id: index + 1, key: name, name, album_artist: 'Fern', year: 2018, track_count: 9, tracks: [],
}));

async function openLibrary(page) {
  const lists = {
    playlists: [{ ref: 'p1', title: 'Late night', count: 130, changed: '1' }],
    'album-tops': [{ ref: 't1', title: 'Best of 2024', count: 2, seconds: 5400, changed: '1' }],
  };
  const writes = [];
  const reads = [];
  Object.defineProperties(writes, { reads: { value: reads }, lists: { value: lists } });
  await page.route('http://lists.test/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const [, kind, ref, part] = url.pathname.split('/');
    const answer = (body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (url.pathname.includes('cover')) return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"/>' });
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: pageHtml });
    if (request.method() !== 'GET' && !url.pathname.endsWith('/analyze')) {
      writes.push([request.method(), url.pathname, request.postDataJSON()]);
    }
    if (url.pathname.endsWith('/analyze')) {
      const name = url.searchParams.get('filename');
      if (name.startsWith('broken')) return answer({ ok: false, error: 'This file is not a playlist.' }, 400);
      const answerLines = (body) => route.fulfill({ contentType: 'application/x-ndjson',
        body: [{ progress: 15 }, { progress: 97 }, body].map(line => `${JSON.stringify(line)}\n`).join('') });
      if (name.startsWith('damaged')) return answerLines({ ok: false, error: 'This playlist file is damaged.' });
      return answerLines({ ok: true, preview: { ref: name, title: name.split('.')[0], kind: name.startsWith('top') ? 'album_top' : 'playlist',
        songs: 96, albums: 31, repeated: 2, missing: 4, missing_names: ['Nobody - Unknown'],
        listed: { playlist: [{ title: 'Song 1', artist: 'Fern' }, { title: 'Song 2', artist: '' }], album_top: [{ title: 'Dawn', artist: 'Fern', year: 2018 }] } } });
    }
    if (url.pathname.endsWith('/import')) {
      const { kind: importedKind, title } = request.postDataJSON();
      const list = { ref: `made-${title}`, title, count: 2 };
      lists[importedKind === 'album_top' ? 'album-tops' : 'playlists'].push(list);
      return answer({ ok: true, kind: importedKind, list });
    }
    if (url.pathname === '/library/list-search') {
      return answer({ ok: true, found: [{ id: 7, title: 'Orchard', artist: 'The Long Field', year: 1998, song: null },
        { id: 8, title: 'Harvest', artist: 'The Long Field', year: 2001, song: 'Orchard Lane' }] });
    }
    if (url.pathname === '/view-data') {
      reads.push(url.pathname);
      const top = lists['album-tops'].find(item => item.ref === url.searchParams.get('album_top'));
      return answer({ surface: { active: 'albums' }, query: '', selected_artist: '', selected_album_top: top?.ref || '', album_top: top || null,
        all_artists_active: !top, artist_count: 1, album_count: 2, artists_sidebar: [], artist_groups: [{ artist: top?.title || 'Fern', albums }] });
    }
    if (!lists[kind]) return answer({ ok: true });
    if (request.method() === 'GET') reads.push(url.pathname);
    if (!ref) {
      if (request.method() === 'POST') {
        const list = { ref: 'made', title: request.postDataJSON().title, count: 1 };
        lists[kind].push(list);
        return answer({ ok: true, list });
      }
      return answer({ ok: true, lists: lists[kind] });
    }
    const list = lists[kind].find(item => item.ref === ref);
    if (part === 'songs') {
      const after = Number(url.searchParams.get('after'));
      return answer({ ok: true, list, library_non_album_tracks: songs.slice(after, after + 100), after: after ? null : 100,
        ...(after ? {} : { duration_seconds: 26000 }) });
    }
    if (request.method() === 'POST' && part === 'items') {
      const sent = Object.values(request.postDataJSON())[0].length;
      const changed = list.title === 'Holds them all' ? 0 : sent;
      list.count += changed;
      list.changed += '1';
      return answer({ ok: true, list, changed });
    }
    if (part === 'items') {
      const changed = Object.values(request.postDataJSON())[0].length;
      list.changed += '1';
      list.count -= changed;
      return answer({ ok: true, list, changed });
    }
    if (request.method() === 'PATCH') list.title = request.postDataJSON().title;
    if (request.method() === 'DELETE' && !part) lists[kind] = lists[kind].filter(item => item !== list);
    return answer({ ok: true, list });
  });
  await page.goto('http://lists.test/');
  for (const file of ['button-component.js', 'unfolding-action-button.js', 'navigation-tree.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', file) });
  }
  for (const file of runtimeModules) await page.addScriptTag({ path: path.join(root, 'music_app/static', file) });
  await page.addScriptTag({ content: menuListeners });
  for (const file of ['base.css', 'button-component.css', 'dialog-component.css', 'navigation-tree.css', 'runtime/compact-data-table.css',
    'runtime/album-track-table.css', 'runtime/album-artbox-and-gallery-card.css', 'runtime/utilities.css', 'runtime/trigger-anchor.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  return writes;
}

const tree = page => page.locator('#sidebar-list');
const dialog = page => page.locator('#app-form-modal');
const songTitles = page => page.locator('#non-album-modal [data-track-row-path]');

const entryRow = (page, title) => dialog(page).locator('.navigation-tree-item--wide')
  .filter({ has: page.getByText(title, { exact: true }) });

test('a playlist opens from the side bar with every song, and Edit renames it and takes songs out', async ({ page }) => {
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await expect(page.locator('#library-navigation-heading')).toHaveText('Playlists');
  await tree(page).getByText('Late night').click();
  await expect(songTitles(page)).toHaveCount(100);
  await expect(songTitles(page).first()).toContainText('Song 1');
  await expect(page.locator('#non-album-modal')).toContainText('130 songs • 7h 13m');
  await songTitles(page).last().scrollIntoViewIfNeeded();
  await expect(songTitles(page)).toHaveCount(130);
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
  await expect(page.locator('[data-gallery-context-summary]')).toHaveText('2 albums • 1h 30m');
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
  await expect(row('Harvest')).toContainText('The Long Field · “Orchard Lane”');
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
    ['POST', '/album-tops', { title: 'Sunday' }],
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
        init.signal.addEventListener('abort', () => { reading.ended = true; controller.error(init.signal.reason); });
      } });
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
  await expect(rows.nth(0)).toContainText('31 albums found · 2 repeated songs removed · 4 songs not in your library');
  await expect(rows.nth(1)).toContainText('96 songs found · 2 repeated songs removed · 4 songs not in your library');
  await expect(rows.nth(2)).toContainText('This file is not a playlist.');
  await expect(rows.nth(3)).toContainText('This playlist file is damaged.');
  await expect(dialog(page).getByRole('progressbar')).toBeHidden();
  await expect(rows.nth(1), 'only a likely Album Top is suggested').not.toContainText('looks like an Album Top');

  // Either choice, once taken, looks the same: green. The suggestion stays whichever is taken.
  const choice = name => rows.nth(0).getByRole('button', { name, exact: true });
  const look = button => button.evaluate(node => [getComputedStyle(node).backgroundColor, getComputedStyle(node).color]);
  const suggestion = rows.nth(0).getByText('This looks like an Album Top');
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
  await expect(dialog(page).locator('[data-playlist-import-entries]')).toHaveCount(0);

  // Missing songs are counted beside "Not found", which looks clickable.
  const notFound = rows.nth(0).locator('summary').last();
  await expect(notFound).toHaveText('Not found (4)');
  await expect(notFound).toHaveCSS('cursor', 'pointer');
  await notFound.click();
  await expect(rows.nth(0).locator('details').last().locator('li')).toHaveText(['Nobody - Unknown', 'and 3 more']);

  // Work already done is not lost to Escape or to a click beside the window.
  await page.keyboard.press('Escape');
  await page.mouse.click(3, 3);
  await expect(rows).toHaveCount(4);
  await expect(dialog(page)).toBeVisible();
  await rows.nth(1).getByRole('button', { name: 'Album Top' }).click();
  await expect(rows.nth(1)).toContainText('31 albums found');
  await dialog(page).getByRole('button', { name: 'Import' }).click();
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('road');
  expect(writes.map(([, , body]) => body)).toEqual([
    { ref: 'top.fpl', kind: 'album_top', title: 'top' },
    { ref: 'road.m3u', kind: 'album_top', title: 'road' },
  ]);
  await expect(tree(page)).toContainText('road');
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
  await expect(page.locator('#non-album-modal')).toContainText('128 songs • 7h 6m');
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
  // Up or down, the drag still changes the selection.
  await expect(selected).toHaveCount(2);
  await page.mouse.move(from.x + 20, from.y + 6);
  await page.mouse.down();
  const above = await title(1).boundingBox();
  await page.mouse.move(above.x + 20, above.y + 6, { steps: 4 });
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
  await remove();
  await expect(list).toContainText('Nothing is selected');
  await expect(page.getByRole('button', { name: 'Edit Playlist' })).toHaveCount(0);
  await expect(page.locator('#library-navigation-heading')).toHaveText('Playlists');
  await expect(tree(page)).toContainText('No Playlists yet');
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
  await expect(dialog(page).locator('[data-playlist-import-entries] li')).toHaveText(['Song 1Fern', 'Song 2']);
  await expect(dialog(page).locator('[data-playlist-import-entries] li').first()).toBeVisible();
  const listed = dialog(page).locator('[data-playlist-import-entries]');
  await expect(listed.locator('summary')).toHaveText('Songs (96)');
  await expect(listed).toContainText('and 94 more');
  await dialog(page).getByRole('button', { name: 'Album Top', exact: true }).click();
  await expect(listed.locator('summary')).toHaveText('Albums (31)');
  await expect(listed.locator('li')).toHaveText(['DawnFern · 2018']);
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

test('a narrow playlist table names the artist and album under the title', async ({ page }) => {
  await page.setViewportSize({ width: 760, height: 800 });
  await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await tree(page).getByText('Late night').click();
  const first = songTitles(page).first();
  await expect(first.locator('.album-track-table__secondary')).toHaveText('Orlo • Static Bloom • 1998');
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
