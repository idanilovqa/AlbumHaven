const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// FTC-IAR-W12 (PR Gates run 51681650570): the case read the gallery's height 1.1 s after the offline tab loaded,
// wheeled by that much and expected the "Can't load more albums" line. The saved copy was still being laid out:
// the wheel stopped mid-list, far from the end, and the page never tried to load more. The real gallery actions
// run here against a stand-in for a gallery whose height grows after the first read.
const VIEWPORT = 480;
const FIRST_LAYOUT = 1500;
const WHOLE_COPY = 12000;
// gallery-refresh-and-status.js loadNextRootGalleryPage: more albums are asked for within this many viewports
// of the loaded end; offline that request fails and the end line shows.
const PREFETCH_VIEWPORTS = 8;

// [laidOutAfter]: how many reads and wheels pass before the whole saved copy is laid out.
function standInGallery({ laidOutAfter }) {
  let steps = 0;
  let endLine = false;
  const scroll = { scrollTop: 0, clientHeight: VIEWPORT, scrollHeight: laidOutAfter > 0 ? FIRST_LAYOUT : WHOLE_COPY };
  const step = () => {
    steps += 1;
    if (steps !== laidOutAfter) return;
    scroll.scrollHeight = WHOLE_COPY;
    // response-state-helpers.js: every applied view clears the end line.
    endLine = false;
  };
  const galleryPage = {
    galleryScroll: {
      hover: async () => {},
      async evaluate(read) {
        const { state } = globalThis;
        globalThis.state = { view: { gallery_page: { has_more: true, next_cursor: 'next', revision: 'r1' } } };
        try {
          return read(scroll);
        } finally {
          globalThis.state = state;
          step();
        }
      },
    },
    page: {
      mouse: {
        async wheel(_x, deltaY) {
          scroll.scrollTop = Math.max(0, Math.min(scroll.scrollHeight - VIEWPORT, scroll.scrollTop + deltaY));
          if (scroll.scrollHeight - scroll.scrollTop - VIEWPORT <= PREFETCH_VIEWPORTS * VIEWPORT) endLine = true;
          step();
        },
      },
    },
    productionViewObserver: { read: () => ({}) },
    waitForGalleryScrollMovement: async () => {},
  };
  return { galleryPage, scroll, endLineShown: () => endLine };
}

async function galleryActions(options) {
  const { GalleryActions } = await import('../e2e/actions/galleryActions.js');
  const gallery = standInGallery(options);
  return { ...gallery, actions: new GalleryActions(gallery.galleryPage) };
}

test('a wheel by a height read before the saved copy is laid out stops mid-list and shows no end line', async () => {
  const { actions, scroll, endLineShown } = await galleryActions({ laidOutAfter: 1 });
  const { maxScrollTop } = await actions.readGalleryScrollState();
  await actions.scrollGalleryBy(maxScrollTop);
  assert.equal(maxScrollTop, FIRST_LAYOUT - VIEWPORT);
  assert.equal(scroll.scrollTop, FIRST_LAYOUT - VIEWPORT);
  assert.ok(WHOLE_COPY - scroll.scrollTop - VIEWPORT > PREFETCH_VIEWPORTS * VIEWPORT, 'more than eight viewports from the end');
  assert.equal(endLineShown(), false);
});

test('scrolling to the loaded end reaches it and shows the end line whenever the saved copy finishes laying out', async () => {
  for (const laidOutAfter of [0, 1, 2]) {
    const { actions, scroll, endLineShown } = await galleryActions({ laidOutAfter });
    const end = await actions.scrollGalleryToLoadedEnd();
    assert.equal(scroll.scrollTop, WHOLE_COPY - VIEWPORT, `laid out after ${laidOutAfter} steps`);
    assert.equal(end.maxScrollTop, WHOLE_COPY - VIEWPORT, `laid out after ${laidOutAfter} steps`);
    assert.equal(endLineShown(), true, `laid out after ${laidOutAfter} steps`);
  }
});

test('FTC-IAR-W12 scrolls to the loaded end, not by a height read once', () => {
  const spec = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'specs', 'instantReturnSignIn.spec.js'), 'utf8');
  assert.match(spec, /const \{ maxScrollTop \} = await library\.scrollGalleryToLoadedEnd\(\);/u);
  assert.doesNotMatch(spec, /scrollGalleryBy\(maxScrollTop\)/u);
  assert.match(spec, /expect\(maxScrollTop, 'the saved first page scrolls toward more albums'\)\.toBeGreaterThan\(0\);/u);
});
