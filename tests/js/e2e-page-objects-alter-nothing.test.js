const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const repoRoot = path.resolve(__dirname, '..', '..');

// A page object reads the app and drives it as a person does. That it never defines or replaces a property of
// an object the app owns is held by the production parity check (scripts/check-e2e-production-parity.cjs), for
// every evaluate body under tests/e2e; the tests here hold what this page object's own readers do.
const loadPage = () => import('../e2e/poms/mobileTouchFeedbackPage.js').then((module) => module.MobileTouchFeedbackPage.prototype);

// The gallery scroller as the watch sees it: a box, a style attribute on its grid container, and observers.
function standInScroller() {
  const observers = [];
  const previous = globalThis.MutationObserver;
  globalThis.MutationObserver = class {
    constructor(callback) { this.callback = callback; }
    observe(target, options) { observers.push({ target, options, callback: this.callback }); }
  };
  const scroll = { box: { width: 390, height: 700 }, getBoundingClientRect() { return this.box; } };
  const measure = scroll.getBoundingClientRect;
  const container = { style: '', getAttribute: () => container.style };
  return {
    scroll,
    measure,
    observers,
    restore: () => { globalThis.MutationObserver = previous; },
    setStyle(next) {
      const oldValue = container.style;
      container.style = next;
      for (const observer of observers) observer.callback([{ target: container, oldValue }]);
    },
    locator: {
      evaluateHandle: async (pageFunction, argument) => {
        const held = pageFunction(scroll, argument);
        return { evaluate: async (read) => read(held) };
      },
    },
  };
}

test('the hidden-gallery watch only listens: the scroller keeps its own functions and gains no property', async () => {
  const page = await loadPage();
  const gallery = standInScroller();
  try {
    const before = Reflect.ownKeys(gallery.scroll);
    const watch = await page.watchHiddenGalleryPhase.call({ galleryScroll: gallery.locator });
    assert.deepEqual(Reflect.ownKeys(gallery.scroll), before);
    assert.equal(gallery.scroll.getBoundingClientRect, gallery.measure);
    assert.equal(gallery.observers.length, 1);
    assert.equal(gallery.observers[0].target, gallery.scroll);
    assert.deepEqual({ ...gallery.observers[0].options }, {
      subtree: true, attributes: true, attributeFilter: ['style'], attributeOldValue: true,
    });

    // Shown: a visual phase is the grid's own business.
    gallery.setStyle('translate: 0 12px');
    assert.deepEqual(await page.readHiddenGalleryPhase.call({}, watch), []);
    // Hidden behind a phone page: a phase that changes now is the fault the case hunts.
    gallery.scroll.box = { width: 0, height: 0 };
    gallery.setStyle('translate: 0 53px; color: red');
    gallery.setStyle('translate: 0 53px; color: blue');
    gallery.setStyle('');
    const records = await page.readHiddenGalleryPhase.call({}, watch);
    assert.deepEqual(records.map(({ call, from, to }) => ({ call, from, to })), [
      { call: 'applyScrollAnchorVisualPhase', from: '0 12px', to: '0 53px' },
      { call: 'applyScrollAnchorVisualPhase', from: '0 53px', to: '' },
    ]);
    assert.ok(records.every((record) => Number.isInteger(record.atMs)));
  } finally {
    gallery.restore();
  }
});

test('restores that moved the gallery are read from the app\'s own record, the last one even when the ring has dropped it', async () => {
  const page = await loadPage();
  const restored = (sequence, extra = {}) => ({
    sequence, type: 'scroll-anchor-restored', albumKey: 'artist/album', from: 0, scrollTop: 700, offsetTop: 12,
    capturedScrollTop: 700, phaseBefore: 0, phaseAfter: 0, sectionTop: 640, caller: 'restoreScrollAnchor < settle', epoch: 5, ...extra,
  });
  const read = (diagnostics) => page.readGalleryAnchorRestores.call({
    page: {
      evaluate: async (pageFunction) => {
        globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = diagnostics;
        try { return pageFunction(); } finally { delete globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__; }
      },
    },
  });
  assert.deepEqual(await read(undefined), []);
  const inRing = await read({
    events: [{ sequence: 1, type: 'scroll-event' }, restored(2), restored(3, { phaseAfter: 53 })],
    lastByType: { 'scroll-anchor-restored': restored(3, { phaseAfter: 53 }) },
  });
  assert.deepEqual(inRing.map((event) => [event.sequence, event.phaseAfter, event.caller]), [
    [2, 0, 'restoreScrollAnchor < settle'], [3, 53, 'restoreScrollAnchor < settle'],
  ]);
  // The album a restore followed is not written out: the report names positions and callers only.
  assert.equal(Object.hasOwn(inRing[0], 'albumKey'), false);
  const dropped = await read({ events: [{ sequence: 9, type: 'scroll-event' }], lastByType: { 'scroll-anchor-restored': restored(4) } });
  assert.deepEqual(dropped.map((event) => event.sequence), [4]);
});

test('the Back case still judges what a person sees, and reports the watch and the app\'s record either way', () => {
  const spec = fs.readFileSync(path.join(repoRoot, 'tests/e2e/mobile-feedback/mobileFeedback.spec.js'), 'utf8');
  const body = spec.slice(spec.indexOf("test('FTC-PHONE-FEEDBACK-022"), spec.indexOf("test('FTC-PHONE-FEEDBACK-023"));
  for (const outcome of [
    /expect\(sample\.scrollTop\)\.toBeCloseTo\(before\.scrollTop, 0\)/,
    /expect\(sample\.cardOffsetTop\)\.toBeCloseTo\(before\.offsetTop, 0\)/,
    /expect\(samples\.length\)\.toBeGreaterThan\(30\)/,
    /expect\(app\.galleryContextName\)\.toHaveText\('Aster Lane'\)/,
    /readGalleryLeadingEdge\(\)\)\.toEqual\(\{ scrollTop: 0, artist: 'Northlight', offsetTop: 0 \}\)/,
  ]) assert.match(body, outcome);
  assert.match(body, /finally \{[\s\S]*readHiddenGalleryPhase\(watch\)[\s\S]*readGalleryAnchorRestores\(\)/);
  assert.doesNotMatch(body, /recordHiddenGalleryRestores|readHiddenGalleryRestores/);
});

test('the restore read returns its fixed fields only, whatever else the app\'s event carries', async () => {
  const page = await loadPage();
  const event = (sequence) => ({
    sequence, type: 'scroll-anchor-restored', from: 0, scrollTop: 700, offsetTop: 12, capturedScrollTop: 700,
    phaseBefore: 0, phaseAfter: 53, sectionTop: 640, caller: 'restoreScrollAnchor < settle', epoch: 5,
    // Names of what the person has on screen; they must not reach an annotation or a console line.
    albumKey: 'fixture-artist/fixture-album', sectionOccurrenceKey: 'fixture-artist#2', artist: 'fixture-artist',
  });
  globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = { events: [event(7)], lastByType: { 'scroll-anchor-restored': event(6) } };
  let restores;
  try {
    restores = await page.readGalleryAnchorRestores.call({ page: { evaluate: async (pageFunction) => pageFunction() } });
  } finally {
    delete globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__;
  }
  assert.deepEqual(restores.map((restore) => restore.sequence), [6, 7]);
  for (const restore of restores) {
    assert.deepEqual(Object.keys(restore).sort(), [
      'caller', 'capturedScrollTop', 'epoch', 'from', 'offsetTop', 'phaseAfter', 'phaseBefore', 'scrollTop', 'sectionTop', 'sequence',
    ]);
  }
  assert.doesNotMatch(JSON.stringify(restores), /fixture-artist|fixture-album|albumKey|sectionOccurrenceKey/u);
});
