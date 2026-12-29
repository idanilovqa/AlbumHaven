'use strict';
// The shown-gallery requirement of waitForSelectedArtistGallery: the awaited artist's gallery is the one on screen.
// While the app loads a view it hides the gallery scroller (display: none), so everything in it has an empty box;
// the plain check reads only whether elements exist and so passes on the gallery being replaced.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const galleryActionsModule = import('../e2e/actions/galleryActions.js');
const BOX = { left: 20, top: 120, right: 220, bottom: 320, width: 200, height: 200 };
const EMPTY = { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };

class FakeElement {
  constructor(bounds, textContent = '') {
    this.bounds = bounds;
    this.textContent = textContent;
    this.classList = { contains: () => false };
  }

  getBoundingClientRect() { return this.bounds; }

  getAttribute() { return ''; }
}
class FakeImageElement extends FakeElement {
  complete = false;

  naturalWidth = 0;
}

// The check exactly as waitForSelectedArtistGallery hands it to the page, run against a stand-in page.
async function shownGalleryCheck({ headings, cards = 1, hidden = false, view, pendingViewTransition = false }, artist, options = {}, extra = {}) {
  const { GalleryActions, readVisibleGalleryCoverReadiness } = await galleryActionsModule;
  let check;
  await GalleryActions.prototype.waitForSelectedArtistGallery.call({
    galleryPage: {
      artistHeadingSelector: 'heading',
      galleryScrollSelector: 'scroller',
      albumCard: {
        cardSelector: 'card', coverImageWithinCardSelector: 'image', coverPlaceholderWithinCardSelector: 'placeholder',
        emptyArtboxWithinCardSelector: 'artbox', titleButtonSelector: 'title',
      },
      waitForPageCondition: async (callback, _options, selectors) => {
        assert.equal(callback, readVisibleGalleryCoverReadiness, 'the covers wait\'s own reader decides what is shown');
        check = () => callback({ ...selectors, ...extra });
      },
    },
  }, artist, { requireShownGallery: true, ...options });
  const bounds = hidden ? EMPTY : BOX;
  const cardElements = Array.from({ length: cards }, () => Object.assign(new FakeElement(bounds), {
    querySelector: (selector) => (selector === 'image' ? new FakeImageElement(bounds) : selector === 'title' ? { textContent: 'Fixture Album' } : null),
  }));
  const previous = Object.fromEntries(['document', 'HTMLElement', 'HTMLImageElement', 'state'].map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  Object.assign(globalThis, {
    HTMLElement: FakeElement,
    HTMLImageElement: FakeImageElement,
    document: {
      querySelector: (selector) => (selector === 'scroller' ? new FakeElement(hidden ? EMPTY : { left: 0, top: 100, right: 600, bottom: 500, width: 600, height: 400 }) : null),
      querySelectorAll: (selector) => (selector === 'card' ? cardElements
        : selector === 'heading' ? headings.map((name) => new FakeElement(bounds, ` ${name} `)) : []),
    },
    state: view === undefined ? undefined : { view, ui: { pendingViewTransition } },
  });
  try {
    return check();
  } finally {
    for (const [key, descriptor] of Object.entries(previous)) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  }
}

const A = 'Fixture Artist A';

test('the shown-gallery check passes on the artist\'s own shown gallery, with one heading or with family sections', async () => {
  assert.equal(await shownGalleryCheck({ headings: [A], view: { selected_artist: A } }, A), true);
  assert.equal(await shownGalleryCheck({ headings: ['Fixture Artist B', A, 'Fixture Artist C'], cards: 3, view: { selected_artist: A } }, A), true);
  // A search that the app answered with this artist's gallery: the applied view carries the query.
  assert.equal(await shownGalleryCheck({ headings: [A], view: { selected_artist: '', query: 'fixture a' } }, A, { queryValue: 'fixture a' }), true);
});

test('the shown-gallery check fails on the old gallery hidden for the load, though it still holds the heading and cards', async () => {
  const loading = { headings: [A, 'Fixture Artist B'], cards: 4, hidden: true, view: { selected_artist: '' }, pendingViewTransition: true };
  assert.equal(await shownGalleryCheck(loading, A), false);
  // Hidden alone is enough, whatever the app's state says.
  assert.equal(await shownGalleryCheck({ ...loading, view: { selected_artist: A }, pendingViewTransition: false }, A), false);
});

test('the shown-gallery check fails on a shown gallery that lacks the artist\'s heading or has no card yet', async () => {
  assert.equal(await shownGalleryCheck({ headings: ['Fixture Artist B'], view: { selected_artist: A } }, A), false);
  assert.equal(await shownGalleryCheck({ headings: [A], cards: 0, view: { selected_artist: A } }, A), false);
});

test('the shown-gallery check fails while a view load is pending or when the applied view is another one', async () => {
  // A load whose answer the app discarded puts the old gallery back on screen with the new row selected.
  assert.equal(await shownGalleryCheck({ headings: [A, 'Fixture Artist B'], view: { selected_artist: '' } }, A), false);
  assert.equal(await shownGalleryCheck({ headings: [A, 'Fixture Artist B'], view: { selected_artist: 'Fixture Artist B' } }, A), false);
  assert.equal(await shownGalleryCheck({ headings: [A], view: { selected_artist: A }, pendingViewTransition: true }, A), false);
  assert.equal(await shownGalleryCheck({ headings: [A], view: undefined }, A), false);
});

test('a shown-gallery wait that times out says which condition did not hold', async () => {
  const { GalleryActions, readVisibleGalleryCoverReadiness } = await galleryActionsModule;
  const failed = { scrollerShown: true, visibleCards: 4, headingShown: true, loadPending: false, appliedArtist: '', appliedQuery: '' };
  const galleryPage = {
    artistHeadingSelector: 'heading', galleryScrollSelector: 'scroller', albumCard: {},
    waitForPageCondition: async () => { throw new Error('Timeout 1ms exceeded.'); },
    page: { evaluate: async (callback, selectors) => {
      assert.equal(callback, readVisibleGalleryCoverReadiness);
      assert.equal(selectors.snapshot, true);
      return failed;
    } },
  };
  await assert.rejects(
    GalleryActions.prototype.waitForSelectedArtistGallery.call({ galleryPage }, A, { requireShownGallery: true, timeout: 1 }),
    (error) => {
      assert.match(error.message, /^The shown gallery of "Fixture Artist A" was not reached: the app's applied view is not this artist \(artist "", query ""\)\. /u);
      assert.match(error.message, /"visibleCards":4/u);
      assert.match(error.cause.message, /Timeout/u);
      return true;
    },
  );
  Object.assign(failed, { scrollerShown: false, visibleCards: 0, headingShown: false, loadPending: true, appliedArtist: A });
  await assert.rejects(
    GalleryActions.prototype.waitForSelectedArtistGallery.call({ galleryPage }, A, { requireShownGallery: true, timeout: 1 }),
    /was not reached: the gallery is hidden; no album card is visible in it; the artist's heading has no box; a view load is pending\. /u,
  );
  // The snapshot the message is built from is the reader's own.
  assert.deepEqual(await shownGalleryCheck({ headings: [A], cards: 2, view: { selected_artist: A, query: '' } }, A, {}, { snapshot: true }), {
    scrollerShown: true, visibleCards: 2, headingShown: true, loadPending: false, appliedArtist: A, appliedQuery: '',
  });
});

test('a clock that ends on the selected artist\'s gallery asks for the shown gallery or the exclusive one', () => {
  const directory = path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary');
  const sites = {
    'coldStartFirstPage.spec.js': [/waitForSelectedArtistGallery\(firstArtist, \{ requireShownGallery: true, timeout: 120000 \}\)/u],
    'selectedArtist.spec.js': [/waitForSelectedArtistGallery\(selectedArtist, \{ requireShownGallery: true, timeout: 120000 \}\)/u],
    'notificationHistoryPerformance.spec.js': [
      /waitForSelectedArtistGallery\('Neal Morse', \{ requireShownGallery: true, timeout: 60000 \}\)/u,
      /waitForSelectedArtistGallery\(TREE_SELECTION_ARTIST, \{ requireShownGallery: true \}\)/u,
    ],
    'allArtistsResponsiveness.spec.js': [
      // selectedArtistGalleryMs keeps the end its budget was set for; the shown gallery is a measure of its own,
      // from the same start, written for the recorded maxima and judged by no budget yet.
      /\[selectedArtistSelectionMs, selectedArtistGalleryMs\] = await Promise\.all\(\[\s+endOf\(navigationPanelActions\.waitForSidebarSelection\(selectedArtistName, \{ timeout: 60000 \}\)\),\s+endOf\(galleryActions\.waitForSelectedArtistGallery\(selectedArtistName, \{ timeout: 60000 \}\)\),\s+selectSidebarArtistAtAndVerify\([^;]+\),\s+\]\);\s+await galleryActions\.waitForSelectedArtistGallery\(selectedArtistName, \{ requireShownGallery: true, timeout: 60000 \}\);\s+selectedArtistShownGalleryMs = performance\.now\(\) - selectedArtistStartedAt;/u,
      /await allArtistsLocalReport\.recordTimingCheckpoint\(\{\s+key: 'recorded-measure',[\s\S]{0,200}?timingMs: selectedArtistShownGalleryMs,[\s\S]{0,200}?metricId: 'all-artists-local-managed-chrome\.selectedArtistShownGalleryMs'/u,
    ],
    'searchBrowse.spec.js': [/(?:waitForSelectedArtistGallery\(searchQuery, \{\s+requireShownGallery: true,[\s\S]*?){2}/u],
  };
  for (const [file, patterns] of Object.entries(sites)) {
    const source = fs.readFileSync(path.join(directory, file), 'utf8');
    for (const pattern of patterns) assert.match(source, pattern, file);
  }
  assert.doesNotMatch(fs.readFileSync(path.join(directory, 'allArtistsResponsiveness.spec.js'), 'utf8'), /measures: \['selectedArtistGalleryMs'\]/u,
    'the measure is taken as it always was: its run names no method change for it');
  // The rule for every performance spec: a clock read in the statement right after this wait ends on the shown
  // gallery (or the exclusive one), or the same test also takes that end as its own measure: the same artist, the
  // clock's name with "ShownGallery" for "Gallery".
  const endsAClock = /waitForSelectedArtistGallery\(([^;]*)\);\s*\n\s*([\w.]+)Ms\s*=\s*(?:performance|Date)\.now\(\)/gu;
  const strong = (options) => /require(?:Shown|Exclusive)(?:Gallery|View): true/u.test(options);
  const weak = (source) => [...source.matchAll(endsAClock)].filter((match) => {
    if (strong(match[1])) return false;
    const artist = match[1].split(',')[0].trim();
    const sibling = `${match[2].replace(/Gallery$/u, 'ShownGallery')}Ms`;
    return !/Gallery$/u.test(match[2])
      || ![...source.matchAll(endsAClock)].some((other) => strong(other[1]) && other[1].split(',')[0].trim() === artist && `${other[2]}Ms` === sibling);
  });
  const plain = 'await a.waitForSelectedArtistGallery(name, { timeout: 60000 });\n  artistGalleryMs = performance.now() - startedAt;';
  const shown = (artist, clock) => `\nawait a.waitForSelectedArtistGallery(${artist}, { requireShownGallery: true });\n  ${clock} = performance.now() - startedAt;`;
  assert.equal(weak(plain).length, 1, 'the rule sees the weak end');
  assert.equal(weak(plain + shown('name', 'artistShownGalleryMs')).length, 0, 'a sibling measure that ends on the shown gallery answers it');
  assert.equal(weak(plain + shown('other', 'artistShownGalleryMs')).length, 1, 'a shown gallery of another artist does not');
  assert.equal(weak(plain + shown('name', 'coversMs')).length, 1, 'nor a clock that is not its sibling by name');
  for (const file of fs.readdirSync(directory).filter((name) => name.endsWith('.js'))) {
    const found = weak(fs.readFileSync(path.join(directory, file), 'utf8')).map((match) => match[0].replace(/\r/gu, ''));
    assert.deepEqual(found, [], file);
  }
});
