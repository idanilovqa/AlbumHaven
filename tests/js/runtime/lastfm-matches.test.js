// The Last.fm matches module without a page: its entries in the Problematic Files list, the words of a row, and the
// requests it sends. tests/components/lastfmMatches.spec.js covers the screens in a browser.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const runtimeRoot = path.resolve(__dirname, '../../../music_app/static/js/runtime');
const read = (file) => fs.readFileSync(path.join(runtimeRoot, file), 'utf8');

function load(answer = () => ({ status: 200, body: {} })) {
  const requests = [];
  const context = vm.createContext({
    console: { warn() {} }, URLSearchParams, setTimeout, clearTimeout, requests,
    state: { utility: { activeTab: 'rules', searchQuery: '', selectedProblemFilters: [], collapsedSections: {} } },
    getUtilityModalElements: () => ({}), isUtilityModalOpen: () => false,
    formatTrackDuration: (seconds) => (seconds ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}` : ''),
    async fetch(url, options) {
      requests.push({ url, method: options.method, body: options.body });
      const { status, body } = await answer(url, options);
      return { ok: status < 400, status, json: async () => body };
    },
  });
  vm.runInContext(read('markup-format-helpers.js'), context);
  vm.runInContext(read('lastfm-matches.js'), context);
  return { requests, context, run: (code) => vm.runInContext(code, context) };
}

const summary = { available: true, can_choose: true, plays: 10, placed: 7, missing_albums: 1, sections: { need: 1, version: 0, split: 0, none: 0, yours: 0 } };
const keys = (list) => Array.from(list, (entry) => entry.key);

test('the entries follow the import, the search and the problem filters', async () => {
  let reply = summary;
  const { context, requests, run } = load(() => ({ status: 200, body: reply }));
  assert.deepEqual(keys(context.getLastfmMatchEntries()), []);
  await Promise.all([context.loadLastfmMatchesSummary(), context.loadLastfmMatchesSummary()]);
  assert.equal(requests.length, 1);
  assert.deepEqual(keys(context.getLastfmMatchEntries()), ['lastfm:matches', 'lastfm:missing-albums']);
  assert.equal(run('getLastfmEntryNavigationOptions(LASTFM_MATCHES_ENTRY, false).subtitle'), '1 song not matched');
  assert.equal(run('getLastfmEntryNavigationOptions(LASTFM_ALBUMS_ENTRY, false).subtitle'), '1 album');
  context.state.utility.searchQuery = 'NOT IN YOUR';
  assert.deepEqual(keys(context.getLastfmMatchEntries()), ['lastfm:missing-albums']);
  context.state.utility.searchQuery = '';
  context.state.utility.selectedProblemFilters = ['Missing cover art'];
  assert.deepEqual(keys(context.getLastfmMatchEntries()), []);
  context.state.utility.selectedProblemFilters = [];

  // The next opening of Settings reads again; an account without a finished import has neither entry.
  reply = { available: false };
  context.resetLastfmMatches();
  await context.loadLastfmMatchesSummary();
  assert.deepEqual(keys(context.getLastfmMatchEntries()), []);

  // The library's songs without a public count have an entry whether or not the account imported its plays.
  reply = { available: false, no_count: { unknown: 3, various: 0, untitled: 1, unheard: 0, missing: 1000 } };
  context.resetLastfmMatches();
  await context.loadLastfmMatchesSummary();
  assert.deepEqual(keys(context.getLastfmMatchEntries()), ['lastfm:no-count']);
  assert.equal(run('getLastfmEntryNavigationOptions(LASTFM_NO_COUNT_ENTRY, false).subtitle'), '1,004 songs');
  reply = { ...summary, no_count: { unknown: 1 } };
  context.resetLastfmMatches();
  await context.loadLastfmMatchesSummary();
  assert.deepEqual(keys(context.getLastfmMatchEntries()), ['lastfm:matches', 'lastfm:missing-albums', 'lastfm:no-count']);
});

test('a failed read of the numbers leaves the other problems alone', async () => {
  const { context } = load(() => ({ status: 500, body: { error: 'No.' } }));
  await context.loadLastfmMatchesSummary();
  assert.deepEqual(keys(context.getLastfmMatchEntries()), []);
});

test('the entries stand before the problems, and the same list is not copied twice', () => {
  const { context } = load();
  const [items, entries] = [[{ key: 'a' }], [{ key: 'lastfm:matches' }]];
  assert.equal(context.withLastfmMatchEntries(items, []), items);
  const listed = context.withLastfmMatchEntries(items, entries);
  assert.deepEqual(keys(listed), ['lastfm:matches', 'a']);
  assert.equal(context.withLastfmMatchEntries(items, entries), listed);
  items.push({ key: 'b' });
  assert.deepEqual(keys(context.withLastfmMatchEntries(items, entries)), ['lastfm:matches', 'a', 'b']);
});

test('a row says why it has no song, which version its plays count on, or what was chosen', () => {
  const { context } = load();
  const song = { title: 'Low <Tide>', artist: 'Someone', album: '', folder: 'Demos', disc: 2, year: 2001, length: 65, labels: ['not_live', 'different_length'] };
  const base = { reason: 'related_artist', counted: null, choice: null };
  assert.match(context.lastfmWhyHtml(base), /By a related artist/);
  const counted = context.lastfmWhyHtml({ ...base, counted: song });
  assert.match(counted, /Low &lt;Tide&gt;/);
  assert.match(counted, /Low &lt;Tide&gt;<span class="[^"]*chip[^"]*">Not live<\/span><span class="[^"]*chip[^"]*">Different length<\/span>/);
  assert.match(counted, />Someone · Folder “Demos” · Disc 2 · 2001 · 1:05</);
  const chosen = context.lastfmWhyHtml({ ...base, counted: song, choice: { song: { ...song, title: 'Chosen', album: 'Quay' } } });
  assert.match(chosen, /Chosen/);
  assert.match(chosen, />Someone · Quay · Disc 2/);
  assert.match(context.lastfmWhyHtml({ ...base, choice: { song: null } }), /Not in my library[^]*Your choice/);
});

test('a name taken back returns to the section its reason belongs to', () => {
  const { context } = load();
  const sections = ['similar_title', 'same_title', 'related_artist', 'several_recordings', 'artist_not_in_library', 'song_not_in_library', 'other_version', '']
    .map((reason) => context.lastfmSectionOf({ reason }));
  assert.deepEqual(sections, ['need', 'need', 'need', 'split', 'none', 'none', 'version', '']);
});

test('Last.fm having no length is told apart from a length nobody knows', () => {
  const { context } = load();
  const text = (item, songs = null) => context.lastfmLengthText?.({ item: { length: item }, songs });
  assert.equal(text(200), '3:20 on Last.fm');
  assert.equal(text(0), 'Last.fm has no length for this song');
  assert.equal(text(null), '');
  assert.equal(text(null, { length: 65 }), '1:05 on Last.fm');
});

test('a refusal is told in the words of the server, a lost connection in plain ones', async () => {
  const refused = load(() => ({ status: 409, body: { error: 'This is not the song you played.' } }));
  await assert.rejects(refused.context.requestLastfmMatches('matches/1/choice', { method: 'PUT', body: { song_id: null } }), /This is not the song you played/);
  assert.deepEqual(refused.requests[0], { url: '/utilities/lastfm/matches/1/choice', method: 'PUT', body: '{"song_id":null}' });
  const lost = load(() => { throw new TypeError('Failed to fetch'); });
  await assert.rejects(lost.context.requestLastfmMatches('matches/summary'), /could not reach the Last\.fm matches\. Try again/);
});

test('bounded interaction: the open Last.fm lists read one page a section however many songs there are', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const open = (songs) => {
    const counter = createInteractionCounter();
    const { context, run } = load((url) => {
      if (url.includes('summary')) return { status: 200, body: { ...summary, sections: { need: songs, version: songs, split: songs, none: songs, yours: songs } } };
      counter.count('requests');
      const after = Number(new URL(url, 'http://x').searchParams.get('after')) || 0;
      const items = Array.from({ length: Math.min(50, songs - after) }, (_, index) => ({ id: after + index }));
      counter.count('responseRows', items.length);
      return { status: 200, body: { items, next: after + 50 < songs ? String(after + 50) : null, total: songs } };
    });
    const slots = ['need', 'version', 'split', 'none', 'yours'].map((section) => ({ getAttribute: () => section }));
    let appear;
    Object.assign(context, {
      IntersectionObserver: class {
        constructor(callback) { counter.count('observers'); appear = callback; }
        observe() {}
        disconnect() { counter.count('observers', -1); }
      },
      usesMobilePageLayout: () => false, searchInputHtml: () => '', buildUtilityCollapsibleSection: (key, title, html) => html,
      closeFloatingWindow() {},
      // Drawing the rows needs a page: tests/components/lastfmMatches.spec.js holds how many are mounted.
      renderLastfmList() {},
    });
    const root = { isConnected: true, querySelectorAll: () => slots, querySelector: () => null };
    return counter.measure(async () => {
      await context.loadLastfmMatchesSummary();
      const detail = { innerHTML: '', firstElementChild: root };
      // Drawn again on every change of the problems; the sections come on screen, leave and come back.
      for (let pass = 0; pass < 3; pass += 1) {
        run('renderLastfmMatchesDetail')(detail, 'lastfm:matches');
        for (const isIntersecting of [true, false, true]) appear(slots.map((target) => ({ target, isIntersecting })));
        await new Promise((resolve) => { setImmediate(resolve); });
      }
    });
  };
  const { large } = await measureScalePair({
    id: 'js:runtime/lastfm-matches.js#renderLastfmMatchesDetail',
    small: 50,
    large: 2000,
    run: open,
    budgets: { requests: 5, observers: 1, responseRows: 250 },
    growth: { metric: 'requests', largeMinusSmallMax: 0 },
  });
  assert.equal(large.requests, 5);
});
