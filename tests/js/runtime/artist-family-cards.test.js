const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const ButtonComponent = require(path.join(repoRoot, 'music_app/static/js/button-component.js'));

function loadContext(view = {}) {
  const context = { console, ButtonComponent, state: { view } };
  context.window = context;
  vm.createContext(context);
  for (const file of ['markup-format-helpers.js', 'alert-components.js', 'compact-data-table.js', 'utility-list-builders.js',
    'gallery-main-components.js', 'artist-family-cards.js']) {
    const name = `music_app/static/js/runtime/${file}`;
    vm.runInContext(fs.readFileSync(path.join(repoRoot, name), 'utf8'), context, { filename: name });
  }
  return context;
}

const plain = (value) => JSON.parse(JSON.stringify(value));
const CARD = { key: 'k1', section: 'member', name: 'Ada Birk', latin_name: null, disambiguation: null,
  reasons: ['Original member, 1980–1989'], missing: [], former: true, source: 'musicbrainz',
  musicbrainz_url: 'https://musicbrainz.org/artist/00000000-0000-4000-8000-000000000002', discogs_url: null,
  in_library: true, artists: ['Ada Birk'] };
const family = (cards, facts = {}) => ({
  selected_artist: 'Velnar', artist_family: { artist: 'Velnar', cards, pending: false, cut: false, ...facts } });

test('a row\'s one line says who connects the artist and how', () => {
  const context = loadContext(family([{ ...CARD, artists: ['Ada Birk', 'ADA B.'] }]));
  assert.deepEqual(plain(context.galleryFamilyPillConfig('Ada Birk')), { detail: ['Original member, 1980–1989'] });
  assert.deepEqual(plain(context.galleryFamilyPillConfig('ADA B.')), { detail: ['The same artist as Ada Birk'] });
  assert.deepEqual(plain(context.galleryFamilyPillConfig('Somebody Else')), {});
});

test('no row and no tooltip holds evidence, a source or a second reason', () => {
  const cards = [
    { ...CARD, missing: ['start date unknown', 'end date unknown'], reasons: ['Bo Falk: former member, 1990–1995', 'Two'] },
    { ...CARD, key: 'k2', name: 'Cai Dahl', source: 'discogs', missing: ['Discogs gives no years'], reasons: ['Member'],
      discogs_url: 'https://www.discogs.com/artist/83', in_library: false, artists: [] }];
  const context = loadContext(family(cards));
  assert.deepEqual(plain(context.galleryFamilyPillConfig('Ada Birk')), { detail: ['Bo Falk: former member, 1990–1995 · Two'] });
  const html = context.buildGalleryFamilyOtherCardsHtml();
  assert.doesNotMatch(html, /Incomplete evidence|Source:|unknown|no years|<div[^>]*title=/);
  assert.match(html, /ui-filter-pill--clipped[^>]*>.*?<span class="ui-filter-pill__label[^"]*" data-hover-label>Cai Dahl<\/span><span class="ui-filter-pill__detail" data-hover-label>Member</);
  assert.match(html, /href="https:\/\/www\.discogs\.com\/artist\/83"/, 'a link known from Discogs alone keeps its icon');
  assert.equal((html.match(/ui-filter-pill__detail/g) || []).length, 1);
});

test('a band that shows fewer albums than it has says how many, on the same line', () => {
  const band = { ...CARD, section: 'band', name: 'Velnar', artists: ['Velnar'], reasons: ['Bo Falk: member', 'Two'],
    albums_on: 8, albums_total: 12 };
  const view = { selected_artist: 'Ada Birk', artist_family: { artist: 'Ada Birk', cards: [band] } };
  assert.deepEqual(plain(loadContext(view).galleryFamilyPillConfig('Velnar')), { detail: ['Bo Falk: member · Two · On 8 of 12 albums'] });
});

test('artists that are not in the library are listed, marked, linked and not selectable', () => {
  const context = loadContext(family([CARD,
    { ...CARD, key: 'k2', name: 'Бо <Фальк>', latin_name: 'Bo Falk', in_library: false, artists: [] },
    { ...CARD, key: 'k3', name: 'Tidewater', artists: [] },
    { ...CARD, key: 'k4', name: 'Cai Dahl', source: 'discogs', musicbrainz_url: null,
      discogs_url: 'https://www.discogs.com/artist/83', in_library: false, artists: [] }]));
  const html = context.buildGalleryFamilyOtherCardsHtml();
  assert.doesNotMatch(html, /Ada Birk/, 'a card with a pill is not listed twice');
  assert.doesNotMatch(html, /data-gallery-family-artist|aria-pressed|<Фальк>/);
  const quiet = html.indexOf('In your library, no albums in this view');
  const remote = html.indexOf('Not in your library');
  assert.ok(quiet >= 0 && quiet < html.indexOf('Tidewater') && html.indexOf('Tidewater') < remote);
  assert.ok(remote < html.indexOf('data-gallery-family-other="k2"'));
  assert.match(html, /Бо &lt;Фальк&gt; \(Bo Falk\)/);
  assert.match(html, /href="https:\/\/www\.discogs\.com\/artist\/83"/);
  assert.doesNotMatch(html, /Source:/);
});

test('a member without an artist of their own links to the albums they are on, and nobody else does', () => {
  const context = loadContext(family([
    { ...CARD, key: 'k2', name: 'Bo "Falk"', in_library: false, artists: [], albums_page: true },
    { ...CARD, key: 'k3', name: 'Cai Dahl', in_library: false, artists: [], albums_page: false }]));
  const html = context.buildGalleryFamilyOtherCardsHtml();
  const links = html.match(/<button[^>]*data-open-artist="[^"]*"[^>]*>/g) || [];
  assert.equal(links.length, 1);
  assert.match(links[0], /data-open-artist="Bo &quot;Falk&quot;"/);
  assert.match(links[0], /class="[^"]*ui-text-link--underlined/);
  assert.match(links[0], /title="Show the albums Bo &quot;Falk&quot; is on"/);
  assert.match(html, />Albums</);
  assert.ok(html.indexOf('data-open-artist') < html.indexOf('ui-external-link'), 'the link comes before the service icons');
});

test('a family still being read, or cut, says so in the shared on-page alert', () => {
  const notes = loadContext(family([], { pending: true, cut: true })).buildGalleryFamilyOtherCardsHtml();
  assert.equal(notes.match(/<section class="on-page-alert on-page-alert--info" role="status"/g).length, 2);
  assert.doesNotMatch(notes, /artist-family-panel__note/);
  assert.doesNotMatch(fs.readFileSync(path.join(repoRoot, 'music_app/static/css/gallery-main.css'), 'utf8'), /artist-family-panel__note/);
  assert.match(loadContext(family([], { pending: true })).buildGalleryFamilyOtherCardsHtml(), /still being looked up/);
  assert.match(loadContext(family([], { cut: true })).buildGalleryFamilyOtherCardsHtml(), /larger than the list/);
  assert.equal(loadContext(family([])).buildGalleryFamilyOtherCardsHtml(), '');
});

test('without a stored family, or with another artist\'s, there is no family to show', () => {
  for (const view of [{}, { selected_artist: 'Velnar', artist_family: null }, { ...family([CARD]), selected_artist: 'Other' }]) {
    const context = loadContext(view);
    assert.equal(context.galleryArtistFamily(), null);
    assert.equal(context.buildGalleryFamilyOtherCardsHtml(), '');
    assert.deepEqual(plain(context.galleryFamilyPillConfig('Ada Birk')), {});
  }
});

test('the family of a session musician is built in one pass over its cards', () => {
  let reads = 0;
  const cards = Array.from({ length: 300 }, (_item, index) => new Proxy(
    { ...CARD, key: `k${index}`, name: `Band ${index}`, in_library: false, artists: [] },
    { get(target, key) { if (key === 'reasons') reads += 1; return target[key]; } }));
  const html = loadContext(family(cards)).buildGalleryFamilyOtherCardsHtml();
  assert.equal(html.match(/data-gallery-family-other=/g).length, 300);
  assert.ok(reads <= 600, `${reads} reads for 300 cards`);
});

test('the panel compares a short signature of the family, worked out once per family', () => {
  const view = family(Array.from({ length: 300 }, (_unused, index) => ({ ...CARD, key: `k${index}` })));
  const context = loadContext(view);
  const signature = context.galleryArtistFamilySignature();
  assert.ok(signature.length < 40, signature);
  const inside = vm.runInContext('JSON', context);
  const stringify = inside.stringify;
  let calls = 0;
  inside.stringify = (...values) => { calls += 1; return stringify(...values); };
  assert.equal(context.galleryArtistFamilySignature(), signature);
  assert.equal(calls, 0, 'the same family is not serialised again');
  inside.stringify = stringify;
  context.state.view = family([{ ...CARD, reasons: ['Member'] }]);
  assert.notEqual(context.galleryArtistFamilySignature(), signature);
  context.state.view = {};
  assert.equal(context.galleryArtistFamilySignature(), '');
});

test('among the artists not in the library, a band more members connect comes first', () => {
  const remote = (key, name, reasons) => ({ ...CARD, key, name, reasons, in_library: false, artists: [] });
  const html = loadContext(family([
    remote('k2', 'Oneman', ['Ada Birk: member']),
    remote('k3', 'Twomen', ['Ada Birk: member', 'Bo Falk: member']),
    remote('k4', 'Other One', ['Bo Falk: member'])])).buildGalleryFamilyOtherCardsHtml();
  const at = (key) => html.indexOf(`data-gallery-family-other="${key}"`);
  assert.ok(at('k3') >= 0 && at('k3') < at('k2') && at('k2') < at('k4'));
});
