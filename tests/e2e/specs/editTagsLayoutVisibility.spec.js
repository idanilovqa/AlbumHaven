import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';

// Owner decision (2026-11-28): Edit Tags and the album folder button are hidden in the phone layout only
// (900 px and narrower, followed live as the window changes). A desktop window always shows them on Album
// Details, whatever width the page was loaded at.
const ALBUM = 'Ordinary Numeric Disc Control';

async function openAlbumDetails({ galleryActions, navigationPanelActions, searchToolbarActions, trackModalActions, page }) {
  await galleryActions.goto('/?surface=albums');
  await navigationPanelActions.clickAllArtists({ expectArtistQueryCleared: true });
  await galleryActions.waitForGalleryReady();
  await new MobileLayoutPage(page).search(ALBUM);
  await searchToolbarActions.waitForQuery(ALBUM);
  await galleryActions.waitForAlbumVisible(ALBUM);
  await galleryActions.clickAlbumDetailsByAlbumName(ALBUM);
  await trackModalActions.waitForInteractiveSummary();
}

// Edit Tags is shown, fully on screen, and opens the tag editor with every track of this album.
async function expectEditTagsUsable({ trackModalActions, tagEditorActions, stepLogger }) {
  await stepLogger.step('Edit Tags shows in the Album Details header and opens the tag editor', async () => {
    const { editTagsButton, trackRows } = trackModalActions.trackModal;
    await expect(trackModalActions.trackModal.title).toContainText(ALBUM);
    await expect(editTagsButton).toBeVisible();
    await expect(editTagsButton).toBeEnabled();
    await expect(editTagsButton).toBeInViewport({ ratio: 1 });
    await expect(trackModalActions.trackModal.dialog.locator('#track-modal-folder')).toBeVisible();
    const trackCount = await trackRows.count();
    expect(trackCount).toBeGreaterThan(0);
    // A real pointer click: Playwright refuses it when another element covers the button.
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: trackCount });
    await tagEditorActions.close();
    await expect(trackModalActions.trackModal.dialog).toBeVisible();
  });
}

test.describe('Edit Tags on a desktop window', () => {
  test('FTC-TAGS-049 a desktop owner sees and opens Edit Tags on Album Details, also after widening a page loaded at 800 px, and the phone width hides it', { tag: '@area:tag-edit' }, async ({
    galleryActions,
    navigationPanelActions,
    page,
    searchToolbarActions,
    stepLogger,
    tagEditorActions,
    trackModalActions,
  }) => {
    const actions = { galleryActions, navigationPanelActions, searchToolbarActions, trackModalActions, page };
    await openAlbumDetails(actions);
    await expectEditTagsUsable({ trackModalActions, tagEditorActions, stepLogger });

    await stepLogger.step('A page loaded at 800 px hides Edit Tags in the phone layout', async () => {
      await page.setViewportSize({ width: 800, height: 900 });
      await openAlbumDetails(actions);
      await expect(trackModalActions.trackModal.editTagsButton).toBeHidden();
      await expect(page.locator('#track-modal-folder')).toBeHidden();
    });

    await stepLogger.step('Widening that page to 1440 px brings Edit Tags back without a reload', async () => {
      await page.setViewportSize({ width: 1440, height: 960 });
      await expect(trackModalActions.trackModal.editTagsButton).toBeVisible();
    });
    await expectEditTagsUsable({ trackModalActions, tagEditorActions, stepLogger });
  });
});
