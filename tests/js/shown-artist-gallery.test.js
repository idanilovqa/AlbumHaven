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
async function shownGalleryCheck({ headings, cards = 1, hidden = false, view, pendingViewTransition = false }, artist, options = {}) {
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
        check = () => callback(selectors);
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

test('a clock that ends on the selected artist\'s gallery asks for the shown gallery or the exclusive one', () => {
  const directory = path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary');
  const sites = {
    'coldStartFirstPage.spec.js': [/waitForSelectedArtistGallery\(firstArtist, \{ requireShownGallery: true, timeout: 120000 \}\)/u],
    'selectedArtist.spec.js': [/waitForSelectedArtistGallery\(selectedArtist, \{ requireShownGallery: true, timeout: 120000 \}\)/u],
    'notificationHistoryPerformance.spec.js': [
      /waitForSelectedArtistGallery\('Neal Morse', \{ requireShownGallery: true, timeout: 60000 \}\)/u,
      /waitForSelectedArtistGallery\(TREE_SELECTION_ARTIST, \{ requireShownGallery: true \}\)/u,
    ],
    'searchBrowse.spec.js': [/(?:waitForSelectedArtistGallery\(searchQuery, \{\s+requireShownGallery: true,[\s\S]*?){2}/u],
  };
  for (const [file, patterns] of Object.entries(sites)) {
    const source = fs.readFileSync(path.join(directory, file), 'utf8');
    for (const pattern of patterns) assert.match(source, pattern, file);
  }
});
