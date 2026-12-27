import { expect, test } from '../support/baseFixtures.js';
import { NavigationPanelActions } from '../actions/index.js';
import { NavigationPanel } from '../poms/index.js';
import {
  removeWholeLibraryGalleryScope, rewindArtistOutOfGalleryProjection,
} from '../helpers/postgresProjectionFixture.js';
import { restartForNextCase } from '../helpers/libraryForNextCase.js';

// FTC-GALLERY-PUBLICATION-001 (owner, 2026-12-16, PR #456): an artist opened while the library's gallery scope is
// not yet published shows its albums at once; the Artists tree waits for that scope's publication without asking
// again on every status poll, and once /status reports a later gallery publication it asks once and shows the tree
// with the artist selected, without a reload. The case owns its isolated database: it removes the scope's header
// under the running app, and the Full Rescan that publishes it again restores it.
const ARTIST = 'E2E Rarity Artist';
const ALBUM = 'Two Track Rarity Fixture';
const ARTIST_URL = `/?surface=albums&artist=${encodeURIComponent(ARTIST)}`;
const WAITING_POLLS = 3;
const PUBLICATION_BOUND_MS = 180_000;
// The status poll schedules the catch-up check at most every 10 s; the paced catch-up then publishes an album every
// 100 ms (as FTC-GALLERY-RESTORE-001).
const CATCH_UP_BOUND_MS = 240_000;

// The artist's heading and album card on screen. Startup-completion helpers cannot answer while the tree
// waits: the page's startup ends with the tree's answer.
async function expectAlbumShown(galleryPage) {
  await expect(galleryPage.headingByArtistName(ARTIST)).toBeVisible({ timeout: 30_000 });
  await expect(galleryPage.albumCard.detailsButtonByArtistAndAlbum(ARTIST, ALBUM)).toBeVisible();
}

// Every way the page reads the tree: the view's whole tree (sidebar), the tree left out of the first page
// (artist_tree) and the windows of the library's own tree, which have an address of their own. The header marks the
// reads that are for the tree alone, whatever address a later change gives them.
function isTreeRead(response) {
  const { pathname, searchParams } = new URL(response.url());
  return pathname === '/library/artist-tree'
    || ['sidebar', 'artist_tree'].includes(searchParams.get('payload_tier'))
    || response.request().headers()['x-album-haven-view-purpose'] === 'artist-tree';
}

const artistsListed = (body) => (body?.artists_sidebar ?? body?.artists)?.map((item) => item.artist);

test('FTC-GALLERY-PUBLICATION-001 an artist opened before its gallery is published shows the tree once it is, asking once', {
  tag: '@area:gallery-search',
}, async ({ page, appBarActions, galleryActions, navigationPanelActions, stepLogger }) => {
  test.setTimeout(300_000);
  // Every tree read and every status answer, in the order the page received them.
  const events = [];
  page.on('response', (response) => {
    const url = response.url();
    const pathname = new URL(url).pathname;
    if (pathname !== '/status' && !isTreeRead(response)) return;
    const event = { kind: pathname === '/status' ? 'status' : 'tree', url, status: response.status(), body: null };
    events.push(event);
    event.read = response.json().then((body) => { event.body = body; }, () => {});
  });
  const treeReads = () => events.filter((event) => event.kind === 'tree');
  const statusesAfter = (index) => events.slice(index + 1).filter((event) => event.kind === 'status' && event.body);

  let missed = null;
  await stepLogger.step('Open an artist while the whole library\'s gallery scope is unpublished', async () => {
    await removeWholeLibraryGalleryScope();
    await galleryActions.goto(ARTIST_URL);
    await expectAlbumShown(galleryActions.galleryPage);
    await expect(navigationPanelActions.navigationPanel.allArtistsLink).toBeVisible();
    await expect.poll(() => treeReads().find((event) => event.body)?.body?.code, {
      timeout: 60_000, message: 'Expected the tree read to answer that the gallery is being prepared',
    }).toBe('gallery_projection_pending');
    const [pending] = treeReads();
    expect(pending.status).toBe(503);
    missed = pending.body.publication_revision;
    expect(typeof missed, 'The pending answer names the publication it missed.').toBe('string');
    // The selected page lists its artist alone until the library's tree is published (as FTC-GALLERY-STARTUP-005Q).
    expect(await navigationPanelActions.readSidebarArtistNames()).toEqual([ARTIST]);
  });

  await stepLogger.step('Status polls reporting that publication ask nothing', async () => {
    const pendingIndex = events.indexOf(treeReads()[0]);
    await expect.poll(() => statusesAfter(pendingIndex).length, {
      timeout: 60_000, message: `Expected ${WAITING_POLLS} status polls while the tree waits`,
    }).toBeGreaterThanOrEqual(WAITING_POLLS);
    expect(statusesAfter(pendingIndex).map((event) => event.body.gallery_publication_revision))
      .toEqual(statusesAfter(pendingIndex).map(() => missed));
    expect(treeReads().map((event) => event.url), 'No tree read while the scope stays unpublished.').toHaveLength(1);
    await expectAlbumShown(galleryActions.galleryPage);
  });

  await stepLogger.step('Full Rescan publishes the scope: the tree is asked for once and shows the artist selected', async () => {
    await appBarActions.triggerFullRescan();
    // The waiting page already lists its artist selected, so the published tree is the one listing more than it.
    await expect.poll(async () => (await navigationPanelActions.readSidebarArtistNames()).length, {
      timeout: PUBLICATION_BOUND_MS, message: 'Expected the published tree to replace the single-artist list',
    }).toBeGreaterThan(1);
    expect(await navigationPanelActions.readSidebarArtistNames()).toContain(ARTIST);
    await navigationPanelActions.waitForSidebarSelection(ARTIST);
    await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM);

    const published = events.findIndex((event) => event.kind === 'status'
      && typeof event.body?.gallery_publication_revision === 'string'
      && event.body.gallery_publication_revision !== missed);
    expect(published, 'A status poll reported the later publication.').toBeGreaterThan(0);
    const before = events.slice(0, published).filter((event) => event.kind === 'tree');
    const firstAfter = events.slice(published).find((event) => event.kind === 'tree');
    expect(before.map((event) => event.url), 'Only the pending read came before the publication.').toHaveLength(1);
    expect(firstAfter?.status, 'The first read after the publication answers the tree.').toBe(200);
    await firstAfter.read;
    expect(artistsListed(firstAfter.body)).toContain(ARTIST);
  });
  await appBarActions.waitForIncrementalScanComplete();
});

// FTC-GALLERY-PUBLICATION-002 (owner, 2026-12-17, PR #456, "all recs"): while the published gallery lags the
// library, the Artists tree shows its last published list straight away, with no whole-library recount on the
// request path, and updates in place once the background rebuild has published the rest: without a reload and
// without reading the tree again for every catch-up batch. The case owns its isolated database and restarts the
// app for the paced catch-up, then restarts it as configured.
test('FTC-GALLERY-PUBLICATION-002 the Artists tree shows its last published list at once and updates in place once the rebuild publishes', {
  tag: '@area:gallery-search',
}, async ({
  freshBrowserSession, page, galleryActions, managedAppLifecycle, navigationPanelActions, stepLogger,
}, testInfo) => {
  test.setTimeout(420_000);
  // Every tree read and every status answer, in the order the page received them, after the restored gallery opens.
  const events = [];
  const reloads = [];
  let recording = false;
  page.on('response', (response) => {
    if (!recording) return;
    const url = response.url();
    const pathname = new URL(url).pathname;
    if (pathname !== '/status' && !isTreeRead(response)) return;
    const event = { kind: pathname === '/status' ? 'status' : 'tree', url, status: response.status(), body: null };
    events.push(event);
    event.read = response.json().then((body) => { event.body = body; }, () => {});
  });
  const catchUpRunning = (event) => event.kind === 'status' && event.body?.relations_source === 'gallery'
    && event.body?.relations_in_progress === true;

  try {
    await stepLogger.step('Run the app with the catch-up paced so the lag can be watched', async () => {
      await managedAppLifecycle.restartWithObservableGalleryCatchUp();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForStatusResult((status) => {
        if (status?.startup_warmup_complete !== true) {
          throw new Error('the restarted app never finished its start-up preparation');
        }
        return true;
      }, { timeout: CATCH_UP_BOUND_MS });
    });

    let published = [];
    await stepLogger.step('A database restored from before the artist: the tree lists the last published artists at once', async () => {
      await rewindArtistOutOfGalleryProjection(ARTIST);
      recording = true;
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      published = await navigationPanelActions.readSidebarArtistNames();
      expect(published.length, 'The tree listed the last published artists.').toBeGreaterThan(1);
      expect(published, 'The last published list predates the artist.').not.toContain(ARTIST);
      expect(events.filter((event) => event.kind === 'tree' && event.status !== 200),
        'No tree read waited or failed while the gallery lagged.').toEqual([]);
      page.on('request', (request) => {
        if (request.resourceType() === 'document' && request.frame() === page.mainFrame()) reloads.push(request.url());
      });
    });

    await stepLogger.step('Once the rebuild has published it, the tree lists the artist in place', async () => {
      const readsBefore = events.filter((event) => event.kind === 'tree').length;
      await expect.poll(async () => navigationPanelActions.readSidebarArtistNames(), {
        timeout: CATCH_UP_BOUND_MS, message: 'Expected the tree to list the artist once the catch-up published it',
      }).toContain(ARTIST);
      expect(reloads, 'The page reloaded to show the updated tree.').toEqual([]);
      await galleryActions.waitForAlbumVisibleUnderHeading(ARTIST, ALBUM, { timeout: CATCH_UP_BOUND_MS });
      await Promise.all(events.map((event) => event.read));
      expect(events.filter((event) => event.kind === 'tree').length, 'The updated tree came with a read this case sees.')
        .toBeGreaterThan(readsBefore);
      const first = events.findIndex(catchUpRunning);
      const last = events.findLastIndex(catchUpRunning);
      expect(first, 'The status reported the background catch-up.').toBeGreaterThanOrEqual(0);
      expect(events.slice(first, last + 1).filter((event) => event.kind === 'tree'),
        'The tree was read again during the catch-up.').toEqual([]);
    });

    await stepLogger.step('The tree updated in place is the one a fresh page shows', async () => {
      // The start-up publication may precede the relation rebuild (ungrouped credits); the rebuild then publishes
      // the current grouping, so the updated tree is compared with a fresh load of the same library, not with the
      // last published list.
      await expect.poll(async () => (await page.request.get('/status').then((response) => response.json()))
        .relations_source, { timeout: CATCH_UP_BOUND_MS, message: 'the catch-up never finished' }).not.toBe('gallery');
      const updated = await navigationPanelActions.readSidebarArtistNames();
      const fresh = await freshBrowserSession.create();
      await fresh.galleryActions.goto('/?surface=albums');
      await fresh.galleryActions.waitForGalleryReady();
      const freshNames = await new NavigationPanelActions(new NavigationPanel(fresh.page, testInfo))
        .readSidebarArtistNames();
      expect(freshNames).toContain(ARTIST);
      expect(updated, 'The tree updated in place differs from a fresh page of the same library.').toEqual(freshNames);
      expect(reloads, 'The page reloaded to show the updated tree.').toEqual([]);
    });
  } finally {
    await restartForNextCase(managedAppLifecycle);
  }
});
