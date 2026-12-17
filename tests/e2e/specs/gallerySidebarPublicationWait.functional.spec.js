import { expect, test } from '../support/baseFixtures.js';
import { removeWholeLibraryGalleryScope } from '../helpers/postgresProjectionFixture.js';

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

// The artist's heading and album card on screen. Startup-completion helpers cannot answer while the tree
// waits: the page's startup ends with the tree's answer.
async function expectAlbumShown(galleryPage) {
  await expect(galleryPage.headingByArtistName(ARTIST)).toBeVisible({ timeout: 30_000 });
  await expect(galleryPage.albumCard.detailsButtonByArtistAndAlbum(ARTIST, ALBUM)).toBeVisible();
}

function isTreeRead(url) {
  return new URL(url).searchParams.get('payload_tier') === 'sidebar';
}

test('FTC-GALLERY-PUBLICATION-001 an artist opened before its gallery is published shows the tree once it is, asking once', {
  tag: '@area:gallery-search',
}, async ({ page, appBarActions, galleryActions, navigationPanelActions, stepLogger }) => {
  test.setTimeout(300_000);
  // Every tree read and every status answer, in the order the page received them.
  const events = [];
  page.on('response', (response) => {
    const url = response.url();
    const pathname = new URL(url).pathname;
    if (pathname !== '/status' && !isTreeRead(url)) return;
    const event = { kind: pathname === '/status' ? 'status' : 'tree', status: response.status(), body: null };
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
    expect(treeReads(), 'No tree read while the scope stays unpublished.').toHaveLength(1);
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
    expect(before, 'Only the pending read came before the publication.').toHaveLength(1);
    expect(firstAfter?.status, 'The first read after the publication answers the tree.').toBe(200);
    await firstAfter.read;
    expect(firstAfter.body?.artists_sidebar?.map((item) => item.artist)).toContain(ARTIST);
  });
  await appBarActions.waitForIncrementalScanComplete();
});
