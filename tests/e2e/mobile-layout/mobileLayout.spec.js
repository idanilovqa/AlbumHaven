import { test, expect } from '../support/mobileFixtures.js';
import path from 'node:path';
import fs from 'node:fs/promises';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { TrackModal } from '../poms/trackModal.js';
import { GlobalPlayer } from '../poms/globalPlayer.js';
import { CoverLookup } from '../poms/coverLookup.js';
import { UtilityAppearanceTab } from '../poms/utilityAppearanceTab.js';
import { UtilityIntegrationsTab } from '../poms/utilityIntegrationsTab.js';

const screenshotDirectory = path.resolve('test-results/mobile-screenshots');
async function capture(page, name) {
  await fs.mkdir(screenshotDirectory, { recursive: true });
  await page.screenshot({ path: path.join(screenshotDirectory, `${name}.png`), fullPage: true, animations: 'disabled' });
}
async function login(app) {
  await app.signIn('rendref', 'Phase Seven Owner Passphrase 2026!');
  await expect(app.galleryContextName).toHaveText('Rendref');
  await expect(app.homePanel).toHaveText('Nothing to show yet. Work in progress.');
}

test.beforeEach(async () => {
  const response = await fetch(`${process.env.MOBILE_LAYOUT_CONTROL_URL}/reset`, { method: 'POST' });
  expect(response.ok).toBeTruthy();
  // The fixture's gallery must never be silently empty: wait for the start-up publication to list its albums.
  await expect.poll(async () => (await (await fetch(`${process.env.MOBILE_LAYOUT_CONTROL_URL}/state`)).json()).gallery_album_count,
    { timeout: 60000, message: 'the reset fixture publishes a gallery with albums' }).toBeGreaterThan(0);
});

test('FTC-PHONE-LAYOUT-001 mobile Home and empty Search restore the unfiltered artist tree', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  await page.goto('/');
  await login(app);
  await app.libraryButton.click();
  await expect(app.artistTreeEntries.first()).toBeVisible();
  const rootArtists = await app.artistTreeEntries.allTextContents();
  expect(rootArtists.length).toBeGreaterThan(1);
  await app.allArtists.click();
  await app.searchButton.click();
  await app.searchInput.fill('Northlight');
  await app.searchInput.press('Enter');
  await expect(app.galleryCards.first()).toBeVisible();
  await app.revealHeaderActions();
  await app.libraryButton.click();
  await expect(app.artist('Northlight')).toBeVisible();
  await expect.poll(() => app.artistTreeEntries.allTextContents()).not.toEqual(rootArtists);
  await app.homeLink.click();
  await expect(app.home).toBeVisible();
  await app.libraryButton.click();
  await expect.poll(() => app.artistTreeEntries.allTextContents()).toEqual(rootArtists);
  // Owner-approved 2026-11-29: the open drawer covers the hamburger; its own Back closes it.
  await app.closeArtistRail.click();
  await expect(app.artistRail).not.toHaveClass(/is-mobile-drawer-open/);
  await app.searchButton.click();
  await expect(app.searchInput).toHaveValue('');
  await app.searchInput.press('Enter');
  await app.revealHeaderActions();
  await app.libraryButton.click();
  await expect(app.artistHeading).toHaveText('Artists');
  await expect.poll(() => app.artistTreeEntries.allTextContents()).toEqual(rootArtists);
  await expect(page).not.toHaveURL(/[?&]q=[^&]+/);
});

test('FTC-PHONE-LAYOUT-002 mobile login, Home rows, artist drawer, search and right-side family panel', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/');
  await capture(page, '01-mobile-login');
  await login(app);
  await expect(app.searchInput).not.toBeVisible();
  await expect(app.recentTab).toHaveAttribute('aria-selected', 'true');
  await expect(app.newsTab).toBeDisabled();
  await capture(page, '02-home-rows');
  await app.libraryButton.click();
  await expect(app.artistRail).toHaveClass(/is-mobile-drawer-open/);
  await expect.poll(() => app.librarySectionLabelsFit()).toBeTruthy();
  await capture(page, '03-artist-navigation');
  await expect(app.artistHeading).toHaveText('Artists');
  await expect(app.artistPlaceholderTabs).toHaveCount(0);
  await app.allArtists.click();
  await app.expectGalleryAlbumInventory([
    'Another Shore', 'First Light', 'The Quiet Hours', 'Fuyu no Minato ni Tomoru, Chiisana Mado',
    'Night Atlas', 'After the Rain', 'Blue Frequency', 'Between Two Skies',
  ], 'Between Two Skies');
  await expect(app.artistRail).not.toHaveClass(/is-mobile-drawer-open/);
  await app.searchButton.click();
  await expect(app.searchInput).toBeFocused();
  await app.searchInput.fill('Northlight');
  await app.searchInput.press('Enter');
  await expect(app.galleryCards.first()).toBeVisible();
  await capture(page, '04-search-gallery');
  await app.revealHeaderActions();
  await app.libraryButton.click();
  await app.artist('Northlight').click();
  await expect(app.artistRail).not.toHaveClass(/is-mobile-drawer-open/);
  const family = app.familyButton;
  await expect(family).toBeVisible();
  await family.click();
  try { await expect(app.familyPanel).toBeVisible(); }
  finally { await fs.writeFile(path.join(screenshotDirectory, 'family-diagnostic.json'), JSON.stringify({errors, ...await app.diagnosticState()}, null, 2)); }
  await capture(page, '05-artist-family');
  const familyBounds = await app.familyPanel.boundingBox();
  expect(familyBounds.x + familyBounds.width).toBeCloseTo(390, 0);
  await page.keyboard.press('Escape');
  await expect(app.familyPanel).not.toBeVisible();
  expect(errors).toEqual([]);
});

test('FTC-PHONE-LAYOUT-003 two- and three-column cards and art-only modes persist to a fresh mobile session', async ({ page, mobileBrowserSessions }) => {
  const app = new MobileLayoutPage(page);
  await login(app);
  await app.browseArtist();
  await app.selectView('cards');
  await app.selectColumns(2);
  await capture(page, '06-home-cards-two-columns');
  await app.selectColumns(3);
  await expect(app.galleryGrid).toHaveCSS('grid-template-columns', /\S+ \S+ \S+/);
  await expect(app.galleryContextName).toHaveText('Northlight');
  await capture(page, '07-home-cards-three-columns');
  const saved = page.waitForResponse(response => response.url().includes('/account/layout-preferences')
    && response.request().method() === 'PUT'
    && response.request().postDataJSON()?.changes?.galleryDisplayPreferences?.defaultGalleryDisplayMode === 'covers');
  await app.selectView('covers');
  expect((await saved).status()).toBe(200);
  await capture(page, '08-home-art-only');
  const session = await mobileBrowserSessions.create({ baseURL: new URL(page.url()).origin, viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  try {
    const another = session.page;
    const anotherApp = new MobileLayoutPage(another);
    await login(anotherApp);
    await anotherApp.browseArtist();
    await expect(anotherApp.galleryCards.first()).toHaveAttribute('data-gallery-display', 'covers');
    await anotherApp.expectGridColumns(3);
    await expect(anotherApp.zoomButton).toHaveCount(0);
  } finally { await session.close(); }
});

test('FTC-PHONE-LAYOUT-004 album details are a page, keep the player, support Back and full artwork', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  await login(app);
  await app.browseArtist();
  await app.galleryAlbums.first().click();
  await expect(app.albumPage).toBeVisible();
  await expect(app.trackTable).toBeVisible();
  const details = new TrackModal(page);
  await details.coverLightboxButton.click();
  await expect(details.lightboxImage).toBeVisible();
  await capture(page, '15-full-artwork');
  await details.lightboxCloseButton.click();
  await expect(app.albumDialogs).toHaveCount(0);
  await expect(app.editTags).not.toBeVisible();
  await capture(page, '09-album-details');
  await app.backButton.click();
  await expect(app.galleryCards.first()).toBeVisible();
  await page.goForward();
  await expect(app.trackTable).toBeVisible();
  await app.backButton.click();
  await app.browseArtist();
  await app.galleryAlbums.first().click();
  await expect(app.trackTable).toBeVisible();
  await expect(app.player).toBeVisible();
});

test('FTC-PHONE-LAYOUT-005 Appearance and Integrations use pages and restricted utilities are absent', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  await login(app);
  await app.openSettings();
  await expect(app.utilityTab('problematic-files')).not.toBeVisible();
  await expect(app.utilityTab('rules')).not.toBeVisible();
  await expect(app.utilitiesDialogs).toHaveCount(0);
  await capture(page, '10-appearance');
  await app.selectUtility('integrations');
  await app.selectSubsection('lastfm');
  await expect(app.pageTitle).toHaveText('Integrations');
  const integrations = new UtilityIntegrationsTab(page);
  // Owner-approved 2026-11-29: the section picker is the shared dropdown input, so its label is its value.
  await expect(app.subsectionButton).toHaveValue('Scrobbling');
  await expect(integrations.lastfmUsername).toBeVisible();
  await capture(page, '11-integrations');
  await app.backButton.click();
  await expect(app.home).toBeVisible();
  await expect(app.profileButton).toHaveCount(0);
  await app.openPassword();
  await expect(app.securityHeading).toBeVisible();
  await capture(page, '12-account');
});

test('FTC-PHONE-LAYOUT-006 narrow phones do not overflow and wide tablets retain desktop geometry', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  await page.setViewportSize({ width: 320, height: 740 });
  await login(app);
  await app.browseArtist();
  await app.selectView('cards');
  expect(await app.galleryTitleFits()).toBe(true);
  await capture(page, '13-narrow-phone');
  const noOverflow = await app.hasNoHorizontalOverflow();
  expect(noOverflow).toBeTruthy();
  await page.setViewportSize({ width: 1180, height: 820 });
  await expect(app.mobileNavigation).not.toBeVisible();
  await expect(app.artistRail).toBeVisible();
  await app.searchInput.fill('Northlight');
  await app.searchInput.press('Enter');
  await expect(app.galleryCards.first()).toBeVisible();
  await expect.poll(async () => (await app.galleryCards.first().boundingBox())?.width || 0).toBeGreaterThan(100);
  await capture(page, '14-wide-tablet');
});


test('FTC-PHONE-LAYOUT-007 mobile appearance can be customized, saved and linked back without changing the base profile', async ({page}) => {
  const app = new MobileLayoutPage(page), appearance = new UtilityAppearanceTab(page);
  await login(app);
  await app.openSettings();
  await expect(app.mobileAppearance).toHaveAttribute('aria-pressed', 'true');
  await expect(app.followAppearance).toHaveAttribute('aria-pressed', 'true');
  await expect(app.appearanceFields).toHaveAttribute('disabled', '');
  await expect(appearance.paletteButton('parchment-pine')).toBeDisabled();
  const basePalette = await appearance.documentRoot.getAttribute('data-appearance-palette');
  await app.customAppearance.click();
  await expect(app.appearanceFields).not.toHaveAttribute('disabled');
  await expect(appearance.paletteButton('parchment-pine')).toBeEnabled();
  await appearance.paletteButton('parchment-pine').click();
  await expect(appearance.documentRoot).toHaveAttribute('data-appearance-palette', 'parchment-pine');
  const saved = page.waitForResponse(response => response.url().endsWith('/account/appearance') && response.request().method() === 'PUT');
  await app.saveAppearance.click();
  expect((await saved).status()).toBe(200);
  await expect(appearance.documentRoot).toHaveAttribute('data-appearance-palette', 'parchment-pine');
  await capture(page, '16-custom-mobile-appearance');
  await page.reload();
  await expect(app.customAppearance).toHaveAttribute('aria-pressed', 'true');
  await expect(appearance.documentRoot).toHaveAttribute('data-appearance-palette', 'parchment-pine');
  await app.followAppearance.click();
  await app.saveAppearance.click();
  await expect.poll(() => appearance.documentRoot.getAttribute('data-appearance-palette')).toBe(basePalette);
});

test('FTC-PHONE-LAYOUT-008 real local playback continues across pages and player artwork opens its album', async ({page}) => {
  const app = new MobileLayoutPage(page), details = new TrackModal(page), player = new GlobalPlayer(page);
  await login(app);
  const mountedPlayer = await player.player.elementHandle();
  await app.browseArtist();
  await app.galleryAlbums.first().click();
  await details.playButtonAt(1).click();
  await expect(player.title).toContainText('Small Hours');
  await expect(player.playButton).toHaveAttribute('aria-label', /Pause/);
  const bounds = await player.playButton.boundingBox();
  expect(bounds.x).toBeGreaterThanOrEqual(0);
  expect(bounds.x + bounds.width).toBeLessThanOrEqual(390);
  await capture(page, '17-playing-album');
  await app.openSettings();
  expect(await player.isConnected(mountedPlayer)).toBeTruthy();
  await expect(player.playButton).toHaveAttribute('aria-label', /Pause/);
  await expect(player.title).toContainText('Coming Home', {timeout: 25000});
  await player.coverButton.click();
  await expect(app.trackTable).toBeVisible();
  await expect(app.utilitiesPage).not.toBeVisible();
  await details.coverLookupButton.click();
  const lookup = new CoverLookup(page);
  await expect(app.coverLookupPage).toBeVisible();
  await expect(lookup.modalDialog).toHaveAttribute('role', 'region');
  await expect(lookup.activeLocalCoverCard).toBeVisible();
  await expect(app.utilitiesPage).not.toBeVisible();
  const coverBounds = await lookup.activeLocalCoverCard.boundingBox();
  expect(coverBounds.y).toBeGreaterThanOrEqual(100);
  expect(coverBounds.y).toBeLessThan(740);
  await capture(page, '18-cover-lookup');
  await app.backButton.click();
  await expect(app.trackTable).toBeVisible();
  await mountedPlayer.dispose();
});

test('FTC-PHONE-LAYOUT-009 artists without albums in the selected sources are not in the artist tree', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  const everyArtist = ['Echo Harbor', 'Mira Vale', 'Northlight', 'Northlight & Mira Vale'];
  await login(app);
  await app.libraryButton.click();
  await expect.poll(() => app.treeArtistNames()).toEqual(everyArtist);
  await app.closeArtistRail.click();
  await app.expectSourcesDot(false);
  await app.setSource('Main Library', false);
  await app.expectSourcesDot(true);
  await app.setSource('Hoard', false);
  await app.libraryButton.click();
  await expect.poll(() => app.treeArtistNames()).toEqual(['Echo Harbor']);
  await app.artist('Echo Harbor').click();
  await app.expectGalleryAlbumInventory(['Another Shore'], 'Another Shore');
  await expect(app.galleryContextName).toHaveText('Echo Harbor');
  // The saved filter also governs the place Back returns to.
  await page.goBack();
  await app.revealHeaderActions();
  await app.libraryButton.click();
  await expect.poll(() => app.treeArtistNames()).toEqual(['Echo Harbor']);
  await app.closeArtistRail.click();
  await app.setSource('Main Library', true);
  await app.expectSourcesDot(true);
  await app.libraryButton.click();
  await expect.poll(() => app.treeArtistNames()).toEqual(everyArtist);
  await app.closeArtistRail.click();
  await app.setSource('Hoard', true);
  await app.expectSourcesDot(false);
});

test('FTC-PHONE-LAYOUT-010 a source switched off on an artist page leaves its artist out of the tree until it is switched back on', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  const everyArtist = ['Echo Harbor', 'Mira Vale', 'Northlight', 'Northlight & Mira Vale'];
  await login(app);
  await app.libraryButton.click();
  await expect.poll(() => app.treeArtistNames()).toEqual(everyArtist);
  await app.artist('Mira Vale').click();
  await expect(app.galleryContextName).toHaveText('Mira Vale');
  // The switch's refresh, and the tree that follows it while the tree is still being built, keep Sources open.
  let refreshed = app.waitForArtistPageSourceRefresh();
  await app.switchSource('Main Library', false);
  await refreshed();
  await app.expectSourcesMenuOpen();
  await app.closeSourcesMenu();
  // The gallery stays on the artist and says why it is empty.
  await expect(app.galleryContextName).toHaveText('Mira Vale');
  await expect(app.sourceFilterEmpty.getByRole('status')).toHaveText('No albums in the selected sources');
  await expect(app.galleryCards).toHaveCount(0);
  await app.libraryButton.click();
  await expect.poll(() => app.treeArtistNames()).toEqual(['Echo Harbor']);
  await expect(app.selectedTreeArtist).toHaveCount(0);
  await app.closeArtistRail.click();
  refreshed = app.waitForArtistPageSourceRefresh();
  await app.switchSource('Main Library', true);
  await refreshed();
  await app.expectSourcesMenuOpen();
  await app.closeSourcesMenu();
  await expect(app.galleryCards.getByRole('button', { name: 'First Light', exact: true })).toBeVisible();
  await app.libraryButton.click();
  await expect.poll(() => app.treeArtistNames()).toEqual(everyArtist);
  await expect(app.selectedTreeArtist).toHaveAttribute('data-sidebar-artist', 'Mira Vale');
  await expect(app.selectedTreeArtist).toBeInViewport();
  await expect(app.galleryContextName).toHaveText('Mira Vale');
});

test('FTC-PHONE-LAYOUT-011 an artist with no albums in the selected sources says so and can show every source again', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  await login(app);
  await page.goto('/?surface=albums&artist=Northlight&gallery_scope=all&category=new_arrivals');
  await expect(app.galleryContextName).toHaveText('Northlight');
  const notice = app.sourceFilterEmpty;
  await expect(notice.getByRole('status')).toHaveText('No albums in the selected sources');
  await expect(app.galleryCards).toHaveCount(0);
  await app.expectSourcesDot(true);
  await notice.getByRole('button', { name: 'Show all sources', exact: true }).click();
  await expect(notice).toHaveCount(0);
  await expect(app.galleryCards.getByRole('button', { name: 'After the Rain', exact: true })).toBeVisible();
  await expect(app.galleryContextName).toHaveText('Northlight');
  await app.expectSourcesDot(false);
});

// D2: the fixture stores MusicBrainz answers for two albums (seed_mobile_d2_musicbrainz): a credit naming two
// library artists and a Latin pseudo-release; one track has a Japanese title and a featured artist.
test('FTC-PHONE-LAYOUT-012 D2 row 37: a long press offers "Go to artist" once per credited artist and opens that artist', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  await login(app);
  await app.browseArtist('Northlight & Mira Vale');
  await app.longPressAlbum('Between Two Skies');
  await expect(app.albumContextMenuItems).toHaveText(['Go to artist: Northlight', 'Go to artist: Mira Vale']);
  await capture(page, '37-go-to-artist');
  await app.albumContextMenu.getByRole('button', { name: 'Go to artist: Mira Vale', exact: true }).click();
  await expect(app.albumContextMenu).toBeHidden();
  await expect(app.galleryContextName).toHaveText('Mira Vale');
  await expect(app.galleryCards.getByRole('button', { name: 'First Light', exact: true })).toBeVisible();
  // An album credited to one artist offers that artist alone.
  await app.longPressAlbum('First Light');
  await expect(app.albumContextMenuItems).toHaveText(['Go to artist: Mira Vale']);
});

test('FTC-PHONE-LAYOUT-013 D2 row 20: a phone tracklist keeps the Latin form on the title\'s line and puts the dimmed credit below', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  await login(app);
  await app.browseArtist('Northlight & Mira Vale');
  await app.galleryCards.getByRole('button', { name: 'Blue Frequency', exact: true }).click();
  await expect(app.trackTable).toBeVisible();
  const row = app.trackTable.locator('[data-track-row-path]').filter({ hasText: '夜明けの歌' });
  const latin = row.locator('.album-track-table__transliteration');
  const credit = row.locator('.album-track-table__secondary');
  await expect(latin).toBeVisible();
  await expect(latin).toContainText('Yoake no Uta');
  await expect(credit).toHaveText('Aster Lane / feat. Mira Vale');
  // The featured artist is underlined on the dimmed line; a credited library artist is a link.
  await expect(credit.locator('.album-track-table__credit-guest')).toHaveText('Mira Vale');
  const link = credit.getByRole('button', { name: 'Mira Vale', exact: true });
  await expect(link).toHaveAttribute('data-open-artist', 'Mira Vale');
  await expect(credit.locator('[title="Not in your library"]')).toHaveText('Aster Lane');
  expect(await credit.innerHTML()).not.toMatch(/="[^"]*<span/);
  // The Latin form starts on the title's own line, after its dot; it may wrap on but never starts a line of its own.
  await expect(latin.locator('[aria-hidden="true"]')).toBeVisible();
  const [titleLine, latinFirstLine] = await Promise.all([
    row.locator('.album-track-table__title').evaluate((node) => { const range = document.createRange(); range.selectNodeContents(node.firstChild); return range.getBoundingClientRect().toJSON(); }),
    latin.evaluate((node) => node.getClientRects()[0].toJSON())]);
  expect(latinFirstLine.top).toBeLessThan(titleLine.bottom);
  const [latinBox, creditBox, rowBox] = await Promise.all([latin.boundingBox(), credit.boundingBox(), row.boundingBox()]);
  expect(creditBox.y).toBeGreaterThanOrEqual(latinBox.y + latinBox.height - 1);
  expect(creditBox.y + creditBox.height).toBeLessThanOrEqual(rowBox.y + rowBox.height);
  const plain = app.trackTable.locator('[data-track-row-path]').filter({ hasText: 'Open Water' });
  expect(rowBox.height).toBeGreaterThan((await plain.boundingBox()).height);
  await capture(page, '20-tracklist-latin-credit');
});

test('FTC-PHONE-LAYOUT-014 D2 row 21: Settings excludes Japanese with a grey removable pill and the tracklist drops its Latin form', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  await login(app);
  await app.openSettings();
  await app.selectSubsection('album-page');
  await app.customAppearance.click();
  await app.latinLanguagesButton.click();
  await expect(app.latinLanguageSwitch('Japanese')).toHaveAttribute('aria-checked', 'false');
  await app.latinLanguageSwitch('Japanese').click();
  await expect(app.latinLanguageSwitch('Japanese')).toHaveAttribute('aria-checked', 'true');
  await expect(app.latinLanguageSwitch('Japanese')).toBeVisible(); // a switch row keeps the menu open
  await app.latinLanguageSwitch('Korean').click();
  await capture(page, '21-choose-languages');
  await page.keyboard.press('Escape');
  await expect(app.latinLanguageSwitch('Japanese')).toBeHidden();
  await expect(app.latinLanguagePills).toHaveText(['Japanese×', 'Korean×']);
  // One chip-input section: the pills sit directly under the control, inside its block, from its left edge;
  // there is no second "Excluded languages" row.
  const picker = page.locator('.appearance-album-page .appearance-transliteration-picker');
  await expect(picker).toHaveCount(1);
  await expect(picker.locator('[data-latin-language-pills] .ui-metadata-pill--removable')).toHaveCount(2);
  await expect(page.locator('.appearance-album-page')).not.toContainText('Excluded languages');
  const [label, control, firstPill] = await Promise.all([picker.locator('strong').first().boundingBox(),
    app.latinLanguagesButton.boundingBox(), app.latinLanguagePills.first().boundingBox()]);
  expect(firstPill.y).toBeGreaterThanOrEqual(control.y + control.height);
  expect(firstPill.y - (control.y + control.height)).toBeLessThanOrEqual(16);
  expect(Math.abs(firstPill.x - label.x)).toBeLessThanOrEqual(1);
  // Grey: the shared neutral metadata pill, with no tone (country violet, genre gold).
  await expect(app.latinLanguagePills.first()).toHaveClass('ui-metadata-pill ui-metadata-pill--removable');
  const [removable, neutral] = await app.latinLanguagePills.first().evaluate((pill) => {
    const plain = Object.assign(document.createElement('span'), { className: 'ui-metadata-pill', textContent: 'x' });
    pill.after(plain);
    const colors = (element) => { const style = getComputedStyle(element); return [style.backgroundColor, style.borderTopColor, style.color]; };
    const result = [colors(pill), colors(plain)];
    plain.remove();
    return result;
  });
  expect(removable).toEqual(neutral);
  await app.latinLanguagePills.filter({ hasText: 'Korean' }).getByRole('button', { name: 'Remove Korean' }).click();
  await expect(app.latinLanguagePills).toHaveText(['Japanese×']);
  await expect(page.locator('[data-latin-preview="jpn"]')).toBeHidden();
  await expect(page.locator('[data-latin-preview="kor"]')).toBeVisible();
  await app.latinLanguagePills.first().scrollIntoViewIfNeeded();
  await capture(page, '21-exclude-languages');
  await app.saveAppearanceChanges();
  await expect(page.locator('html')).toHaveAttribute('data-excluded-latin-languages', 'jpn');
  await app.backButton.click();

  await app.browseArtist('Northlight & Mira Vale');
  await app.galleryCards.getByRole('button', { name: 'Blue Frequency', exact: true }).click();
  const row = app.trackTable.locator('[data-track-row-path]').filter({ hasText: '夜明けの歌' });
  await expect(row).toBeVisible();
  await expect(row.locator('.album-track-table__transliteration')).toHaveCount(0);
  await expect(row).not.toContainText('Yoake no Uta');
  await capture(page, '21-tracklist-without-latin');

  // Removing the pill brings the Latin form back after a reload.
  await app.openSettings();
  await app.selectSubsection('album-page');
  await app.latinLanguagePills.first().getByRole('button', { name: 'Remove Japanese' }).click();
  await expect(app.latinLanguagePills).toHaveCount(0);
  // With none chosen the section is the control alone: no placeholder and no empty row under it.
  await expect(page.locator('.appearance-album-page [data-latin-language-pills]')).toBeHidden();
  await expect(page.locator('.appearance-album-page .appearance-transliteration-picker')).not.toContainText('None');
  await app.saveAppearanceChanges();
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-excluded-latin-languages', '');
  await app.backButton.click(); // back to Blue Frequency, the view Settings opened from
  await expect(app.pageTitle).toHaveText('Blue Frequency');
  await expect(app.trackTable.locator('[data-track-row-path]').filter({ hasText: '夜明けの歌' })
    .locator('.album-track-table__transliteration')).toContainText('Yoake no Uta');
});

test('FTC-PHONE-LAYOUT-015 D2 U2: a phone card title cut at two lines fills both lines; a title that fits keeps whole words', async ({ page }) => {
  const long = 'Fuyu no Minato ni Tomoru, Chiisana Mado';
  const app = new MobileLayoutPage(page);
  await login(app);
  await app.browseArtist();
  await app.selectView('cards');
  await app.selectColumns(3);
  await expect.poll(async () => (await app.cardTitleLines(long)).clamped).toBe(true);
  const cut = await app.cardTitleLines(long);
  expect(cut.visible).toHaveLength(2);
  for (const width of cut.visible) expect(width).toBeGreaterThan(cut.width * 0.85);
  expect((await app.cardTitleLines('Night Atlas')).clamped).toBe(false);
  await capture(page, 'u2-clamped-title');
});

test('FTC-PHONE-LAYOUT-016 D2 rows 38/39: a phone card and list row show the source as a frameless glyph on the cover, not in the card text', async ({ page }) => {
  const app = new MobileLayoutPage(page);
  await login(app);
  await app.browseArtist('Echo Harbor');
  for (const view of ['cards', 'list']) {
    await app.selectView(view);
    const card = app.galleryCards.filter({ has: page.getByRole('button', { name: 'Another Shore', exact: true }) });
    const glyph = card.getByRole('button', { name: 'New Arrivals', exact: true });
    await expect(glyph).toBeVisible();
    await expect(card.locator('.gallery-card-info .gallery-source-action')).toHaveCount(0);
    const [cover, box] = await Promise.all([card.locator('.album-card__artbox-trigger').boundingBox(), glyph.boundingBox()]);
    expect(box.x - cover.x).toBeGreaterThanOrEqual(0);
    expect(box.x - cover.x).toBeLessThanOrEqual(4);
    expect(box.y - cover.y).toBeGreaterThanOrEqual(0);
    expect(box.y - cover.y).toBeLessThanOrEqual(4);
    expect([Math.round(box.width), Math.round(box.height)]).toEqual([24, 24]);
    expect(await glyph.evaluate((node) => { const style = getComputedStyle(node); return [style.borderTopWidth, style.backgroundColor, style.boxShadow]; }))
      .toEqual(['0px', 'rgba(0, 0, 0, 0)', 'none']);
    await capture(page, `38-source-glyph-${view}`);
  }
});
