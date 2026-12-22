const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const template = fs.readFileSync(
  path.join(repoRoot, 'music_app', 'templates', 'components', 'navigation-tree-item.html'),
  'utf8',
);
const sources = [
  'music_app/static/js/navigation-tree.js',
  'music_app/static/js/runtime/view-state-helpers.js',
  'music_app/static/js/runtime/browser-navigation-helpers.js',
  'music_app/static/js/runtime/render-markup-helpers.js',
].map(relativePath => fs.readFileSync(path.join(repoRoot, relativePath), 'utf8'));

function loadHelpers() {
  const context = {
    URL,
    URLSearchParams,
    document: {
      getElementById(id) {
        return id === 'navigation-tree-item-template' ? { textContent: template } : null;
      },
    },
    state: { view: {} },
    window: { location: { origin: 'http://localhost:5000' } },
  };
  vm.createContext(context);
  sources.forEach(source => vm.runInContext(source, context));
  return context;
}

function artists(count) {
  return Array.from({ length: count }, (_, index) => ({
    artist: `Artist ${String(index).padStart(4, '0')}`,
    artist_display: `Artist ${String(index).padStart(4, '0')}`,
    count: index + 1,
  }));
}

test('large artist inventories render a bounded selection-aware window', () => {
  const context = loadHelpers();
  const source = artists(6000);
  const selectedArtist = source[4321].artist;
  const windowRange = context.resolveSidebarVirtualWindow(source, {
    selectedArtist,
    forceSelected: true,
  });
  const html = context.buildSidebarHtml({
    surface: { active: 'albums' },
    artist_count: source.length,
    selected_artist: selectedArtist,
    show_all_artists_sidebar_link: true,
  }, source, { virtualWindow: windowRange });

  assert.equal(windowRange.virtualized, true);
  assert.equal(windowRange.end - windowRange.start, 160);
  assert.ok(windowRange.start <= 4321 && windowRange.end > 4321);
  assert.equal((html.match(/data-sidebar-artist=/g) || []).length, 160);
  assert.equal((html.match(/artist-link active/g) || []).length, 1);
  assert.match(html, /data-sidebar-artist="Artist 4321"/);
  assert.match(html, /data-sidebar-virtual-spacer="before"/);
  assert.match(html, /data-sidebar-virtual-spacer="after"/);
  assert.match(html, />6000<\/span>/);
});

test('a library page on screen overrides the default All Artists fallback', () => {
  const coreSource = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'core-state-and-helpers.js'),
    'utf8',
  );
  // Derived from the page on screen, never stored (owner 2026-11-18).
  assert.match(
    coreSource,
    /const selectionSuppressed = Boolean\([^;]*\|\| \(typeof libraryLooseTracksPageOpen === 'function' && libraryLooseTracksPageOpen\(\)\),\s*\);/s,
  );
  assert.match(coreSource, /effectiveAllArtistsActive = !selectionSuppressed && isAllArtistsViewShown\(effectiveView\);/);
  assert.match(coreSource, /selectedArtistOverride:\s*selectionSuppressed\s*\?\s*''/s);
  assert.doesNotMatch(coreSource, /suppressSidebarSelection/);
});

test('All artists is marked only while its gallery is shown, never as the default under another view', () => {
  const context = loadHelpers();
  const source = artists(3);
  const allArtistsRow = (view) => context.buildSidebarHtml(view, source, {})
    .match(/<a [^>]*data-sidebar-all-artists="1"[^>]*>/)[0];
  for (const view of [
    { surface: { active: 'albums' }, selected_series: 'series-mbid-1' },
    { surface: { active: 'albums' }, selected_artist: 'Artist 1' },
    { surface: { active: 'albums' }, query: 'night' },
  ]) {
    const row = allArtistsRow(view);
    assert.doesNotMatch(row, /aria-current|is-selected/, JSON.stringify(view));
  }
  assert.match(allArtistsRow({ surface: { active: 'albums' } }), /aria-current="true"/);
  assert.match(allArtistsRow({ surface: { active: 'albums' }, all_artists_active: true }), /is-selected/);
});

test('scroll position advances the artist window while preserving canonical order', () => {
  const context = loadHelpers();
  const source = artists(6000);
  const first = context.resolveSidebarVirtualWindow(source, { scrollTop: 0, viewportHeight: 720 });
  const later = context.resolveSidebarVirtualWindow(source, { scrollTop: 47000, viewportHeight: 720 });
  const html = context.buildSidebarHtml({ surface: { active: 'albums' } }, source, {
    virtualWindow: later,
  });
  const renderedIndexes = [...html.matchAll(/data-sidebar-virtual-index="(\d+)"/g)]
    .map(match => Number(match[1]));

  assert.equal(first.start, 0);
  assert.ok(later.start > first.start);
  assert.equal(later.end - later.start, 160);
  assert.deepEqual(renderedIndexes, Array.from(
    { length: later.end - later.start },
    (_, offset) => later.start + offset,
  ));
});

test('nearby scroll events retain the mounted artist window', () => {
  const context = loadHelpers();
  const source = artists(6000);
  const current = context.resolveSidebarVirtualWindow(source, {
    scrollTop: 47000,
    viewportHeight: 720,
  });
  const nearby = context.resolveSidebarVirtualWindow(source, {
    scrollTop: 47047,
    viewportHeight: 720,
    previousWindow: current,
  });

  assert.deepEqual(
    { start: nearby.start, end: nearby.end },
    { start: current.start, end: current.end },
  );
});

test('deep windows keep exact spacer geometry for long artist names', () => {
  const context = loadHelpers();
  const source = artists(6000);
  source[4321].artist = 'A very long artist name that remains complete for assistive technology';
  source[4321].artist_display = source[4321].artist;
  const windowRange = context.resolveSidebarVirtualWindow(source, {
    selectedArtist: source[4321].artist,
    forceSelected: true,
  });
  const html = context.buildSidebarHtml({
    surface: { active: 'albums' },
    selected_artist: source[4321].artist,
  }, source, { virtualWindow: windowRange });
  const css = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'css', 'runtime', 'base-layout.css'),
    'utf8',
  );

  assert.match(css, /\.artist-list\[data-sidebar-virtualized='true'\] \.artist-link\s*\{[^}]*height:\s*41px/s);
  // The list is a flex column; a shrinking row breaks the fixed extent the reveal scroll relies on.
  assert.match(css, /\.artist-list\[data-sidebar-virtualized='true'\] \.artist-link\s*\{[^}]*flex-shrink:\s*0/s);
 // Owner 2026-11-18: every tree row truncates, a search's short (unvirtualized) tree like the full one.
 assert.doesNotMatch(css, /(?<!virtualized='true'\] )\.artist-link\s*\{[^}]*height:\s*41px/s);
 assert.match(css, /\.artist-link \.artist-name-label\s*\{[^}]*white-space:\s*nowrap[^}]*text-overflow:\s*ellipsis/s);
  assert.match(html, new RegExp(`data-sidebar-virtual-spacer="before"[^>]*height:${windowRange.start * 47 - 6}px`));
  assert.match(html, new RegExp(`data-sidebar-virtual-spacer="after"[^>]*height:${(source.length - windowRange.end) * 47 - 6}px`));
  assert.match(html, /A very long artist name that remains complete for assistive technology/);
  assert.equal((html.match(/artist-link active/g) || []).length, 1);
});

test('small artist inventories retain full markup without virtual spacers', () => {
  const context = loadHelpers();
  const source = artists(200);
  const windowRange = context.resolveSidebarVirtualWindow(source, {
    scrollTop: 47000,
    viewportHeight: 720,
  });
  const html = context.buildSidebarHtml({ surface: { active: 'albums' } }, source, {
    virtualWindow: windowRange,
  });

  assert.equal(windowRange.virtualized, false);
  assert.equal((html.match(/data-sidebar-artist=/g) || []).length, source.length);
  assert.doesNotMatch(html, /data-sidebar-virtual-spacer=/);
});

test('sidebar scrolling advances the mounted window without changing scroll position', () => {
  const source = artists(6000);
  const coreSource = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'core-state-and-helpers.js'),
    'utf8',
  );
  class FakeElement {
    constructor() {
      this.dataset = {};
      this.listeners = new Map();
      this.scrollTop = 0;
      this.scrollHeight = 300000;
      this.clientHeight = 720;
      this.hidden = false;
    }
    addEventListener(type, listener) { this.listeners.set(type, listener); }
    getBoundingClientRect() { return { top: 0, bottom: 720, width: 240, height: 720 }; }
    querySelector() { return null; }
  }
  const sidebarList = new FakeElement();
  const scrollContainer = new FakeElement();
  sidebarList.closest = () => scrollContainer;
  const ranges = [];
  let signatureCalls = 0;
  const context = {
    appBootstrap: { getInitialView: () => ({ artists_sidebar: source }) },
    document: {
      getElementById: id => id === 'sidebar-list' ? sidebarList : null,
      querySelector: () => null,
      activeElement: null,
    },
    window: { location: { href: 'http://localhost:5000/', origin: 'http://localhost:5000' } },
    HTMLElement: FakeElement,
    URL,
    Intl,
    Map,
    Set,
    console,
  };
  vm.createContext(context);
  vm.runInContext(sources.at(-1), context);
  vm.runInContext(`${coreSource}\n;globalThis.__state = state; globalThis.__renderSidebar = renderSidebar;`, context);
  context.resolveSidebarArtists = () => source;
  context.resolveViewSurface = () => 'albums';
  context.isAllArtistsViewShown = (view) => !view.query && !view.selected_artist && !view.selected_series;
  context.buildSidebarHtml = (_view, _artists, options) => {
    ranges.push({ ...options.virtualWindow });
    return '<span></span>';
  };
  context.buildSidebarStructureSignature = (_artists, options) => {
    signatureCalls += 1;
    return `${options.virtualWindow.start}:${options.virtualWindow.end}`;
  };
  context.applySidebarSelectionMarkup = () => {};
  context.scheduleBrowserAnimationFrame = callback => { callback(); return 1; };

  context.__renderSidebar();
  assert.equal(ranges.at(-1).start, 0);
  assert.equal(typeof scrollContainer.listeners.get('scroll'), 'function');
  scrollContainer.scrollTop = 47000;
  scrollContainer.listeners.get('scroll')();
  assert.ok(ranges.at(-1).start > 0);
  assert.equal(scrollContainer.scrollTop, 47000);
  const renderCount = ranges.length;
  const signatureCount = signatureCalls;
  scrollContainer.scrollTop += 47;
  scrollContainer.listeners.get('scroll')();
  assert.equal(ranges.length, renderCount, 'retained windows must not rebuild or rescan the sidebar');
  assert.equal(signatureCalls, signatureCount, 'retained windows must not recompute the full structure signature');
});

test('window replacement restores keyboard focus to the same artist link', () => {
  const coreSource = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'core-state-and-helpers.js'),
    'utf8',
  );
  const original = {
    closest: selector => selector === '.artist-link' ? original : null,
    getAttribute: name => name === 'data-sidebar-artist' ? 'Focused Artist' : null,
  };
  let focused = false;
  const replacement = {
    getAttribute: name => name === 'data-sidebar-artist' ? 'Focused Artist' : null,
    focus: options => { focused = options?.preventScroll === true; },
  };
  const sidebarList = {
    contains: element => element === original,
    querySelector: () => null,
    querySelectorAll: () => [replacement],
  };
  const context = {
    appBootstrap: { getInitialView: () => ({}) },
    document: { activeElement: original },
    window: { location: { href: 'http://localhost:5000/', origin: 'http://localhost:5000' } },
    URL,
    Intl,
    Map,
    Set,
    console,
  };
  vm.createContext(context);
  vm.runInContext(`${coreSource}\n;globalThis.__capture = captureSidebarFocus; globalThis.__restore = restoreSidebarFocus;`, context);

  const focusIdentity = context.__capture(sidebarList);
  context.__restore(sidebarList, focusIdentity);
  assert.equal(focused, true);
});

test('original-script artists show their romanized name in parentheses and re-render when it arrives (J3)', () => {
  const context = loadHelpers();
  const source = [{ artist: '星門', artist_display: '星門', count: 5 }, { artist: 'Avlen', artist_display: 'Avlen', count: 16 }];
  const before = context.buildSidebarStructureSignature(source);
  context.setRomanizedArtistNames({ '星門': 'Seimon' });
  const html = context.buildSidebarHtml({ surface: { active: 'albums' } }, source, {});
  assert.match(html, /星門 <span class="navigation-tree-label-secondary">\(Seimon\)<\/span>/);
  assert.equal((html.match(/navigation-tree-label-secondary/g) || []).length, 1);
  assert.notEqual(context.buildSidebarStructureSignature(source), before);
  assert.equal(context.romanizedArtistLabel(' 星門 '), '(Seimon)');
  assert.equal(context.romanizedArtistLabel('Avlen'), '');
});

test('the romanized name lookup gives the bare Latin form for hover text (J3)', () => {
  const context = loadHelpers();
  context.setRomanizedArtistNames({ '星門': 'Seimon' });
  assert.equal(context.romanizedArtistName('星門'), 'Seimon');
  assert.equal(context.romanizedArtistName('Кипелов'), '');
});

test('a search with no artist says No match found under a disabled All artists and its separator (owner 2026-11-21)', () => {
  const context = loadHelpers();
  const searched = { surface: { active: 'albums' }, query: 'dragonland', artist_count: 0, show_all_artists_sidebar_link: true };
  const empty = context.buildSidebarHtml(searched, [], {});
  assert.match(empty, /aria-disabled="true"[^>]*data-sidebar-all-artists="1"/);
  assert.doesNotMatch(empty, /<a[^>]*data-sidebar-all-artists="1"[^>]*href=/);
  assert.match(empty, /role="separator" aria-label="Artists"><\/div><p class="navigation-tree-empty" role="status">No match found<\/p>$/);

  const found = context.buildSidebarHtml(searched, artists(2), {});
  assert.doesNotMatch(found, /aria-disabled|No match found/);
  assert.match(found, /role="separator" aria-label="Artists"/, 'All artists keeps the All Loose Tracks separator');
  const browsing = context.buildSidebarHtml({ surface: { active: 'albums' }, show_all_artists_sidebar_link: true }, [], {});
  assert.doesNotMatch(browsing, /No match found|aria-disabled/, 'an empty library without a search is not a failed search');
  assert.notEqual(
    context.buildSidebarStructureSignature([], { view: searched }),
    context.buildSidebarStructureSignature([], { view: { ...searched, query: '' } }),
    'clearing a search with no artist redraws the empty tree',
  );
});

// One sidebar scroll that moves the virtual window. `frameOnly` measures just the
// animation frame the scroll schedules, which renders the new window. `scheduledRender`
// measures instead, after that scroll, the side bar frame a view render schedules
// (scheduleSidebarRender) for a newly selected artist, with the real main-panel owner
// (syncLibraryNavigationToMainPanel) loaded.
async function sidebarWindowScroll(cardinality, { frameOnly = false, scheduledRender = false } = {}) {
  const { countedCollection, createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  const coreSource = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'core-state-and-helpers.js'),
    'utf8',
  );
  const schedulingSource = fs.readFileSync(
    path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', 'browser-scheduling-helpers.js'),
    'utf8',
  );
  {
    const counter = createInteractionCounter();
    class CountedElement {
      constructor() {
        this.dataset = {};
        this.listeners = new Map();
        this.scrollTop = 0;
        this.scrollHeight = cardinality * 47;
        this.clientHeight = 0;
        this.hidden = false;
        this.markup = '';
      }
      set innerHTML(value) {
        counter.count('renderCommits');
        counter.count('domMutations');
        counter.count('markupBytes', value.length);
        this.markup = value;
      }
      get innerHTML() { return this.markup; }
      addEventListener(type, listener) { counter.count('listeners'); this.listeners.set(type, listener); }
      getBoundingClientRect() { return { top: 0, bottom: 720, width: 240, height: 720 }; }
      querySelector() { counter.count('domQueries'); return null; }
      querySelectorAll() { counter.count('domQueries'); return []; }
    }
    const sidebarList = new CountedElement();
    // The structure signature is written to the list on every window change, so its bytes count.
    sidebarList.dataset = new Proxy({}, {
      set(target, property, value) {
        if (property === 'sidebarStructureSignature') counter.count('markupBytes', String(value).length);
        target[property] = value;
        return true;
      },
    });
    const sidebar = new CountedElement();
    sidebar.clientHeight = 720;
    sidebarList.closest = selector => (selector === '.sidebar' ? sidebar : null);
    const frames = [];
    const source = countedCollection(artists(cardinality), counter);
    const context = {
      appBootstrap: { getInitialView: () => ({ surface: { active: 'albums' }, artists_sidebar: source }) },
      document: {
        getElementById(id) {
          if (id === 'sidebar-list') return sidebarList;
          return id === 'navigation-tree-item-template' ? { textContent: template } : null;
        },
        querySelector() { counter.count('domQueries'); return null; },
        activeElement: null,
      },
      window: {
        location: { href: 'http://localhost:5000/', origin: 'http://localhost:5000' },
        requestAnimationFrame(callback) { counter.count('animationFrames'); frames.push(callback); return frames.length; },
      },
      HTMLElement: CountedElement,
      URL,
      URLSearchParams,
      Intl,
      Map,
      Set,
      WeakMap,
      console,
    };
    vm.createContext(context);
    sources.forEach(item => vm.runInContext(item, context));
    vm.runInContext(schedulingSource, context);
    vm.runInContext(`${coreSource}\n;globalThis.__renderSidebar = renderSidebar;`, context);
    if (scheduledRender) {
      for (const owner of ['shell-navigation-drawer.js', 'gallery-refresh-and-status.js']) {
        const ownerPath = path.join(repoRoot, 'music_app', 'static', 'js', 'runtime', owner);
        vm.runInContext(fs.readFileSync(ownerPath, 'utf8'), context, { filename: ownerPath });
      }
    }
    const flushFrames = () => { while (frames.length) frames.shift()(); };
    context.__renderSidebar();
    flushFrames();
    const scroll = sidebar.listeners.get('scroll');
    assert.equal(typeof scroll, 'function');
    sidebar.scrollTop = 200 * 47;
    if (frameOnly) {
      scroll();
      assert.equal(frames.length, 1, 'the scroll schedules one render frame');
    }
    if (scheduledRender) {
      scroll();
      flushFrames();
    }
    const work = await counter.measure(() => {
      if (scheduledRender) vm.runInContext("state.view.selected_artist = 'Artist 0200'; scheduleSidebarRender();", context);
      else if (!frameOnly) scroll();
      flushFrames();
    });
    if (scheduledRender) {
      assert.equal(vm.runInContext('state.ui.libraryNavigationMainPanelKey', context), 'gallery:|Artist 0200|0',
        'the side bar frame follows the newly selected main panel');
      assert.equal(vm.runInContext('state.ui.libraryNavigationMode', context), 'artists', 'the tree stays on Artists');
    }
    const indexes = [...sidebarList.markup.matchAll(/data-sidebar-virtual-index="(\d+)"/g)].map(match => Number(match[1]));
    assert.deepEqual([indexes[0], indexes.length], [160, 160], 'the scroll must mount the window that holds row 200');
    assert.ok(sidebarList.dataset.sidebarStructureSignature.length <= 32, 'the signature names the list, not its artists');
    return work;
  }
}

test('bounded interaction: sidebar window scroll renders only the new window at 14,000 artists', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  await measureScalePair({
    id: 'js:runtime/core-state-and-helpers.js#ensureSidebarVirtualScrollListeners',
    small: 400,
    large: 14000,
    run: sidebarWindowScroll,
    budgets: { itemsVisited: 160, renderCommits: 1, domMutations: 1, markupBytes: 66500, domQueries: 2, animationFrames: 2, listeners: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('bounded interaction: sidebar window render frame renders only the new window at 14,000 artists', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  await measureScalePair({
    id: 'js:runtime/core-state-and-helpers.js#ensureSidebarVirtualScrollListeners#2',
    small: 400,
    large: 14000,
    run: cardinality => sidebarWindowScroll(cardinality, { frameOnly: true }),
    budgets: { itemsVisited: 160, renderCommits: 1, domMutations: 1, markupBytes: 66500, domQueries: 2, animationFrames: 1, listeners: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('bounded interaction: the side bar frame a view render schedules follows the selected artist without re-rendering 14,000 artists', async () => {
  const { measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  await measureScalePair({
    id: 'js:runtime/gallery-refresh-and-status.js#scheduleSidebarRender',
    small: 400,
    large: 14000,
    run: cardinality => sidebarWindowScroll(cardinality, { scheduledRender: true }),
    budgets: { itemsVisited: 0, renderCommits: 0, domMutations: 0, markupBytes: 0, domQueries: 7, animationFrames: 2, listeners: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('the artist tree lists no artist while every gallery source is switched off', () => {
  const context = loadHelpers();
  vm.runInContext(fs.readFileSync(path.join(repoRoot, 'music_app/static/js/runtime/gallery-main-state.js'), 'utf8'), context);
  const view = { artists_sidebar: artists(3) };
  context.state.gallery = { mainState: context.createGalleryMainState({ sources: { main_library: false, hoard: false } }) };
  assert.equal(context.resolveSidebarArtists(view).length, 3, 'the server already scoped a partial filter');
  context.state.gallery.mainState = context.createGalleryMainState({ sources: { main_library: false, hoard: false, new_arrivals: false } });
  assert.equal(context.resolveSidebarArtists(view).length, 0);
  assert.equal(context.resolveSidebarArtists(view, artists(2)).length, 0);
});


// Owner 2026-12-19 (question 13): while the library's tree waits for its first publication, NavigationTree's
// placeholder rows stand under All artists in place of any artist row.
test('a tree still being built keeps the rows the page has, clickable, with placeholder rows under them', () => {
  const context = loadHelpers();
  const view = { surface: { active: 'albums' }, query: '', selected_artist: '', artist_count: 6 };
  const options = { view, allArtistsActiveOverride: true, treeBuilding: true };
  const html = context.buildSidebarHtml(view, [], options);
  assert.match(html, /data-sidebar-all-artists="1"/);
  assert.match(html, /data-navigation-tree-skeleton/);
  assert.doesNotMatch(html, /data-sidebar-artist=/);
  // The start-up preview's rows stay clickable above the placeholders (FTC-GALLERY-STARTUP-008P).
  const preview = context.buildSidebarHtml(view, [{ artist: 'Aardvark', count: 2 }, { artist: 'Beacon', count: 1 }], options);
  assert.match(preview, /data-sidebar-artist="Aardvark"[\s\S]*data-sidebar-artist="Beacon"[\s\S]*data-navigation-tree-skeleton/);
  // A selected page keeps its own artist's row above the placeholders (FTC-GALLERY-PUBLICATION-001).
  const selected = { ...view, selected_artist: 'Northlight' };
  const selectedHtml = context.buildSidebarHtml(selected, [{ artist: 'Northlight', count: 3 }],
    { ...options, view: selected, allArtistsActiveOverride: false });
  assert.match(selectedHtml, /data-sidebar-artist="Northlight"[\s\S]*data-navigation-tree-skeleton/);
  assert.notEqual(
    context.buildSidebarStructureSignature([], options),
    context.buildSidebarStructureSignature([], { ...options, treeBuilding: false }),
    'the placeholder rows are a shape of their own, replaced when the tree arrives',
  );
});
