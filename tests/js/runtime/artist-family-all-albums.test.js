const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// The Artist Family panel's "All albums" switch: one saved choice for every artist. The data request carries it, the
// page's address never does, and the panel's switch row holds it beside "Combine similar artists".
const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (name) => fs.readFileSync(path.join(repoRoot, name), 'utf8');

function load() {
  const stored = new Map();
  const context = {
    console, URL, URLSearchParams, state: { view: {}, gallery: {} },
    getLocalStorageItem: (key, fallback = '') => (stored.has(key) ? stored.get(key) : fallback),
    setLocalStorageItem: (key, value) => { stored.set(key, String(value)); return true; },
  };
  context.window = { ...context, location: { origin: 'http://localhost:5000' } };
  vm.createContext(context);
  for (const file of ['view-state-helpers.js', 'browser-navigation-helpers.js', 'view-value-helpers.js',
    'gallery-display-preference-helpers.js']) {
    const name = `music_app/static/js/runtime/${file}`;
    vm.runInContext(read(name), context, { filename: name });
  }
  return { context, stored };
}

const params = (url) => new URL(url, 'http://localhost').searchParams;

test('the choice is off until it is made, and is saved as one value', () => {
  const { context, stored } = load();
  assert.equal(context.getFamilyAllAlbumsPreference(), false);
  context.setFamilyAllAlbumsPreference(true);
  assert.equal(context.getFamilyAllAlbumsPreference(), true);
  assert.deepEqual([...stored], [['albumhaven.familyAllAlbums.v1', 'true']]);
  context.setFamilyAllAlbumsPreference(false);
  assert.equal(context.getFamilyAllAlbumsPreference(), false);
});

test('an artist\'s data request carries the choice; the page\'s address and other views never do', () => {
  const { context } = load();
  const artist = { surface: { active: 'albums' }, selected_artist: 'Velnar' };
  assert.equal(params(context.buildApiUrl(artist)).has('family_albums'), false);
  context.setFamilyAllAlbumsPreference(true);
  assert.equal(params(context.buildApiUrl(artist)).get('family_albums'), 'all');
  assert.equal(params(context.buildUrl(artist)).has('family_albums'), false);
  assert.equal(params(context.buildApiUrl({ surface: { active: 'albums' } })).has('family_albums'), false);
  assert.equal(params(context.buildApiUrl({ surface: { active: 'albums' }, query: 'vel' })).has('family_albums'), false);
});

test('the panel\'s switch row holds both switches, in the page and in the builder', () => {
  const page = read('music_app/templates/index.html');
  const row = page.slice(page.indexOf('artist-family-panel__combine-row'), page.indexOf('data-gallery-family-panel-body'));
  const combine = row.indexOf('data-toggle-combine-similar-artists="1"');
  const all = row.indexOf('data-toggle-family-all-albums="1"');
  assert.ok(combine >= 0 && combine < all);
  assert.equal(row.match(/class="gallery-switch"/g).length, 2);
  assert.match(row, /<span>All albums<\/span>/);
  const css = read('music_app/static/css/gallery-main.css');
  assert.match(css, /\.artist-family-panel__combine-row \{[^}]*display: flex; justify-content: space-between;/);
  // The shared switch's own sizes: a knob of another size ends off centre when it is on.
  assert.doesNotMatch(css, /\.artist-family-panel[^{]*\.gallery-switch__(track|knob)/);
});

test('pressing the switch saves the choice and reads the view again, once', () => {
  const source = read('music_app/static/js/runtime/bootstrap-gallery-event-handlers.js');
  const start = source.indexOf(`event.target.closest('[data-toggle-family-all-albums="1"]')`);
  const handler = source.slice(start, source.indexOf('return;', start));
  assert.match(handler, /setFamilyAllAlbumsPreference\(!getFamilyAllAlbumsPreference\(\)\);/);
  assert.equal(handler.match(/refreshCurrentViewAfterBackgroundCompletion\(/g).length, 1);
  assert.doesNotMatch(handler, /fetch\(|fetchJson\(|forEach\(/);
});
