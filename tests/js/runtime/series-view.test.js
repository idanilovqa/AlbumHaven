// MusicBrainz Delivery 2, S6: the approved Series view (round 2 mockups 1B, 2, 3A,
// 4A and 4B), rule by rule with each negative case.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const repoRoot = path.join(__dirname, '..', '..', '..');
const runtime = (name) => path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', name);
const navigationItemTemplate = fs.readFileSync(path.join(repoRoot, 'music_app', 'templates', 'components', 'navigation-tree-item.html'), 'utf8');
const CENDREL = '520f6fcd-251d-46cd-83a9-0bc725d42333';
const SERIES = { mbid: CENDREL, name: 'Cendrel Projects', type: 'Release group series', type_label: 'Album series' };

function load(files) {
  const context = {
    URL,
    URLSearchParams,
    escapeHtml: (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;'),
    document: { getElementById(id) { return id === 'navigation-tree-item-template' ? { textContent: navigationItemTemplate } : null; } },
    state: { view: {} },
  };
  context.window = { ...context, CSS: null, location: { origin: 'http://localhost:5000' } };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'button-component.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'navigation-tree.js'), 'utf8'), context);
  context.NavigationTree = context.window.NavigationTree;
  context.ButtonComponent = context.window.ButtonComponent;
  for (const file of files) vm.runInContext(fs.readFileSync(runtime(file), 'utf8'), context, { filename: file });
  return context;
}

const components = () => load(['gallery-main-components.js', 'alert-components.js', 'album-details-components.js']);
const viewHelpers = () => load(['view-state-helpers.js', 'browser-navigation-helpers.js', 'view-value-helpers.js',
  'markup-format-helpers.js', 'render-markup-helpers.js']);

// X5: several series are never comma-separated; each is its own line.
test('web album details read "Series: <name>"; the name links to its gallery; names are never comma-joined', () => {
  const html = components().buildAlbumDetailsSeriesHtml(
    { musicbrainz_series: [{ ...SERIES, kind: 'series' }, { ...SERIES, mbid: 'b', name: 'Second Series', kind: 'series' }] },
    { inline: true });
  assert.equal(html, `<div class="album-details-series album-details-series--inline" data-album-details-series="series"><span class="album-details-series__label">Series:</span> <span class="album-details-series__names"><button type="button" class="ui-text-link album-details-series__link" title="Show all albums in this series" data-open-series="${CENDREL}">Cendrel Projects</button><button type="button" class="ui-text-link album-details-series__link" title="Show all albums in this series" data-open-series="b">Second Series</button></span></div>`);
  const featured = components().buildAlbumDetailsSeriesHtml(
    { musicbrainz_series: [{ mbid: 'c', name: 'Metal Albums', kind: 'featured_in' }] }, { inline: true });
  assert.match(featured, /<span class="album-details-series__label">Featured In:<\/span> <span class="album-details-series__names"><button[^>]*data-open-series="c">Metal Albums<\/button><\/span><\/div>$/);
});

test('4A: phone album details show a SERIES block naming each series as a link to its gallery', () => {
  const html = components().buildAlbumDetailsSeriesHtml({ musicbrainz_series: [{ ...SERIES, kind: 'series', number: '18' }] });
  assert.match(html, /^<div class="album-details-series" data-album-details-series="series">/);
  assert.match(html, /<div class="section-split-label">Series<\/div>/);
  assert.match(html, new RegExp(`<button type="button" class="ui-text-link album-details-series__link" title="Show all albums in this series" data-open-series="${CENDREL}">Cendrel Projects</button>`));
  assert.doesNotMatch(html, /Featured In/);
});

test('lists and awards show in a FEATURED IN block beside SERIES, or instead of it', () => {
  const { buildAlbumDetailsSeriesHtml } = components();
  const list = { mbid: 'd5471f85-4b54-45da-9de7-c9ad9843c4bd', name: '100 Greatest Metal Albums', kind: 'featured_in' };
  const both = buildAlbumDetailsSeriesHtml({ musicbrainz_series: [list, { ...SERIES, kind: 'series' }] });
  assert.deepEqual([...both.matchAll(/data-album-details-series="([a-z_]+)"><div class="section-split-label">([^<]+)</g)]
    .map((match) => [match[1], match[2]]), [['series', 'Series'], ['featured_in', 'Featured In']]);
  const only = buildAlbumDetailsSeriesHtml({ musicbrainz_series: [list] });
  assert.match(only, /^<div class="album-details-series" data-album-details-series="featured_in"><div class="section-split-label">Featured In<\/div>/);
  assert.doesNotMatch(only, />Series</);
});

test('1B: an album in no series shows no SERIES block', () => {
  const { buildAlbumDetailsSeriesHtml } = components();
  assert.equal(buildAlbumDetailsSeriesHtml({}), '');
  assert.equal(buildAlbumDetailsSeriesHtml({ musicbrainz_series: [] }), '');
});

test('Featured In opens the same gallery, labelled Featured In', () => {
  const content = components().resolveSeriesGalleryBarContent({
    series: { ...SERIES, kind: 'featured_in', type_label: 'Featured In' }, albumCount: 2, mobile: false });
  assert.match(content.metadataHtml, /^<span class="gallery-bar__summary">Featured In<\/span>/);
});

test('2: the desktop Series header is the name and its i; "Album series • N albums" is the line under it', () => {
  const content = components().resolveSeriesGalleryBarContent({ series: SERIES, albumCount: 10, mobile: false });
  assert.equal(content.name, 'Cendrel Projects');
  assert.equal(content.inlineTotal, '');
  assert.equal(content.metadataHtml,
    '<span class="gallery-bar__summary">Album series</span><span class="gallery-bar__artist-total">10 albums</span>');
});

// The series header's edit icon chooses its type, Series or Featured In, for whoever may
// change it; nobody else sees it, and a series with no albums here has none.
test('U3: one series header carries an edit icon that opens its type menu, only where the type may be changed', () => {
  const context = components();
  for (const mobile of [false, true]) {
    const editable = context.resolveSeriesGalleryBarContent({ series: SERIES, albumCount: 3, mobile, canEditKind: true });
    assert.match(editable.kindEditHtml, /^<button [^>]*class="[^"]*action-button--small action-button--bare series-kind-edit"/);
    assert.match(editable.kindEditHtml, new RegExp(`data-series-kind-edit="${CENDREL}"`));
    assert.match(editable.kindEditHtml, /aria-label="Change the type of Cendrel Projects"/);
    assert.match(editable.kindEditHtml, /title="Series or Featured In"/);
    assert.match(editable.kindEditHtml, /ui-icon--edit/);
  }
  assert.equal(context.resolveSeriesGalleryBarContent({ series: SERIES, albumCount: 3 }).kindEditHtml, '');
  assert.equal(context.resolveSeriesGalleryBarContent({ canEditKind: true }).kindEditHtml, '');
});

test('the phone Series header reads like the artist header: the name, with its album count as the sub-line', () => {
  const content = components().resolveSeriesGalleryBarContent({ series: SERIES, albumCount: 1, mobile: true });
  assert.deepEqual({ ...content }, { name: 'Cendrel Projects', inlineTotal: '', metadataHtml: '', summary: '1 album', kindEditHtml: '' });
});

test('a series with no albums here reads "Series" with its totals', () => {
  const content = components().resolveSeriesGalleryBarContent({ series: null, seriesCount: 0, albumCount: 0, mobile: false });
  assert.deepEqual({ ...content }, { name: 'Series', inlineTotal: '', metadataHtml: '', summary: '0 series · 0 albums', kindEditHtml: '' });
});

const FEATURED = 'd5471f85-4b54-45da-9de7-c9ad9843c4bd';
const TREE = [
  { mbid: 'eaf64fe2-2c12-44a6-9210-4b717d107c6e', name: 'CORVA! TWIN', count: 1, kind: 'series', owner_kind: null },
  { mbid: FEATURED, name: 'Example Press: The 100 Greatest Albums of All Time', count: 2, kind: 'featured_in', owner_kind: null },
  { mbid: CENDREL, name: 'Cendrel Projects', count: 10, kind: 'series', owner_kind: null },
];
const treeTags = (html) => [...html.matchAll(/<(?:a|button|div) [^>]*>/g)].map((match) => match[0]);
const treeLabels = (html) => [...html.matchAll(/artist-name-label">([^<]*)</g)].map((match) => match[1]);
// The Series mode's own tree (state.ui.seriesTree, read from /series-tree) drawn for a view.
function treeHtml(tree, view = {}, groups = {}, helpers = viewHelpers()) {
  helpers.state.ui = { ...(helpers.state.ui || {}), seriesTree: tree };
  return helpers.buildSeriesSidebarHtml(view, groups);
}

test('2 and 4B: the Series tree uses the artist tree items, each with its count, the open one selected', () => {
  const html = treeHtml(TREE, { selected_series: CENDREL }, {});
  const item = treeTags(html).find((tag) => tag.includes(`data-sidebar-series="${CENDREL}"`));
  assert.match(item, /class="artist-link active navigation-tree-item is-selected"/);
  assert.match(item, new RegExp(`href="/albums\\?series=${CENDREL}"`));
  assert.match(item, /data-nav="1"/);
  assert.match(html, /Cendrel Projects<\/span><span class="navigation-tree-count artist-count">10<\/span>/);
  assert.equal(treeTags(html).filter((tag) => tag.includes('is-selected')).length, 1);
});

test('two subsections: the series under a "Series" heading, then Featured In under its heading; no "All" rows', () => {
  const html = treeHtml(TREE, {}, {});
  assert.deepEqual(treeLabels(html), ['Series', 'CORVA! TWIN', 'Cendrel Projects', 'Featured In',
    'Example Press: The 100 Greatest Albums of All Time']);
  assert.doesNotMatch(html, /All series|All Featured In|data-sidebar-all-series/);
  assert.equal(treeTags(html).some((tag) => tag.includes('is-selected')), false);
});

test('a tree with series alone has the Series heading and no Featured In; one with none has no Series heading', () => {
  const seriesOnly = treeHtml(TREE.filter((item) => item.kind === 'series'), {}, {});
  assert.deepEqual(treeLabels(seriesOnly), ['Series', 'CORVA! TWIN', 'Cendrel Projects']);
  assert.doesNotMatch(seriesOnly, /navigation-tree-separator/);
  const featuredOnly = treeHtml(TREE.filter((item) => item.kind === 'featured_in'), {}, {});
  assert.deepEqual(treeLabels(featuredOnly), ['Featured In', 'Example Press: The 100 Greatest Albums of All Time']);
});

test('4B: the Series and Featured In headings are collapsible buttons, never a link, a selection or a count', () => {
  const html = treeHtml(TREE, {}, {});
  const headings = treeTags(html).filter((tag) => tag.includes('data-series-tree-group'));
  assert.equal(headings.length, 2);
  assert.match(headings[0], /data-series-tree-group="series"/);
  assert.match(headings[1], /data-series-tree-group="featured_in"/);
  for (const heading of headings) {
    assert.match(heading, /^<button [^>]*type="button"/);
    assert.match(heading, /navigation-tree-group-heading/);
    assert.match(heading, /aria-expanded="true"/);
    assert.doesNotMatch(heading, /data-nav="|href=|aria-current|is-selected/);
  }
  assert.doesNotMatch(html, /(?:Series|Featured In)<\/span><span class="navigation-tree-count/);
});

test('4B: a collapsed Featured In keeps its heading and hides its series; the series above stay', () => {
  const html = treeHtml(TREE, { selected_series: CENDREL },
    { series: false, featured_in: true });
  assert.deepEqual(treeLabels(html), ['Series', 'CORVA! TWIN', 'Cendrel Projects', 'Featured In']);
  assert.match(html, /aria-expanded="false"[^>]*data-series-tree-group="featured_in"|data-series-tree-group="featured_in"[^>]*aria-expanded="false"/);
});

test('a collapsed Series keeps its heading and hides its series; Featured In below stays', () => {
  const html = treeHtml(TREE, {}, { series: true, featured_in: false });
  assert.deepEqual(treeLabels(html), ['Series', 'Featured In', 'Example Press: The 100 Greatest Albums of All Time']);
  assert.match(html, /aria-expanded="false"[^>]*data-series-tree-group="series"|data-series-tree-group="series"[^>]*aria-expanded="false"/);
});

test("4B: the collapsed groups come from the viewer's saved preference by default", () => {
  const helpers = viewHelpers();
  helpers.state.ui = { seriesTree: TREE, seriesTreeCollapsedGroups: { series: false, featured_in: true } };
  assert.deepEqual(treeLabels(helpers.buildSeriesSidebarHtml({ selected_artist: 'Mavra' })),
    ['Series', 'CORVA! TWIN', 'Cendrel Projects', 'Featured In']);
});

test('every gallery shows the Series mode\'s own tree, a series gallery included; nothing else is selected', () => {
  const helpers = viewHelpers();
  helpers.state.ui = { seriesTree: TREE.slice(0, 1) };
  assert.deepEqual(helpers.resolveSeriesTreeItems().map((item) => item.name), ['CORVA! TWIN']);
  const html = helpers.buildSeriesSidebarHtml({ selected_artist: 'Mavra' }, {});
  assert.equal(treeTags(html).some((tag) => /is-selected|aria-current/.test(tag)), false);
  // Until the Series mode has read its tree, placeholder rows stand where it will appear, as in Custom Collections.
  helpers.state.ui = {};
  assert.match(helpers.buildSeriesSidebarHtml({ selected_artist: 'Mavra' }, {}), /data-navigation-tree-skeleton/);
  helpers.state.ui = { seriesTree: [] };
  assert.equal(helpers.buildSeriesSidebarHtml({ selected_artist: 'Mavra' }, {}), '');
  // While the projection first fills, its progress stands above the placeholder rows.
  helpers.state.ui = { seriesTreeIndexing: { done: 500, total: 2000 } };
  const preparing = helpers.buildSeriesSidebarHtml({ selected_artist: 'Mavra' }, {});
  assert.match(preparing, /Preparing Series: 500 of 2,000 albums[^]*data-navigation-tree-skeleton/);
});

test('each subsection heading carries the fold arrow of the artist tree', () => {
  const helpers = viewHelpers();
  const arrow = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m14 6-6 6 6 6"></path></svg>';
  const getElementById = helpers.document.getElementById;
  helpers.document.getElementById = (id) => (id === 'artist-tree-fold-button'
    ? { querySelector: (selector) => (selector === 'svg' ? { outerHTML: arrow } : null) } : getElementById(id));
  const html = treeHtml(TREE, {}, {}, helpers);
  const chevrons = [...html.matchAll(/<span class="navigation-tree-group-heading__chevron">([^]*?)<\/span>/g)];
  assert.deepEqual(chevrons.map((match) => match[1]), [arrow, arrow]);
  assert.match(html, /aria-expanded="true"[^>]*>[^]*?navigation-tree-group-heading__chevron/);
  // Rows never carry it.
  assert.equal((html.match(/navigation-tree-group-heading__chevron/g) || []).length, 2);
});

test('4B: the separator comes before Featured In only where NavigationTree draws one', () => {
  const view = {};
  // NavigationTree now draws separators itself; remove it to check the fallback.
  const without = viewHelpers();
  delete without.window.NavigationTree.renderSeparator;
  assert.equal(typeof without.window.NavigationTree.renderSeparator, 'undefined');
  assert.doesNotMatch(treeHtml(TREE, view, {}, without), /separator/);
  const helpers = viewHelpers();
  const labels = [];
  helpers.window.NavigationTree.renderSeparator = ({ label }) => { labels.push(label); return '<div role="separator"></div>'; };
  const html = treeHtml(TREE, view, {}, helpers);
  assert.deepEqual(labels, ['Featured In']);
  assert.match(html, /Cendrel Projects<\/span>[^]*<div role="separator"><\/div><button[^>]*data-series-tree-group="featured_in"/);
  // No Series group above it: no separator at the top.
  labels.length = 0;
  treeHtml(TREE.filter((item) => item.kind === 'featured_in'), {}, {}, helpers);
  assert.deepEqual(labels, []);
});

test('4B: a group with no series is left out, heading and all', () => {
  const html = treeHtml(TREE.filter((item) => item.kind === 'series'), {});
  assert.deepEqual(treeLabels(html), ['Series', 'CORVA! TWIN', 'Cendrel Projects']);
  assert.equal(treeHtml([], {}, {}), '');
});

test('3A: a Featured In series is a selectable tree item that opens its gallery', () => {
  const html = treeHtml(TREE, { selected_series: FEATURED }, {});
  const item = treeTags(html).find((tag) => tag.includes(`data-sidebar-series="${FEATURED}"`));
  assert.match(item, /class="artist-link active navigation-tree-item is-selected"/);
  assert.match(item, new RegExp(`href="/albums\\?series=${FEATURED}" data-nav="1"`));
});

function seriesKindSaver(response) {
  const context = load(['gallery-main-interactions.js']);
  const calls = { fetch: [], toasts: [], refreshes: [] };
  context.fetch = async (url, options) => { calls.fetch.push([url, options]); return response; };
  context.showToast = (...args) => calls.toasts.push(args);
  context.refreshCurrentViewAfterBackgroundCompletion = async (options) => { calls.refreshes.push(options); return true; };
  context.loadSeriesTree = async ({ fresh } = {}) => { assert.equal(fresh, true); calls.trees = (calls.trees || 0) + 1; return true; };
  return { save: context.saveSeriesKind, calls, context };
}

test('5B: a series kind is saved for that series, then the tree is read again and an open Series view reloads in place', async () => {
  const { save, calls, context } = seriesKindSaver({ ok: true, json: async () => ({}) });
  context.state.view = { selected_series: FEATURED };
  assert.equal(await save(FEATURED, 'series'), true);
  const [[url, options]] = calls.fetch;
  assert.equal(url, `/api/musicbrainz/series/${FEATURED}/kind`);
  assert.equal(options.method, 'PUT');
  assert.deepEqual(JSON.parse(options.body), { kind: 'series' });
  assert.deepEqual(calls.refreshes.map((item) => ({ ...item })), [{ preserveScroll: true }]);
  // The view's header names the kind; the tree, the Series mode's own read, regroups.
  assert.equal(calls.trees, 1);
  assert.deepEqual(calls.toasts, []);
  await save(FEATURED, null);
  assert.deepEqual(JSON.parse(calls.fetch[1][1].body), { kind: null });
  assert.equal(calls.trees, 2);
});

test('5B: saved while an artist gallery is open, only the tree is read again; the gallery stays', async () => {
  const { save, calls, context } = seriesKindSaver({ ok: true, json: async () => ({}) });
  context.state.view = { selected_artist: 'Mavra', selected_series: '' };
  assert.equal(await save(FEATURED, 'featured_in'), true);
  assert.equal(calls.trees, 1);
  assert.deepEqual(calls.refreshes, []);
});

test('5B: a refused save says why and leaves the tree as it is', async () => {
  const { save, calls } = seriesKindSaver({ ok: false, json: async () => ({ detail: 'Action not permitted.' }) });
  assert.equal(await save(FEATURED, 'featured_in'), false);
  assert.deepEqual(calls.toasts.map((args) => [...args]), [['Action not permitted.', 'error', 3200]]);
  assert.deepEqual(calls.refreshes, []);
});

test('the Series view is part of the page and data URLs only without a search or an artist', () => {
  const { buildUrl, buildApiUrl, parseUrlStateFromUrl } = viewHelpers();
  assert.equal(parseUrlStateFromUrl(`/?surface=albums&series=${CENDREL}`, 'http://localhost').selected_series, CENDREL);
  assert.equal(parseUrlStateFromUrl('/?surface=albums', 'http://localhost').selected_series, '');
  assert.equal(parseUrlStateFromUrl(`/albums?series=${CENDREL}`, 'http://localhost').selected_series, CENDREL);
  const view = { surface: { active: 'albums' }, selected_series: CENDREL };
  assert.equal(new URL(buildUrl(view), 'http://localhost').searchParams.get('series'), CENDREL);
  const api = new URL(buildApiUrl(view), 'http://localhost');
  assert.equal(api.searchParams.get('series'), CENDREL);
  // The first page is the server's own size; a series never asks for a payload tier.
  assert.equal(api.searchParams.has('gallery_page_size'), false);
  assert.equal(api.searchParams.has('payload_tier'), false);
  // The way back to one of its albums asks for the series through that album, and nothing else for more.
  const back = new URL(buildApiUrl(view, { seriesThroughAlbum: 41 }), 'http://localhost');
  assert.deepEqual([back.searchParams.get('series'), back.searchParams.get('gallery_through_album')], [CENDREL, '41']);
  assert.equal(api.searchParams.has('gallery_through_album'), false);
  for (const other of [{ ...view, query: 'cendrel' }, { ...view, selected_artist: 'Cendrel Project' }]) {
    assert.equal(new URL(buildUrl(other), 'http://localhost').searchParams.has('series'), false);
    assert.equal(new URL(buildApiUrl(other), 'http://localhost').searchParams.has('series'), false);
  }
});

test('the series on screen is read again through its last loaded album; any other request starts at the first page', () => {
  const context = viewHelpers();
  const albums = (count) => [{ artist: 'Cendrel Projects', albums: Array.from({ length: count }, (_, i) => ({ key: `s${i}` })) }];
  const through = (view, options) => new URL(context.buildApiUrl(view, options), 'http://localhost').searchParams.get('gallery_through');
  const opened = { surface: { active: 'albums' }, selected_series: CENDREL };
  context.state.view = { ...opened, artist_groups: albums(260), gallery_page: { end_cursor: 'place-260', page_size: 200 } };
  assert.equal(through(context.state.view), 'place-260');
  assert.equal(through(opened), 'place-260', 'back from an album page, by the address');
  assert.equal(through(opened, { seriesThroughAlbum: 7 }), null, 'the way back to one album');
  assert.equal(through({ ...opened, selected_series: 'another' }), null);
  assert.equal(through({ surface: { active: 'albums' } }), null, 'All artists');
  context.state.view = { ...context.state.view, artist_groups: albums(200) };
  assert.equal(through(opened), null, 'only its first page is loaded');
  context.state.view = { ...context.state.view, artist_groups: albums(260), selected_artist: 'Mavra' };
  assert.equal(through(opened), null, 'an artist is on screen');
});

// Series is a library navigation mode, in both rails, never an ad hoc element.
function navBlock(template, marker) {
  const at = template.indexOf(marker);
  return template.slice(at, template.indexOf('</nav>', at));
}
const modeOrder = (rail) => [...rail.matchAll(/'data-library-navigation-mode': '([a-z-]+)'/g)].map((match) => match[1]);
const SLEEVES = /<rect x="2\.5" y="2\.5" width="9" height="9" rx="1\.6"><\/rect><circle cx="7" cy="7" r="1\.8"><\/circle><rect x="12\.5" y="12\.5" width="9" height="9" rx="1\.6"><\/rect><circle cx="17" cy="17" r="1\.8"><\/circle>/;

test('both rails offer Artists, Series, Custom Collections as library navigation modes, Series with the Linked sleeves icon', () => {
  const template = fs.readFileSync(path.join(repoRoot, 'music_app', 'templates', 'index.html'), 'utf8');
  const expanded = navBlock(template, 'class="library-navigation-mode-rail');
  const compact = navBlock(template, 'id="shell-navigation-compact"');
  // The saved lists (Playlists, Album Tops) follow them.
  const modes = ['artists', 'series', 'custom-collections', 'playlists', 'album-tops'];
  assert.deepEqual(modeOrder(expanded), modes);
  assert.deepEqual(modeOrder(compact), modes);
  for (const rail of [expanded, compact]) {
    const series = rail.slice(rail.indexOf("'data-library-navigation-mode': 'series'"));
    assert.match(series.slice(0, series.indexOf('{% endcall %}')), SLEEVES);
  }
  // The expanded Series button is its rail's own action; the folded one unfolds the tree like its neighbours.
  assert.match(expanded, /action_button\('Series', class_name='library-navigation-mode-action', title='Series'/);
  assert.match(compact, /action_button\('Series', class_name='shell-navigation-compact-action', title='Series', attributes=\{'data-toggle-artist-tree-fold': '1', 'data-library-navigation-mode': 'series'/);
});

test('no Series special case is left: one mode value, no separate Series button or tree flag', () => {
  const template = fs.readFileSync(path.join(repoRoot, 'music_app', 'templates', 'index.html'), 'utf8');
  assert.doesNotMatch(template, /series-tree-navigation-button|data-open-series-tree/);
  for (const file of ['shell-navigation-drawer.js', 'core-state-and-helpers.js', 'gallery-main-interactions.js']) {
    const source = fs.readFileSync(runtime(file), 'utf8');
    assert.doesNotMatch(source, /showsSeriesTree|openNavigationTree|ui\.navigationTree|series-tree-navigation-button|data-open-series-tree/, file);
  }
});

const WIKI = { extract: 'A reference book of one thousand and one albums <chosen> by critics.', url: 'https://en.wikipedia.org/wiki/1001_Albums_You_Must_Hear_Before_You_Die' };

function seriesInfo(series) {
  const context = components();
  context.document = { ...context.document, querySelector: () => null, addEventListener() {} };
  context.ButtonComponent = context.window.ButtonComponent || context.ButtonComponent;
  vm.runInContext(fs.readFileSync(runtime('gallery-main-interactions.js'), 'utf8'), context, { filename: 'gallery-main-interactions.js' });
  const overlay = { attributes: {}, innerHTML: '', setAttribute(name, value) { this.attributes[name] = value; } };
  context.renderGallerySeriesInfo(overlay, series);
  return overlay;
}

const MUSICBRAINZ_LINK = `<a class="ui-external-link ui-external-link--musicbrainz" href="https://musicbrainz.org/series/${CENDREL}" target="_blank" rel="noopener noreferrer" aria-label="Open Cendrel Projects on MusicBrainz"><span class="ui-external-link__icon" aria-hidden="true"></span><span class="ui-external-link__text">MusicBrainz</span></a>`;

test('a series i shows its kind, name, MusicBrainz facts, then the Wikipedia introduction and both links', () => {
  const overlay = seriesInfo({ ...SERIES, kind: 'series', album_count: 3, disambiguation: 'piano <works>', member_count: 22,
    musicbrainz_url: `https://musicbrainz.org/series/${CENDREL}`, wikipedia: WIKI });
  assert.equal(overlay.attributes['aria-label'], 'Information about Cendrel Projects');
  assert.match(overlay.innerHTML, /<header><div><span>Album series<\/span><h2>Cendrel Projects<\/h2><\/div><\/header>/);
  const body = overlay.innerHTML.slice(overlay.innerHTML.indexOf('artist-info-overlay__body'));
  const facts = body.indexOf('<p class="artist-info-overlay__source" data-series-info-facts>piano &lt;works&gt; · You have 3 of 22</p>');
  const summary = body.indexOf('<p data-series-info-summary>A reference book of one thousand and one albums &lt;chosen&gt; by critics.</p>');
  const links = body.indexOf(`<div class="artist-info-overlay__links"><div class="ui-external-link-list">${MUSICBRAINZ_LINK}<a class="ui-external-link ui-external-link--wikipedia"`);
  assert.ok(facts > 0 && summary > facts && links > summary, 'MusicBrainz facts first, then Wikipedia, then the links');
  assert.match(body, /ui-external-link--wikipedia"[^>]*><span class="ui-external-link__icon" aria-hidden="true"><\/span><span class="ui-external-link__text">Wikipedia<\/span><\/a><\/div><\/div>/);
});

test('a series without Wikipedia or a known size shows its album count and only the MusicBrainz link', () => {
  const overlay = seriesInfo({ ...SERIES, kind: 'featured_in', type_label: 'Featured In', album_count: 1, disambiguation: null,
    member_count: null, musicbrainz_url: `https://musicbrainz.org/series/${CENDREL}` });
  assert.match(overlay.innerHTML, /<span>Featured In<\/span><h2>Cendrel Projects<\/h2>/);
  assert.match(overlay.innerHTML, /<p class="artist-info-overlay__source" data-series-info-facts>1 album<\/p>/);
  assert.match(overlay.innerHTML, new RegExp(`<div class="ui-external-link-list">${MUSICBRAINZ_LINK.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&')}</div>`));
  assert.doesNotMatch(overlay.innerHTML, /data-series-info-summary|wikipedia/i);
  // A size below what the library holds is not a total: the album count shows instead.
  const over = seriesInfo({ ...SERIES, album_count: 4, member_count: 3, musicbrainz_url: `https://musicbrainz.org/series/${CENDREL}` });
  assert.match(over.innerHTML, /data-series-info-facts>4 albums<\/p>/);
});

test('a series with no picture of its own shows no art box in its info panel', () => {
  const overlay = seriesInfo({ ...SERIES, kind: 'series', wikipedia: WIKI });
  assert.doesNotMatch(overlay.innerHTML, /artist-info-overlay__image|♪/);
});

test('every series has an i, with or without Wikipedia; artists always keep theirs', () => {
  const { gallerySeriesHasInfo, buildFamilyArtistHeaderHtml } = components();
  for (const series of [SERIES, { ...SERIES, wikipedia: WIKI }, { ...SERIES, wikipedia: null }]) {
    assert.equal(gallerySeriesHasInfo(series), true);
  }
  assert.equal(gallerySeriesHasInfo(null), false);
  assert.match(buildFamilyArtistHeaderHtml({ artist: 'Cendrel Projects', series: { ...SERIES, wikipedia: WIKI }, albumCount: 2 }), /data-artist-info-trigger/);
  assert.match(buildFamilyArtistHeaderHtml({ artist: 'Genius Rock Opera', series: SERIES, albumCount: 3 }), /data-artist-info-trigger/);
  assert.match(buildFamilyArtistHeaderHtml({ artist: 'Avlen', albumCount: 3 }), /data-artist-info-trigger/);
  const chrome = fs.readFileSync(runtime('gallery-main-interactions.js'), 'utf8');
  assert.match(chrome, /if \(!gallerySeriesHasInfo\(series\)\) oldInfo\?\.remove\(\);/, 'the Series header drops its i only without a series');
  const grid = fs.readFileSync(runtime('virtual-artist-grid.js'), 'utf8');
  assert.equal((grid.match(/buildFamilyArtistHeaderHtml\(\{[^)]*series: (?:safeG|g)roup\.series,/g) || []).length, 2);
});

// Request capture (bounded interactions): opening a series runs the real fetchAndRender and URL
// builders; the series already on screen sends nothing.
const { createGalleryRefreshContext, useRealViewUrls } = require('../helpers/gallery-refresh-context');
const { createRequestCapture, jsonResponse, measureInteractionContract } = require('../helpers/request-capture');

const functionSource = (file, name) => {
  const source = fs.readFileSync(runtime(file), 'utf8').replace(/\r\n/g, '\n');
  const start = source.indexOf(`function ${name}(`);
  assert.ok(start >= 0, name);
  return source.slice(start, source.indexOf('\n}\n', start) + 3);
};
const settleSeriesRequests = async () => { for (let turn = 0; turn < 20; turn += 1) await new Promise(setImmediate); };
const seriesRequestShape = (url) => {
  const parsed = new URL(url, 'http://localhost');
  return [parsed.pathname, parsed.searchParams.get('series'), parsed.searchParams.get('artist')];
};

// A page at `href` showing `view`, with the real request owners and series openers.
function seriesPage(href, view = {}) {
  const fixture = createGalleryRefreshContext();
  const { context } = fixture;
  useRealViewUrls(context);
  context.window.location.href = href;
  context.state.gallery = {};
  context.state.ui = { ...(context.state.ui || {}) };
  context.state.view = { surface: { active: 'albums' }, query: '', selected_artist: '', payload_tier: 'full', ...view };
  context.closeTrackModal = () => {};
  fixture.modes = [];
  context.setLibraryNavigationMode = (mode) => { fixture.modes.push(mode); context.state.ui.libraryNavigationMode = mode; };
  for (const [file, name] of [['bootstrap-gallery-event-handlers.js', 'isMountedViewSettled'],
    ['gallery-main-interactions.js', 'openLinkedGallery'], ['gallery-main-interactions.js', 'openArtistGallery'],
    ['gallery-main-interactions.js', 'openSeriesGallery'], ['gallery-main-interactions.js', 'openSeriesViewFromLocation']]) {
    vm.runInContext(functionSource(file, name), context);
  }
  const capture = createRequestCapture(url => jsonResponse({
    surface: { active: 'albums' }, selected_series: new URL(url, 'http://localhost').searchParams.get('series') || '',
    artist_groups: [], payload_tier: 'full',
  }));
  context.fetch = capture.fetch;
  return { ...fixture, capture };
}

async function seriesPass(page, action) {
  const before = page.capture.requests.length;
  await action();
  await settleSeriesRequests();
  return page.capture.urls().slice(before);
}

test('request capture: a series link opens its gallery once per click, and the series already shown stays', async () => {
  // The series already on screen stays, clicked any number of times: only its tree is brought up.
  const shown = seriesPage(`http://localhost/albums?series=${CENDREL}`, { selected_series: CENDREL });
  assert.deepEqual(await seriesPass(shown, () => {
    for (let click = 0; click < 3; click += 1) shown.context.openSeriesGallery(CENDREL);
  }), []);
  // Only the side bar's mode changes; the tree follows a series that opens from the main panel by itself.
  assert.deepEqual(shown.modes, ['series', 'series', 'series']);
  await measureInteractionContract('js:runtime/gallery-main-interactions.js#navigate', {
    setup: () => ({ page: seriesPage('http://localhost/albums') }),
    async act({ page }, pass) {
      const requests = await seriesPass(page, () => page.context.openSeriesGallery(FEATURED));
      // The first click loads the series; clicked again, the series it left on screen stays.
      assert.deepEqual(requests.map(seriesRequestShape), pass === 1 ? [['/view-data', FEATURED, null]] : []);
      return { requests };
    },
  });
});

test('request capture: a Series view address opens its series once, and a shown series stays', async () => {
  // A page that already shows a series opens nothing more.
  const shown = seriesPage(`http://localhost/albums?series=${CENDREL}`, { selected_series: CENDREL });
  assert.deepEqual(await seriesPass(shown, () => shown.context.openSeriesViewFromLocation()), []);
  await measureInteractionContract('js:runtime/gallery-main-interactions.js#openSeriesViewFromLocation', {
    setup: () => ({ page: seriesPage(`http://localhost/albums?series=${CENDREL}`) }),
    async act({ page }, pass) {
      const requests = await seriesPass(page, () => page.context.openSeriesViewFromLocation());
      // The unsearched first render opens the address's series; once it is shown, nothing more.
      assert.deepEqual(requests.map(seriesRequestShape), pass === 1 ? [['/view-data', CENDREL, null]] : []);
      return { requests };
    },
  });
  // An address without a series opens nothing.
  const plain = seriesPage('http://localhost/albums');
  assert.deepEqual(await seriesPass(plain, () => plain.context.openSeriesViewFromLocation()), []);
});

test('request capture: a credited artist link opens that artist\'s gallery once, and the artist already shown stays', async () => {
  // A card's or Album Details' credited name opens that artist's gallery in the Artists tree.
  const shown = seriesPage('http://localhost/albums?artist=Ada%20North', { selected_artist: 'Ada North' });
  shown.context.state.ui.libraryNavigationMode = 'series';
  assert.deepEqual(await seriesPass(shown, () => {
    for (let click = 0; click < 3; click += 1) shown.context.openArtistGallery('Ada North');
  }), []);
  assert.equal(shown.context.state.ui.libraryNavigationMode, 'artists');
  const page = seriesPage(`http://localhost/albums?series=${CENDREL}`, { selected_series: CENDREL });
  assert.deepEqual((await seriesPass(page, () => page.context.openArtistGallery('Ben Sol'))).map(seriesRequestShape),
    [['/view-data', null, 'Ben Sol']]);
});
