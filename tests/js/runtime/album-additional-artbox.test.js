const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');

const runtimeRoot = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime');
const read = (file) => fs.readFileSync(path.join(runtimeRoot, file), 'utf8');

function load(overrides = {}) {
  const menu = { hidden: true, dataset: {}, style: {}, innerHTML: '' };
  const calls = { fetches: [], lookups: [], renders: 0, toasts: [], closed: 0 };
  const context = vm.createContext({
    console,
    URL,
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;'),
    state: { modalReleases: [], modalReleaseIndex: 0, coverLookup: { modal: {} } },
    ButtonComponent: require('../../../music_app/static/js/button-component.js'),
    albumHasDisplayCover: (album) => Boolean(album?.cover_ref),
    buildAlbumDisplayCoverUrl: (album) => `/cover/${album.cover_ref || album.remote_cover_url}`,
    ensureAlbumCardContextMenu: () => menu,
    placePointerMenu: (target, x, y) => { target.style.left = `${x}px`; target.style.top = `${y}px`; },
    hideAlbumCardContextMenu: () => { menu.hidden = true; },
    renderTrackModalRelease: () => { calls.renders += 1; },
    openCoverLookupModal: (album, options) => { calls.lookups.push([album.key, options]); },
    closeCoverLookupModal: () => { calls.closed += 1; },
    syncCoverLookupSaveButton: () => {},
    showToast: (message) => calls.toasts.push(message),
    hasPendingLocalCoverSelection: () => Boolean(context.state.coverLookup.modal.pendingLocalRef),
    fetch: async (url, options) => {
      calls.fetches.push({ url, body: JSON.parse(options.body) });
      return { ok: true, json: async () => ({ ok: true, additional_artworks: overrides.savedArtworks || [] }) };
    },
    ...overrides.context,
  });
  const stubs = { ...context };
  if (overrides.withLookup) {
    context.document = { getElementById: () => null };
    context.window = {};
    vm.runInContext(read('cover-lookup-modal-and-drawer.js'), context);
  }
  vm.runInContext(read('album-artbox.js'), context);
  vm.runInContext(read('album-additional-artbox.js'), context);
  // The harness's own Album Details and dialog stand-ins stay in place of the real ones.
  if (overrides.withLookup) Object.assign(context, stubs);
  return { context, menu, calls };
}

const testimony = () => ({ key: 'neal-morse::testimony', name: 'Testimony', cover_ref: 'D:/Music/Testimony/cover.jpg' });

test('the first artbox offers Add another artbox only when it has art and no second artbox', () => {
  const { context, menu } = load();
  context.state.modalReleases = [testimony()];
  assert.equal(context.showAlbumArtboxContextMenu(10, 20, 0), true);
  assert.match(menu.innerHTML, /data-album-card-action="add-artbox">Add another artbox</);

  context.state.modalReleases = [{ key: 'no-art', name: 'No art' }];
  assert.equal(context.showAlbumArtboxContextMenu(10, 20, 0), false, 'an album without art cannot add an artbox');

  context.state.modalReleases = [{ ...testimony(), additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: 'D:/Music/Testimony/back.jpg' }] }];
  assert.equal(context.showAlbumArtboxContextMenu(10, 20, 0), false, 'at most two artboxes');
  assert.equal(context.showAlbumArtboxContextMenu(10, 20, 1), true);
  assert.match(menu.innerHTML, /data-album-card-action="remove-artbox">Remove artbox</);
});

test('the album page offers Edit MusicBrainz ID on the album cover, also where nothing else is offered, not on a phone', () => {
  const ENTRY = /data-album-card-action="musicbrainz-album-info"/;
  const offered = (album, { slot = 0, allowed = true, phone = false } = {}) => {
    const { context, menu } = load({ context: { isMobileClient: () => phone, usesMobilePageLayout: () => phone,
      buildAlbumMenuMusicBrainzInfoItems: (shown) => (allowed && shown?.key
        ? ['<button data-album-card-action="musicbrainz-album-info"></button>'] : []) } });
    context.state.modalReleases = [album];
    const opened = context.showAlbumArtboxContextMenu(10, 20, slot);
    return [opened, opened && ENTRY.test(menu.innerHTML) && menu.albumContext === album];
  };
  const bare = { key: 'no-art', name: 'No art' };
  assert.deepEqual(offered(testimony()), [true, true], 'beside Add another artbox');
  assert.deepEqual(offered(bare), [true, true], 'alone');
  assert.deepEqual(offered(bare, { allowed: false }), [false, false]);
  assert.deepEqual(offered(bare, { phone: true }), [false, false]);
  assert.deepEqual(offered(testimony(), { slot: 1 }), [true, false]);
});

test('a new second artbox shows a plain + Add art box and disappears when Album Details closes', () => {
  const { context, calls } = load();
  context.state.modalReleases = [testimony()];
  context.beginAlbumAdditionalArtbox();
  assert.equal(calls.renders, 1);
  const html = context.buildAlbumAdditionalArtboxHtml(testimony());
  assert.match(html, /album-artbox--add/);
  assert.match(html, /class="album-artbox__add" data-open-additional-artbox="1"><span class="album-artbox__add-plus" aria-hidden="true">\+<\/span><span>Add art<\/span>/);
  context.openAlbumAdditionalArtboxLookup();
  assert.deepEqual(JSON.parse(JSON.stringify(calls.lookups)), [['neal-morse::testimony', { artboxSlot: 1 }]], 'the same Cover Look Up opens for slot 1');

  context.clearPendingAlbumAdditionalArtbox();
  assert.equal(context.buildAlbumAdditionalArtboxHtml(testimony()), '', 'an empty artbox never outlives Album Details');
});

test('a saved second artbox renders its own art and keeps the main cover separate', () => {
  const { context } = load();
  const album = { ...testimony(), additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: 'D:/Music/Testimony/back.jpg' }] };
  const html = context.buildAlbumAdditionalArtboxHtml(album);
  assert.match(html, /data-artbox-slot="1"/);
  assert.match(html, /src="\/cover\/D:\/Music\/Testimony\/back\.jpg"/);
  assert.doesNotMatch(html, /cover\.jpg/);
});

test('Cover Look Up for the second artbox blocks the first artbox art', () => {
  const { context } = load();
  context.state.coverLookup.modal = { artboxSlot: 1, album: { ...testimony(), remote_cover_url: 'https://img.example/front.jpg' } };
  assert.equal(context.isCoverLookupItemInFirstArtbox({ candidate_cover_ref: 'D:/Music/Testimony/cover.jpg' }, 'local'), true);
  assert.equal(context.isCoverLookupItemInFirstArtbox({ candidate_cover_ref: 'D:/Music/Testimony/back.jpg' }, 'local'), false);
  assert.equal(context.isCoverLookupItemInFirstArtbox({ url: 'https://img.example/front.jpg' }, 'remote'), true);
  // Owner 2026-12-11: its linked remote cover card is the second artbox's own, as the album cover's is in its lookup.
  assert.equal(context.isCoverLookupItemInFirstArtbox({}, 'saved-remote'), false);
});

// Opens Cover Look Up for the second artbox the way openCoverLookupModal does: its store seeds the saved covers.
function openSecondArtboxLookup(context, album, possibleMatches = []) {
  context.state.modalReleases = [album];
  context.state.coverLookup.modal = {
    artboxSlot: 1, album, possibleMatches, candidateGeneration: 'g1',
    selectedRemoteId: '', pendingLocalRef: '', pendingPastedImageId: '', localCovers: [], otherArt: [],
  };
  context.coverLookupArtboxStore().seed(album);
}

const remoteEntry = (id) => ({ key: `remote:${id}`, reference: { kind: 'remote', candidate_id: id, candidate_generation: 'g1' } });
const localEntry = (ref) => ({ key: `local:${ref}`, reference: { kind: 'local', candidate_cover_ref: ref } });

test('saving the second artbox posts slot 1 and updates Album Details', async () => {
  const saved = [{ slot: 1, position: 1, source_kind: 'remote', remote_cover_url: 'https://img.example/back.jpg' }];
  const { context, calls } = load({ savedArtworks: saved, withLookup: true });
  const album = testimony();
  openSecondArtboxLookup(context, album, [
    { id: 'c1', url: 'https://img.example/front.jpg' }, { id: 'c2', url: 'https://img.example/back.jpg' },
  ]);
  context.applyCoverLookupSelectionIntent(remoteEntry('c2'));
  await context.coverLookupArtboxStore().save();
  assert.equal(calls.fetches[0].url, '/utilities/cover-lookup/additional-artwork');
  assert.deepEqual(calls.fetches[0].body, {
    album: testimony(), slot: 1, covers: [{ source_kind: 'remote', remote_url: 'https://img.example/back.jpg' }],
  });
  assert.deepEqual(JSON.parse(JSON.stringify(album.additional_artworks)), saved);
  assert.equal(calls.closed, 1);
  assert.equal(calls.renders, 1);
});

// Owner 2026-12-11: "Yes, up to 3 covers". The second artbox saves its numbered stack in order, as the album cover.
test('saving the second artbox posts its numbered covers in order', async () => {
  const { context, calls } = load({ withLookup: true });
  const album = { ...testimony(), additional_artworks: [{ slot: 1, position: 1, source_kind: 'local', cover_ref: 'ref-back' }] };
  openSecondArtboxLookup(context, album, [{ id: 'c2', url: 'https://img.example/booklet.jpg' }]);
  assert.equal(context.applyCoverLookupSelectionIntent(localEntry('ref-inlay'), { held: true }), true);
  context.applyCoverLookupSelectionIntent(remoteEntry('c2'));
  context.applyCoverLookupSelectionIntent(localEntry('ref-back'));
  assert.equal(context.applyCoverLookupSelectionIntent(localEntry('ref-cd')), false, 'a fourth cover waits for the limit');
  await context.coverLookupArtboxStore().save();
  assert.deepEqual(calls.fetches.map((call) => call.body.covers), [[
    { source_kind: 'local', source_cover_ref: 'ref-inlay' },
    { source_kind: 'remote', remote_url: 'https://img.example/booklet.jpg' },
    { source_kind: 'local', source_cover_ref: 'ref-back' },
  ]]);
});

test('saving the second artbox updates the hydrated Album Details cache used on reopen', () => {
  let cachedAlbum = testimony();
  const second = {
    slot: 1,
    source_kind: 'local',
    cover_ref: 'N:\\Music\\Dragonland\\Holy War\\cover-existing-1.jpg',
  };
  const { context } = load({
    context: {
      cacheHydratedTrackModalAlbum(_key, album) {
        cachedAlbum = album;
      },
    },
  });
  context.state.modalReleases = [{ ...testimony(), album_id: 742056 }];

  context.applyAlbumAdditionalArtworks(testimony().key, [second]);
  context.state.modalReleases = [cachedAlbum];

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.getAlbumAdditionalArtwork(cachedAlbum))),
    second,
  );
});

test('Album Details link row shows only known Discogs and MusicBrainz release pages', () => {
  const context = vm.createContext({ URL, escapeHtml: (value) => String(value ?? '').replaceAll('"', '&quot;'),
    ButtonComponent: require(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'button-component.js')) });
  vm.runInContext(read('album-details-components.js'), context);
  const html = context.buildAlbumServiceLinksHtml([
    { provider: 'discogs', url: 'https://www.discogs.com/release/663181' },
    { provider: 'musicbrainz', url: 'https://musicbrainz.org/release/11111111-2222-4333-8444-555555555555' },
    { provider: 'discogs', url: 'https://evil.example/release/1' },
    { provider: 'musicbrainz', url: 'http://musicbrainz.org/release/11111111-2222-4333-8444-555555555555' },
    { provider: 'spotify', url: 'https://open.spotify.com/album/x' },
  ]);
  // Each is the shared external service link, so the one dark-theme rule for the Discogs record covers it.
  assert.equal((html.match(/<a class="ui-external-link /g) || []).length, 2);
  assert.match(html, /<a class="ui-external-link ui-external-link--discogs" href="https:\/\/www\.discogs\.com\/release\/663181" target="_blank" rel="noopener noreferrer"[^>]*><span class="ui-external-link__icon" aria-hidden="true"><\/span><span class="ui-external-link__text">Discogs</);
  assert.match(html, /ui-external-link--musicbrainz"[^>]*>.*<span class="ui-external-link__text">MusicBrainz</);
  assert.doesNotMatch(html, /<img|album-details-service-link[_"]/, 'no page-local copy of the link or its icon');
  assert.equal(context.buildAlbumServiceLinksHtml([]), '', 'no known release page, no link row');
});

test('any other site has one badge that goes by the name of the site, and only a plain https page gets it', () => {
  const context = vm.createContext({ URL, ButtonComponent: require(path.join(runtimeRoot, '..', 'button-component.js')),
    escapeHtml: value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;') });
  vm.runInContext(read('album-details-components.js'), context);
  const web = (url, name) => context.buildAlbumServiceLinkHtml({ provider: 'web', url, name });

  for (const [url, name, shown] of [
    ['https://www.metal-archives.com/albums/1', 'Metal Archives', 'Metal Archives'],
    ['https://amberline.bandcamp.com/album/x', 'Bandcamp', 'Bandcamp'],
    ['https://www.tapes.example/x', '', 'tapes.example'],
    ['https://tapes.example/x', '<b>"', '&lt;b>&quot;'],
  ]) {
    const html = web(url, name);
    assert.ok(html.includes(`<span class="album-details-service-link__label">${shown}</span>`), html);
    assert.ok(html.includes(`title="${shown}"`));
    assert.match(html, /target="_blank" rel="noopener noreferrer"/);
    assert.match(html, /<svg class="ui-icon album-details-service-link__icon"/);
  }
  const known = context.buildAlbumServiceLinkHtml({ provider: 'web', url: 'https://metal-archives.com/a', name: 'Metal Archives',
    icon: '/static/images/icons/metalarchives-favicon-16.png' });
  assert.match(known, /<img class="album-details-service-link__icon" src="\/static\/images\/icons\/metalarchives-favicon-16\.png" alt=""/);
  assert.match(known, /__label">Metal Archives</);
  for (const icon of ['https://tapes.example/favicon.ico', '/static/images/icons/../x.png', '" onerror="x']) {
    assert.doesNotMatch(context.buildAlbumServiceLinkHtml({ provider: 'web', url: 'https://tapes.example/a', icon }), /<img/);
  }
  for (const url of ['http://tapes.example/x', 'javascript:alert(1)', 'https://user:pass@tapes.example/x', '', null]) {
    assert.equal(web(url, 'Tapes'), '', String(url));
  }
});

test('AlbumTrackTable renders a sub-section as a shaded row where its tracks start', () => {
  const context = vm.createContext({ escapeHtml: (value) => String(value ?? ''), ButtonComponent: require(path.join(runtimeRoot, '..', 'button-component.js')) });
  vm.runInContext(read('compact-data-table.js'), context);
  vm.runInContext(read('player-track-source.js'), context);
  vm.runInContext(read('album-track-table.js'), context);
  const html = context.buildAlbumTrackTableHtml({
    groups: [{ discNumber: 1, tracks: [
      { path: 'a', title: 'At the Fathomless Depths', trackNumber: 1, section: "Storm of the Light's Bane" },
      { path: 'b', title: "Night's Blood", trackNumber: 2, section: "Storm of the Light's Bane" },
      { path: 'c', title: 'Where Dead Angels Lie (Demo)', trackNumber: 3, section: 'Where Dead Angels Lie' },
    ] }],
    totalLength: '1h 5m',
  });
  assert.equal((html.match(/class="compact-data-table"/g) || []).length, 1, 'sections stay inside one table');
  const first = html.indexOf("Storm of the Light's Bane");
  const second = html.indexOf('>Where Dead Angels Lie<');
  assert.ok(first < html.indexOf('At the Fathomless Depths') && html.indexOf("Night's Blood") < second && second < html.indexOf('Where Dead Angels Lie (Demo)'));
  assert.match(html, /compact-data-table-row--full-span album-track-table__section-row"[^>]*aria-label="Where Dead Angels Lie"/);
  assert.equal((html.match(/album-track-table__section-row"/g) || []).length, 2, 'one heading per sub-section, not per track');
  assert.equal((html.match(/class="album-track-table__total"/g) || []).length, 1, 'one Total Length for the album');
});

test('UI-14: a saved second artbox opens full size with Cover Look Up and quick search on hover', () => {
  const { context } = load();
  const album = { ...testimony(), additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: 'D:/Music/Testimony/back.jpg' }] };
  const html = context.buildAlbumAdditionalArtboxHtml(album);
  assert.match(html, /class="track-modal-cover-button" type="button" data-open-lightbox="1" data-cover-src="\/cover\/D:\/Music\/Testimony\/back\.jpg"/);
  assert.match(html, /album-artbox__overlay">[\s\S]*data-open-additional-artbox="1"[\s\S]*data-additional-artbox-quick-search="1"/);
});

test('UI-14: the album cover lookup dims the art in the second artbox', () => {
  const { context } = load();
  context.state.coverLookup.modal = { artboxSlot: 0, album: { ...testimony(), additional_artworks: [{ slot: 1, cover_ref: 'D:/Music/Testimony/back.jpg', remote_url: 'https://img.example/back.jpg' }] } };
  assert.equal(context.isCoverLookupItemInSecondArtbox({ candidate_cover_ref: 'D:/Music/Testimony/back.jpg' }, 'local'), true);
  assert.equal(context.isCoverLookupItemInSecondArtbox({ candidate_cover_ref: 'D:/Music/Testimony/cover.jpg' }, 'local'), false);
  assert.equal(context.isCoverLookupItemInSecondArtbox({ url: 'https://img.example/back.jpg' }, 'remote'), true);
  assert.equal(context.isCoverLookupItemInFirstArtbox({ candidate_cover_ref: 'D:/Music/Testimony/back.jpg' }, 'local'), false, 'its own lookup can choose it');
});

// Owner report 2026-12-09 (Dragonland - Holy War on Sandbox1): the album payload lists the saved covers without their
// files, so before /selected-covers names them the shared saved pick looked like the second artbox's alone.
test('UI-14: the album cover lookup keeps a shared saved pick once the saved selection names it', () => {
  const { context } = load();
  const shared = 'D:/Music/Holy War/cover-existing-1.jpg';
  const album = {
    ...testimony(), cover_ref: 'D:/Music/Holy War/cover.jpg', selected_covers_loaded: true,
    selected_covers: [{ selection_id: 's1', kind: 'local', image_url: '/cover?selection_id=s1' }, { selection_id: 's2', kind: 'local', image_url: '/cover?selection_id=s2' }],
    additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: shared }],
  };
  context.state.coverLookup.modal = { artboxSlot: 0, album, savedCoverCardsPending: true };
  assert.equal(context.isCoverLookupItemInSecondArtbox({ candidate_cover_ref: shared }, 'local'), false, 'not judged before it is known');
  album.selected_covers = [
    { selection_id: 's1', kind: 'local', candidate_cover_ref: 'D:/Music/Holy War/cover.jpg' },
    { selection_id: 's2', kind: 'local', candidate_cover_ref: shared },
  ];
  context.state.coverLookup.modal.savedCoverCardsPending = false;
  assert.equal(context.isCoverLookupItemInSecondArtbox({ candidate_cover_ref: shared }, 'local'), false, 'a saved pick keeps its number');
  album.selected_covers = album.selected_covers.slice(0, 1);
  assert.equal(context.isCoverLookupItemInSecondArtbox({ candidate_cover_ref: shared }, 'local'), true, 'a picture only the second artbox saved is dimmed');
});

test('UI-14: a Cover Look Up opened with another copy of the album still sees the saved second artbox', () => {
  const { context } = load();
  context.state.modalReleases = [{ ...testimony(), additional_artworks: [{ slot: 1, source_kind: 'local', cover_ref: 'D:/Music/Testimony/back.jpg' }] }];
  // A gallery card or notification copy of the album carries no additional_artworks of its own.
  context.state.coverLookup.modal = { artboxSlot: 0, album: testimony() };
  assert.equal(context.isCoverLookupItemInSecondArtbox({ candidate_cover_ref: 'D:/Music/Testimony/back.jpg' }, 'local'), true);
});

test('UI-14: Holy War second artbox survives an empty gallery copy and virtual-key rebound', () => {
  const { context } = load();
  const second = {
    slot: 1,
    source_kind: 'local',
    cover_ref: 'D:/Music/Dragonland/Holy War/back.jpg',
  };
  context.state.modalReleases = [
    {
      key: 'album:42',
      album_id: 42,
      name: 'Holy War gallery copy',
      additional_artworks: [],
    },
    {
      key: 'dragonland::holy-war::2002',
      album_id: 42,
      name: 'Holy War',
      cover_ref: 'D:/Music/Dragonland/Holy War/cover.jpg',
      additional_artworks: [second],
    },
  ];
  const lookupCopy = {
    key: 'album:42',
    album_ref: 'album:42',
    album_id: 42,
    name: 'Holy War',
    cover_ref: 'D:/Music/Dragonland/Holy War/cover.jpg',
    additional_artworks: [],
  };
  context.state.coverLookup.modal = {
    artboxSlot: 1,
    album: lookupCopy,
    artboxCleared: false,
    selectedRemoteId: '',
    pendingLocalRef: '',
    pendingPastedImageId: '',
  };

  assert.deepEqual(
    JSON.parse(JSON.stringify(context.getAlbumAdditionalArtwork(lookupCopy))),
    second,
  );
  assert.equal(
    context.isCoverLookupItemInFirstArtbox({ candidate_cover_ref: lookupCopy.cover_ref }, 'local'),
    true,
    'the first artbox remains independent',
  );
});

test('UI-14: stable album ID wins when an earlier release shares a runtime alias', () => {
  const { context } = load();
  const wrong = { slot: 1, cover_ref: 'D:/Music/Other/back.jpg' };
  const holyWar = { slot: 1, cover_ref: 'D:/Music/Dragonland/Holy War/back.jpg' };
  context.state.modalReleases = [
    {
      key: 'shared-release-alias',
      album_id: 7,
      additional_artworks: [wrong],
    },
    {
      key: 'dragonland::holy-war::2002',
      album_ref: 'shared-release-alias',
      album_id: 42,
      additional_artworks: [holyWar],
    },
  ];

  const resolved = context.getAlbumAdditionalArtwork({
    key: 'shared-release-alias',
    album_id: 42,
    additional_artworks: [],
  });

  assert.deepEqual(JSON.parse(JSON.stringify(resolved)), holyWar);
});

// Owner 2026-12-11: the second artbox shows its saved linked remote cover as the album cover's lookup shows its own,
// the selected REMOTE card; nothing else starts selected.
test('UI-14: the second artbox lookup selects its saved remote art as its linked remote cover', () => {
  const { context } = load({ withLookup: true });
  const album = { ...testimony(), additional_artworks: [{ slot: 1, position: 1, source_kind: 'remote', remote_cover_url: 'https://img.example/back.jpg' }] };
  openSecondArtboxLookup(context, album, [{ id: 'r1', url: 'https://img.example/back.jpg' }]);
  const modal = context.state.coverLookup.modal;
  assert.equal(modal.remoteCover.url, 'https://img.example/back.jpg');
  assert.equal(context.isCoverLookupSavedRemoteCover({ id: 'r1', url: 'https://img.example/back.jpg' }), true);
  assert.equal(context.isCoverLookupSavedRemoteCover({ id: 'r2', url: 'https://img.example/other.jpg' }), false);
  assert.equal(modal.activeLocalSelectionRef, '');
  assert.equal(modal.savedCoverStackSize, 1);
});

// Owner 2026-12-11: "It should not disappear after save, just be empty like in default state". An emptied second
// artbox stays as the empty + Add art box a new one shows, until Album Details closes.
const expectEmptySecondArtbox = (context, album, message) => {
  const html = context.buildAlbumAdditionalArtboxHtml(album);
  assert.match(html, /data-artbox-slot="1"/, message);
  assert.match(html, /album-artbox--add/, message);
  assert.match(html, /class="album-artbox__add" data-open-additional-artbox="1">/, message);
  assert.equal(html, (() => {
    const fresh = load().context;
    fresh.state.modalReleases = [testimony()];
    fresh.beginAlbumAdditionalArtbox();
    return fresh.buildAlbumAdditionalArtboxHtml(testimony());
  })(), 'exactly the box Add another artbox shows');
};

test('UI-14: saving the second artbox with nothing selected empties it and leaves the empty box', async () => {
  const album = { ...testimony(), additional_artworks: [{ slot: 1, position: 1, source_kind: 'local', cover_ref: 'D:/Music/Testimony/back.jpg' }] };
  let answer;
  const answered = new Promise((resolve) => { answer = resolve; });
  const { context, calls } = load({ withLookup: true, context: { fetch: async (url, options) => {
    calls.fetches.push({ url, body: JSON.parse(options.body) });
    return answered;
  } } });
  openSecondArtboxLookup(context, album);
  // Clicking its ticked cover is the "no cover" choice, as in the album cover.
  context.selectLocalCoverFromLookup('D:/Music/Testimony/back.jpg');
  await context.coverLookupArtboxStore().save();
  assert.deepEqual(calls.fetches.map((call) => call.url), ['/utilities/cover-lookup/additional-artwork/remove']);
  assert.equal(calls.closed, 1);
  expectEmptySecondArtbox(context, album, 'at once, before the server answers');
  answer({ ok: true, json: async () => ({ ok: true, additional_artworks: [] }) });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expectEmptySecondArtbox(context, album, 'once the server has emptied it');
  context.clearPendingAlbumAdditionalArtbox();
  assert.equal(context.buildAlbumAdditionalArtboxHtml(album), '', 'reopened, it is an album without a second artbox');
});

// Owner 2026-12-11: "second artbox cannot deselect all covers and save, like first can". Unticking every numbered
// cover is the album cover's "no cover" too: Save empties the artbox.
test('saving the second artbox with every numbered cover unticked empties it, as the album cover does', async () => {
  const saved = ['ref-back', 'ref-inlay', 'ref-cd'];
  const album = {
    ...testimony(),
    additional_artworks: saved.map((ref, index) => ({ slot: 1, position: index + 1, source_kind: 'local', cover_ref: ref })),
  };
  const { context, calls } = load({ savedArtworks: [], withLookup: true });
  openSecondArtboxLookup(context, album);
  assert.equal(context.state.coverLookup.modal.orderedCoverSelections.length, 3);
  for (const ref of saved) context.applyCoverLookupSelectionIntent(localEntry(ref));
  assert.equal(context.state.coverLookup.modal.orderedCoverSelections.length, 0, 'no cover is selected');
  await context.coverLookupArtboxStore().save();
  assert.deepEqual(calls.fetches.map((call) => call.url), ['/utilities/cover-lookup/additional-artwork/remove']);
  assert.equal(calls.closed, 1);
  assert.equal(context.getAlbumAdditionalArtwork(album), null, 'the artbox holds no cover');
  await new Promise((resolve) => setTimeout(resolve, 0));
  expectEmptySecondArtbox(context, album, 'Album Details still shows the emptied second artbox');
});

test('request capture: saving then removing the second artbox posts once each, whatever the possible matches', async () => {
  const id = 'js:runtime/album-additional-artbox.js#postAlbumAdditionalArtwork';
  const album = () => ({ key: 'synthetic-artist::synthetic-album', name: 'Synthetic Album', cover_ref: 'cover-ref-front' });
  await measureInteractionContract(id, {
    setup(possibleMatches) {
      const capture = createRequestCapture(url => jsonResponse({
        ok: true,
        additional_artworks: url.endsWith('/remove') ? [] : [{ slot: 1, source_kind: 'remote', remote_cover_url: 'https://img.example/back.jpg' }],
      }));
      const { context } = load({ context: { fetch: capture.fetch }, withLookup: true });
      const matches = Array.from({ length: possibleMatches }, (_, index) => ({ id: `c${index}`, url: `https://img.example/${index}.jpg` }));
      return { capture, context, matches };
    },
    async act({ capture, context, matches }) {
      const before = capture.requests.length;
      const current = album();
      context.state.modalReleases = [current];
      const selected = matches[matches.length - 1];
      openSecondArtboxLookup(context, current, matches);
      context.applyCoverLookupSelectionIntent(remoteEntry(selected.id));
      await context.coverLookupArtboxStore().save();
      assert.equal(context.getAlbumAdditionalArtwork(current)?.slot, 1, 'the saved second artbox shows');
      await context.removeAlbumAdditionalArtbox();
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(context.getAlbumAdditionalArtwork(current), null, 'the removed second artbox is gone');
      const requests = capture.requests.slice(before).map(({ url, options }) => ({ url, method: options.method }));
      assert.deepEqual(requests, [
        { url: '/utilities/cover-lookup/additional-artwork', method: 'POST' },
        { url: '/utilities/cover-lookup/additional-artwork/remove', method: 'POST' },
      ]);
      return { requests };
    },
  });
});

test('Remove artbox empties the second artbox at once and puts it back if the server refuses', async () => {
  // Owner (11-09): clicking Remove artbox was too slow; it must act immediately.
  let answer;
  const pending = new Promise((resolve) => { answer = resolve; });
  const { context, calls } = load({ context: { fetch: async () => pending } });
  const back = { slot: 1, source_kind: 'local', cover_ref: 'D:/Music/Testimony/back.jpg' };
  context.state.modalReleases = [{ ...testimony(), additional_artworks: [back] }];
  const renders = calls.renders;

  await context.removeAlbumAdditionalArtbox();
  assert.equal(context.state.modalReleases[0].additional_artworks.length, 0, 'gone before the server answers');
  assert.equal(context.buildAlbumAdditionalArtboxHtml(context.state.modalReleases[0]), '', 'Remove artbox takes the box away');
  assert.ok(calls.renders > renders);

  answer({ ok: false, json: async () => ({ ok: false, error: 'Locked by another save.' }) });
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.deepEqual(JSON.parse(JSON.stringify(context.state.modalReleases[0].additional_artworks)), [back]);
  assert.deepEqual(calls.toasts, ['Locked by another save.']);
});
