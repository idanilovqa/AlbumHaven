const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { measureInteractionContract } = require('../helpers/request-capture');

const SOURCE = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/ratings-and-love.js'), 'utf8');

function load({ owner = true, allowed = true, respond = async () => ({ ok: true, payload: { ok: true } }) } = {}) {
  const requests = [];
  const toasts = [];
  const context = {
    LASTFM_MARK_HTML: '<i></i>',
    console,
    URLSearchParams,
    escapeHtml: String,
    hoverNoteAttributes: (note) => ` data-hover-note="${note}"`,
    window: { AlbumHavenCapabilities: { allows: () => allowed, isCurrentLibraryOwner: () => owner } },
    document: { querySelectorAll: () => [] },
    state: { modalReleases: [] },
    trackModalHydratedAlbumDetails: new Map(),
    flattenVisibleAlbums: () => [],
    getIndexedAlbum: () => null,
    showToast: (message, tone) => toasts.push([message, tone]),
    fetch: async (url, init) => {
      requests.push([url, init?.body ? JSON.parse(init.body) : null]);
      const { ok, payload } = await respond(requests.length);
      return { ok, json: async () => payload };
    },
  };
  vm.createContext(context);
  vm.runInContext(SOURCE, context);
  return { context, requests, toasts, plain: (value) => JSON.parse(JSON.stringify(value)) };
}

test('love goes Off, Loved, Obsessed, Off and keeps the stars', async () => {
  const { context, requests, plain } = load();
  const track = { track_preference: { rating: 4, love_tier: 'off' } };
  context.noteTrackPreference('a.flac', track);

  for (const [shown, next] of [['off', 'loved'], ['loved', 'obsessed'], ['obsessed', 'off']]) {
    await context.cycleTrackLove({ dataset: { loveTrack: 'a.flac', loveTier: shown } });
    assert.equal(track.track_preference.love_tier, next);
  }

  assert.deepEqual(plain(requests), [
    ['/track-preferences', { track_ref: 'a.flac', track_preference: { rating: 4, love_tier: 'loved' } }],
    ['/track-preferences', { track_ref: 'a.flac', track_preference: { rating: 4, love_tier: 'obsessed' } }],
    ['/track-preferences', { track_ref: 'a.flac', track_preference: { rating: 4, love_tier: 'off' } }],
  ]);
});

test('a page read that answers after a save with the value from before does not put it back', async () => {
  const { context, plain, requests } = load();
  context.noteTrackPreference('a.flac', { track_preference: { rating: null, love_tier: 'loved' } });
  await context.cycleTrackLove({ dataset: { loveTrack: 'a.flac', loveTier: 'loved' } });
  await context.cycleTrackLove({ dataset: { loveTrack: 'a.flac', loveTier: 'obsessed' } });
  // The read began before the saves: it still says Loved.
  const late = { track_preference: { rating: null, love_tier: 'loved' } };
  assert.equal(context.noteTrackPreference('a.flac', late).love_tier, 'off');
  await context.cycleTrackLove({ dataset: { loveTrack: 'a.flac', loveTier: 'off' } });
  assert.equal(plain(requests).at(-1)[1].track_preference.love_tier, 'loved');
});

test('picks made during a save send only the last one, with both the stars and love', async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const { context, requests, plain } = load({
    respond: async (count) => { if (count === 1) await gate; return { ok: true, payload: { ok: true } }; },
  });
  context.noteTrackPreference('a.flac', { track_preference: { rating: null, love_tier: 'off' } });

  const first = context.saveTrackPreference('a.flac', { rating: 1 });
  context.saveTrackPreference('a.flac', { rating: 2 });
  context.saveTrackPreference('a.flac', { love_tier: 'loved' });
  // A list read before the save finished still holds the old values.
  const stale = { track_preference: { rating: null, love_tier: 'off' } };
  context.noteTrackPreference('a.flac', stale);
  release();
  await first;

  assert.deepEqual(plain(stale.track_preference), { rating: 2, love_tier: 'loved' });
  assert.deepEqual(plain(requests.map(([, body]) => body.track_preference)), [
    { rating: 1, love_tier: 'off' }, { rating: 2, love_tier: 'loved' },
  ]);
});

test('a refused save puts the saved values back and says why', async () => {
  const { context, toasts, plain } = load({
    respond: async () => ({ ok: false, payload: { ok: false, error: 'This album is no longer in the library.' } }),
  });
  const album = { key: 'album::one', album_preference: { rating: 6, disc_ratings: [] } };
  context.flattenVisibleAlbums = () => [album];

  await context.setRating({ dataset: { ratingAlbum: 'album::one', ratingValue: '6' } }, 9);

  assert.deepEqual(plain(album.album_preference), { rating: 6, disc_ratings: [] });
  assert.deepEqual(toasts, [['This album is no longer in the library.', 'error']]);
});

test('clearing an album rating saves an empty rating', async () => {
  const { context, requests, plain } = load();

  await context.setRating({ dataset: { ratingAlbum: 'album::one', ratingValue: '6' } }, 0);

  assert.deepEqual(plain(requests), [['/album-ratings', { album_key: 'album::one', rating: null }]]);
});

test('a member saves by reference, and a song without one cannot be changed', () => {
  const { context, plain } = load({ owner: false });
  context.noteTrackPreference('a.flac', {}, 'ref-1');

  assert.deepEqual(plain(context.trackPreferenceTarget('a.flac')), { media_ref: 'ref-1' });
  assert.equal(context.canChangeTrackPreference('a.flac'), true);
  assert.equal(context.canChangeTrackPreference('b.flac'), false);
  assert.equal(context.buildLoveButtonHtml({ identity: 'b.flac' }), '');
  assert.match(context.buildLoveButtonHtml({ identity: 'b.flac', tier: 'loved' }), /^<span [^>]*role="img" aria-label="Loved"/);
});

test('arrow, digit and delete keys choose a rating and other keys do not', () => {
  const { context } = load();
  const pick = (key, value = 3) => context.ratingFromKey(key, value, 5);

  assert.deepEqual(['ArrowRight', 'ArrowUp', 'ArrowLeft', 'ArrowDown', 'Home', 'End', 'Delete', '4'].map((key) => pick(key)), [4, 4, 2, 2, 0, 5, 0, 4]);
  assert.equal(pick('ArrowRight', 5), 5);
  assert.equal(pick('ArrowLeft', 0), 0);
  assert.deepEqual([' ', '7', 'Enter', 'a'].map((key) => pick(key)), [null, null, null, null]);
});

function loadListens({ answer = {}, shown = true } = {}) {
  const loaded = load({ respond: async () => ({ ok: true, payload: { ok: true, available: true, albums: {}, artists: {}, ...answer } }) });
  const timers = [];
  Object.assign(loaded.context, {
    getLocalStorageItem: () => (shown ? null : 'off'),
    setTimeout: (run) => timers.push(run),
    clearTimeout: (id) => { if (id) timers[id - 1] = () => {}; },
  });
  return { ...loaded, timers };
}

test('request capture: the cards and headers drawn together ask for their listens once, whatever the page already knows', async () => {
  await measureInteractionContract('js:runtime/ratings-and-love.js#loadGalleryListens', {
    setup(known) {
      const page = loadListens({ answer: { albums: { 900000: { plays: 1250000, estimated: true } } } });
      vm.runInContext(`for (let i = 1; i <= ${known}; i += 1) galleryListens.known.set('album:' + i, { plays: i });`, page.context);
      return page;
    },
    async act({ context, requests, timers }, pass) {
      const before = requests.length;
      for (let id = 1; id <= 20; id += 1) assert.notEqual(context.galleryListensText('album', String(id)), '');
      for (let id = 900001; id < 900040; id += 1) assert.equal(context.galleryListensText('album', String(id)), '');
      context.galleryListensText('album', '900000');
      context.galleryListensText('artist', 'AC/DC: Live & Loud');
      // Answered, with a number or without one: the second drawing asks for nothing.
      assert.equal(timers.length, 1);
      if (pass === 1) {
        await timers[0]();
        const query = new URL(requests[0][0], 'http://localhost').searchParams;
        assert.equal(query.getAll('album').length, 40);
        assert.deepEqual(query.getAll('artist'), ['AC/DC: Live & Loud']);
      }
      assert.match(context.galleryListensText('album', '900000'), /<i><\/i>~1\.25M<span class="gallery-listens__word"> listens</);
      return { requests: requests.slice(before).map(([url]) => url) };
    },
  });
});

test('more places than one request may name are asked for in parts', async () => {
  const { context, requests, timers } = loadListens();
  for (let id = 1; id <= 130; id += 1) context.galleryListensText('album', String(id));
  await timers[0]();
  await timers[1]();
  assert.deepEqual(requests.map(([url]) => url.match(/album=/g).length), [100, 30]);
  assert.equal(timers.length, 2);
});

test('an artist\'s listens lead to its page on Last.fm, or to the list of its pages', () => {
  const { context } = loadListens();
  Object.assign(context, { LASTFM_MARK_HTML: '<i></i>' });
  vm.runInContext(`galleryListens.known.set('artist:One + Two', { plays: 1200, pages: ['One + Two/Three'] });
    galleryListens.known.set('artist:Several', { plays: 1200, pages: ['Several', 'Several & Friends'] });
    galleryListens.known.set('album:7', { plays: 1200, pages: ['Never'] });`, context);
  assert.match(context.galleryListensText('artist', 'One + Two'),
    /^<a class="gallery-listens__link" href="https:\/\/www\.last\.fm\/music\/One\+%2B\+Two%2FThree" target="_blank" rel="noopener noreferrer"/);
  assert.match(context.galleryListensText('artist', 'Several'), /^<button type="button" class="gallery-listens__link" data-lastfm-pages="Several"/);
  assert.match(context.galleryListensText('album', '7'), /^<span class="gallery-listens__number" data-hover-note="1,200 listens by everyone on Last\.fm"/);
});

test('listens switched off on the device, or a server without Last.fm, ask for nothing', async () => {
  const off = loadListens({ shown: false });
  assert.equal(off.context.galleryListensText('album', '1'), '');
  assert.equal(off.timers.length, 0);

  const without = loadListens({ answer: { available: false } });
  without.context.galleryListensText('album', '1');
  await without.timers[0]();
  without.context.galleryListensText('album', '2');
  assert.equal(without.timers.length, 1);
});

test('new numbers are asked for again for what is on screen, and complete the open album when it is one of them', async () => {
  const { context, requests, timers } = loadListens({ answer: { albums: { 7: { plays: 20, estimated: false } } } });
  const place = { dataset: { galleryListens: 'album', listensKey: '7' }, innerHTML: 'old' };
  const refreshed = [];
  Object.assign(context, {
    document: { querySelectorAll: () => [place] },
    getAlbumRequestKey: (album) => album.key,
    invalidateAllHydratedTrackModalAlbumDetails: (...sent) => refreshed.push(sent),
    refreshOpenTrackModalAfterInventoryMutation: async () => refreshed.push('open album'),
  });
  context.state.modalReleases = [{ key: 'a::one' }];
  context.state.modalReleaseIndex = 0;
  vm.runInContext("galleryListens.known.set('album:7', { plays: 10 });", context);

  context.refreshLastfmNumbers(['b::one']);
  assert.equal(place.innerHTML, 'old', 'the number shown stays until the new one is here');
  await timers[0]();
  assert.match(place.innerHTML, />20</);
  assert.equal(requests.length, 1);
  assert.deepEqual(refreshed, [[0, ['b::one']]]);

  context.refreshLastfmNumbers(['a::one']);
  assert.equal(refreshed.at(-1), 'open album');
});

test('opening an artist or album asks once for its Last.fm numbers, drawing it again does not', () => {
  const { context, requests, plain, timers } = loadListens();
  const later = () => timers.splice(0).forEach((run) => run());
  context.noteLastfmVisit('artist', 'Band');
  context.noteLastfmVisit('artist', 'Band');
  assert.equal(requests.length, 0, 'not while the place is being opened');
  later();
  context.noteLastfmVisit('album_id', 7);
  later();
  context.noteLastfmVisit('album_id', 0);
  context.noteLastfmVisit('album_id', 7);
  later();
  // Opened and left at once: no visit.
  context.noteLastfmVisit('album_id', 8);
  context.noteLastfmVisit('album_id', 0);
  context.noteLastfmVisit('artist', '');
  later();

  const visit = '/lastfm-listens/visit';
  assert.deepEqual(plain(requests), [[visit, { artist: 'Band' }], [visit, { album_id: 7 }], [visit, { album_id: 7 }]]);
});

test('opening the app, or looking at it again, asks for your new plays and loves; a hidden app asks for nothing', () => {
  const { context, requests, plain } = load();
  context.document.visibilityState = 'hidden';
  context.noteAppOpened();
  assert.equal(requests.length, 0);
  context.document.visibilityState = 'visible';
  context.noteAppOpened();
  assert.deepEqual(plain(requests), [['/lastfm-listens/visit', { app: true }]]);
});

test('the app asks a few seconds after it opens or comes back, and not at all when it was left meanwhile', () => {
  const { context, requests, timers } = loadListens();
  context.clearTimeout = () => {};
  context.document.visibilityState = 'visible';
  context.noteAppOpenedSoon();
  assert.equal(requests.length, 0, 'the return itself asks for nothing');
  context.document.visibilityState = 'hidden';
  timers.pop()();
  assert.equal(requests.length, 0);
  context.document.visibilityState = 'visible';
  context.noteAppOpenedSoon();
  timers.pop()();
  assert.equal(requests.length, 1);
});

test('after a reconnect every number is read again, later and once; the two hearts of one song read it once', async () => {
  const { context, requests, timers } = loadListens();
  context.refreshLastfmNumbersSoon();
  context.refreshLastfmNumbersSoon();
  vm.runInContext("galleryListens.known.set('album:7', { plays: 1 })", context);
  timers.splice(0).forEach((run) => run());
  assert.equal(vm.runInContext('galleryListens.known.size', context), 0);

  await Promise.all([context.loadTrackPreference('a.flac'), context.loadTrackPreference('a.flac')]);
  assert.equal(requests.length, 1);
});

test('with Last.fm listens hidden, opening an artist asks for nothing and an album still for its loves', () => {
  const { context, requests, plain, timers } = loadListens({ shown: false });
  context.noteLastfmVisit('artist', 'Band');
  assert.equal(timers.length, 0);
  context.noteLastfmVisit('album_id', 7);
  timers.splice(0).forEach((run) => run());
  assert.deepEqual(plain(requests), [['/lastfm-listens/visit', { album_id: 7 }]]);
});
