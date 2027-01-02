// FTC-MBID-029: songs renamed in Edit Tags onto another album of the artist, when the two albums are rated
// differently, ask nothing and carry no rating over. Through the real UI:
// - the save goes through at once, with no "Choose which rating to keep" window;
// - one card is left, the existing album's, with its own rating and the songs of both;
// - renamed back, the two albums stand again, the renamed one with its own rating, at once and after a reload.
import { randomUUID } from 'node:crypto';
import { expect, test } from '../support/baseFixtures.js';
import { RatingChoiceDialog } from '../poms/ratingChoiceDialog.js';
import { BONUS_JOIN_MAIN, createBonusJoinFixture, removeBonusJoinFixture } from '../helpers/bonusJoinFixture.js';
import { rememberRecentCoverMissesExcept } from '../helpers/rescanCoverPassScope.js';

test.use({ viewport: { width: 1440, height: 960 } });

// Two albums of one artist and year. The second is the one renamed onto the first, and back.
const KEPT = { ...BONUS_JOIN_MAIN, rating: 4 };
const RENAMED = { title: 'Night Ferry Tapes', songs: ['Ferry Song 1', 'Ferry Song 2'], firstNumber: 4, files: ['04.mp3', '05.mp3'], rating: 9 };
const cardRating = (rating) => `Album rating ${rating}/10`;

let fixture = null;
let coverPassScope = null;

async function rescan(galleryActions, appBarActions) {
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
}

test.beforeEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  test.setTimeout(600000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createBonusJoinFixture(`E2E Bonus Join ${randomUUID().replaceAll('-', '')}`, { main: KEPT, bonus: RENAMED });
  } finally {
    await managedAppLifecycle.restart();
  }
  // Each rescan's cover lookup searches only this case's own albums.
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

test('FTC-MBID-029 songs renamed onto another album rated differently ask no rating question: the existing album keeps its rating with the songs of both, and renamed back the album shows its own rating again', { tag: '@area:tag-edit' }, async ({
  galleryActions, page, stepLogger, tagEditorActions,
}, testInfo) => {
  test.setTimeout(600000);
  const question = new RatingChoiceDialog(page);
  const joinedSongs = [...KEPT.songs, ...RENAMED.songs];
  const openArtist = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisible(KEPT.title, { timeout: 60000 });
  };
  const openEditor = async (album) => {
    await galleryActions.openAlbumTagEditorFromContextMenu(album.title);
    await tagEditorActions.waitForOpen({ expectedTrackCount: album.songs.length });
  };
  const cardShows = (album, when) => expect.poll(
    async () => (await galleryActions.readAlbumRatingSurface(fixture.artist, album.title)).ariaLabel,
    { message: `${album.title} shows its rating ${when}`, timeout: 30000 },
  ).toBe(cardRating(album.rating));

  await stepLogger.step('Rate the two albums differently in Edit Tags', async () => {
    for (const album of [KEPT, RENAMED]) {
      await openArtist();
      await openEditor(album);
      await tagEditorActions.setAlbumRating(album.rating);
      await tagEditorActions.applyAndWaitForSavedFiles();
      await openArtist();
      await cardShows(album, 'after a reload');
    }
  });

  await stepLogger.step('Renaming one onto the other\'s title saves at once, with no rating question', async () => {
    await openEditor(RENAMED);
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(KEPT.title);
    // The save's first answer is its acceptance: an answer that asks for a rating fails here.
    await tagEditorActions.applyAndWaitForSavedFiles();
    await expect(question.dialog, 'no rating question opens').toHaveCount(0);
  });

  await stepLogger.step('One card is left: the existing album with its own rating and the songs of both', async () => {
    await expect(async () => {
      await openArtist();
      await expect(galleryActions.albumArtboxByName(RENAMED.title), 'the renamed album has no card while its songs are away').toHaveCount(0);
      await expect(galleryActions.albumArtboxByName(KEPT.title)).toHaveCount(1);
    }).toPass({ timeout: 120000, intervals: [2000, 5000] });
    await cardShows(KEPT, 'after the rename');
    await openArtist();
    await cardShows(KEPT, 'after the rename and a reload');
    await openEditor({ title: KEPT.title, songs: joinedSongs });
    await testInfo.attach('rename-onto-rated-album.png', { body: await page.screenshot(), contentType: 'image/png' });
  });

  await stepLogger.step('Renamed back, both albums stand with their own ratings, at once and after a reload', async () => {
    await tagEditorActions.selectTracksByFilenames(RENAMED.files);
    await tagEditorActions.setAlbumName(RENAMED.title);
    await tagEditorActions.applyAndWaitForSavedFiles();
    await expect(question.dialog, 'no rating question opens').toHaveCount(0);
    await galleryActions.waitForAlbumVisible(RENAMED.title, { timeout: 60000 });
    for (const album of [KEPT, RENAMED]) await cardShows(album, 'after renaming back');
    await openArtist();
    await galleryActions.waitForAlbumVisible(RENAMED.title, { timeout: 60000 });
    for (const album of [KEPT, RENAMED]) await cardShows(album, 'after renaming back and a reload');
    await openEditor(RENAMED);
    await tagEditorActions.close();
    await testInfo.attach('renamed-back.png', { body: await page.screenshot(), contentType: 'image/png' });
  });
});
