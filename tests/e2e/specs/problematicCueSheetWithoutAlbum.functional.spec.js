import { expect, test } from '../support/baseFixtures.js';
import { createWatchedCueAlbumFixture } from '../helpers/libraryFilesystemWatcherFixture.js';

// Owner, 2026-12-11: a CUE sheet whose audio file has no album in the library is stored with that problem.
// "Show them in PF list only (not in the library). With proper type." The sheet here names no performer, title or
// date and its WAV image has no tags, so the image has no album and the sheet's tracks cannot be virtual tracks.
const ARTIST_FOLDER = 'CUE Sheet Without Album Fixture';
const ALBUM = 'AlbumHaven CUE No Album';
const SHEET = `${ALBUM}.cue`;
const TRACKS = ['No Album Tone One', 'No Album Tone Two', 'No Album Tone Three'];
const TYPE = 'CUE sheet without album';
const MESSAGE = 'The audio file this CUE sheet plays has no album in the library.';

test('FTC-UTIL-PROBLEMS-025 a scanned CUE sheet whose audio has no album is listed in Problematic Files with its type and message, and never in the library', {
  tag: '@area:problematic-files',
}, async ({
  appBarActions,
  context,
  galleryActions,
  managedAppLifecycle,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(300000);
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Scan a folder holding an untagged image and a three-track CUE sheet with no album', async () => {
      await managedAppLifecycle.stop();
      fixture = await createWatchedCueAlbumFixture({
        artist: ARTIST_FOLDER, album: ALBUM, year: 2026, trackTitles: TRACKS, secondsPerTrack: 2,
        sheetAlbumTags: false, ownedDirectoryName: 'cue-sheet-without-album', context, managedAppLifecycle,
      });
      await managedAppLifecycle.restart();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await appBarActions.triggerFullRescanAndWait();
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });

    await stepLogger.step('Settings > Problematic Files lists the sheet once, named by its file, with its type', async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      let listed = [];
      await expect.poll(async () => {
        listed = (await utilityProblematicFilesActions.readCompleteListItems().catch(() => []))
          .filter((item) => item.title === SHEET);
        return listed.length;
      }, { timeout: 60000, intervals: [500, 1000, 2000] }).toBe(1);
      expect(listed[0].meta).toContain(`CUE sheet · ${TYPE}`);
      expect(listed[0].meta).not.toContain(ARTIST_FOLDER);
    });

    // Owner, 2026-12-11: "you need to put path to the cue sheet, so user can open it. and obviously open folder,
    // if the way user operates the app allows for that. for owners only"; "The path should be the path to the folder,
    // not to the file"; "All labels should start left edge under the info block". This run is the owner on the
    // computer running Album Haven, so the detail shows the sheet's folder and offers to open it (never clicked: it
    // would open the system file explorer).
    await stepLogger.step('Its detail names the sheet, its folder, its type and the problem, and offers only its folder', async () => {
      const detail = await utilityProblematicFilesActions.selectAlbumByTitle(SHEET);
      expect(detail.title).toBe(SHEET);
      expect(detail.artist).toBe('CUE sheet');
      expect(detail.problemReasons).toEqual([TYPE]);
      expect(await utilityProblematicFilesActions.readCueSheetProblemMessage()).toBe(MESSAGE);
      const { rendered: folders, payload } = await utilityProblematicFilesActions.readSelectedDetailFolders();
      expect(Object.keys(folders)).toEqual(['cue']);
      expect(folders.cue.label).toBe('Path:');
      expect(folders.cue.folders).toEqual([fixture.albumDirectory]);
      expect(folders.cue.valuesIndented, 'the folder sits indented under its label, as an album\'s').toBe(true);
      const lefts = await utilityProblematicFilesActions.readCueSheetDetailLefts();
      expect(Math.abs(lefts.pathLabel - lefts.summary), 'Path starts at the info block\'s left edge').toBeLessThanOrEqual(1);
      expect(Math.abs(lefts.problemLabel - lefts.summary), 'the problem label starts at the info block\'s left edge')
        .toBeLessThanOrEqual(1);
      expect(payload.allowed['library.files.open_location']).toBe(true);
      expect(await utilityProblematicFilesActions.readSelectedDetailLinks()).toEqual([]);
      const { utilityProblematicFilesTab: tab } = utilityProblematicFilesActions;
      await expect(tab.detailEditTagsButton).toHaveCount(0);
      await expect(tab.detailOpenInExplorerButton).toBeVisible();
      await expect(tab.detailOpenInExplorerButton).toBeEnabled();
      await expect(tab.detailOpenInExplorerButton).toHaveAccessibleName('Open In File Explorer');
    });

    await stepLogger.step('Its type is a filter of the list that shows the sheet alone', async () => {
      expect(await utilityProblematicFilesActions.readProblemFilterValues()).toContain(TYPE);
      await utilityProblematicFilesActions.applySingleProblemFilter(TYPE);
      expect((await utilityProblematicFilesActions.readVisibleListItems()).map((item) => item.title)).toEqual([SHEET]);
      await utilityProblematicFilesActions.clearProblemFilter(TYPE);
    });

    await stepLogger.step('The library holds no album or track of the sheet: search finds none of them', async () => {
      await settingsModalAppBarActions.closeSettings();
      const payload = await searchToolbarActions.searchAndReadViewDataPayload('No Album Tone');
      await searchToolbarActions.waitForQuery('No Album Tone');
      const served = JSON.stringify(payload);
      for (const title of [...TRACKS, SHEET]) expect(served).not.toContain(title);
      expect(await galleryActions.hasVisibleAlbum(ALBUM)).toBe(false);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
