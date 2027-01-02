const fs = require('node:fs');
const path = require('node:path');

// Playlists and Album Tops on the page's real runtime modules, dialogs and Loose Tracks page; the server's answers
// are made up here.
const root = path.resolve(__dirname, '../..');
const read = file => fs.readFileSync(path.join(root, 'music_app', file), 'utf8');
const stripJinja = markup => markup.replace(/{%[^]*?%}|{{[^]*?}}/g, '');
const modals = stripJinja(read('templates/partials/primary-modals.html') + read('templates/partials/app-form-modal.html')
  + read('templates/partials/overlay-shells.html')
    // The viewer's close button, as its macro draws it.
    .replace(/{% call action_button\('Close full-screen cover'[^]*?%}([^]*?){% endcall %}/,
      '<button type="button" class="image-lightbox-close" id="image-lightbox-close" aria-label="Close full-screen cover">$1</button>'));
const searchField = stripJinja(read('templates/partials/search-input.html').match(/{% macro search_input\([^]*?-%}([^]*?){%- endmacro %}/)[1])
  .replace('type="search" name="" id=""', 'type="search" id="saved-list-search"').replaceAll('type=""', 'type="button"');
const runtimeModules = JSON.parse(read('static/js/component-manifest.json')).bundle.modules.filter(file => !file.endsWith('/bootstrap-init.js'));
// bootstrap-init.js starts the whole page, so only its own right-click menu listeners are taken from it.
const bootstrap = read('static/js/runtime/bootstrap-init.js');
const menuListeners = bootstrap.slice(bootstrap.indexOf("document.addEventListener('contextmenu'"), bootstrap.indexOf('function reconcileLoopEditSessionExpiry'))
  + bootstrap.match(/^window\.addEventListener\('scroll', hideAlbumCardContextMenuOnScroll, true\);/m)[0];
// The gallery's view button, with the phone's Rated and Not rated in it.
const viewCluster = read('templates/index.html').match(/<div class="gallery-view-cluster[^]*?<\/div>/)[0]
  .replace(/{% for value, label[^]*?%}([^]*?){% endfor %}/, (_, button) => [['1', 'Rated'], ['0', 'Not rated']]
    .map(([value, label]) => button.replace(/{%[^]*?%}/g, '').replaceAll('{{ value }}', value).replaceAll('{{ label }}', label)).join(''));
// The player's text and its button back to the playing list; only its buttons take a click here, where nothing makes
// room for it.
const player = `<style>.global-player { pointer-events: none; } .global-player button { pointer-events: auto; }</style><div class="global-player" data-player-seekbar-presentation="regular"><div class="player-shell"><div class="player-controls">
  <button type="button" class="ui-button ui-button--icon action-button action-button--bare player-saved-list" id="player-saved-list" hidden><span class="ui-button__content"></span></button></div><div class="player-main">
  ${read('templates/index.html').match(/<div class="player-meta">[^]*?<\/button>\s*<\/div>\s*<\/div>/)[0]}</div></div></div>`;
const treeItem = read('templates/components/navigation-tree-item.html');
const mode = (label, key) => `<button data-library-navigation-mode="${key}" aria-pressed="false">${label}<svg data-icon="${key}" width="24" height="24"></svg></button>`;
const pageHtml = `<!doctype html><html><body><div id="app-shell">
  <aside id="shell-navigation-rail"><div class="sidebar-top shell-navigation-rail-header"><h2 id="library-navigation-heading">Artists</h2>
    <span class="library-navigation-header-action" id="library-navigation-header-action"></span></div>
    <nav class="library-navigation-mode-rail">${mode('Artists', 'artists')}${mode('Playlists', 'playlists')}${mode('Album Tops', 'album-tops')}</nav>
    <div id="sidebar-list" class="navigation-tree" data-navigation-tree="artists"></div></aside>
  <script id="navigation-tree-item-template" type="text/plain">${treeItem}</script>
  <template id="saved-list-search-field">${searchField}</template><form id="search-form"></form>
  ${player}
  <main><div class="gallery-bar" data-gallery-bar-instance="gallery"><div class="gallery-bar__context"><div class="gallery-bar__title"><span data-gallery-context-name></span></div><span class="gallery-bar__summary" data-gallery-context-summary></span></div>
    <div class="gallery-bar__actions">${viewCluster}</div></div>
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
// The albums of a long Album Top, in its order.
const manyAlbums = Array.from({ length: 40 }, (_, index) => ({
  album_id: index + 1, key: `a${index + 1}`, name: `Album ${index + 1}`, album_artist: `Artist ${index % 7}`, year: 2020 - index, track_count: 9,
  tracks: [], cover_ref: `cover-${index + 1}`, album_preference: { rating: index % 4 ? 0 : 8 },
}));

async function openLibrary(page, { albumsOfTop = albums } = {}) {
  const top = { order: 'original', show_positions: true, positions_on_cover: false, shade_positions: true, group_artists: false, load_new_albums: false, albums: [...albumsOfTop] };
  const lists = {
    playlists: [{ ref: 'p1', title: 'Late night', count: 130, changed: '1' }],
    'album-tops': [{ ref: 't1', title: 'Best of 2024', count: albumsOfTop.length, seconds: 5400, changed: '1',
      covers: albumsOfTop.slice(0, 4).map(album => ({ cover_ref: album.cover_ref })) }],
  };
  const writes = [];
  const reads = [];
  Object.defineProperties(writes, { reads: { value: reads }, lists: { value: lists }, top: { value: top } });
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
      return answerLines({ ok: true, preview: { ref: name, title: name.split('.')[0], kind: name.startsWith('top') ? 'album_top' : 'playlist', relisten: name.includes('relisten'),
        songs: 96, albums: 31, repeated: 2, missing: 4, missing_names: ['Nobody - Unknown'], without_album: name.startsWith('road') ? 3 : 0 } });
    }
    if (url.pathname.endsWith('/local-playlists/entries')) {
      reads.push(url.pathname + url.search);
      return answer({ ok: true, others: Array.from({ length: url.searchParams.get('kind') === 'album_top' ? 28 : 94 }, (_, index) => 1000 + index), entries: url.searchParams.get('kind') === 'album_top'
        ? [{ id: 21, position: 1, title: 'Dawn', artist: 'Fern', year: 2018 }, { id: 22, position: 2, title: 'Ashes', artist: 'Ivy', year: 1999 }, { id: 23, position: 3, title: 'Meadow', artist: 'Birch', year: 2005 }]
        : [{ id: 31, title: 'Song 1', artist: 'Fern', album: 'Dawn' }, { id: 32, title: 'Song 2', artist: '', album: '' }] });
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
      const shown = lists['album-tops'].find(item => item.ref === url.searchParams.get('album_top'));
      const rated = url.searchParams.get('rated') || '';
      const numbered = top.albums.map((album, index) => ({ ...album, album_top_number: index + 1 }))
        .filter(album => !rated || (rated === '1') === (album.album_preference?.rating > 0));
      return answer({ surface: { active: 'albums' }, query: '', selected_artist: '', selected_album_top: shown?.ref || '',
        album_top: shown ? { ...shown, ...top, albums: undefined, rated, rated_count: numbered.length } : null,
        all_artists_active: !shown, artist_count: 1, album_count: shown ? shown.count : 2, artists_sidebar: [],
        artist_groups: shown && top.group_artists && top.order === 'artist'
          ? [...new Set(numbered.map(album => album.album_artist))].sort().map(artist => ({ artist, albums: numbered.filter(album => album.album_artist === artist) }))
          : [{ artist: shown?.title || 'Fern', albums: shown ? numbered : albums }] });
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
    if (part === 'albums') {
      return answer({ ok: true, albums: top.albums.map((album, index) => ({ id: album.album_id, title: album.name, artist: album.album_artist,
        artist_sort: album.album_artist.toLowerCase(), year: album.year, released: '', position: index + 1, cover_ref: album.cover_ref })),
        ...(url.searchParams.has('newer') ? { newer: [{ id: 99, title: 'Newest album', artist: 'Artist 1', artist_sort: 'artist 1', year: 2026, released: '' }] } : {}) });
    }
    if (part === 'songs') {
      const after = Number(url.searchParams.get('after'));
      const reach = songs.findIndex(song => song.path === url.searchParams.get('through')) + 1 > 100 ? 130 : after + 100;
      return answer({ ok: true, list, library_non_album_tracks: songs.slice(after, reach), after: reach >= 130 ? null : 100,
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
    if (request.method() === 'PATCH') {
      const { title, album_ids: ids, ...settings } = request.postDataJSON();
      if (title) list.title = title;
      Object.assign(top, settings, ids ? { order: 'custom', arranged: true, albums: ids.map(id => top.albums.find(album => album.album_id === id)).filter(Boolean) } : {});
      if (ids || Object.keys(settings).length) list.changed += '1';
    }
    if (request.method() === 'DELETE' && !part) lists[kind] = lists[kind].filter(item => item !== list);
    return answer({ ok: true, list });
  });
  await page.goto('http://lists.test/');
  for (const file of ['button-component.js', 'unfolding-action-button.js', 'navigation-tree.js']) {
    await page.addScriptTag({ path: path.join(root, 'music_app/static/js', file) });
  }
  for (const file of runtimeModules) await page.addScriptTag({ path: path.join(root, 'music_app/static', file) });
  await page.addScriptTag({ content: `${menuListeners}\nattachModalEvents();` });
  for (const file of ['base.css', 'scrollbar.css', 'button-component.css', 'unfolding-action-button.css', 'dialog-component.css', 'navigation-tree.css', 'runtime/compact-data-table.css',
    'runtime/album-track-table.css', 'runtime/album-artbox-and-gallery-card.css', 'runtime/utilities.css', 'gallery-main.css', 'runtime/trigger-anchor.css', 'mobile-layout.css',
    // The gallery's cards; the same sheet would lay the Loose Tracks page over the side bar here.
    ...(albumsOfTop === albums ? [] : ['runtime/non-album-and-player.css'])]) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  return writes;
}

// The page as the app lays it out: the gallery scrolls inside a page as high as the window.
const letGalleryScroll = page => page.evaluate(() => {
  document.getElementById('app-shell').style.cssText = 'display:flex;height:100vh';
  const main = document.querySelector('main');
  main.id = 'shell-main-surface';
  main.style.cssText = 'position:relative;display:flex;flex-direction:column;flex:1;min-width:0';
  document.getElementById('albums-scroll').style.cssText = 'flex:1;min-height:0;overflow-y:auto';
});

module.exports = { openLibrary, letGalleryScroll, fileRef, manyAlbums };
