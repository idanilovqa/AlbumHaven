const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const helperPath = path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'js', 'runtime', 'modal-and-overlay-helpers.js');

// The album card under the pointer sits in the gallery's scroller; the page itself scrolls too.
function openMenuOverScrolledGallery() {
  const element = (scrollTop, parentElement = null) => ({ scrollTop, scrollLeft: 0, parentElement, dataset: {} });
  const root = element(0);
  const gallery = element(400, root);
  const card = element(0, gallery);
  const menu = { ...element(0), id: 'album-card-context-menu', hidden: false, albumContext: {} };
  const context = vm.createContext({
    document: {
      scrollingElement: root,
      elementFromPoint: (x, y) => (x === 120 && y === 340 ? card : null),
      getElementById: (id) => (id === menu.id ? menu : null),
    },
  });
  vm.runInContext(fs.readFileSync(helperPath, 'utf8'), context, { filename: helperPath });
  context.recordPointerMenuScrollOrigin(menu, 120, 340);
  return { context, menu, root, gallery, other: element(0) };
}

test('a scroll event that reports a scroll finished before the album menu opened keeps the menu open (FTC-TAGS-048)', () => {
  const { context, menu, root, gallery } = openMenuOverScrolledGallery();
  context.hideAlbumCardContextMenuOnScroll({ target: gallery });
  context.hideAlbumCardContextMenuOnScroll({ target: context.document });
  assert.equal(menu.hidden, false);
  assert.equal(menu.dataset.albumKey, undefined);
  assert.equal(root.scrollTop, 0);
});

test('the album menu closes once the gallery, the page or any other scroller really moves', () => {
  for (const move of [
    ({ gallery }) => { gallery.scrollTop = 401; return gallery; },
    ({ gallery }) => { gallery.scrollLeft = 3; return gallery; },
    ({ context, root }) => { root.scrollTop = 20; return context.document; },
    ({ other }) => other,
  ]) {
    const opened = openMenuOverScrolledGallery();
    opened.context.hideAlbumCardContextMenuOnScroll({ target: move(opened) });
    assert.equal(opened.menu.hidden, true);
    assert.equal(opened.menu.scrollOrigin, null);
  }
});
