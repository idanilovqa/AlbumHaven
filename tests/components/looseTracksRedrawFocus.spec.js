const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountLooseTracksShell } = require('./helpers/looseTracksShell.js');

// Loose Tracks draws its header and its list anew when an answer arrives. The control that has the focus goes with
// them, and the focus fell to the page behind the window.
const TRACKS = Array.from({ length: 60 }, (_, index) => ({
  path: `loose-${index}.flac`, filename: `loose-${index}.flac`, title: `Loose ${index}`, artist: 'Artist', duration: '3:00',
}));
const PARTS = [['a button of the header', '#non-album-modal-header button'], ['a row of the list', '[data-track-row-path="loose-30.flac"]']];

async function open(page, viewport) {
  await page.setViewportSize(viewport);
  const errors = await mountLooseTracksShell(page, TRACKS);
  await page.evaluate(() => {
    libraryNonAlbumHydrationCache = { tracks: state.view.library_non_album_tracks, listKey: getLibraryLooseTracksListKey() };
    openNonAlbumModal({ libraryWide: true, syncNavigation: false });
  });
  await expect(page.locator('[data-track-row-path]')).toHaveCount(TRACKS.length);
  return errors;
}

// The list drawn anew, as a late answer does it, with the focus on `selector`; where the focus is then.
const redraw = (page, selector) => page.evaluate((from) => {
  const list = document.querySelector('.non-album-modal-table-wrap');
  const control = document.querySelector(from);
  // A row takes the focus once the selection is on the list; a phone's rows never do by themselves.
  if (control.matches('[data-track-row-path]') && !control.hasAttribute('tabindex')) control.tabIndex = -1;
  control.focus();
  const [had, top] = [document.activeElement === control, list.scrollTop];
  rerenderOpenLibraryNonAlbumModal();
  return { had, replaced: !control.isConnected, moved: list.scrollTop - top,
    now: document.activeElement === list ? 'window' : document.activeElement === document.body ? 'page' : document.activeElement.id };
}, selector);

for (const [name, selector] of PARTS) {
  test(`Loose Tracks drawn anew while ${name} has the focus keeps the focus in the window and its place`, async ({ page }) => {
    const errors = await open(page, { width: 1280, height: 800 });
    expect(await redraw(page, selector)).toEqual({ had: true, replaced: true, moved: 0, now: 'window' });
    expect(errors).toEqual([]);
  });
}

test('Loose Tracks drawn anew leaves the focus alone where it is outside the window', async ({ page }) => {
  const errors = await open(page, { width: 1280, height: 800 });
  await page.evaluate(() => document.body.insertAdjacentHTML('beforeend', '<button id="outside">Play</button>'));
  expect(await redraw(page, '#outside')).toEqual({ had: true, replaced: false, moved: 0, now: 'outside' });
  expect(errors).toEqual([]);
});

test('on a phone Loose Tracks is a page and takes no focus when it is drawn anew', async ({ page }) => {
  const errors = await open(page, { width: 390, height: 844 });
  expect(await redraw(page, PARTS[1][1])).toMatchObject({ had: true, replaced: true, now: 'page' });
  expect(errors).toEqual([]);
});
