import { expect, test } from '../support/baseFixtures.js';
import {
  createWriteUndoFixture,
  matchWriteUndoFixture,
  removeWriteUndoFixture,
} from '../helpers/editsQueueWriteUndoFixture.js';

// The cover in a Problematic Files detail, through the real UI. The album's files are fine; it is listed only because
// its MusicBrainz release has a song it lacks.
const COVER_PIXELS = 1600;
const MISSING_SONG = 'Harbour Bells';
const MISSING_LABEL = 'MBID: Missing tracks';
let fixture;

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  if (!fixture) return;
  try {
    await managedAppLifecycle.stop();
    await removeWriteUndoFixture(fixture);
  } finally {
    fixture = undefined;
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

test('FTC-MBID-043 the cover in the detail of an album listed by a MusicBrainz label opens full size, and Escape returns to the open detail', { tag: '@area:problematic-files' }, async ({
  appBarActions,
  galleryActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createWriteUndoFixture({ caseFolder: 'problem-detail-cover', title: 'Copper Quay', coverPixels: COVER_PIXELS });
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await matchWriteUndoFixture(fixture, { missing: MISSING_SONG });

  await stepLogger.step('The album is listed for its missing song alone, and its detail opens', async () => {
    const [listed] = await utilityProblematicFilesActions.waitForServerListing(fixture.album, (items) => (
      items.length === 1 && (items[0].problem_reasons || []).includes(MISSING_LABEL)
    ));
    expect(listed.problem_reasons).toEqual([MISSING_LABEL]);
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await utilityProblematicFilesActions.search(fixture.album);
    await utilityProblematicFilesActions.waitForSearchResults(fixture.album);
    expect((await utilityProblematicFilesActions.selectAlbumByTitle(fixture.album)).title).toBe(fixture.album);
  });

  await stepLogger.step('A click on the cover shows the whole picture, larger than in the detail', async () => {
    const cover = await utilityProblematicFilesActions.openDetailCoverFullSize();
    expect(cover.fullWidth).toBeGreaterThan(2 * cover.thumbnailWidth);
    expect(cover.fileWidth, 'the file itself, not its small copy').toBe(COVER_PIXELS);
  });

  await stepLogger.step('Escape closes the picture alone: the same detail is still open', async () => {
    await utilityProblematicFilesActions.closeDetailCoverWithEscape();
    expect((await utilityProblematicFilesActions.readSelectedDetailSummary()).title).toBe(fixture.album);
    expect((await utilityProblematicFilesActions.readActiveListItem()).title).toContain(fixture.album);
  });
});
