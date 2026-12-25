import { test, expect } from '../fixtures/mobileFeedbackTest.js';
import { TrackModal } from '../poms/trackModal.js';
import { GlobalPlayer } from '../poms/globalPlayer.js';
import { UtilityAppearanceTab } from '../poms/utilityAppearanceTab.js';
import { UtilityIntegrationsTab } from '../poms/utilityIntegrationsTab.js';

test('FTC-PHONE-FEEDBACK-022 Artist Tree album Back keeps the restored mobile gallery position stable', async ({ page, app }, testInfo) => {
  await app.libraryButton.click();
  await app.artist('Northlight').click();
  await expect(app.galleryContextName).toHaveText('Northlight family');
  await expect(app.galleryCards.first()).toBeVisible();
  await app.scrollRegion('gallery', 700);

  const before = await app.readVisibleGalleryAnchor();
  expect(before.scrollTop).toBeGreaterThan(0);

  // The case judges what a person sees: the gallery back at the same place, still, with nothing shifted. Whether it
  // passes or fails, every run also reports each visual phase that changed while the album page hid the gallery and
  // the app's own record of restores that moved it, so full CI runs keep hunting the trigger of the old
  // 647-instead-of-700 restore. Both are read by listening: nothing in the page is replaced.
  const watch = await app.watchHiddenGalleryPhase();
  try {
    await app.openAlbumFromGalleryAnchor(before.albumKey);
    await expect(app.albumPage).toBeVisible();
    await app.backButton.click();
    await expect(app.albumPage).not.toBeVisible();

    const samples = await app.observeGalleryStability(before.albumKey, 2500);
    expect(samples.length).toBeGreaterThan(30);
    for (const sample of samples) {
      expect(sample.scrollTop).toBeCloseTo(before.scrollTop, 0);
      expect(sample.cardOffsetTop).not.toBeNull();
      expect(sample.cardOffsetTop).toBeCloseTo(before.offsetTop, 0);
    }
    await expect(app.galleryContextName).toHaveText('Aster Lane');

    // The restored place leaves no shifted content: scrolled back to the top, the first artist starts at the edge.
    await app.scrollRegion('gallery', -2000);
    await expect.poll(() => app.readGalleryLeadingEdge()).toEqual({ scrollTop: 0, artist: 'Northlight', offsetTop: 0 });
  } finally {
    for (const record of await app.readHiddenGalleryPhase(watch)) {
      testInfo.annotations.push({ type: 'hidden-gallery-restore', description: JSON.stringify(record) });
      console.log(`[hidden-gallery-restore] ${JSON.stringify(record)}`);
    }
    for (const record of await app.readGalleryAnchorRestores()) {
      testInfo.annotations.push({ type: 'gallery-anchor-restore', description: JSON.stringify(record) });
      console.log(`[gallery-anchor-restore] ${JSON.stringify(record)}`);
    }
  }
});

test('FTC-PHONE-FEEDBACK-023 mobile touch scrolling moves the gallery monotonically without layout jitter', async ({ page, app }) => {
  await app.libraryButton.click();
  await app.allArtists.click();
  await expect(app.galleryCards.first()).toBeVisible();

  const scrollBox = await app.galleryScroll.boundingBox();
  if (!scrollBox) throw new Error('Gallery scroll surface is not visible.');
  const anchor = await app.readVisibleGalleryAnchor();
  const samples = [];
  const cdp = await page.context().newCDPSession(page);
  try {
    const x = Math.round(scrollBox.x + scrollBox.width / 2);
    const startY = Math.round(scrollBox.y + Math.min(scrollBox.height - 32, scrollBox.height * .82));
    const endY = Math.round(scrollBox.y + Math.max(32, scrollBox.height * .12));
    const point = y => ({ x, y, radiusX: 1, radiusY: 1, force: 1, id: 1 });
    await cdp.send('Input.dispatchTouchEvent', {
      type: 'touchStart',
      touchPoints: [point(startY)],
    });
    for (let step = 1; step <= 24; step += 1) {
      const y = Math.round(startY + ((endY - startY) * step) / 24);
      await cdp.send('Input.dispatchTouchEvent', {
        type: 'touchMove',
        touchPoints: [point(y)],
      });
      // Paces the touch moves as a finger's drag does.
      await page.waitForTimeout(12);
      samples.push(await app.readGalleryScrollSample(anchor.albumKey));
    }
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  } finally {
    await cdp.detach();
  }
  await expect.poll(() => app.readScroll(app.galleryScroll)).toBeGreaterThan(250);
  const moving = samples.filter((sample, index) => (
    index === 0 || sample.scrollTop !== samples[index - 1].scrollTop
  ));
  expect(moving.length).toBeGreaterThan(5);
  const committedStart = moving.findIndex(sample => sample.scrollTop >= 8);
  expect(committedStart).toBeGreaterThanOrEqual(0);
  const committedMoving = moving.slice(committedStart);
  const backwardDeltas = committedMoving.slice(1).map((sample, index) => (
    committedMoving[index].scrollTop - sample.scrollTop
  )).filter(delta => delta > 0);
  expect(backwardDeltas, JSON.stringify(committedMoving)).toEqual([]);
  const anchorCoordinates = samples
    .map(sample => sample.anchorCoordinate)
    .filter(value => Number.isFinite(value));
  expect(anchorCoordinates.length).toBeGreaterThan(5);
  expect(Math.max(...anchorCoordinates) - Math.min(...anchorCoordinates)).toBeLessThanOrEqual(1);
});

test('FTC-PHONE-FEEDBACK-024 row-body opens the sixteen-track album; scrolling shows a bar thumbnail; search leaves details', async ({ page, app, snapshot }) => {
  await app.search('Sixteen Horizons');
  await app.openAlbumBody('Sixteen Horizons');
  await expect(app.albumRows).toHaveCount(16);
  await expect(app.albumThumbnail).not.toBeVisible();
  const art = await app.albumCover.boundingBox(), table = await app.trackTable.boundingBox();
  expect(art.x).toBeCloseTo(table.x, 0);
  expect(art.x + art.width).toBeCloseTo(table.x + table.width, 0);
  await snapshot('21-sixteen-track-album');
  await app.scrollRegion('album', 520);
  await expect(app.albumThumbnail).toBeVisible();
  await snapshot('22-sticky-album-identity');
  await app.playRow(10);
  const player = new GlobalPlayer(page);
  await expect(player.title).toContainText('Quiet Motion');
  await expect(player.playButton).toHaveAttribute('aria-label', /Pause/);
  await expect(app.playerGlyph).toBeVisible();
  await expect(player.title).toHaveText('Quiet Motion');
  await expect(app.playerArtist).toHaveText('Northlight');
  await expect(app.playerTime).toHaveCSS('white-space', 'nowrap');
  await app.search('Echo Harbor');
  await expect(app.albumPage).not.toBeVisible();
  await expect(app.galleryCards.first()).toContainText('Another Shore');
  await expect(player.player).toBeVisible();
  await snapshot('23-search-from-album');
});

test('FTC-PHONE-FEEDBACK-025 single expanding search and zoom support 1/2/3 columns; Rows disappears at desktop width', async ({ page, app, snapshot }) => {
  await expect(app.searchButton).toHaveCount(1);
  await app.searchButton.click();
  await expect(app.searchInput).toBeFocused();
  await app.searchButton.click();
  await expect(app.searchInput).not.toBeVisible();
  await app.search('Northlight');
  await app.selectView('covers');
  for (const columns of [3, 2, 1]) {
    await app.selectColumns(columns);
    await app.expectGridColumns(columns);
    await expect(app.zoomButton).toHaveCount(0);
  }
  await expect.poll(async () => (await app.galleryCards.first().boundingBox())?.width).toBeGreaterThan(320);
  await snapshot('24-single-column-art');
  await page.setViewportSize({ width: 1366, height: 900 });
  await app.activeView.click();
  await expect(app.viewCluster.getByRole('button', { name: 'Rows', exact: true })).not.toBeVisible();
  await page.keyboard.press('Escape');
  await expect(app.mobileNavigation).not.toBeVisible();
  await snapshot('25-desktop-gallery');
});

test('FTC-PHONE-FEEDBACK-026 owner Settings drawer exposes real sections; subsections include Library and Scrobbling', async ({ page, app, snapshot }) => {
  await app.openSettings();
  await app.settingsSectionsButton.click();
  await expect(app.settingsDrawer.getByRole('button', { name: 'Rules', exact: true })).toBeVisible();
  await expect(app.settingsDrawer.getByRole('button', { name: 'Loops', exact: true })).toBeVisible();
  await expect(app.settingsDrawer.getByRole('button', { name: 'Log History', exact: true })).toBeVisible();
  expect((await app.settingsDrawer.boundingBox()).width).toBeLessThanOrEqual(390 * .75 + 1);
  await snapshot('26-settings-drawer');
  await page.keyboard.press('Escape');
  for (const section of ['rules', 'loops', 'log-history']) {
    await app.selectUtility(section);
    await expect(app.utilitiesPage).toHaveAttribute('data-active-tab', section);
  }
  await app.selectUtility('integrations');
  await app.selectSubsection('library');
  // Owner-approved 2026-11-29: the section picker is the shared dropdown input, so its label is its value.
  await expect(app.subsectionButton).toHaveValue('Library');
  await snapshot('27-library-settings');
  await app.selectSubsection('lastfm');
  const integration = new UtilityIntegrationsTab(page);
  await expect(integration.lastfmUsername).toBeVisible();
  await expect(app.subsectionButton).toHaveValue('Scrobbling');
  await snapshot('28-scrobbling-settings');
});

test('FTC-PHONE-FEEDBACK-027 mobile Appearance stays on Mobile, follows saved desktop, uses a page surface and pins player preview', async ({ page, app, snapshot }) => {
  const appearance = new UtilityAppearanceTab(page);
  await app.openSettings();
  await expect(app.mobileAppearance).toHaveAttribute('aria-pressed', 'true');
  await app.customAppearance.click();
  await appearance.paletteButton('parchment-pine').click();
  await app.saveAppearance.click();
  await expect(appearance.documentRoot).toHaveAttribute('data-appearance-palette', 'parchment-pine');
  await expect(app.appearanceEditor).toHaveCSS('background-color', 'rgb(232, 224, 207)');
  await expect(app.appearanceEditor).toHaveCSS('color', 'rgb(57, 60, 50)');
  await expect(app.searchControl).toHaveCSS('background-color', 'rgb(32, 36, 34)');
  await snapshot('29-light-appearance-page');
  await app.selectSubsection('seekbar');
  await expect(appearance.playerPreviewDock).toBeVisible();
  await app.scrollRegion('album', 350);
  await app.expectPlayerPreviewPinned(appearance.playerPreviewDock, 300);
  await snapshot('30-pinned-player-preview');
  await app.selectSubsection('album-page');
  await expect(app.albumLayout('classic_bar')).toBeVisible();
  await expect(app.albumLayout('stacked_bar')).toBeVisible();
  await expect(app.albumLayout('editorial_canvas')).toBeVisible();
  await snapshot('31-mobile-album-options');
});

test('FTC-PHONE-FEEDBACK-028 Cover Look Up has one header, two candidates, pinned action and artwork controls below the image', async ({ page, app, snapshot }) => {
  const details = new TrackModal(page);
  await app.search('Northlight');
  await app.openAlbumBody('Sixteen Horizons');
  await details.coverLookupButton.click();
  await expect(app.pageTitle).toHaveText('Cover Art Look Up');
  // Owner 2026-12-06 "Every file its own card" (af7b1e4cf): cover.jpg and the file it was copied from are separate cards.
  await expect(app.coverCandidates).toHaveCount(3);
  const first = await app.coverCandidates.nth(0).boundingBox(), second = await app.coverCandidates.nth(1).boundingBox();
  expect(first.y).toBeCloseTo(second.y, 0);
  expect(second.x).toBeGreaterThan(first.x);
  await expect(app.manualCoverSearch).toBeVisible();
  await expect(app.coverResults).toBeVisible();
  const before = await app.findBetterArt.boundingBox();
  await app.scrollRegion('cover', 800);
  const after = await app.findBetterArt.boundingBox();
  expect(after.y).toBeCloseTo(before.y, 0);
  expect(after.y + after.height).toBeLessThanOrEqual((await app.player.boundingBox()).y);
  await snapshot('32-cover-lookup');
  await app.backButton.click();
  await details.coverLightboxButton.click();
  await expect(app.fullArtwork).toBeVisible();
  // Owner-approved 2026-11-30: on a phone the next cover is a swipe away; there are no Previous or Next buttons.
  await expect(app.previousCoverButton).not.toBeVisible();
  await expect(app.nextCoverButton).not.toBeVisible();
  const firstCover = await app.fullArtwork.getAttribute('src');
  expect(firstCover).toBeTruthy();
  await app.swipeFullArtwork('left');
  await expect(app.fullArtwork, 'a left swipe shows the next cover').not.toHaveAttribute('src', firstCover);
  await expect(app.fullArtwork).toBeVisible();
  await snapshot('33-full-artwork-next-cover');
  await app.swipeFullArtwork('right');
  await expect(app.fullArtwork, 'a right swipe brings the first cover back').toHaveAttribute('src', firstCover);
});

test('FTC-PHONE-FEEDBACK-029 long related family stays narrow and All Artists follows the top scrolled artist', async ({ page, app, snapshot }) => {
  await app.libraryButton.click();
  await expect(app.artistHeading).toHaveText('Artists');
  expect((await app.artistRail.boundingBox()).width).toBeLessThanOrEqual(390 * .75 + 1);
  await app.artist('Northlight').click();
  await app.familyButton.click();
  await expect(app.familyPanel).toBeVisible();
  expect((await app.familyPanel.boundingBox()).width).toBeLessThanOrEqual(390 * .75 + 1);
  await expect.poll(() => app.familyArtists.count()).toBeGreaterThan(5);
  await snapshot('34-extended-artist-family');
  await page.keyboard.press('Escape');
  await app.libraryButton.click();
  await app.allArtists.click();
  await expect(app.home).not.toBeVisible();
  await app.scrollRegion('gallery', 1100);
  await expect(app.galleryContextName).not.toHaveText(/^(Home|Gallery)$/);
  await snapshot('35-all-artists-scrolled');
});
