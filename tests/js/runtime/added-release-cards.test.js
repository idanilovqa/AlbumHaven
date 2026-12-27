const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');

const runtime = path.join(__dirname, '../../../music_app/static/js/runtime');
// The page's fixed elements, bound when a script loads; the release menu does not exist until it is first shown.
const getElementById = id => (id === 'home-release-context-menu' ? null : { addEventListener() {}, querySelector: () => null });
const settle = async () => { for (let turn = 0; turn < 5; turn += 1) await new Promise(resolve => setImmediate(resolve)); };

function load(globals = {}) {
  const listeners = {};
  const context = vm.createContext({
    console, Date, Math, JSON, clearTimeout() {}, setTimeout: () => 1,
    escapeHtml: value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'),
    window: {
      AlbumHavenCapabilities: { allows: () => true },
      addEventListener: (type, listener) => { (listeners[type] ||= []).push(listener); },
    },
    document: { getElementById, addEventListener() {}, querySelector: () => null, querySelectorAll: () => [] },
    state: { gallery: { mainState: { view: 'cards' } }, view: {} },
    albumHasDisplayCover: album => Boolean(album.cover_preview_url),
    buildAlbumDisplayCoverUrl: album => album.cover_preview_url,
    formatAlbumDuration: seconds => `${Math.round(seconds / 60)}m`,
    getSurfaceFramedAlbumCardKey: () => '',
    showToast() {},
    ...globals,
  });
  for (const name of ['alert-components.js', 'album-artbox.js', 'gallery-main-components.js', 'gallery-main-state.js', 'gallery-card-component.js',
    'release-countdown.js', 'virtual-artist-grid.js', 'home-releases.js']) {
    vm.runInContext(fs.readFileSync(path.join(runtime, name), 'utf8'), context);
  }
  return { context, fire: (type, event) => { for (const listener of listeners[type] || []) listener(event); } };
}

const day = (offset) => {
  const date = new Date(Date.now() + offset * 86400000);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
};
const added = (changes = {}) => ({
  key: 'added-release::7', album_ref: 'added-release::7', name: 'Wanted', album_artist: 'The Artist', year: 2027,
  inventory_status: 'added', library_root_category: 'main_library', release_type: 'ALBUM', release_date: day(40),
  track_count_preview: 9, total_duration_seconds: 2700, cover_preview_url: '/home/releases/7/cover?size=thumb', tracks: [], ...changes,
});
const pressOn = (key, changes = {}) => {
  const claimed = [];
  const card = { dataset: { galleryCardKey: key } };
  return { claimed, event: {
    clientX: 5, clientY: 6, pointerId: 1, pointerType: 'touch', isPrimary: true,
    preventDefault() { claimed.push('default'); }, stopImmediatePropagation() { claimed.push('others'); },
    target: { closest: selector => (selector.includes('added-release::') && key.startsWith('added-release::') ? card : null) }, ...changes,
  } };
};

test('an added album is an ordinary card with its cover, title, artist, year, tracks and length, never a missing one', () => {
  const { context } = load();
  const html = context.albumCardHtml(added());
  for (const shown of [/data-gallery-card-key="added-release::7"/, /src="\/home\/releases\/7\/cover\?size=thumb"/, /Wanted/, /The Artist/, /2027/, /9 tracks/, /45m/]) assert.match(html, shown);
  assert.doesNotMatch(html, /not found|data-artbox-state="missing"|class="star/i);
  assert.match(context.albumCardHtml(added({ track_count_preview: 0, total_duration_seconds: 0 })), /<span class="track-count">Album<\/span>/);
  assert.match(context.albumCardHtml(added({ track_count_preview: 0, release_type: 'EP' })), /<span class="track-count">EP<\/span>/);
});

test('the countdown stands on the card only for a day still to come, in the chosen place', () => {
  let saved = { style: 'f3', position: 'bottom' };
  const { context } = load();
  context.window.AlbumHavenDevicePreferences = { read: (field, fallback) => (field === 'releaseCountdown' ? saved : fallback) };
  const bottom = context.albumCardHtml(added());
  assert.match(bottom, /<section class="album-card has-release-countdown rc-bottom-bar"/);
  assert.match(bottom, /data-release-countdown="f3"[\s\S]*<\/section>\s*$/);
  const key = context.getAlbumCardRenderKey(added());
  saved = { style: 'r3', position: 'over' };
  assert.notEqual(context.getAlbumCardRenderKey(added()), key, 'a changed style draws the card again');
  assert.match(context.albumCardHtml(added()), /has-release-countdown rc-over"[\s\S]*<\/button><span class="release-countdown/);
  for (const release_date of [day(-1), '2099-05', '2099']) assert.doesNotMatch(context.albumCardHtml(added({ release_date })), /release-countdown/);
  assert.doesNotMatch(context.albumCardHtml(added(), { displayMode: 'covers' }), /release-countdown/);
  assert.doesNotMatch(context.albumCardHtml({ ...added(), key: 'artist::wanted', album_ref: '', inventory_status: 'active' }), /release-countdown/);
});

test('a click opens the release and right-click shows its own menu; a library album keeps the gallery handlers', async () => {
  const opened = [];
  const menus = [];
  const requests = [];
  const { context, fire } = load({
    fetch: async (url) => { requests.push(url); return { ok: true, json: async () => ({ ok: true, release: { id: 7, title: 'Wanted', added: true, can_remove: true, tracks: [] } }) }; },
    openTrackModal: (album, options) => opened.push([album.name, options.originCardKey]),
  });
  context.showHomeReleaseMenu = (x, y, id, release) => menus.push([x, y, id, release.can_remove]);
  const click = pressOn('added-release::7');
  fire('click', click.event);
  await settle();
  assert.deepEqual([click.claimed, opened], [['default', 'others'], [['Wanted', 'added-release::7']]]);
  fire('contextmenu', pressOn('added-release::7').event);
  await settle();
  assert.deepEqual(menus, [[5, 6, '7', true]]);
  // A press before the answer drops the late menu.
  fire('contextmenu', pressOn('added-release::7').event);
  fire('pointerdown', pressOn('artist::album').event);
  await settle();
  assert.equal(menus.length, 1);
  const asked = requests.length;
  for (const type of ['click', 'contextmenu']) {
    const other = pressOn('artist::album');
    fire(type, other.event);
    assert.deepEqual(other.claimed, []);
  }
  assert.equal(requests.length, asked);
});

test('a long press opens the menu once, and the click and context menu that end it do nothing more', async () => {
  const timers = [];
  const opened = [];
  const menus = [];
  const { context, fire } = load({
    setTimeout: (callback) => { timers.push(callback); return timers.length; },
    fetch: async () => ({ ok: true, json: async () => ({ ok: true, release: { id: 7, added: true, can_remove: true, tracks: [] } }) }),
    openTrackModal: () => opened.push(1),
  });
  context.showHomeReleaseMenu = () => menus.push(1);
  fire('pointerdown', pressOn('added-release::7').event);
  timers.at(-1)();
  fire('contextmenu', pressOn('added-release::7').event);
  fire('pointerup', {});
  fire('click', pressOn('added-release::7').event);
  await settle();
  assert.deepEqual([menus.length, opened.length], [1, 0]);
});

test('removing an album from its gallery card asks the gallery for its cards again', async () => {
  const calls = [];
  const { context } = load({
    fetch: async (url, options) => { calls.push([url, options.method]); return { ok: true, json: async () => ({ ok: true, added: false }) }; },
    refreshCurrentViewAfterBackgroundCompletion: async (options) => { calls.push(['gallery', options.preserveScroll]); },
  });
  await context.setHomeReleaseInLibrary(7, false);
  assert.deepEqual(calls, [['/home/releases/7/library', 'DELETE'], ['gallery', true]]);
});

// Bounded-interaction contract (tests/ci/bounded-interactions.json).
test('bounded interaction: every gesture on an added card does the same work however many albums the gallery holds', async () => {
  await measureScalePair({
    id: 'js:runtime/home-releases.js#bindAddedReleaseCards',
    small: 20,
    large: 14000,
    async run(albums) {
      const counter = createInteractionCounter();
      const cards = Array.from({ length: albums }, (_unused, index) => ({ key: `artist::${index}` }));
      const { context, fire } = load({
        document: {
          getElementById, addEventListener() {},
          querySelector: () => { counter.count('domQueries'); return {}; },
          querySelectorAll: () => { counter.count('domQueries', cards.length); return cards; },
        },
        setTimeout: () => { counter.count('timers'); return 1; },
        fetch: async () => { counter.count('requests'); return { ok: true, json: async () => ({ ok: true, release: { id: 7, added: true, tracks: [] } }) }; },
        openTrackModal() {}, hideAlbumCardContextMenu() {},
      });
      context.renderArtistGroups = () => counter.count('renderCommits');
      return counter.measure(async () => {
        for (const type of ['pointerdown', 'pointermove', 'pointerup', 'pointercancel', 'click', 'contextmenu']) fire(type, pressOn('added-release::7').event);
        fire('keydown', { key: 'Escape' });
        fire('scroll', {});
        fire('album-haven:release-countdown-change', {});
        await settle();
      });
    },
    budgets: { requests: 2, timers: 1, domQueries: 1, renderCommits: 1 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
  });
});
