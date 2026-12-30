const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');

const searchToolbarUrl = pathToFileURL(path.join(
  __dirname,
  '..',
  'e2e',
  'poms',
  'searchToolbar.js',
)).href;

test('search and gallery settlement use section headings and the owning single-artist GalleryBar only', async () => {
  const { SearchToolbar } = await import(searchToolbarUrl);
  const { GalleryPage } = await import(new URL('./galleryPage.js', searchToolbarUrl));
  const { ScanPage } = await import(new URL('./scanPage.js', searchToolbarUrl));
  for (const headingSelector of [
    SearchToolbar.prototype.artistHeadingSelector,
    GalleryPage.prototype.artistHeadingSelector,
    ScanPage.prototype.galleryHeadingSelector,
  ]) {
    const selectors = headingSelector.split(', ');
    assert.deepEqual(selectors, [
      '#artist-groups .artist-name',
      '[data-gallery-bar][data-gallery-context-kind="single-artist"] [data-gallery-context-name]',
    ]);
    for (const excludedContext of ['gallery', 'family', 'artist']) {
      assert.equal(selectors.some(selector => selector.includes(`data-gallery-context-kind="${excludedContext}"`)), false);
    }
  }
});

for (const barShown of [false, true]) {
  test(`a search without a result ${barShown ? 'never settles while the Gallery bar still shows' : 'settles over a hidden Gallery bar that keeps'} the last artist`, async () => {
    const { SearchToolbar } = await import(searchToolbarUrl);
    const texts = {
      '#library-loader-title': 'Nothing found',
      '#library-loader-status': 'No artists, albums, or tracks matched your search.',
    };
    const toolbar = Object.create(SearchToolbar.prototype, {
      productionViewObserver: { value: { read: () => ({
        activeRequestCount: 0, pendingPayloadReadCount: 0, stateRevision: 1, latestFullPayload: { query: 'nothing' },
      }) } },
      input: { value: { inputValue: async () => 'nothing' } },
      page: { value: {
        url: () => 'http://localhost/?q=nothing',
        evaluate: async () => ({ query: 'nothing', surface: 'albums', artists: [], sidebarArtists: [] }),
        locator: selector => ({
          isVisible: async () => selector === '#library-loader',
          textContent: async () => texts[selector] || '',
          allTextContents: async () => (selector.includes('data-gallery-context-name')
            && (barShown || !selector.includes(':visible')) ? ['Previous Artist'] : []),
        }),
      } },
    });
    const settled = toolbar.waitForQuerySettled('nothing', { timeout: 200 });
    if (barShown) await assert.rejects(settled, /"canonicalApplied":false/);
    else await settled;
  });
}

test('settled search query prefers the current runtime view after a local clear', async () => {
  const { resolveCurrentCanonicalQuery } = await import(searchToolbarUrl);

  assert.equal(resolveCurrentCanonicalQuery('Joseph', ''), '');
  assert.equal(resolveCurrentCanonicalQuery('Joseph', 'Neal Morse'), 'Neal Morse');
  assert.equal(resolveCurrentCanonicalQuery('Joseph', null), 'Joseph');
});

test('settled search canonical evidence follows local query and family-filter transitions', async () => {
  const { resolveCurrentCanonicalView } = await import(searchToolbarUrl);
  const networkPayload = {
    query: 'Ария',
    surface: { active: 'albums' },
    artist_groups: [{ artist: 'Ария', albums: [{ name: 'Герой асфальта' }] }],
  };

  assert.deepEqual(resolveCurrentCanonicalView(networkPayload, {
    query: '',
    surface: 'albums',
    artists: ['Виталий Дубинин'],
  }), {
    query: '',
    surface: 'albums',
    artists: ['Виталий Дубинин'],
  });

  assert.deepEqual(resolveCurrentCanonicalView(networkPayload, {
    query: 'Ария',
    surface: 'albums',
    artists: ['Виталий Дубинин'],
  }), {
    query: 'Ария',
    surface: 'albums',
    artists: ['Виталий Дубинин'],
  });
  assert.deepEqual(resolveCurrentCanonicalView(networkPayload, null), {
    query: 'Ария', surface: 'albums', artists: ['Ария'],
  });
  assert.deepEqual(resolveCurrentCanonicalView(networkPayload, {
    query: 'Ария', surface: 'albums', artists: [],
  }), { query: 'Ария', surface: 'albums', artists: [] });
});


test('Home settlement uses the preserved runtime sidebar when the latest response omits it', async () => {
  const { resolveCurrentCanonicalSidebar, hasAppliedCanonicalSidebar } = await import(searchToolbarUrl);
  const payload = { query: '', surface: { active: 'albums' } };
  const runtime = { query: '', surface: 'home', sidebarArtists: ['Neal Morse', 'The Neal Morse Band'] };
  const canonical = resolveCurrentCanonicalSidebar(payload, runtime);
  const settled = { loaderVisible: false, payloadPresent: true, settledEmpty: false };
  assert.deepEqual(canonical, runtime.sidebarArtists);
  assert.equal(hasAppliedCanonicalSidebar(canonical, [...canonical], settled), true);
  assert.equal(hasAppliedCanonicalSidebar(canonical, [], settled), false);
  assert.equal(hasAppliedCanonicalSidebar(canonical, ['Neal Morse'], settled), false);
  assert.equal(hasAppliedCanonicalSidebar(canonical, ['Neal Morse', 'Stale Artist'], settled), false);
  assert.equal(hasAppliedCanonicalSidebar(canonical, [...canonical].reverse(), settled), false);
});

test('Home sidebar observation preserves explicit runtime clearing and real empty-state guards', async () => {
  const { resolveCurrentCanonicalSidebar, hasAppliedCanonicalSidebar } = await import(searchToolbarUrl);
  const payload = { artists_sidebar: [{ artist: 'Old Artist' }] };
  assert.deepEqual(resolveCurrentCanonicalSidebar(payload, null), ['Old Artist']);
  assert.deepEqual(resolveCurrentCanonicalSidebar(payload, { sidebarArtists: [] }), []);
  assert.equal(hasAppliedCanonicalSidebar([], [], { loaderVisible: true, payloadPresent: true }), false);
  assert.equal(hasAppliedCanonicalSidebar([], [], { loaderVisible: false, payloadPresent: false }), false);
  assert.equal(hasAppliedCanonicalSidebar([], ['Stale Artist'], { loaderVisible: false, payloadPresent: true }), false);
});


test('local clear settlement reads supported current-view family base groups without mutating state', async () => {
  const { readRuntimeCanonicalView, resolveCurrentCanonicalView } = await import(searchToolbarUrl);
  const { hasAppliedCanonicalArtistSurface } = await import(new URL('../helpers/productionViewObserver.js', searchToolbarUrl));
  const runtime = {
    view: { query: '', surface: { active: 'albums' }, selected_artist: 'Primary',
      artist_groups: [{ artist: 'Primary' }],
      related_filter_base_primary_groups: [{ artist: 'Primary' }],
      related_filter_base_family_groups: [{ artist: 'Family', albums: [{ name: 'Retained' }] }],
    },
    ui: { viewStateRevision: 1 }, busy: false,
  };
  const before = JSON.stringify(runtime);
  assert.equal(typeof readRuntimeCanonicalView, 'function');
  const snapshot = readRuntimeCanonicalView(runtime);
  const canonical = resolveCurrentCanonicalView({ query: 'Primary', artist_groups: [{ artist: 'Primary' }] }, snapshot);
  assert.deepEqual(canonical.artists, ['Primary', 'Family']);
  assert.equal(hasAppliedCanonicalArtistSurface(canonical.artists, ['Family']), true);
  assert.equal(hasAppliedCanonicalArtistSurface(canonical.artists, ['Unrelated']), false);
  assert.equal(hasAppliedCanonicalArtistSurface(canonical.artists, []), false);
  assert.equal(JSON.stringify(runtime), before);
});

test('runtime canonical evidence rejects unrelated gallery cache scope and query', async () => {
  const { readRuntimeCanonicalView } = await import(searchToolbarUrl);
  assert.equal(typeof readRuntimeCanonicalView, 'function');
  for (const cache of [
    { relatedFilterBaseArtist: 'Other owner', relatedFilterBaseQuery: '' },
    { relatedFilterBaseArtist: 'Primary', relatedFilterBaseQuery: 'old query' },
    { relatedFilterBaseArtist: 'Primary', relatedFilterBaseQuery: '', accountId: 'foreign', libraryId: 'foreign' },
  ]) {
    const snapshot = readRuntimeCanonicalView({
      view: { query: '', selected_artist: 'Primary', artist_groups: [{ artist: 'Primary' }] },
      gallery: { ...cache, relatedFilterBaseFamilyGroups: [{ artist: 'Foreign cache' }] },
    });
    assert.deepEqual(snapshot.artists, ['Primary']);
  }
});
