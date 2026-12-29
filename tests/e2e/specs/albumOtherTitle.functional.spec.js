import { expect, test } from '../support/baseFixtures.js';
import { OTHER_TITLE } from '../helpers/otherTitleAlbumFixture.js';
import { createTaggedAlbums, readAlbumFileTags, removeTaggedAlbums } from '../helpers/taggedAlbumsFixture.js';

// An album MusicBrainz has only under another title, through the real UI. The app's own matcher finds it with the
// fixture MusicBrainz's answers: the artist by its name, then the release among the artist's own by the songs. Two
// lengths are off, so the match is no certain one and its title waits for approval. The app runs with MusicBrainz file
// writing on (the case's app environment). The setting and Write to files are the whole library's: the case runs in a
// job of its own.
const { album, artist, misspelt, release, released, songs, year } = OTHER_TITLE;
const MATCHED_WITHIN = 180000;
const TITLES = [misspelt.released, ...songs.slice(1).map(([title]) => title)];
let fixture = null;

// Settings → Library → Library data corrections: "Write in tags" lets Write to files write MusicBrainz changes.
async function chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, mode) {
  await settingsModalAppBarActions.openSettings();
  await librarySettingsActions.open();
  await librarySettingsActions.chooseDataCorrectionsMode(mode);
  await librarySettingsActions.save();
  await settingsModalAppBarActions.closeSettings();
}

test.afterEach(async ({ appBarActions, galleryActions, librarySettingsActions, managedAppLifecycle, settingsModalAppBarActions }) => {
  if (!fixture) return;
  try {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, 'Display only');
    await appBarActions.waitForScanAndCoverRefreshIdle();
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

test('FTC-MBID-068 an album MusicBrainz has only under another title is found by its songs, and its new title waits for approval: Write to files leaves it out of the files until then', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  appBarActions,
  galleryActions,
  librarySettingsActions,
  managedAppLifecycle,
  musicBrainzInfoActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(600_000);
  await managedAppLifecycle.stop();
  try {
    fixture = await createTaggedAlbums('album-other-title', [OTHER_TITLE]);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, 'Write in tags');
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();

  const openArtist = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
    await galleryActions.waitForGalleryReady();
  };
  const openQueue = async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
  };
  // The first song is shown as released all along; its play button keeps the file's own title until that is written.
  const expectShown = async (title, first) => {
    await openArtist();
    await galleryActions.selectAlbumDetailsByIdentity({ artist, album: title, year });
    await trackModalActions.waitForExactAlbumDetails({ title: `${artist} • ${title} • ${year}`, trackTitles: [first, ...TITLES.slice(1)] });
    await expect.poll(async () => (await trackModalActions.readTrackCreditAt(0)).title, { timeout: 30000 }).toBe(misspelt.released);
    await trackModalActions.close();
  };
  // Each file's album and title tags.
  const readTags = async () => (await readAlbumFileTags(fixture)).map((tags) => ({ album: tags.album, title: tags.title }));
  const tags = (title, first) => TITLES.map((song, index) => ({ album: title, title: index ? song : first }));

  await stepLogger.step('The Edits Queue lists the album\'s title with the release\'s, waiting for approval', async () => {
    // Opened again until it lists what the matcher has found by then.
    await expect(async () => {
      await openQueue();
      await expect(utilityEditsQueueActions.changeRow('album_title', album, released)).toHaveCount(1, { timeout: 5000 });
    }).toPass({ timeout: MATCHED_WITHIN, intervals: [3000] });
    const [row] = (await utilityEditsQueueActions.readKindRows('album_title')).filter((text) => text.includes(released));
    expect(row).toMatch(new RegExp(`${album}\\s*→\\s*${released}`, 'u'));
    await utilityEditsQueueActions.expectRowState('album_title', album, 'waiting');
    await utilityEditsQueueActions.expectChangeState('case', album, misspelt.released, 'Applied');
    await settingsModalAppBarActions.closeSettings();
  });

  await stepLogger.step('The album is still shown under its own title, and MusicBrainz Info names the release', async () => {
    await expectShown(album, misspelt.tagged);
    await musicBrainzInfoActions.open(album, 'Edit MusicBrainz ID');
    const shown = await musicBrainzInfoActions.read();
    expect(shown.lines).toEqual([`Release: ${released} (${year})`, `This album belongs to ${artist}`]);
    expect(shown.reference).toBe(release);
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('Write to files writes the capitals that need no approval, and no file takes the waiting title', async () => {
    expect(await readTags(), 'finding the release writes nothing').toEqual(tags(album, misspelt.tagged));
    await openQueue();
    expect(await utilityEditsQueueActions.writeToFilesAndWait()).not.toMatch(/could not be written/u);
    await expect.poll(readTags, { timeout: 60000 }).toEqual(tags(album, misspelt.released));
    await utilityEditsQueueActions.expectRowState('album_title', album, 'waiting');
  });

  await stepLogger.step('Approved, the title is written into every file and the album is shown under it', async () => {
    await utilityEditsQueueActions.approveChange('album_title', album, released);
    await utilityEditsQueueActions.expectApproved('album_title', album);
    expect(await utilityEditsQueueActions.writeToFilesAndWait()).not.toMatch(/could not be written/u);
    await expect.poll(readTags, { timeout: 60000 }).toEqual(tags(released, misspelt.released));
    await settingsModalAppBarActions.closeSettings();
    await expect(() => expectShown(released, misspelt.released)).toPass({ timeout: 60000, intervals: [2000] });
  });
});
