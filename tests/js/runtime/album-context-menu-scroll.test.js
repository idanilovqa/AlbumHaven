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
  const item = element(0, menu);
  menu.contains = (node) => node === menu || node === item;
  const context = vm.createContext({
    document: {
      scrollingElement: root,
      elementFromPoint: (x, y) => (x === 120 && y === 340 ? card : null),
      getElementById: (id) => (id === menu.id ? menu : null),
    },
  });
  vm.runInContext(fs.readFileSync(helperPath, 'utf8'), context, { filename: helperPath });
  context.recordPointerMenuScrollOrigin(menu, 120, 340);
  return { context, menu, item, root, gallery, other: element(0) };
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

test('a long album menu scrolls inside itself and stays, and still closes when the gallery moves', () => {
  const { context, menu, item, gallery } = openMenuOverScrolledGallery();
  for (const target of [menu, item]) {
    target.scrollTop = 60;
    context.hideAlbumCardContextMenuOnScroll({ target });
    assert.equal(menu.hidden, false);
  }
  gallery.scrollTop = 401;
  context.hideAlbumCardContextMenuOnScroll({ target: gallery });
  assert.equal(menu.hidden, true);
});

// A page shift: the side bar's edge moves, the gallery refits and scrolls to keep its place, then announces.
function shiftUnderOpenMenu({ cardStillUnder, postponed = false, menuBox = { left: 420, top: 340, right: 640, bottom: 600 } }) {
  const opened = openMenuOverScrolledGallery();
  const { context, menu, gallery } = opened;
  const card = { parentElement: gallery, scrollTop: 0, scrollLeft: 0, getAttribute: () => 'card-7', closest: () => card };
  const frames = [];
  let looks = 0;
  let unsettled = true;
  Object.assign(context, {
    requestAnimationFrame: (run) => frames.push(run),
    isArtistTreeShiftUnsettled: () => unsettled,
    isGallerySettlementPostponed: () => postponed,
    window: { innerWidth: 1400, innerHeight: 760 },
  });
  // The side bar ends at 320 px.
  context.document.getElementById = (id) => (id === menu.id ? menu
    : id === 'shell-navigation-rail' ? { getBoundingClientRect: () => ({ right: 320 }) } : null);
  menu.getBoundingClientRect = () => menuBox;
  menu.style = { left: '420px', top: '340px' };
  context.document.elementsFromPoint = () => { looks += 1; return cardStillUnder ? [menu, card] : [menu]; };
  menu.closest = () => null;
  menu.pointerOrigin = [120, 340];
  menu.dataset.originCardKey = 'card-7';
  return { ...opened, frames, looks: () => looks, settle: () => { unsettled = false; context.settleAlbumCardContextMenuAfterShift(); } };
}

test('a page shift leaves the album menu open while its card is still under the point it was opened at', () => {
  const { context, menu, gallery, frames, looks, settle } = shiftUnderOpenMenu({ cardStillUnder: true });
  gallery.scrollTop = 460;
  context.hideAlbumCardContextMenuOnScroll({ target: gallery });
  assert.equal(menu.hidden, false, 'the refit\'s own scroll does not close it');
  settle();
  settle();
  assert.equal(frames.length, 1, 'one frame is asked for, whatever is announced twice');
  context.hideAlbumCardContextMenuOnScroll({ target: gallery });
  assert.equal(looks(), 0, 'nothing is read before that frame');
  frames[0]();
  assert.equal(looks(), 1);
  assert.equal(menu.hidden, false);
  assert.deepEqual(menu.style, { left: '420px', top: '340px' }, 'the menu was not moved');
  context.hideAlbumCardContextMenuOnScroll({ target: gallery });
  assert.equal(menu.hidden, false, 'the place the gallery settled at is the menu\'s new starting place');
  gallery.scrollTop = 500;
  context.hideAlbumCardContextMenuOnScroll({ target: gallery });
  assert.equal(menu.hidden, true, 'a scroll after the shift closes it as before');
});

test('a page shift closes the album menu when its card is no longer under that point', () => {
  const { menu, frames, looks, settle } = shiftUnderOpenMenu({ cardStillUnder: false });
  settle();
  frames[0]();
  assert.equal(looks(), 1);
  assert.equal(menu.hidden, true);
  assert.equal(menu.pointerOrigin, null);
});

test('with no album menu open, a settled shift asks for no frame and reads nothing', () => {
  const { menu, frames, looks, settle } = shiftUnderOpenMenu({ cardStillUnder: true });
  menu.hidden = true;
  settle();
  assert.equal(frames.length, 0);
  assert.equal(looks(), 0);
});

test('a menu that the move left over the side bar or outside the window closes, though its card is still under the point', () => {
  for (const menuBox of [
    { left: 300, top: 340, right: 520, bottom: 600 },
    { left: 1200, top: 340, right: 1420, bottom: 600 },
    { left: 420, top: 600, right: 640, bottom: 860 },
    { left: 420, top: -4, right: 640, bottom: 256 },
  ]) {
    const { menu, frames, settle } = shiftUnderOpenMenu({ cardStillUnder: true, menuBox });
    settle();
    frames[0]();
    assert.equal(menu.hidden, true, JSON.stringify(menuBox));
  }
});

test('when the gallery put its settled layout off, the menu closes without a look: it would be judged too early', () => {
  const { menu, frames, looks, settle } = shiftUnderOpenMenu({ cardStillUnder: true, postponed: true });
  settle();
  frames[0]();
  assert.equal(looks(), 0);
  assert.equal(menu.hidden, true);
});
