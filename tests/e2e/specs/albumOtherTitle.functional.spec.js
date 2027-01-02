import { expect, test } from '../support/baseFixtures.js';
import { OTHER_ARTIST, OTHER_TITLE } from '../helpers/otherTitleAlbumFixture.js';
import { createTaggedAlbums, readAlbumFileTags, removeTaggedAlbums } from '../helpers/taggedAlbumsFixture.js';

// An album MusicBrainz has only under another title, through the real UI. The app's own matcher finds it with the
// fixture MusicBrainz's answers: the artist by its name, then the release among the artist's own by the songs. Two
// lengths are off, so the match is no certain one and its title waits for approval. A second album, in the same app
// start, fits its release in every song but is tagged with another artist altogether: that waits too. The app runs with MusicBrainz file
// writing on (the case's app environment). The setting and Write to files are the whole library's: the case runs in a
// job of its own.
const { album, artist, misspelt, release, released, songs, year } = OTHER_TITLE;
const { misspelt: otherMisspelt } = OTHER_ARTIST;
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

test('FTC-MBID-068 / FTC-MBID-016 an album MusicBrainz has only under another title is found by its songs, and its new title waits for approval, as a completely different album artist does even on a perfect match: Write to files leaves both out of the files until then', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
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
    fixture = await createTaggedAlbums('album-other-title', [OTHER_TITLE, OTHER_ARTIST]);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, 'Write in tags');
  await appBarActions.waitForScanAndCoverRefreshIdle();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();

  const openQueue = async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
  };
  // The first song is shown as released all along; its play button keeps the file's own title until that is written.
  const expectAlbumShown = async (name, title, [first, ...others], firstShown) => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(name)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: name, album: title, year });
    await trackModalActions.waitForExactAlbumDetails({ title: `${name} • ${title} • ${year}`, trackTitles: [first, ...others] });
    await expect.poll(async () => (await trackModalActions.readTrackCreditAt(0)).title, { timeout: 30000 }).toBe(firstShown);
    await trackModalActions.close();
  };
  const expectShown = (title, first) => expectAlbumShown(artist, title, [first, ...TITLES.slice(1)], misspelt.released);
  const otherTitles = (first) => [first, ...OTHER_ARTIST.songs.slice(1).map(([title]) => title)];
  const expectOtherArtistShown = (first) => (
    expectAlbumShown(OTHER_ARTIST.released, OTHER_ARTIST.album, otherTitles(first), otherMisspelt.released));
  // The album and title tags of the first album's files, and the artist and title tags of the second's.
  const readTags = async () => (await readAlbumFileTags(fixture)).slice(0, songs.length)
    .map((file) => ({ album: file.album, title: file.title }));
  const readArtistTags = async () => (await readAlbumFileTags(fixture)).slice(songs.length)
    .map((file) => ({ albumArtist: file.albumArtist, artist: file.artist, title: file.title }));
  const artistTags = (name, first) => otherTitles(first).map((title) => ({ albumArtist: name, artist: name, title }));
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

  await stepLogger.step('The other album\'s artist waits too, one change with its songs\' artist, and is shown meanwhile', async () => {
    await expect(async () => {
      await openQueue();
      await expect(utilityEditsQueueActions.changeRow('album_artist_renamed', OTHER_ARTIST.album, OTHER_ARTIST.released))
        .toHaveCount(1, { timeout: 5000 });
    }).toPass({ timeout: MATCHED_WITHIN, intervals: [3000] });
    await utilityEditsQueueActions.expectOneArtistRow(OTHER_ARTIST.album, { from: OTHER_ARTIST.artist, to: OTHER_ARTIST.released });
    await utilityEditsQueueActions.expectRowState('album_artist_renamed', OTHER_ARTIST.album, 'waiting');
    await utilityEditsQueueActions.expectChangeState('case', OTHER_ARTIST.album, otherMisspelt.released, 'Applied');
    await settingsModalAppBarActions.closeSettings();
    await expectOtherArtistShown(otherMisspelt.tagged);
  });

  await stepLogger.step('The album is still shown under its own title, and MusicBrainz Info names the release', async () => {
    await expectShown(album, misspelt.tagged);
    await musicBrainzInfoActions.open(album, 'Edit MusicBrainz ID');
    const shown = await musicBrainzInfoActions.read();
    expect(shown.facts).toEqual([`Release: ${released} ${year}`, `Artist: ${artist}`]);
    expect(shown.lines).toEqual([released]);
    expect(shown.reference).toBe(release);
    await musicBrainzInfoActions.closeDialog();
  });

  await stepLogger.step('Write to files writes the capitals that need no approval, and no file takes the waiting title or artist', async () => {
    expect(await readTags(), 'finding the release writes nothing').toEqual(tags(album, misspelt.tagged));
    expect(await readArtistTags()).toEqual(artistTags(OTHER_ARTIST.artist, otherMisspelt.tagged));
    await openQueue();
    expect(await utilityEditsQueueActions.writeToFilesAndWait()).not.toMatch(/could not be written/u);
    await expect.poll(readTags, { timeout: 60000 }).toEqual(tags(album, misspelt.released));
    await expect.poll(readArtistTags, { timeout: 60000 }).toEqual(artistTags(OTHER_ARTIST.artist, otherMisspelt.released));
    await utilityEditsQueueActions.expectRowState('album_title', album, 'waiting');
    await utilityEditsQueueActions.expectRowState('album_artist_renamed', OTHER_ARTIST.album, 'waiting');
  });

  await stepLogger.step('Approved, the title and the artist are written into every file, and each album is shown under its own', async () => {
    await utilityEditsQueueActions.approveChange('album_title', album, released);
    await utilityEditsQueueActions.expectApproved('album_title', album);
    await utilityEditsQueueActions.approveChange('album_artist_renamed', OTHER_ARTIST.album, OTHER_ARTIST.released);
    await utilityEditsQueueActions.expectApproved('album_artist_renamed', OTHER_ARTIST.album);
    expect(await utilityEditsQueueActions.writeToFilesAndWait()).not.toMatch(/could not be written/u);
    await expect.poll(readTags, { timeout: 60000 }).toEqual(tags(released, misspelt.released));
    await expect.poll(readArtistTags, { timeout: 60000 }).toEqual(artistTags(OTHER_ARTIST.released, otherMisspelt.released));
    await settingsModalAppBarActions.closeSettings();
    await expect(() => expectShown(released, misspelt.released)).toPass({ timeout: 60000, intervals: [2000] });
    await expect(() => expectOtherArtistShown(otherMisspelt.released)).toPass({ timeout: 60000, intervals: [2000] });
  });
});
