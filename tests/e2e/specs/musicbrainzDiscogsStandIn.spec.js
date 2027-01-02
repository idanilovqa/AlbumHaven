// MusicBrainz Delivery 2, through the real UI: where MusicBrainz has nothing for an album or artist,
// its certain Discogs release or artist stands in. Each case seeds synthetic Discogs rows before its
// app starts (tests/e2e/helpers/musicbrainzIdentityFixture.js, DISCOGS_STAND_IN). The comparer's
// own parity is covered in tests/py/test_discogs_correction_source.py.
import { expect, test } from '../support/baseFixtures.js';
import { DISCOGS_STAND_IN } from '../helpers/musicbrainzIdentityFixture.js';

async function openAlbumDetails({ galleryActions, searchToolbarActions, trackModalActions }, { artist, album }) {
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await searchToolbarActions.search(album, { submitWithEnter: true });
  await searchToolbarActions.waitForQuery(album);
  await galleryActions.clickAlbumDetailsByArtistAndAlbum(artist, album);
  await trackModalActions.waitForInteractiveSummary();
}

test('FTC-MBID-005 Album Details links the Discogs release an album lookup found', { tag: '@area:gallery-search' }, async ({
  galleryActions, searchToolbarActions, stepLogger, trackModalActions,
}) => {
  const { release } = DISCOGS_STAND_IN.lookup;
  await openAlbumDetails({ galleryActions, searchToolbarActions, trackModalActions }, DISCOGS_STAND_IN.lookup);
  await stepLogger.step('The release pages under the art include the lookup\'s Discogs release', async () => {
    await expect.poll(() => trackModalActions.readReleasePages(), { timeout: 30000 }).toEqual([
      { label: 'Discogs', href: `https://www.discogs.com/release/${release}` },
    ]);
  });
});

test('FTC-MBID-006 Album Details shows a Discogs-only album\'s release type and genres', { tag: '@area:gallery-search' }, async ({
  galleryActions, searchToolbarActions, stepLogger, tagEditorActions, trackModalActions,
}) => {
  const { file, fileGenre, genres, release, styles } = DISCOGS_STAND_IN.details;
  await openAlbumDetails({ galleryActions, searchToolbarActions, trackModalActions }, DISCOGS_STAND_IN.details);
  await stepLogger.step('The header shows the Discogs format\'s type and its styles, then genres, in lower case', async () => {
    await expect.poll(async () => (await trackModalActions.readReleaseTypeAndGenres()).genres, { timeout: 30000 })
      .toEqual([...styles, ...genres].map((name) => name.toLowerCase()));
    expect((await trackModalActions.readReleaseTypeAndGenres()).releaseType.toLowerCase()).toBe('compilation');
  });
  await stepLogger.step('Its Discogs release is linked under the art', async () => {
    expect(await trackModalActions.readReleasePages()).toEqual([
      { label: 'Discogs', href: `https://www.discogs.com/release/${release}` },
    ]);
  });
  await stepLogger.step('Edit Tags shows the genre in its file with the file\'s own capitals', async () => {
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 18 });
    await tagEditorActions.selectTrackByFilename(file);
    await tagEditorActions.expectGenreShownAs(fileGenre);
    await tagEditorActions.close();
  });
});

test('FTC-MBID-007 the Gallery header shows a Discogs-only artist\'s country, top genre and Discogs page', { tag: '@area:gallery-search' }, async ({
  galleryActions, searchToolbarActions, stepLogger,
}) => {
  const { artist, discogsArtist, genres } = DISCOGS_STAND_IN.header;
  const labels = genres.map((name) => name.toLowerCase());
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await searchToolbarActions.search(artist, { submitWithEnter: true });
  await searchToolbarActions.waitForQuery(artist);
  await galleryActions.waitForContextName(artist);
  await stepLogger.step('Line one has the Discogs country; line two only the highest-ranked genre, in lower case', async () => {
    await expect.poll(() => galleryActions.readArtistContextMetadata(), { timeout: 60000 }).toEqual({
      countries: ['Sweden'], genres: [labels[0]],
    });
  });
  await stepLogger.step('Artist info lists the Discogs genres and links the Discogs artist page', async () => {
    await galleryActions.openArtistInfoPanel();
    await expect.poll(() => galleryActions.readArtistInfoSnapshot(), { timeout: 60000 }).toEqual(expect.objectContaining({
      heading: artist,
      countries: ['Sweden'],
      genres: labels,
      links: [`https://www.discogs.com/artist/${discogsArtist}`],
    }));
    await galleryActions.closeArtistInfoPanel();
  });
});

// A row shows a change as "from → to", however the arrow is spaced.
const escaped = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const changeShown = (from, to) => new RegExp(`${escaped(from)}\\s*→\\s*${escaped(to)}`);

test('FTC-MBID-008 a Discogs release\'s changes apply or wait in the Edits Queue exactly as MusicBrainz ones', { tag: '@area:problematic-files' }, async ({
  galleryActions, settingsModalAppBarActions, stepLogger, utilityEditsQueueActions, utilityTabBarActions,
}) => {
  const { album, local, tracks } = DISCOGS_STAND_IN.corrections;
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('edits-queue');
  // One row a kind: Discogs's own lower-case title for another track proposes nothing.
  await stepLogger.step('Capitals the tag lacks are applied automatically, and Discogs\'s lower case never is', async () => {
    const rows = (await utilityEditsQueueActions.readKindRows('case', { timeout: 120000 }))
      .filter((text) => text.includes(album));
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatch(changeShown(local[0], tracks[0]));
    await utilityEditsQueueActions.expectRowState('case', album, 'applied');
  });
  await stepLogger.step('A new track title waits for approval', async () => {
    const rows = (await utilityEditsQueueActions.readKindRows('track_title'))
      .filter((text) => text.includes(album));
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatch(changeShown(local[1], tracks[1]));
    await utilityEditsQueueActions.expectRowState('track_title', album, 'waiting');
  });
});
