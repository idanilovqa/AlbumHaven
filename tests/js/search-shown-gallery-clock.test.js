'use strict';
// The page's own clock of a search (artist-family, searchGalleryShownMs): Enter in the search field to the first
// frame that shows the searched artist's gallery, run here against a stand-in page.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const clockModule = import('../e2e/syntheticLargeLibrary/searchShownGalleryClock.js');
const SELECTORS = { shownArtist: 'Artist A', shownQuery: 'artist a' };

async function standInPage() {
  const { armSearchShownGalleryClock } = await clockModule;
  const page = { now: 0, shown: false, frames: [], listeners: new Set() };
  const context = vm.createContext({
    state: { ui: {}, view: { query: '', selected_artist: 'Artist A' } },
    window: {},
    performance: { now: () => page.now },
    requestAnimationFrame: (callback) => page.frames.push(callback),
    addEventListener: (type, listener) => page.listeners.add(listener),
    removeEventListener: (type, listener) => page.listeners.delete(listener),
    galleryShown: () => {
      page.now += 2;
      return page.shown;
    },
  });
  vm.runInContext(`(${armSearchShownGalleryClock})(${JSON.stringify({ searchInputSelector: '#field', gallerySelectors: SELECTORS })}, galleryShown)`, context);
  page.state = context.state;
  page.finish = () => ({ ...context.window.albumHavenSearchShownClock.finish() });
  page.key = (key, selector, timeStamp) => {
    for (const listener of [...page.listeners]) listener({ key, timeStamp, target: { matches: (wanted) => wanted === selector } });
  };
  page.frame = (now) => {
    page.now = now;
    for (const callback of page.frames.splice(0)) callback();
  };
  return page;
}

test('the clock runs from Enter in the search field to the first frame that shows the searched gallery', async () => {
  const page = await standInPage();
  page.key('n', '#field', 5);
  page.key('Enter', '#other', 6);
  assert.equal(page.frames.length, 0, 'neither typing nor Enter elsewhere starts it');
  page.key('Enter', '#field', 10);
  page.shown = true;
  page.frame(20);
  page.state.view = { query: 'artist a', selected_artist: 'Artist A' };
  page.state.ui.pendingViewTransition = {};
  page.frame(40);
  page.state.ui.pendingViewTransition = null;
  page.shown = false;
  page.frame(60);
  page.shown = true;
  page.frame(75);
  page.key('Enter', '#field', 80);
  page.frame(90);
  // The gallery is read only once the searched view is applied: at 60 and 75.
  assert.deepEqual(page.finish(), { submittedAt: 10, shownAt: 77, galleryReads: 2, galleryReadMs: 4 });
  assert.equal(page.listeners.size, 0);
});

test('a clock that never saw Enter or the gallery is an error, not a time', async () => {
  const { startSearchShownGalleryClock } = await clockModule;
  const pageObjects = { artist: 'Artist A', query: 'artist a', galleryPage: { albumCard: {} }, searchToolbar: { inputSelector: '#field' } };
  const finishWith = async (stamps) => {
    let calls = 0;
    const clock = await startSearchShownGalleryClock({ evaluate: async () => (calls++ ? stamps : undefined) }, pageObjects);
    return clock.finish();
  };
  assert.deepEqual(await finishWith({ submittedAt: 10, shownAt: 75, galleryReads: 2, galleryReadMs: 4 }), { shownMs: 65, galleryReads: 2, galleryReadMs: 4 });
  await assert.rejects(finishWith({ submittedAt: null, shownAt: null }), /did not end/u);
  await assert.rejects(finishWith({ submittedAt: 10, shownAt: null }), /did not end/u);

  const page = await standInPage();
  page.key('Enter', '#field', 10);
  assert.equal(page.finish().shownAt, null);
  page.state.view = { query: 'artist a', selected_artist: 'Artist A' };
  page.shown = true;
  page.frame(20);
  assert.equal(page.frames.length, 0, 'a finished clock stops looking');
});

test('artist-family records the shown gallery beside its unchanged searchGalleryReadyMs', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary', 'artistFamilyResponsiveness.spec.js'), 'utf8');
  assert.match(source, /key: 'recorded-measure',[\s\S]{0,120}?timingMs: searchGalleryShownMs,\s+details: \{ metricId: 'artist-family-local-managed-chrome\.searchGalleryShownMs', \.\.\.clockReads \}/u);
  // Armed before the search and read after the older clock has stopped.
  assert.match(source, /await startSearchShownGalleryClock\([\s\S]*?let searchSubmittedAt = 0;[\s\S]*?return Date\.now\(\) - searchSubmittedAt;\s+\},\s+\);[\s\S]*?await searchShownClock\.finish\(\)/u);
});
