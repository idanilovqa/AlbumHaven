import { expect } from '@playwright/test';
import { CapabilityBoundaryPage } from '../poms/capabilityBoundaryPage.js';
import { GalleryPage } from '../../poms/galleryPage.js';
import { GalleryActions } from '../../actions/galleryActions.js';
import { TrackModal } from '../../poms/trackModal.js';
import { TrackModalActions } from '../../actions/trackModalActions.js';
import { CoverLookup } from '../../poms/coverLookup.js';
import { CoverLookupActions } from '../../actions/coverLookupActions.js';
import { UtilityProblematicFilesTab } from '../../poms/utilityProblematicFilesTab.js';
import { UtilityProblematicFilesActions } from '../../actions/utilityProblematicFilesActions.js';
import { MobileLayoutPage } from '../../poms/mobileLayoutPage.js';
import { openCapabilityFixtureAlbum } from './capabilityEditorActions.js';

async function expectControl(control, allowed) {
  if (allowed) await expect(control).toBeVisible();
  else await expect(control).toBeHidden();
}

// A phone browses from its Home page through the Artists drawer, and an album is a page it leaves with Back.
export async function openBoundaryAlbum(page, galleryActions, profile) {
  if (profile.phone) await new MobileLayoutPage(page).browseArtist('Settings Navigation Fixture');
  await openCapabilityFixtureAlbum(galleryActions);
}

export async function closeBoundaryAlbum(trackModalActions, profile) {
  if (profile.phone) await trackModalActions.backFromMobilePage();
  else await trackModalActions.close();
}

// Settings sections: the dialog's tabs, or on a phone its sections drawer; the selected tab is the same state.
export function settingsSections(page, profile, ui) {
  if (!profile.phone) {
    return {
      async expectOffered(expected) {
        for (const [key, allowed] of expected) await expectControl(ui.tab(key), allowed);
      },
      select: (key) => ui.tab(key).click(),
      close: () => ui.settings.closeSettings(),
    };
  }
  const phone = new MobileLayoutPage(page);
  return {
    async expectOffered(expected) {
      await phone.settingsSectionsButton.click();
      await expect(phone.settingsDrawer).toBeVisible();
      for (const [key, allowed] of expected) {
        await expectControl(phone.settingsDrawer.locator(`[data-mobile-settings-choice="${key}"]`), allowed);
      }
      await phone.settingsDrawer.locator('[data-close-mobile-settings]').click();
      await expect(phone.settingsDrawer).toBeHidden();
    },
    select: (key) => phone.selectUtility(key),
    async close() {
      await phone.backButton.click();
      await expect(phone.utilitiesPage).toBeHidden();
    },
  };
}

export async function assertCapabilityBoundary(page, profile, testInfo) {
  const allowed = new Set(profile.visible);
  const ui = new CapabilityBoundaryPage(page);
  if (profile.noView) {
    await page.goto('/admin/members');
    await expect(ui.usersHeading).toBeVisible();
    await expect(ui.addUser).toBeVisible();
    await expect(ui.ownerActions).toHaveCount(0);
    const response = await page.goto('/');
    expect(response.status()).toBe(403);
    await expect(ui.forbidden).toBeVisible();
    await expect(ui.libraryShell).toHaveCount(0);
    await expect(ui.player).toHaveCount(0);
    return;
  }
  const galleryPage = new GalleryPage(page, testInfo);
  const gallery = new GalleryActions(galleryPage);
  const album = new TrackModal(page, testInfo);
  const tracks = new TrackModalActions(album);
  const covers = new CoverLookupActions(new CoverLookup(page, testInfo));
  await page.goto('/');
  await openBoundaryAlbum(page, gallery, profile);
  await expect(album.title).toContainText('Uninterrupted Session');
  await expect(album.trackRows).toHaveCount(1);
  await expect(album.detailedCoverImage).toBeVisible();
  await expectControl(album.playButtonAt(0), allowed.has('play'));
  await expectControl(album.editTagsButton, allowed.has('edit'));
  await expectControl(album.coverLookupButton, allowed.has('covers'));
  await expectControl(ui.folder, allowed.has('folder'));
  await expectControl(ui.coverLookup, allowed.has('covers'));
  await expectControl(ui.scanIndicator, allowed.has('scan'));
  if (!allowed.has('play')) await expect(ui.player).toBeHidden();
  if (!allowed.has('create')) await expect(ui.visibleLoopCreation).toHaveCount(0);
  if (allowed.has('covers')) {
    await tracks.openCoverLookup();
    await covers.waitForModalReady();
    await expect(covers.coverLookup.findBetterButton).toBeVisible();
    await expectControl(covers.coverLookup.manualUrlInput, !profile.providerOnly);
    await expectControl(covers.coverLookup.addImageButton, !profile.providerOnly);
    await expectControl(covers.coverLookup.manualExtractButton, !profile.providerOnly);
    await expectControl(covers.coverLookup.activeLocalCoverCard, !profile.providerOnly);
    // Owner 2026-11-17: covers are never edited on TV, so Cover Look Up there has no Save.
    await expectControl(covers.coverLookup.saveRemoteButton, !profile.providerOnly);
    await expectControl(ui.coverDelete.first(), allowed.has('delete'));
    if (profile.phone) await covers.backFromMobilePage();
    else await covers.closeModal();
  }
  await closeBoundaryAlbum(tracks, profile);
  const card = galleryPage.albumCard.cardByIdentity('Settings Navigation Fixture', 'Boundary Arrival', '2026');
  await expect(card).toBeVisible();
  // Two pressings share the title (INT-007): Problematic Files below selects this one by its key.
  const boundaryKey = await galleryPage.albumCard.readRequestKeyByIdentity('Settings Navigation Fixture', 'Boundary Arrival', '2026');
  await card.click({ button: 'right' });
  if (profile.name === 'mobile') {
    // A phone's long press offers the album's artists and nothing else.
    await expect(ui.galleryContextMenu).toBeVisible();
    await expect(ui.galleryContextMenu.locator('[data-album-card-action]:not([data-album-card-action="go-to-artist"])')).toHaveCount(0);
    await expect(ui.galleryContextMenu.locator('[data-album-card-action="go-to-artist"]').first()).toBeVisible();
    await expect(ui.galleryFolder).toBeHidden();
    await expect(ui.galleryVersion).toBeHidden();
  } else {
    await expectControl(ui.galleryFolder, allowed.has('folder'));
    await expectControl(ui.galleryVersion, allowed.has('repair'));
  }
  await page.keyboard.press('Escape');
  await gallery.selectAlbumDetailsByIdentity({
    artist: 'Settings Navigation Fixture', album: 'Missing Boundary Session', year: '2026',
  });
  await expect(album.title).toContainText('Missing Boundary Session');
  await expect(album.missingAlert).toBeVisible();
  await expectControl(album.removeMissingAlbumButton, allowed.has('delete'));
  await closeBoundaryAlbum(tracks, profile);
  await ui.menu.settingsButton.click();
  await expect(ui.menu.accountMenu).toBeVisible();
  await expectControl(ui.menu.adminPanelMenuItem, allowed.has('admin'));
  await ui.menu.settingsMenuItem.click();
  await expect(ui.settingsDialog).toBeVisible();
  const sections = settingsSections(page, profile, ui);
  await sections.expectOffered([
    ['appearance', true],
    ...['problematic-files', 'rules', 'log-history'].map((key) => [key, allowed.has('repair')]),
    ['loops', allowed.has('practice')],
    ['integrations', allowed.has('integrations')],
  ]);
  await sections.select('appearance');
  await expect(ui.tab('appearance')).toHaveAttribute('aria-selected', 'true');
  await expect(ui.notice).toBeHidden();
  if (allowed.has('repair')) {
    await sections.select('problematic-files');
    await expect(ui.tab('problematic-files')).toHaveAttribute('aria-selected', 'true');
    const problems = new UtilityProblematicFilesTab(page, testInfo);
    const problemActions = new UtilityProblematicFilesActions(problems);
    await problemActions.selectListItemByKey(boundaryKey);
    await expect(problems.detailTitle).toContainText('Boundary Arrival');
    // Owner (2026-11-25): folders reach only path readers; an enrolled member has no library.paths.read.
    const folders = await problemActions.readSelectedDetailFolders();
    expect(folders.payload.allowed['library.paths.read'], `${profile.name} reads no paths`).not.toBe(true);
    expect(folders.payload.hasAlbumFolders || folders.payload.hasDuplicateFolders, `${profile.name} receives no folder`).toBe(false);
    await expect(problems.detailFolderRows).toHaveCount(0);
    await expect(problems.detectedProblemsHeading).toHaveCount(0);
    await expect(problems.albumProblemPills.first()).toBeVisible();
    await expect(problems.excludeProblemButton).toBeVisible();
    await expectControl(problems.detailEditTagsButton, allowed.has('edit'));
    await expectControl(problems.detailOpenInExplorerButton, allowed.has('folder'));
    for (const key of ['rules', 'log-history']) {
      await sections.select(key);
      await expect(ui.tab(key)).toHaveAttribute('aria-selected', 'true');
      await expect(ui.notice).toBeHidden();
    }
  }
  if (allowed.has('practice')) {
    await sections.select('loops');
    await expect(ui.tab('loops')).toHaveAttribute('aria-selected', 'true');
    await expect(ui.notice).toBeHidden();
  }
  await sections.close();
  if (allowed.has('admin')) {
    await page.goto('/admin/members');
    await expect(ui.usersHeading).toBeVisible();
    await expect(ui.addUser).toBeVisible();
    await expect(ui.ownerActions).toHaveCount(0);
  } else {
    const response = await page.goto('/admin/members');
    expect(response.status()).toBe(403);
    await expect(ui.adminForbidden).toBeVisible();
  }
}
