const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Playlists and Album Tops on the page's real runtime modules, dialogs and Loose Tracks page; the server's answers
// are made up here.
const root = path.resolve(__dirname, '../..');
const read = file => fs.readFileSync(path.join(root, 'music_app', file), 'utf8');
const stripJinja = markup => markup.replace(/{%[^]*?%}|{{[^]*?}}/g, '');
const modals = stripJinja(read('templates/partials/primary-modals.html') + read('templates/partials/app-form-modal.html'));
const searchField = stripJinja(read('templates/partials/search-input.html').match(/{% macro search_input\([^]*?-%}([^]*?){%- endmacro %}/)[1])
  .replace('type="search" name="" id=""', 'type="search" id="saved-list-search"').replaceAll('type=""', 'type="button"');
const runtimeModules = JSON.parse(read('static/js/component-manifest.json')).bundle.modules.filter(file => !file.endsWith('/bootstrap-init.js'));
const treeItem = read('templates/components/navigation-tree-item.html');
const mode = (label, key) => `<button data-library-navigation-mode="${key}" aria-pressed="false">${label}</button>`;
const pageHtml = `<!doctype html><html><body><div id="app-shell">
  <aside id="shell-navigation-rail"><h2 id="library-navigation-heading">Artists</h2>
    <nav class="library-navigation-mode-rail">${mode('Artists', 'artists')}${mode('Playlists', 'playlists')}${mode('Album Tops', 'album-tops')}</nav>
    <div id="sidebar-list" class="navigation-tree" data-navigation-tree="artists"></div></aside>
  <script id="navigation-tree-item-template" type="text/plain">${treeItem}</script>
  <template id="saved-list-search-field">${searchField}</template><form id="search-form"></form>
  <main><div data-gallery-bar-instance="gallery"><strong data-gallery-context-name></strong><span data-gallery-context-summary></span>
    <div class="gallery-bar__actions"></div></div>
    <div id="albums-scroll"><div id="albums-spacer-top"></div><div id="artist-groups"></div><div id="albums-spacer-bottom"></div></div></main>
  </div>${modals}</body></html>`;

const songs = Array.from({ length: 130 }, (_, index) => ({
  track_id: index + 1, path: `song-${index + 1}`, title: `Song ${index + 1}`, artist: 'Orlo', album: 'Static Bloom',
  duration_seconds: 200, exception_type: 'Custom Collection',
}));
const albums = ['Dawn', 'Hearth'].map((name, index) => ({
  album_id: index + 1, key: name, name, album_artist: 'Fern', year: 2018, track_count: 9, tracks: [],
}));

async function openLibrary(page) {
  const lists = {
    playlists: [{ ref: 'p1', title: 'Late night', count: 130 }],
    'album-tops': [{ ref: 't1', title: 'Best of 2024', count: 2 }],
  };
  const writes = [];
  await page.route('http://lists.test/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const [, kind, ref, part] = url.pathname.split('/');
    const answer = (body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
    if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: pageHtml });
    if (request.method() !== 'GET' && !url.pathname.endsWith('/analyze')) {
      writes.push([request.method(), url.pathname, request.postDataJSON()]);
    }
    if (url.pathname.endsWith('/analyze')) {
      const name = url.searchParams.get('filename');
      if (name.startsWith('broken')) return answer({ ok: false, error: 'This file is not a playlist.' }, 400);
      return answer({ ok: true, preview: { ref: name, title: name.split('.')[0], kind: name.startsWith('top') ? 'album_top' : 'playlist',
        songs: 96, albums: 31, repeated: 2, missing: 4, missing_names: ['Nobody - Unknown'] } });
    }
    if (url.pathname.endsWith('/import')) {
      const { kind: importedKind, title } = request.postDataJSON();
      const list = { ref: `made-${title}`, title, count: 2 };
      lists[importedKind === 'album_top' ? 'album-tops' : 'playlists'].push(list);
      return answer({ ok: true, kind: importedKind, list });
    }
    if (url.pathname === '/library/list-search') {
      return answer({ ok: true, found: [{ id: 7, title: 'Orchard', artist: 'The Long Field', year: 1998 }] });
    }
    if (url.pathname === '/view-data') {
      const top = lists['album-tops'].find(item => item.ref === url.searchParams.get('album_top'));
      return answer({ surface: { active: 'albums' }, query: '', selected_artist: '', selected_album_top: top?.ref || '', album_top: top || null,
        all_artists_active: !top, artist_count: 1, album_count: 2, artists_sidebar: [], artist_groups: [{ artist: top?.title || 'Fern', albums }] });
    }
    if (!lists[kind]) return answer({ ok: true });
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
      return answer({ ok: true, list, library_non_album_tracks: songs.slice(after, after + 100), after: after ? null : 100 });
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
  for (const file of ['base.css', 'dialog-component.css', 'navigation-tree.css', 'runtime/compact-data-table.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  return writes;
}

const tree = page => page.locator('#sidebar-list');
const dialog = page => page.locator('#app-form-modal');
const songTitles = page => page.locator('#non-album-modal [data-track-row-path]');

test('a playlist opens from the side bar with every song, and Edit renames it and takes songs out', async ({ page }) => {
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Playlists', exact: true }).click();
  await expect(page.locator('#library-navigation-heading')).toHaveText('Playlists');
  await tree(page).getByText('Late night').click();
  await expect(songTitles(page)).toHaveCount(100);
  await expect(songTitles(page).first()).toContainText('Song 1');
  await expect(page.locator('#non-album-modal')).toContainText('130 songs');
  await songTitles(page).last().scrollIntoViewIfNeeded();
  await expect(songTitles(page)).toHaveCount(130);
  await expect(songTitles(page).last()).toContainText('Song 130');

  await page.getByRole('button', { name: 'Edit Playlist' }).click();
  await dialog(page).getByLabel('Name').fill('Late nights');
  await dialog(page).getByRole('button', { name: 'Remove Song 2', exact: true }).click();
  await dialog(page).getByRole('button', { name: 'Save' }).click();
  await expect(dialog(page)).toBeHidden();
  expect(writes).toEqual([
    ['PATCH', '/playlists/p1', { title: 'Late nights' }],
    ['DELETE', '/playlists/p1/items', { track_ids: [2] }],
  ]);
  await expect(tree(page)).toContainText('Late nights');
});

test('an Album Top is made from the library search and opens as a gallery of its own', async ({ page }) => {
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await tree(page).getByText('New Album Top').click();
  await expect(dialog(page).getByRole('button', { name: 'Create' })).toBeDisabled();
  await dialog(page).getByLabel('Name').fill('Sunday');
  await dialog(page).locator('input[type="search"]').fill('orch');
  await dialog(page).getByRole('button', { name: 'Add Orchard' }).click();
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
  await dialog(page).getByRole('button', { name: 'Delete' }).click();
  await expect(dialog(page)).toContainText('Delete Sunday?');
  await dialog(page).getByRole('button', { name: 'Delete' }).click();
  await expect(page.locator('[data-gallery-context-name]')).toHaveText('Gallery');
  expect(writes.at(-1).slice(0, 2)).toEqual(['DELETE', '/album-tops/made']);
});

test('playlist files show what was found, take the chosen kind and open once imported', async ({ page }) => {
  const writes = await openLibrary(page);
  await page.getByRole('button', { name: 'Album Tops', exact: true }).click();
  await tree(page).getByText('New Album Top').click();
  await page.locator('[data-saved-list-files]').setInputFiles(['top.fpl', 'road.m3u', 'broken.pls']
    .map(name => ({ name, mimeType: 'application/octet-stream', buffer: Buffer.from('x') })));
  const rows = dialog(page).locator('.saved-list-import');
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0)).toContainText('31 albums found · 4 songs not in your library');
  await expect(rows.nth(1)).toContainText('96 songs found · 2 repeats removed · 4 songs not in your library');
  await expect(rows.nth(2)).toContainText('This file is not a playlist.');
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
