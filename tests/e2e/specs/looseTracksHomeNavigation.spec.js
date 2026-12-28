import { expect, test } from '../support/baseFixtures.js';
import { setNextLibraryLooseTracksAnswerDeferred } from '../helpers/coverLookupProviderHelpers.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import {
  PERFORMANCE_AUTH_PASSWORD,
  PERFORMANCE_AUTH_USERNAME,
} from '../support/performanceAuthentication.js';

test.use({ reuseAuthentication: false, viewport: { width: 390, height: 844 } });

test('FTC-NON-ALBUM-017 returns from Loose Tracks through bounded Home navigation', {
  tag: '@area:gallery-search',
}, async ({ page, galleryActions }) => {
  const mobile = new MobileLayoutPage(page);
  await page.goto('/login');
  await mobile.username.fill(PERFORMANCE_AUTH_USERNAME);
  await mobile.password.fill(PERFORMANCE_AUTH_PASSWORD);
  await Promise.all([
    page.waitForResponse(response => response.request().isNavigationRequest() && response.ok()),
    mobile.signInButton.click(),
  ]);
  // Phones open on Home after sign-in (mobile Home start page since 2026-10-23), not the gallery.
  await expect(mobile.home).toBeVisible();

  await mobile.libraryButton.click();
  // All Loose Tracks shows its track count in its name (owner 2026-11-16), so the POM finds the row itself.
  await mobile.collectionsModeButton.click();
  await mobile.collectionsLibraryWideLooseTracksButton.click();
  await expect(mobile.pageTitle).toHaveText('Loose Tracks');

  const homeRequests = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname === '/home-data' || url.pathname === '/view-data') homeRequests.push(url);
  });
  await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname === '/home-data' && response.ok()),
    page.getByRole('link', { name: 'Album Haven library', exact: true }).click(),
  ]);
  await expect(mobile.home).toBeVisible();
  expect(homeRequests.some(url => url.pathname === '/view-data'
    && url.searchParams.get('surface') === 'home')).toBe(false);

  await mobile.libraryButton.click();
  const firstArtist = mobile.artistTreeEntries.first();
  const artist = await firstArtist.getAttribute('data-sidebar-artist');
  await Promise.all([
    page.waitForResponse((response) => {
      const url = new URL(response.url());
      return url.pathname === '/view-data' && url.searchParams.get('artist') === artist && response.ok();
    }),
    firstArtist.click(),
  ]);
  await galleryActions.waitForGalleryReady();
  await expect(mobile.galleryContextName).toHaveText(artist);
});

// Owned data: the rarity fixture's two tracks join the 'Night' Custom Collection for FTC-NON-ALBUM-019, then go back.
// The case runs alone on its own isolated app, database and media copy (test-data matrix mutationOwnership).
const RARITY_ARTIST = 'E2E Rarity Artist';
const RARITY_ALBUM = 'Two Track Rarity Fixture';
const RARITY_YEAR = '2026';
const RARITY_FILENAMES = ['01 - Apply Rarity Here.mp3', '02 - Remain Editable.mp3'];
const NIGHT_COLLECTION = 'Night';
const DESKTOP_VIEWPORT = { width: 1440, height: 960 };

test('FTC-NON-ALBUM-019 direct Custom Collection URL repaints its tree after deferred projection hydration', {
  tag: ['@area:gallery-search', '@area:tag-edit'],
}, async ({ page, artistPageSettingsActions, galleryActions, tagEditorActions, trackModalActions }, testInfo) => {
  const mobile = new MobileLayoutPage(page);
  await page.goto('/login');
  await page.getByLabel('Username').fill(PERFORMANCE_AUTH_USERNAME);
  await page.getByLabel('Password', { exact: true }).fill(PERFORMANCE_AUTH_PASSWORD);
  await Promise.all([
    page.waitForResponse(response => response.request().isNavigationRequest() && response.ok()),
    page.getByRole('button', { name: 'Sign in', exact: true }).click(),
  ]);
  // Phones open on Home after sign-in, not the gallery.
  await expect(mobile.home).toBeVisible();

  let collectionMutated = false;
  // Both tracks go back on their album from the artist's Loose Tracks page. Edit Tags takes that page's place (as on
  // main, f4ac22797), so the saved notice is read on the Status page, as main's Loose Tracks saves read it.
  const restoreFixture = async () => {
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await artistPageSettingsActions.openNonAlbumTracks(RARITY_FILENAMES.length);
    await artistPageSettingsActions.openNonAlbumTracksInTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: RARITY_FILENAMES.length });
    await tagEditorActions.selectAllTracks();
    // The Album tag goes back, which removes the Custom Collection exception after the shared confirm.
    await tagEditorActions.setAlbumName(RARITY_ALBUM, { exceptionRule: 'confirm' });
    await tagEditorActions.clearException();
    await tagEditorActions.applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' });
    collectionMutated = false;
  };

  try {
    // The collection is made in the desktop Tag Editor; the phone then loads its URL directly.
    await page.setViewportSize(DESKTOP_VIEWPORT);
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: RARITY_ARTIST, album: RARITY_ALBUM, year: RARITY_YEAR });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: RARITY_FILENAMES.length });
    for (const filename of RARITY_FILENAMES) {
      await tagEditorActions.selectTrackByFilename(filename);
      // Owner rule 2026-11-29: an exception clears the track's Album tag after the shared confirm.
      await tagEditorActions.setException('Custom Collection', { albumRule: 'confirm' });
      await tagEditorActions.setCustomCollectionName(NIGHT_COLLECTION);
    }
    collectionMutated = true;
    await tagEditorActions.applyAndWaitForSavedFiles({
      savedNotificationDelivery: 'status-page',
      beforeSavedNotification: () => trackModalActions.close(),
    });

    await page.setViewportSize({ width: 390, height: 844 });
    const looseTrackRequests = [];
    // Library-wide reads only (no artist, no availability), as the isolated app defers them: the artist
    // page left behind can still refresh its own Loose Tracks while the collection URL loads.
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (url.pathname === '/library/loose-tracks' && !url.searchParams.get('artist')
        && !url.searchParams.get('availability')) looseTrackRequests.push(request);
    });
    // The isolated app answers the first library-wide read as the store's "preparing" (deferred) answer; the
    // page must ask again and paint its tree from the real projection.
    await setNextLibraryLooseTracksAnswerDeferred(testInfo, true);
    await page.goto(`/loose-tracks?collection=${NIGHT_COLLECTION}`);
    // A phone shows the collection's page with the tree closed; the page's hamburger reopens the tree (ead7b988b,
    // FTC-LOOSE-NAV-003).
    await expect(mobile.pageTitle).toHaveText(NIGHT_COLLECTION);
    await expect(mobile.artistRail).toHaveAttribute('aria-hidden', 'true');
    await mobile.pageHeader.getByRole('button', { name: 'Open library navigation', exact: true }).click();
    await expect(mobile.artistRail).toHaveAttribute('aria-hidden', 'false');

    const collection = artistPageSettingsActions.artistPageSettings.customCollectionTreeItem(NIGHT_COLLECTION);
    await expect(page.getByRole('heading', { name: 'Custom Collections', exact: true })).toBeVisible();
    await expect(collection).toBeVisible();
    await expect(collection).toHaveAttribute('aria-current', 'true');
    // Exactly two reads: the deferred answer, then the one complete answer that holds the collection.
    expect(looseTrackRequests).toHaveLength(2);
    const [deferred, hydrated] = await Promise.all(
      looseTrackRequests.map(async (request) => (await request.response()).json()),
    );
    expect(deferred.non_album_tracks_deferred).toBe(true);
    expect(hydrated.non_album_tracks_deferred).toBe(false);
    expect(hydrated.library_non_album_tracks.map((track) => track.custom_collection_name)).toContain(NIGHT_COLLECTION);

    await restoreFixture();
  } finally {
    // An unanswered arm never reaches a later test.
    await setNextLibraryLooseTracksAnswerDeferred(testInfo, false);
    if (collectionMutated) {
      await tagEditorActions.dismissTopmostOverlayWithEscape();
      await restoreFixture();
    }
  }
});

test.describe('desktop library navigation inactivity', () => {
  test.use({ viewport: { width: 1200, height: 800 } });

  test('FTC-GALLERY-NAV-032 hides the expanded view rail after inactivity and restores it only from the left edge', {
    tag: '@area:gallery-search',
  }, async ({ page, galleryActions, navigationPanelActions }) => {
    await page.clock.install({ time: Date.now() });
    await page.goto('/login');
    await page.getByLabel('Username').fill(PERFORMANCE_AUTH_USERNAME);
    await page.getByLabel('Password', { exact: true }).fill(PERFORMANCE_AUTH_PASSWORD);
    await Promise.all([
      page.waitForResponse(response => response.request().isNavigationRequest() && response.ok()),
      page.getByRole('button', { name: 'Sign in' }).click(),
    ]);
    // Owner (2026-12-26): sign-in opens Home.
    await galleryActions.switchToAllArtistsFromHome();
    await galleryActions.waitForGalleryReady();

    const navigation = navigationPanelActions.navigationPanel;
    const rail = navigation.artistRail;
    const viewBar = navigation.libraryViewsBar;
    const edge = navigation.libraryViewsEdge;
    const initialTreeLeft = await navigation.readSidebarListLeft();
    await expect(viewBar).toBeVisible();
    // The rail stays while one of its rows has the focus; leaving Home clicked All Artists.
    await galleryActions.galleryPage.allArtistsLink.blur();
    await page.mouse.move(700, 300);
    await page.clock.fastForward(30_001);
    await expect(viewBar).toBeHidden();
    await expect(edge).toBeVisible();
    expect(await navigation.readLibraryViewsEdgeWidths()).toEqual({ hitWidth: 2, markWidth: '2px' });
    await expect.poll(() => navigation.readSidebarListLeft()).toBeLessThan(initialTreeLeft - 50);

    await page.mouse.move(3, 300);
    await expect(viewBar).toBeHidden();

    await page.mouse.move(1, 300);
    await expect(viewBar).toBeVisible();
    await expect(edge).toBeHidden();

    await navigation.artistTreeFoldButton.click();
    await expect(navigation.appShell).toHaveClass(/is-artist-tree-folded/);
    await page.clock.fastForward(30_001);
    await expect(edge).toBeHidden();
    await expect(rail).not.toHaveClass(/is-library-mode-rail-hidden/);
    // The fold is an account preference: restore it so later tests for this account start unfolded.
    await navigation.artistTreeModeButton.click();
    await expect(navigation.appShell).not.toHaveClass(/is-artist-tree-folded/);
  });

  test('FTC-GALLERY-NAV-038 keeps the hidden view rail closed at the left edge while a modal covers the gallery', {
    tag: '@area:gallery-search',
  }, async ({ page, galleryActions, navigationPanelActions, trackModalActions }) => {
    // Owner 2026-11-16: "when some kind of modal opened and the gallery/main window is in the background
    // overlay, moving a mouse/cursor to the left side of the screen SHOULD NOT trigger side bar expanding".
    await page.clock.install({ time: Date.now() });
    await page.goto('/login');
    await page.getByLabel('Username').fill(PERFORMANCE_AUTH_USERNAME);
    await page.getByLabel('Password', { exact: true }).fill(PERFORMANCE_AUTH_PASSWORD);
    await Promise.all([
      page.waitForResponse(response => response.request().isNavigationRequest() && response.ok()),
      page.getByRole('button', { name: 'Sign in' }).click(),
    ]);
    // Owner (2026-12-26): sign-in opens Home.
    await galleryActions.switchToAllArtistsFromHome();
    await galleryActions.waitForGalleryReady();
    // The Artist Tree fold is saved per account; this case needs the expanded tree whatever an earlier test left.
    const navigation = navigationPanelActions.navigationPanel;
    if (await navigation.foldedAppShell.count()) {
      await navigation.artistTreeModeButton.click();
      await expect(navigation.appShell).not.toHaveClass(/is-artist-tree-folded/);
    }

    const rail = navigation.artistRail;
    const viewBar = navigation.libraryViewsBar;
    const albumDetails = trackModalActions.trackModal.dialog;
    // The rail stays while one of its rows has the focus; leaving Home clicked All Artists.
    await galleryActions.galleryPage.allArtistsLink.blur();
    await page.mouse.move(700, 300);
    await page.clock.fastForward(30_001);
    await expect(viewBar).toBeHidden();
    const hiddenTreeLeft = await navigation.readSidebarListLeft();

    await galleryActions.galleryPage.albumOpenTriggers.first().click();
    await expect(albumDetails).toBeVisible();
    await page.mouse.move(0, 300);
    await page.mouse.move(1, 500);
    await page.mouse.move(0, 700);
    await page.clock.fastForward(1_000);
    await expect(viewBar).toBeHidden();
    await expect(rail).toHaveClass(/is-library-mode-rail-hidden/);
    expect(await navigation.readSidebarListLeft()).toBe(hiddenTreeLeft);
    await expect(albumDetails).toBeVisible();

    await page.keyboard.press('Escape');
    await expect(albumDetails).toBeHidden();
    await page.mouse.move(700, 300);
    await page.mouse.move(1, 300);
    await expect(viewBar).toBeVisible();
  });

  test('FTC-NON-ALBUM-018 ends Loose Tracks range selection after release outside the table', {
    tag: '@area:gallery-search',
  }, async ({ page, artistPageSettingsActions, galleryActions }) => {
    await page.goto('/login');
    await page.getByLabel('Username').fill(PERFORMANCE_AUTH_USERNAME);
    await page.getByLabel('Password', { exact: true }).fill(PERFORMANCE_AUTH_PASSWORD);
    await Promise.all([
      page.waitForResponse(response => response.request().isNavigationRequest() && response.ok()),
      page.getByRole('button', { name: 'Sign in', exact: true }).click(),
    ]);
    // Owner (2026-12-26): sign-in opens Home.
    await galleryActions.switchToAllArtistsFromHome();
    await galleryActions.waitForGalleryReady();

    // All Loose Tracks shows its track count in its name (owner 2026-11-16), so the POM finds the row itself.
    await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
    await expect(page.getByRole('heading', { name: 'Loose Tracks', exact: true })).toBeVisible();

    const looseTracks = artistPageSettingsActions.artistPageSettings;
    const rows = looseTracks.nonAlbumTrackRows;
    await expect(rows.nth(3)).toBeVisible();
    const first = await rows.nth(0).boundingBox();
    const second = await rows.nth(1).boundingBox();
    const fourth = await rows.nth(3).boundingBox();
    const table = await looseTracks.nonAlbumTrackTable.boundingBox();

    await page.mouse.move(first.x + first.width / 2, first.y + first.height / 2);
    await page.mouse.down();
    await page.mouse.move(second.x + second.width / 2, second.y + second.height / 2);
    await page.mouse.move(Math.max(1, table.x - 8), second.y + second.height / 2);
    await page.mouse.up();
    await page.mouse.move(fourth.x + fourth.width / 2, fourth.y + fourth.height / 2);

    await expect(looseTracks.selectedNonAlbumTrackRows).toHaveCount(2);
    await expect(rows.nth(3)).not.toHaveClass(/album-track-table__row--selected/);
    await expect(looseTracks.nonAlbumSelectionCount).toHaveText('2 selected');
  });
});
