'use strict';
// Clocks of the performance cases that end on the right thing: the gallery that is shown, and a start-up end read on
// the page's own clock.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');

// The selected-artist gallery check, run against a stand-in page.
async function selectedArtistGalleryCheck(pageState, artist, options) {
  const { GalleryActions } = await import(pathToFileURL(path.join(__dirname, '..', 'e2e', 'actions', 'galleryActions.js')).href);
  let check;
  await GalleryActions.prototype.waitForSelectedArtistGallery.call({
    galleryPage: { artistHeadingSelector: 'heading', waitForPageCondition: async (callback, _options, selectors) => { check = () => callback(selectors); } },
  }, artist, options);
  const previous = { document: globalThis.document, location: globalThis.location };
  globalThis.document = {
    querySelectorAll: (selector) => (selector === 'heading' ? pageState.headings.map((textContent) => ({ textContent })) : []),
    querySelector: (selector) => (selector.includes('album-card') ? (pageState.cards ? {} : null)
      : selector.includes('artist-link.active') ? (pageState.activeRow ? { textContent: pageState.activeRow } : null) : null),
  };
  globalThis.location = { search: pageState.search || '' };
  try {
    return check();
  } finally {
    globalThis.document = previous.document;
    globalThis.location = previous.location;
  }
}

test('a first artist clicked from All Artists is not ready while the All Artists gallery still shows', async () => {
  // All Artists, a moment after the click: the tree row is selected, the old gallery still shows every artist.
  const allArtists = { headings: ['Fixture Artist A', 'Fixture Artist B'], cards: true, activeRow: 'Fixture Artist A' };
  const ownGallery = { headings: ['Fixture Artist A'], cards: true, activeRow: 'Fixture Artist A' };
  assert.equal(await selectedArtistGalleryCheck(allArtists, 'Fixture Artist A', { timeout: 1 }), true, 'the plain check passes on the old gallery');
  assert.equal(await selectedArtistGalleryCheck(allArtists, 'Fixture Artist A', { timeout: 1, requireExclusiveView: true }), false);
  assert.equal(await selectedArtistGalleryCheck(ownGallery, 'Fixture Artist A', { timeout: 1, requireExclusiveView: true }), true);

  const source = require('node:fs').readFileSync(path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary', 'coldStartFirstPage.spec.js'), 'utf8');
  assert.match(source, /waitForSelectedArtistGallery\(firstArtist, \{ requireShownGallery: true, timeout: 120000 \}\)/u);
});

// A clock can also be wrong without a late wait: timed by the test process around a wait on the page, it reads
// how long the page took to answer. The All Artists start-up ends are read on the page's clock instead.
function startupHydrationClocks(source) {
  const from = source.indexOf('export async function measureStartupSidebarHydration');
  const body = source.slice(from, source.indexOf('\nexport ', from + 1));
  return {
    body,
    timedByTheTestProcess: /measureActionTime\([\s\S]{0,120}?waitForSidebar(?:FullyHydrated|AndAllArtistsCountSynchronized)\(/u.test(body),
    readOnThePage: /fullSidebarMs = [^\n]*sinceEntryMs\(/u.test(body) && /fullCountSynchronizedMs = [^\n]*sinceEntryMs\(/u.test(body)
      && /end\.seenAtMs - entry\.seenAtMs/u.test(body),
  };
}

test('the All Artists start-up ends are read on the page\'s clock, never timed by the test process around a page wait', () => {
  const before = startupHydrationClocks(`
export async function measureStartupSidebarHydration(galleryActions, navigationPanelActions) {
  const fullSidebarMsPromise = measureActionTime(
    async () => {},
    async () => navigationPanelActions.waitForSidebarFullyHydrated(),
  );
}
export function next() {}`);
  assert.deepEqual([before.timedByTheTestProcess, before.readOnThePage], [true, false], 'the rule sees the old way');

  const helper = require('node:fs').readFileSync(
    path.join(__dirname, '..', 'e2e', 'helpers', 'allArtistsResponsivenessHelpers.js'), 'utf8',
  );
  const now = startupHydrationClocks(helper);
  assert.ok(now.body.length > 200, 'the start-up measurement is still where this rule looks');
  assert.deepEqual([now.timedByTheTestProcess, now.readOnThePage], [false, true]);
});
