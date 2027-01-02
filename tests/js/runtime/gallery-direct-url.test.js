const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
function load(view, search = '') {
  const context = { state: { view, gallery: {} }, URL, window: { location: { href: `https://localhost/${search}` } } };
  vm.createContext(context);
  for (const file of ['gallery-album-types.js', 'gallery-main-state.js', 'gallery-main-interactions.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime', file), 'utf8'), context);
  }
  return context;
}
function directView() {
  const group = artist => ({ artist, albums: [{ key: artist }] });
  return { selected_artist: 'Neal Morse', related_filter_artists: ['Cosmic Cathedral'], primary_filter_active: false,
    related_artists: ['Cosmic Cathedral', 'The Neal Morse Band'], primary_artist_groups: [],
    family_artist_groups: [group('Cosmic Cathedral')], artist_groups: [group('Cosmic Cathedral')],
    related_filter_base_primary_groups: [group('Neal Morse')],
    related_filter_base_family_groups: [group('Cosmic Cathedral'), group('The Neal Morse Band')] };
}
test('direct filtered view initializes selected identities and can restore every family album', () => {
  const c = load(directView());
  const state = c.ensureGalleryMainState();
  assert.deepEqual(Array.from(state.familyArtists), ['Cosmic Cathedral']);
  assert.equal(state.familySelectionExplicit, true);
  const availableArtists = Array.from(c.getGalleryFamilyPanelGroups(), g => g.artist);
  for (const artist of ['The Neal Morse Band', 'Neal Morse']) {
    c.state.gallery.mainState = c.reduceGalleryMainState(c.state.gallery.mainState, { type: 'toggle-family-artist', artist, availableArtists });
  }
  assert.equal(c.getFilteredGalleryMainModel().totals.albumCount, 3);
});
test('browser navigation restores related and primary filters, including primary only', () => {
  const c = load(directView(), '?artist=Neal+Morse&related_artist=Cosmic+Cathedral&primary_filter=1');
  c.syncGalleryMainStateFromLocation();
  assert.deepEqual(Array.from(c.state.gallery.mainState.familyArtists), ['Neal Morse', 'Cosmic Cathedral']);
  c.window.location.href = 'https://localhost/?artist=Neal+Morse&primary_filter=1';
  c.syncGalleryMainStateFromLocation();
  assert.deepEqual(Array.from(c.state.gallery.mainState.familyArtists), ['Neal Morse']);
});
test('navigation to another primary artist initializes that view selection', () => {
  const c = load(directView());
  c.ensureGalleryMainState();
  const next = { selected_artist: 'Devin Townsend', related_filter_artists: ['Casualties of Cool'] };
  c.syncGalleryMainStateFromView(c.state.view, next);
  assert.deepEqual(Array.from(c.state.gallery.mainState.familyArtists), ['Casualties of Cool']);
});
test('the server-chosen Sources open the gallery, and an address naming none keeps the saved selection', () => {
  const saved = { main_library: true, new_arrivals: false, hoard: false };
  const c = load({ visible_library_categories: ['main_library'] }, 'albums?q=Roots');
  c.window.AlbumHavenDevicePreferences = { read: (field, fallback) => (field === 'gallerySources' ? saved : fallback) };
  const plain = value => JSON.parse(JSON.stringify(value));
  assert.deepEqual(plain(c.ensureGalleryMainState().sources), saved);
  c.syncGalleryMainStateFromLocation();
  assert.deepEqual(plain(c.state.gallery.mainState.sources), saved);
  c.window.location.href = 'https://localhost/albums?q=Roots&category=main_library&category=hoard';
  c.syncGalleryMainStateFromLocation();
  assert.deepEqual(plain(c.state.gallery.mainState.sources), { main_library: true, new_arrivals: false, hoard: true });
});
// Owner (2026-12-15): a page opened from the app's copy showed New Arrivals alone, the Sources of when it was
// kept, after the account had saved all three. Once the saved preferences are read again, they apply, unless the
// address names its own sources.
test('the account\'s saved Sources replace a kept page\'s, unless the address names sources', () => {
  let saved = { main_library: false, new_arrivals: true, hoard: false };
  const c = load({ visible_library_categories: ['new_arrivals'] }, '');
  c.window.AlbumHavenDevicePreferences = { read: (field, fallback) => (field === 'gallerySources' ? saved : fallback) };
  const plain = value => JSON.parse(JSON.stringify(value));
  assert.deepEqual(plain(c.ensureGalleryMainState().sources), saved);
  saved = { main_library: true, new_arrivals: true, hoard: true };
  assert.equal(c.applySavedGallerySources(), true);
  assert.deepEqual(plain(c.state.gallery.mainState.sources), saved);
  assert.equal(c.applySavedGallerySources(), false, 'nothing changes the second time');
  c.window.location.href = 'https://localhost/albums?category=new_arrivals';
  saved = { main_library: true, new_arrivals: false, hoard: false };
  assert.equal(c.applySavedGallerySources(), false);
  assert.deepEqual(plain(c.state.gallery.mainState.sources), { main_library: true, new_arrivals: true, hoard: true });
});
