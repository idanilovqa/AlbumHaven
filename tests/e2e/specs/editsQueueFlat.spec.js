import { expect, test } from '../support/baseFixtures.js';
import {
  FLAT_CHANGES,
  createFlatFixture,
  flatOrder,
  removeFlatChanges,
  seedFlatChanges,
  takeFlatOrderAway,
  waitForFlatOrder,
} from '../helpers/editsQueueFlatFixture.js';
import {
  WRITE_UNDO_SONGS,
  WRITE_UNDO_YEAR,
  createWriteUndoFixture,
  matchWriteUndoFixture,
  removeWriteUndoFixture,
} from '../helpers/editsQueueWriteUndoFixture.js';

// The Edits Queue's Flat view over more changes than its pages hold, through the real UI. A second browser saves the
// tags, as another device does while the queue is open. The numbers below are the whole queue's: the case runs in a
// job of its own.
const FLAT_READ = '/api/musicbrainz/corrections/flat';
const QUEUE_READ = '/api/musicbrainz/corrections/edits';
let real = null;
let fixture = null;

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  if (!real) return;
  try {
    await managedAppLifecycle.stop();
    if (fixture) await removeFlatChanges(fixture);
    await removeWriteUndoFixture(real);
  } finally {
    real = null;
    fixture = null;
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

test('FTC-MBID-056 Flat lists every change once by artist and album, a loose track among them, to the end of its pages; a renamed album takes its new place at the next load, and the list changes over to the stored order with its first row where it is', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  appBarActions,
  freshBrowserSession,
  galleryActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await managedAppLifecycle.stop();
  try {
    real = await createWriteUndoFixture({ caseFolder: 'edits-queue-flat', title: 'Lantern Quay' });
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await matchWriteUndoFixture(real);
  await managedAppLifecycle.stop();
  try {
    fixture = createFlatFixture(real);
    await seedFlatChanges(fixture);
  } finally {
    await managedAppLifecycle.restart();
  }
  await waitForFlatOrder(fixture);

  const queue = utilityEditsQueueActions;
  const renamed = `Zephyr Landing ${real.token}`;
  let flatReads = 0;
  page.on('request', (request) => { if (new URL(request.url()).pathname === FLAT_READ) flatReads += 1; });
  // Loads the page and opens Flat; whether the server said the stored order is there to read.
  const loadFlat = async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    const answer = page.waitForResponse((response) => new URL(response.url()).pathname === QUEUE_READ);
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    const { flat_ready: ready } = await (await answer).json();
    await queue.expectLoaded();
    await queue.showFlat();
    return ready;
  };
  const other = await freshBrowserSession.create();
  const rename = async (from, to, confirm = () => undefined) => {
    await other.galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(real.artist)}`);
    await other.galleryActions.waitForGalleryReady();
    await other.tagEditorActions.openForAlbum({ artist: real.artist, album: from, year: WRITE_UNDO_YEAR,
      expectedTrackCount: WRITE_UNDO_SONGS.length, galleryActions: other.galleryActions, trackModalActions: other.trackModalActions });
    await other.tagEditorActions.selectAllTracks();
    await other.tagEditorActions.setAlbumName(to);
    await other.tagEditorActions.applyAndWaitForSavedFiles({ confirmButton: confirm(other.tagEditorActions.tagEditor) });
    await waitForFlatOrder(fixture, to);
  };

  await stepLogger.step('Flat lists every change by artist and album, the loose track among them, and scrolls to the end without a gap or a repeat', async () => {
    expect(await loadFlat(), 'the stored order is complete').toBe(true);
    await queue.expectFlatCount(FLAT_CHANGES);
    expect(await queue.readWholeFlatList()).toEqual(flatOrder(fixture));
    expect(flatReads, 'its pages came one after another').toBeGreaterThan(1);
  });

  await stepLogger.step('An album renamed on another device leaves the open list as it is', async () => {
    const before = await queue.readMountedRows();
    await rename(real.album, renamed, (editor) => editor.newAlbumOverlay.getByRole('button', { name: 'Save anyway', exact: true }));
    expect(await queue.readMountedRows()).toEqual(before);
    await queue.expectFlatCount(FLAT_CHANGES);
  });

  await stepLogger.step('The next load lists it under its new name in its new place, once, and every other change where it was', async () => {
    const order = flatOrder(fixture, renamed);
    expect(order, 'the new name has another place').not.toEqual(flatOrder(fixture).map((row) => row.replace(real.album, renamed)));
    expect(await loadFlat()).toBe(true);
    await queue.expectFlatCount(FLAT_CHANGES);
    expect(await queue.readWholeFlatList()).toEqual(order);
  });

  const order = flatOrder(fixture);
  let first = null;
  await stepLogger.step('Before the one-time fill, Flat sorts the changes the page has read', async () => {
    await takeFlatOrderAway();
    flatReads = 0;
    expect(await loadFlat(), 'the stored order is not there yet').toBe(false);
    await queue.wheelFlatBy(900);
    // The save starts the app's next pass, which fills the order; the open list goes on as it was.
    await rename(renamed, real.album);
    expect(flatReads, 'the open list has not read the stored order').toBe(0);
    first = await queue.readAnchor();
    const { name } = (await queue.readMountedRows()).find((row) => row.id === first.id);
    expect(order.indexOf(name), 'scrolled into the list').toBeGreaterThan(10);
  });

  await stepLogger.step('With its next read the open list changes over to the stored order, and its first row stays where it is', async () => {
    await queue.undoAllWithProgress();
    await expect.poll(() => flatReads, { message: 'the list reads the stored order' }).toBeGreaterThan(0);
    await queue.expectFlatCount(FLAT_CHANGES);
    await expect.poll(async () => (await queue.readAnchor()).id).toBe(first.id);
    await expect.poll(async () => Math.abs((await queue.readAnchor()).top - first.top)).toBeLessThanOrEqual(1);
    // What stands around it is the stored order's.
    const names = (await queue.readMountedRows()).map((row) => row.name);
    const start = order.indexOf(names[0]);
    expect(names).toEqual(order.slice(start, start + names.length));
    expect(await queue.readWholeFlatList(), 'every change once, to the end').toEqual(order);
  });
});
