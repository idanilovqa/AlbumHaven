import assert from 'node:assert/strict';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const galleryPageUrl = pathToFileURL(path.join(repoRoot, 'tests/e2e/poms/galleryPage.js')).href;

// FTC-TAGS-067: a post-save refresh re-rendered the grid twice after the traversal read scrollTop 3474, moving it to
// 2702; the next wheel landed at 3088, which can never move past the stale 3474.
function withGallery({ scrollTop, renderGeneration }, run) {
  class FakeElement {}
  const gallery = Object.assign(new FakeElement(), { scrollTop, scrollHeight: 20000, clientHeight: 515 });
  const saved = { document: globalThis.document, HTMLElement: globalThis.HTMLElement, diagnostics: globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ };
  globalThis.document = { querySelector: () => gallery };
  globalThis.HTMLElement = FakeElement;
  globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = {
    latestScroll: { renderGeneration, renderRafOwner: 9, scrollTop },
    latestRender: { renderGeneration, renderRafOwner: 9, viewportTop: scrollTop },
  };
  try {
    return run(gallery, globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__);
  } finally {
    if (saved.document === undefined) delete globalThis.document; else globalThis.document = saved.document;
    if (saved.HTMLElement === undefined) delete globalThis.HTMLElement; else globalThis.HTMLElement = saved.HTMLElement;
    if (saved.diagnostics === undefined) delete globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__; else globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__ = saved.diagnostics;
  }
}

test('a committed data re-render supersedes a movement measured from the stale start position', async () => {
  const { hasSettledVirtualGalleryRender } = await import(galleryPageUrl);
  const args = { galleryScrollSelector: '#albums-scroll', priorPosition: 3474, expectedDirection: 1 };
  withGallery({ scrollTop: 3088, renderGeneration: 6 }, (gallery, grid) => {
    assert.equal(hasSettledVirtualGalleryRender(args), false, 'without a start generation the criteria are unchanged');
    assert.equal(hasSettledVirtualGalleryRender({ ...args, priorRenderGeneration: 6 }), false,
      'the same generation is the traversal\'s own render: keep waiting');
    assert.equal(hasSettledVirtualGalleryRender({ ...args, priorRenderGeneration: 4 }), 'superseded');

    grid.latestRender.renderRafOwner = 10;
    assert.equal(hasSettledVirtualGalleryRender({ ...args, priorRenderGeneration: 4 }), false,
      'an uncommitted render is never superseding');
    grid.latestRender.renderRafOwner = 9;

    gallery.scrollTop = 3860;
    grid.latestScroll.scrollTop = 3860;
    grid.latestRender.viewportTop = 3860;
    assert.equal(hasSettledVirtualGalleryRender({ ...args, priorRenderGeneration: 4 }), true,
      'met movement in a committed render is settled, whatever the generation');
  });
});

test('gallery scroll movement reports a superseding render and keeps the strict path otherwise', async () => {
  const { GalleryPage } = await import(galleryPageUrl);
  const pom = Object.create(GalleryPage.prototype);
  const waited = [];
  pom.page = {
    async waitForFunction(predicate, args, options) {
      waited.push({ args, options });
      return { jsonValue: async () => 'superseded', dispose: async () => {} };
    },
  };
  pom.waitForPageCondition = async () => assert.fail('the superseding path reads the predicate value');
  const outcome = await pom.waitForGalleryScrollMovement(3474, 1, { timeout: 5000, priorRenderGeneration: 4 });
  assert.equal(outcome, 'superseded');
  assert.equal(waited.length, 1);
  assert.equal(waited[0].args.priorRenderGeneration, 4);
  assert.equal(waited[0].args.priorPosition, 3474);
  assert.ok(waited[0].options.timeout > 0 && waited[0].options.timeout <= 5000);

  const strict = Object.create(GalleryPage.prototype);
  let strictWaits = 0;
  strict.page = { waitForFunction: async () => assert.fail('no start generation keeps the original wait') };
  strict.waitForPageCondition = async (_predicate, _options, args) => {
    strictWaits += 1;
    assert.equal(args.priorRenderGeneration, undefined);
  };
  assert.equal(await strict.waitForGalleryScrollMovement(3474, 1, { timeout: 5000 }), undefined);
  assert.equal(strictWaits, 1);
});

test('extent growth from the traversal\'s own wheel becomes the next start generation', async () => {
  const { GalleryPage } = await import(galleryPageUrl);
  const pom = Object.create(GalleryPage.prototype);
  const generations = [];
  let top = 6226;
  pom.galleryScroll = { evaluate: async () => ({ scrollTop: top, maxScrollTop: 11272, renderGeneration: 7 }) };
  pom.page = {
    async waitForFunction(_predicate, args) {
      generations.push(args.priorRenderGeneration);
      return { jsonValue: async () => true, dispose: async () => {} };
    },
  };
  await pom.waitForGalleryScrollMovement(6226, 1, {
    timeout: 5000,
    previousMaxScrollTop: 6226,
    priorRenderGeneration: 5,
    onExtentExpanded: async () => { top = 6792; },
  });
  assert.deepEqual(generations, [5, 7]);
});
