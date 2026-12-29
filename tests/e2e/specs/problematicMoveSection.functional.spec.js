import { expect, test } from '../support/baseFixtures.js';
import { OwnedLibraryRootActions } from '../actions/ownedLibraryRootActions.js';
import { writeOwnedSourceAlbum } from '../helpers/librarySourceAlbums.js';
import { SettingsIntegrations } from '../poms/settingsIntegrations.js';

// The "Move Album" section of a Problematic Files detail, through the real UI. The app offers a move for an album in New
// Arrivals; one of this one's songs has no track number, so the album is listed. Nothing is moved.
const ALBUM = {
  artist: 'Marlow Kite Moves', album: 'Copper Ferry',
  tracks: [{ artist: 'Marlow Kite Moves', title: 'Amber Pier' }, { artist: 'Marlow Kite Moves', title: 'Low Lantern', trackNumber: null }],
};
const PROBLEM = 'Missing track number';
const SECTION = 'Move Album';

test('FTC-UTIL-PROBLEMS-051 the Move Album section of a New Arrivals album has its chevron left of its name, and closes and opens by mouse and keyboard without moving its header', { tag: '@area:problematic-files' }, async ({
  appBarActions,
  galleryActions,
  page,
  settingsModalAppBarActions,
  stepLogger,
  utilityIntegrationsActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(300_000);
  const roots = new OwnedLibraryRootActions({ settings: new SettingsIntegrations(page), appBarActions, galleryActions,
    settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions });
  const { header, content } = utilityProblematicFilesActions.utilityProblematicFilesTab.detailSection(SECTION);
  const moveButton = content.getByRole('button', { name: 'Move to Main Library', exact: true });
  try {
    await stepLogger.step('An album in New Arrivals with a song without a number is listed, and its detail offers the move', async () => {
      await roots.addRoots([{ category: 'new_arrivals', folder: 'New Arrivals move section',
        write: (ownedRoot) => writeOwnedSourceAlbum(ownedRoot, ALBUM) }]);
      await utilityProblematicFilesActions.waitForServerListing(ALBUM.album, (items) => (
        items.length === 1 && (items[0].problem_reasons || []).includes(PROBLEM)
      ));
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.search(ALBUM.album);
      await utilityProblematicFilesActions.waitForSearchResults(ALBUM.album);
      expect((await utilityProblematicFilesActions.selectAlbumByTitle(ALBUM.album)).title).toBe(ALBUM.album);
      await expect(header).toHaveAttribute('aria-expanded', 'true');
      await expect(moveButton).toBeVisible();
    });

    let open;
    await stepLogger.step('The chevron stands left of the name, on its line', async () => {
      await header.scrollIntoViewIfNeeded();
      open = await utilityProblematicFilesActions.readDetailSectionBoxes(SECTION);
      const gap = open.title.x - (open.chevron.x + open.chevron.width);
      expect(gap, 'the chevron ends before the name starts').toBeGreaterThanOrEqual(0);
      expect(gap, 'they stand side by side, not at the two ends of the line').toBeLessThanOrEqual(16);
      expect(Math.abs(open.chevron.y + open.chevron.height / 2 - (open.title.y + open.title.height / 2)),
        'on one line').toBeLessThanOrEqual(2);
    });

    await stepLogger.step('A click closes the section, and neither the name nor the header moves', async () => {
      await header.click();
      await expect(header).toHaveAttribute('aria-expanded', 'false');
      await expect(moveButton).toBeHidden();
      const closed = await utilityProblematicFilesActions.readDetailSectionBoxes(SECTION);
      expect(closed.title).toEqual(open.title);
      expect(closed.header).toEqual(open.header);
    });

    await stepLogger.step('Enter on the header opens it again with the move it offered', async () => {
      await header.focus();
      await page.keyboard.press('Enter');
      await expect(header).toHaveAttribute('aria-expanded', 'true');
      await expect(moveButton).toBeVisible();
      expect((await utilityProblematicFilesActions.readDetailSectionBoxes(SECTION)).title).toEqual(open.title);
    });
  } finally {
    await roots.restore();
  }
});
