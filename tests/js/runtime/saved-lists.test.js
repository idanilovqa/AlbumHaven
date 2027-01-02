const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');

const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/saved-lists.js'), 'utf8');
const LIST = { ref: 'p1', title: 'Late night', count: 3 };
const settle = () => new Promise(resolve => setImmediate(resolve));

function node(overrides = {}) {
  const listeners = {};
  return {
    dataset: {}, value: '', innerHTML: '', listeners,
    addEventListener(type, listener) { listeners[type] = listener; },
    focus() {}, before() {}, remove() {}, click() {},
    ...overrides,
  };
}

function load({ songs = 3 } = {}) {
  const capture = createRequestCapture((url) => {
    if (url.includes('/songs')) {
      const after = Number(new URL(url, 'http://lists.test').searchParams.get('after'));
      const rows = Array.from({ length: Math.min(200, songs - after) }, (_, index) => ({ track_id: after + index + 1 }));
      return jsonResponse({ ok: true, list: LIST, library_non_album_tracks: rows, after: after + 200 < songs ? after + 200 : null });
    }
    return jsonResponse({ ok: true, list: LIST, lists: [LIST], found: [] });
  });
  const elements = {};
  const timers = new Map();
  const context = {
    URLSearchParams, console, fetchGivingUpWhenUnreachable: capture.fetch,
    escapeHtml: value => String(value ?? ''),
    state: { ui: { libraryNavigationMode: 'playlists', nonAlbumCollectionName: '@playlist:p1' }, view: {} },
    playlistPageRef: key => (String(key || '').startsWith('@playlist:') ? key.slice(10) : ''),
    libraryLooseTracksPageOpen: () => true,
    resolveViewAlbumTop: () => '',
    buildUrl: view => `/albums?album_top=${view.selected_album_top}`,
    fetchAndRender: url => capture.fetch(url),
    prepareMobileGalleryNavigation: () => false,
    findAlbumTrackTableScroller: () => null,
    getNonAlbumModalElements: () => ({ overlay: null }),
    ButtonComponent: { renderButton: () => '<button></button>', renderActionButton: () => '<button></button>' },
    document: {
      getElementById: id => (elements[id] ||= node()),
      querySelector: () => null,
      createElement: () => node({ firstElementChild: node() }),
    },
    setTimeout(callback) { timers.set(timers.size + 1, callback); return timers.size; },
    clearTimeout: id => timers.delete(id),
    window: {
      NavigationTree: {
        renderItem: ({ label, count, selected }) => `[${label}${count === undefined ? '' : ` ${count}`}${selected ? ' open' : ''}]`,
        renderSeparator: () => '', renderSkeleton: () => '[loading]', renderEmpty: ({ text }) => `[${text}]`,
      },
    },
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  return { context, capture, elements, runTimers() { const due = [...timers.values()]; timers.clear(); due.forEach(run => run()); } };
}

const since = (capture, from) => capture.requests.slice(from).map(({ url, options }) => ({ url, method: options.method }));

test('an opening playlist that is drawn again reads its songs once, and anew the next time it opens', async () => {
  const { capture, context } = load();
  const from = capture.requests.length;
  await Promise.all([context.readOpeningPlaylist('@playlist:p1', ''), context.readOpeningPlaylist('@playlist:p1', '')]);
  assert.equal(since(capture, from).length, 1);
  await context.readOpeningPlaylist('@playlist:p1', '');
  assert.equal(since(capture, from).length, 2);
});

test('a moved song is saved by the song now above it, one move after another, and a refused move is put back', async () => {
  const { capture, context } = load();
  const said = [];
  Object.assign(context, { nonAlbumTrackSelectionController: null, refreshOpenLooseTracksPage: () => said.push('drawn'), showToast: text => said.push(text) });
  await context.loadPlaylistPage('@playlist:p1');
  const held = context.openPlaylist('@playlist:p1');
  held.rows.forEach((row, index) => { row.song_id = index + 1; });
  const answer = context.fetchGivingUpWhenUnreachable;
  const sent = [];
  let refused = false;
  context.fetchGivingUpWhenUnreachable = (url, options) => {
    if (!url.endsWith('/items/reorder')) return answer(url, options);
    sent.push([options.method, url, JSON.parse(options.body)]);
    return refused ? Promise.resolve(jsonResponse({ ok: false, error: 'This song is no longer in the playlist.' }, { status: 400 })) : answer(url, options);
  };
  const drain = async () => { for (let turn = 0; turn < 12; turn += 1) await settle(); };
  context.songMoved(0, 2);
  context.songMoved(1, 0);
  assert.deepEqual(held.rows.slice(0, 3).map(({ song_id: id }) => id), [3, 2, 1]);
  await drain();
  assert.deepEqual(sent, [
    ['POST', '/playlists/p1/items/reorder', { track_id: 1, after_id: 3 }], ['POST', '/playlists/p1/items/reorder', { track_id: 3, after_id: null }]]);
  assert.equal(held.moves, 0);
  assert.deepEqual(said, []);
  refused = true;
  const from = capture.requests.length;
  context.songMoved(0, 1);
  await drain();
  assert.deepEqual(said, ['This song is no longer in the playlist.', 'drawn']);
  assert.ok(since(capture, from).some(({ url }) => url.includes('/songs?after=0')));
});

test('request capture: the shared list request asks the server once', async () => {
  await measureInteractionContract('js:runtime/saved-lists.js#requestSavedLists', {
    setup: () => load(),
    async act({ capture, context }) {
      const from = capture.requests.length;
      await context.loadPlaylistPage('@playlist:p1');
      return { requests: since(capture, from) };
    },
  });
});

test('request capture: the side bar reads the lists once, however often it is redrawn', async () => {
  await measureInteractionContract('js:runtime/saved-lists.js#loadSavedLists', {
    setup: redraws => ({ ...load(), redraws }),
    async act({ capture, context, elements, redraws }) {
      const from = capture.requests.length;
      await Promise.all(Array.from({ length: redraws }, () => context.showSavedListNavigation('playlists')));
      assert.equal(elements['sidebar-list'].innerHTML, '[Late night 3 open]');
      return { requests: since(capture, from) };
    },
  });
});

test('request capture: each change to a list is one request, whatever its length', async () => {
  await measureInteractionContract('js:runtime/saved-lists.js#changeSavedList', {
    setup: length => ({ ...load(), length }),
    async act({ capture, context, length }) {
      const from = capture.requests.length;
      const track_ids = Array.from({ length }, (_, index) => index + 1);
      await context.changeSavedList('playlists', 'POST', '', { title: 'Late night' });
      await context.changeSavedList('playlists', 'PATCH', 'p1', { title: 'Night' });
      await context.changeSavedList('playlists', 'POST', 'p1/items', { track_ids });
      await context.changeSavedList('album-tops', 'DELETE', 't1/items', { album_ids: track_ids });
      await context.changeSavedList('album-tops', 'DELETE', 't1');
      const requests = since(capture, from);
      assert.deepEqual(requests.map(({ url, method }) => `${method} ${url}`), ['POST /playlists', 'PATCH /playlists/p1',
        'POST /playlists/p1/items', 'DELETE /album-tops/t1/items', 'DELETE /album-tops/t1']);
      return { requests };
    },
  });
});

test("request capture: the end of a playlist's rows reads one next page", async () => {
  await measureInteractionContract('js:runtime/saved-lists.js#observePlaylistPageEnd', {
    async setup(songs) {
      const loaded = load({ songs });
      const added = [];
      const observers = [];
      Object.assign(loaded.context, {
        LOOSE_TRACKS_ROWS_PER_CHUNK: 100,
        appendNonAlbumTrackChunks(_table, _plan, chunks, { done }) { added.push(...chunks); done(); },
        attachSharedPlayer() {}, nonAlbumTrackSelectionController: null,
        IntersectionObserver: class {
          constructor(callback) { this.callback = callback; observers.push(this); }
          observe() { this.live = true; }
          disconnect() { this.live = false; }
        },
      });
      const table = { querySelector: () => ({ lastElementChild: { isConnected: true } }) };
      await loaded.context.loadPlaylistPage('@playlist:p1');
      loaded.context.observePlaylistPageEnd(table, {}, '@playlist:p1');
      return { ...loaded, added, observers };
    },
    async act({ added, capture, observers }) {
      const from = capture.requests.length;
      const reach = () => observers.filter(({ live }) => live).forEach(observer => observer.callback([{ isIntersecting: true }]));
      reach();
      reach();
      await settle();
      const requests = since(capture, from);
      if (requests.length) assert.ok(added.some(({ rowOffset }) => rowOffset === Number(requests[0].url.split('after=')[1])));
      return { requests };
    },
  });
});

test('request capture: the Send to menu reads the lists once, however long the pointer moves over it', async () => {
  await measureInteractionContract('js:runtime/saved-lists.js#installSendToList', {
    setup(moves) {
      const loaded = load();
      let draws = 0;
      const attributes = { 'aria-expanded': 'false' };
      const opener = { getAttribute: name => attributes[name], setAttribute(name, value) { attributes[name] = value; } };
      const layer = {
        style: {}, classList: { add() {}, remove() {} }, offsetTop: 0,
        getBoundingClientRect: () => ({ top: 10, bottom: 100, right: 100 }),
        set innerHTML(_html) { draws += 1; },
      };
      const item = {
        dataset: { sendToList: 'playlists' }, isConnected: true,
        querySelector: selector => (selector === '[data-send-to-list-open]' ? opener : layer),
      };
      Object.assign(loaded.context, { pointerMenuBottomLimit: () => 700, POINTER_MENU_EDGE_MARGIN_PX: 8 });
      loaded.context.window.innerWidth = 1280;
      const menu = node({ querySelector: () => item });
      loaded.context.installSendToList(menu, () => {});
      const over = found => menu.listeners.mouseover({ target: { closest: selector => (selector === found ? item : null) } });
      return { ...loaded, moves, drawn: () => draws, enter: () => over('[data-send-to-list]'), leave: () => over('.album-card-context-menu-item') };
    },
    async act({ capture, drawn, enter, leave, moves }) {
      const [from, drawnBefore] = [capture.requests.length, drawn()];
      for (let move = 0; move < moves; move += 1) enter();
      await settle();
      const requests = since(capture, from);
      assert.equal(drawn() - drawnBefore, 1 + requests.length, 'drawn once, and once more when its lists arrive');
      leave();
      return { requests };
    },
  });
});

test('request capture: songs dragged to the side bar are one request when they are dropped, however far they are moved', async () => {
  await measureInteractionContract('js:runtime/saved-lists.js#carrySongsToPlaylist', {
    setup(moves) {
      const loaded = load();
      const listeners = {};
      const classList = { add() {}, remove() {} };
      const list = { dataset: { openSavedList: 'p2' }, classList };
      Object.assign(loaded.context, { AbortController, showToast() {} });
      Object.assign(loaded.context.document, {
        createElement: () => node({ style: {} }), body: { append() {} }, documentElement: { classList },
        elementFromPoint: () => ({ closest: () => list }),
        addEventListener(type, listener) { listeners[type] = listener; },
      });
      loaded.context.window.addEventListener = () => {};
      return { ...loaded, moves, listeners };
    },
    async act({ capture, context, listeners, moves }) {
      const from = capture.requests.length;
      const at = { clientX: 5, clientY: 5, buttons: 1 };
      const row = { querySelector: () => ({ dataset: { trackId: 's1', trackTitle: 'Ember' } }) };
      assert.equal(context.carrySongsToPlaylist(at, [row]), true);
      for (let move = 0; move < moves; move += 1) listeners.pointermove(at);
      assert.equal(capture.requests.length, from);
      listeners.pointerup(at);
      await settle();
      return { requests: since(capture, from) };
    },
  });
});

test('request capture: a search in the list window is one request once typing pauses', async () => {
  await measureInteractionContract('js:runtime/saved-lists.js#openSavedListDialog', {
    setup(letters) {
      const loaded = load();
      const fields = {};
      loaded.context.showAppFormDialog = ({ onMount }) => {
        onMount({ querySelector: selector => (fields[selector] ||= node()) }, { setSubmitEnabled() {} });
        return new Promise(() => {});
      };
      loaded.context.openSavedListDialog('playlists');
      return { ...loaded, letters, search: fields['input[type="search"]'] };
    },
    async act({ capture, letters, runTimers, search }) {
      const from = capture.requests.length;
      for (let length = 1; length <= letters; length += 1) search.listeners.input({ target: { value: 'x'.repeat(length) } });
      runTimers();
      await settle();
      return { requests: since(capture, from) };
    },
  });
});

test('request capture: an Album Top opens with one gallery request', async () => {
  await measureInteractionContract('js:runtime/saved-lists.js#showAlbumTopGallery', {
    setup: () => load(),
    async act({ capture, context }) {
      const from = capture.requests.length;
      context.openSavedList('album-tops', 't1');
      assert.equal(capture.requests.at(-1).url, '/albums?album_top=t1');
      return { requests: since(capture, from) };
    },
  });
});

test('a list that could not be read says so in the side bar, and an account that may not make lists sees no New row', async () => {
  const { context, elements } = load();
  context.fetchGivingUpWhenUnreachable = async () => jsonResponse({ ok: false, error: 'The library is offline.' }, { status: 503 });
  context.window.AlbumHavenCapabilities = { allows: () => false };
  await context.showSavedListNavigation('playlists');
  assert.equal(elements['sidebar-list'].innerHTML, '[The library is offline.]');
});

test('an import says how many repeats were removed, whichever kind is chosen', () => {
  const { context } = load();
  const preview = { songs: 1, albums: 31, repeated: 2, missing: 4, without_album: 1 };
  const own = () => ({ added: new Map(), dropped: new Set() });
  const lists = { playlist: own(), album_top: own() };
  const said = kind => context.playlistImportSummaryHtml({ preview, kind, lists }).replace(/<small>/g, ' | ').replace(/<[^>]+>/g, '');
  assert.equal(said('playlist'), '1 song will be imported | 2 repeats removed');
  assert.equal(said('album_top'), '31 albums will be imported | 2 repeats removed · 1 song without an album left out');
  lists.album_top.dropped.add(4).add(5);
  lists.album_top.added.set(9, {});
  assert.match(said('album_top'), /^30 albums/);
});

test('a slow answer for the playlist that was left never replaces the one opened since', async () => {
  const { context } = load();
  const answers = {};
  context.fetchGivingUpWhenUnreachable = url => new Promise((resolve) => {
    const ref = url.includes('/p1/') ? 'p1' : 'p2';
    answers[ref] = () => resolve(jsonResponse({ ok: true, list: { ref, title: ref, count: 1 }, library_non_album_tracks: [{ track_id: 1 }], after: null }));
  });
  const left = context.loadPlaylistPage('@playlist:p1');
  const opened = context.loadPlaylistPage('@playlist:p2');
  answers.p2();
  await opened;
  answers.p1();
  assert.equal((await left).length, 0);
  assert.equal(context.openPlaylist('@playlist:p2').title, 'p2');
});

test('a lost connection leaves the open playlist on screen; a deleted last playlist leaves nothing selected', async () => {
  const { context } = load();
  const opened = [];
  Object.assign(context, { PLAYLIST_PAGE_PREFIX: '@playlist:', openLooseTracksPage: ({ collectionName }) => { opened.push(collectionName); },
    setLibraryNavigationMode: () => {}, refreshOpenLooseTracksPage: () => {} });
  context.fetchGivingUpWhenUnreachable = () => Promise.reject(new TypeError('Failed to fetch'));
  context.refreshSavedLists('playlists');
  await settle(); await settle();
  assert.deepEqual(opened, []);
  context.fetchGivingUpWhenUnreachable = async () => ({ ok: false, status: 404, json: async () => ({ ok: false, error: 'This list no longer exists.' }) });
  context.refreshSavedLists('playlists');
  await settle(); await settle();
  assert.deepEqual(opened, ['@playlist:none-playlists']);
});
