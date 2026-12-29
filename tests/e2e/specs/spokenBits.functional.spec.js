import { expect, test } from '../support/baseFixtures.js';
import { SPOKEN_BITS } from '../helpers/spokenBitsAlbumFixture.js';
import { createTaggedAlbums, readAlbumFileTags, removeTaggedAlbums } from '../helpers/taggedAlbumsFixture.js';
import { CorrectedTrackValues } from '../poms/correctedTrackValues.js';

// Songs titled with nothing but their number, which the release calls spoken bits: Album Details names them so, the
// files keep the number. The app's own matcher finds the release with the fixture MusicBrainz's answers.
const { album, artist, numbers, songs, year } = SPOKEN_BITS;
const SHOWN = '[dialogue]';
const MATCHED_WITHIN = 180000;
let fixture = null;

test.afterEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  if (!fixture) return;
  try {
    await managedAppLifecycle.stop();
    await removeTaggedAlbums(fixture);
  } finally {
    fixture = null;
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

test('FTC-MBID-018 spoken bits tagged with their number alone show as [dialogue], and their files keep the number', { tag: '@area:album-details' }, async ({
  appBarActions, galleryActions, managedAppLifecycle, page, settingsModalAppBarActions, stepLogger, trackModalActions,
  utilityEditsQueueActions, utilityTabBarActions,
}) => {
  test.setTimeout(480_000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createTaggedAlbums('album-spoken-bits', [SPOKEN_BITS]);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  const tracks = new CorrectedTrackValues(page);

  await stepLogger.step('Album Details shows both as [dialogue] in their places, neither by its number, and every song by its title', async () => {
    // Opened again until the matcher has found the release and the album was compared.
    await expect(async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
      await galleryActions.waitForGalleryReady();
      await galleryActions.clickAlbumDetailsByAlbumName(album);
      await trackModalActions.waitForLoadedSummary();
      await expect(tracks.rowShowing(SHOWN)).toHaveCount(2, { timeout: 5000 });
    }).toPass({ timeout: MATCHED_WITHIN, intervals: [3000] });
    await expect(tracks.rows).toHaveCount(songs.length);
    for (const [index, [title]] of songs.entries()) {
      const shown = numbers.includes(title) ? SHOWN : title;
      expect((await trackModalActions.readTrackCreditAt(index)).title).toBe(shown);
    }
    for (const number of numbers) await expect(tracks.rowShowing(number)).toHaveCount(0);
    await trackModalActions.close();
  });

  await stepLogger.step('The Edits Queue lists both as applied, with the number each replaces', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    await utilityEditsQueueActions.search(album);
    await utilityEditsQueueActions.waitForUsable('placeholder');
    for (const number of numbers) {
      const row = utilityEditsQueueActions.changeRow('placeholder', album, SHOWN).filter({ hasText: number });
      await expect(row).toHaveCount(1);
      await expect(row).toContainText('Applied');
    }
  });

  await stepLogger.step('The files keep their tags', async () => {
    expect(await readAlbumFileTags(fixture)).toEqual(songs.map(([title]) => (
      { artist, albumArtist: artist, album, title, year })));
  });
});
