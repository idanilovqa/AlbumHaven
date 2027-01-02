// FTC-MBID-090: Combine in Problematic Files, for one album whose two folders' files carry different album ratings,
// asks which rating stays before it moves anything. Through the real UI:
// - the window "Choose which rating to keep" shows both folders with the album's cover, name and each one's rating
//   and track count, none chosen, and its button off until one is;
// - Cancel moves nothing: the album is still in two folders, every file where it was;
// - asked again and answered, the folders are one, and the album's card shows the chosen rating, also after a reload.
import { randomUUID } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { expect, test } from '../support/baseFixtures.js';
import { RatingChoiceDialog } from '../poms/ratingChoiceDialog.js';
import { TWO_FOLDERS_EARLY, TWO_FOLDERS_LATE, createBonusJoinFixture, removeBonusJoinFixture } from '../helpers/bonusJoinFixture.js';
import { rememberRecentCoverMissesExcept } from '../helpers/rescanCoverPassScope.js';

test.use({ viewport: { width: 1440, height: 960 } });

const IN_SEVERAL_FOLDERS = 'Album in multiple folders';
const ALBUM = TWO_FOLDERS_EARLY.title;
const FOLDERS = [TWO_FOLDERS_EARLY, TWO_FOLDERS_LATE];

let fixture = null;
let coverPassScope = null;

async function rescan(galleryActions, appBarActions) {
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
}

// How many music files each of the album's two folders holds on disk; a folder that is gone holds none.
async function filesPerFolder() {
  return Promise.all(FOLDERS.map(async (folder) => {
    const names = await fs.readdir(path.join(fixture.owner, folder.folder)).catch(() => []);
    return names.filter((name) => name.endsWith('.mp3')).length;
  }));
}

test.beforeEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  test.setTimeout(600000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createBonusJoinFixture(`E2E Bonus Join ${randomUUID().replaceAll('-', '')}`,
      { main: TWO_FOLDERS_EARLY, bonus: TWO_FOLDERS_LATE });
  } finally {
    await managedAppLifecycle.restart();
  }
  // Each rescan's cover lookup searches only this case's own album.
  coverPassScope = await rememberRecentCoverMissesExcept({ trackPathPrefixes: [fixture.owner] });
  await rescan(galleryActions, appBarActions);
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  const scope = coverPassScope;
  coverPassScope = null;
  try {
    await managedAppLifecycle.stop();
    try {
      if (fixture) await removeBonusJoinFixture(fixture);
    } finally {
      fixture = null;
      await managedAppLifecycle.restart();
    }
    await rescan(galleryActions, appBarActions);
  } finally {
    if (scope) await scope.restore();
  }
});

test('FTC-MBID-090 Combine of an album whose two folders are rated differently asks which rating stays: both folders shown with cover, name and rating, none chosen, Cancel moves nothing, and the chosen rating is the combined album\'s', { tag: '@area:problematic-files' }, async ({
  galleryActions, page, settingsModalAppBarActions, stepLogger, utilityProblematicFilesActions, utilityTabBarActions,
}, testInfo) => {
  test.setTimeout(600000);
  const tab = utilityProblematicFilesActions.utilityProblematicFilesTab;
  const question = new RatingChoiceDialog(page);
  const openArtist = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisible(ALBUM, { timeout: 60000 });
  };
  const openAlbumFolders = async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('problematic-files');
    await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
    await utilityProblematicFilesActions.applySingleProblemFilter(IN_SEVERAL_FOLDERS);
    await utilityProblematicFilesActions.search(fixture.artist);
    await utilityProblematicFilesActions.waitForSearchResults(fixture.artist);
    await utilityProblematicFilesActions.selectAlbumByTitle(ALBUM);
    await expect(tab.detailTitle).toHaveText(ALBUM, { timeout: 60000 });
    await expect(tab.duplicateCopies, 'the album lists its two folders').toHaveCount(2);
  };
  // Combine into the first folder, confirmed, up to the rating question.
  const combineUntilAsked = async () => {
    await tab.albumCombineStartButton.click();
    await expect(tab.albumCombineKeepChoices).toHaveCount(2);
    await tab.albumCombineKeepRings.first().click();
    await expect(tab.albumCombineKeepChoices.first(), 'the first folder is the one kept').toBeChecked();
    await expect(tab.albumCombineConfirmButton).toBeEnabled();
    await tab.albumCombineConfirmButton.click();
    await expect(tab.albumCombineDialog).toBeVisible();
    await tab.albumCombineAcceptButton.click();
    await expect(question.dialog).toBeVisible({ timeout: 60000 });
  };

  await stepLogger.step('The scan shows one album in two folders, listed in Problematic Files', async () => {
    await openArtist();
    await expect(galleryActions.albumArtboxByName(ALBUM), 'the two folders are one album card').toHaveCount(1);
    expect(await filesPerFolder()).toEqual([3, 2]);
    await openAlbumFolders();
  });

  await stepLogger.step('Combine asks which rating to keep: both folders with cover, name, rating and track count, none chosen', async () => {
    await combineUntilAsked();
    await expect(question.rows).toHaveCount(2);
    await expect(question.rowOf(ALBUM), 'both rows name the album').toHaveCount(2);
    for (const folder of FOLDERS) {
      const row = question.rowRated(folder.tagRating);
      await expect(row, `the folder rated ${folder.tagRating} is listed once`).toHaveCount(1);
      await expect(row).toBeVisible();
      await expect(row).toContainText(`${folder.songs.length} tracks`);
      await expect(question.coverOf(row), 'the row shows the album\'s cover').toBeVisible();
    }
    await expect(question.chosenRows, 'nothing is chosen in advance').toHaveCount(0);
    await expect(question.keep, 'no rating can be kept before one is chosen').toBeDisabled();
    await testInfo.attach('rating-choice-combine-asked.png', { body: await page.screenshot(), contentType: 'image/png' });
  });

  await stepLogger.step('Cancel moves nothing: the album still lists two folders and every file is where it was', async () => {
    await question.cancel.click();
    await expect(question.dialog).toBeHidden();
    // Back at the choice of the folder to keep, as it was left: both folders, the first chosen.
    await expect(tab.albumCombineKeepChoices).toHaveCount(2);
    await expect(tab.albumCombineKeepChoices.first()).toBeChecked();
    await expect(tab.albumCombineConfirmButton).toBeEnabled();
    await expect(tab.albumFoldersCombinedToast).toHaveCount(0);
    expect(await filesPerFolder()).toEqual([3, 2]);
    // Cancel of that choice too: the album lists its two folders again.
    await tab.albumCombineCancelButton.click();
    await expect(tab.albumCombineKeepChoices).toHaveCount(0);
    await expect(tab.duplicateCopies, 'the album still lists its two folders').toHaveCount(2);
    expect(await filesPerFolder()).toEqual([3, 2]);
  });

  await stepLogger.step('Asked again, the second folder\'s rating is chosen and kept: one folder, and the card shows that rating', async () => {
    const chosen = TWO_FOLDERS_LATE.tagRating;
    await combineUntilAsked();
    const row = question.rowRated(chosen);
    await row.click();
    await expect(row).toHaveAttribute('aria-current', 'true');
    await expect(question.chosenRows, 'one rating is chosen').toHaveCount(1);
    await expect(question.keep).toBeEnabled();
    await question.keep.click();
    await expect(question.dialog).toBeHidden();
    await expect(tab.albumFoldersCombinedToast).toBeVisible({ timeout: 120000 });
    expect(await filesPerFolder(), 'every music file is in the kept folder').toEqual([5, 0]);

    const cardRating = () => expect.poll(
      async () => (await galleryActions.readAlbumRatingSurface(fixture.artist, ALBUM)).ariaLabel,
      { message: 'the combined album shows the chosen rating', timeout: 60000 },
    ).toBe(`Album rating ${chosen}/10`);
    await openArtist();
    await expect(galleryActions.albumArtboxByName(ALBUM)).toHaveCount(1);
    await cardRating();
    await openArtist();
    await cardRating();
    await testInfo.attach('rating-choice-combine-kept.png', { body: await page.screenshot(), contentType: 'image/png' });
  });
});
