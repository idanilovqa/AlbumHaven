// FTC-MBID-049: a MusicBrainz look up asked for in the album menu runs at once, through the real UI. The menu offers
// one "Search MusicBrainz for the album", for an album that has a match and for one that has none. Its card runs in the
// notification drawer and then shows the result, with no MusicBrainz sync started; a match picked by hand stays.
// FTC-MBID-053: an album whose files are all copies set apart from their album is looked up song by song: the card and
// its results show the release those songs are of. Such an album leaves the gallery, so its card is one still on screen.
import { expect, test } from '../support/baseFixtures.js';
import { readMatchAndExceptions, setAlbumApartAsCopies, TAG_WARNINGS } from '../helpers/musicbrainzTagWarningsFixture.js';

// The album's match is seeded before the app starts (musicbrainzIdentityFixture.js --case, TAG_WARNING_CASES).
const { artist: ARTIST, album: MATCHED, unmatchedAlbum: UNMATCHED } = TAG_WARNINGS;

test('FTC-MBID-049 a MusicBrainz look up started from the album menu runs at once for a matched and an unmatched album, and its card shows the result', { tag: '@area:album-details' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
}) => {
  test.setTimeout(300_000);
  const sent = [];
  page.on('request', (request) => {
    const { pathname } = new URL(request.url());
    if (request.method() === 'POST' && pathname.startsWith('/api/musicbrainz/')) sent.push(pathname);
  });
  await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
  await galleryActions.waitForGalleryReady();

  for (const [kind, album, result] of [
    ['a matched album', MATCHED, 'MBID found'],
    ['an unmatched album', UNMATCHED, 'Release not found on MusicBrainz'],
  ]) {
    const card = coverLookupActions.coverLookup.musicBrainzLookupCard(album);
    await stepLogger.step(`The menu of ${kind} offers one look up for the album and one for the artist, and none that waits`, async () => {
      await galleryActions.openAlbumContextMenu(album);
      const menu = galleryActions.galleryPage.albumCard;
      await expect(menu.contextMenuItem('Search MusicBrainz for the artist')).toBeVisible();
      await expect(menu.contextMenuItem('Search MusicBrainz for the album')).toBeVisible();
      await expect(menu.contextMenu).not.toContainText('Queue MusicBrainz');
    });
    await stepLogger.step(`Search MusicBrainz for ${kind}: its card runs in the notification drawer`, async () => {
      await galleryActions.galleryPage.albumCard.contextMenuItem('Search MusicBrainz for the album').click();
      await coverLookupActions.openDrawer();
      await expect(card.root).toHaveCount(1);
      await expect(card.status).toHaveText('Looking up');
    });
    await stepLogger.step(`The card of ${kind} shows the result by itself`, async () => {
      await expect(card.status).toHaveText(result, { timeout: 120_000 });
      await expect(card.root).toHaveCount(1);
      await coverLookupActions.closeDrawer();
    });
  }
  expect(sent, 'two look ups were started, and no sync').toEqual(['/api/musicbrainz/lookups', '/api/musicbrainz/lookups']);
  expect((await readMatchAndExceptions({ artist: ARTIST, album: MATCHED })).match, 'the match picked by hand stays').toBe('release');
});

test('FTC-MBID-053 a look up of an album of loose tracks shows the release its songs are copies of', { tag: '@area:album-details' }, async ({
  coverLookupActions,
  galleryActions,
  page,
  stepLogger,
}) => {
  test.setTimeout(300_000);
  const { coverLookup } = coverLookupActions;
  const card = coverLookup.musicBrainzLookupCard(UNMATCHED);
  const onlyLooseTracks = page.getByText(/only loose tracks/i);
  let release;
  await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
  await galleryActions.waitForGalleryReady();

  await stepLogger.step('With the album menu open, a scan finds every file to be a copy of another album; look it up', async () => {
    await galleryActions.openAlbumContextMenu(UNMATCHED);
    release = await setAlbumApartAsCopies({ artist: ARTIST, album: UNMATCHED, original: MATCHED });
    await galleryActions.galleryPage.albumCard.contextMenuItem('Search MusicBrainz for the album').click();
    await coverLookupActions.openDrawer();
    await expect(card.root).toHaveCount(1);
  });
  await stepLogger.step('Its card shows that a release was found, by itself', async () => {
    await expect(card.status).toHaveText('MBID found', { timeout: 120_000 });
    await expect(card.root).toHaveCount(1);
    await expect(onlyLooseTracks).toHaveCount(0);
  });
  await stepLogger.step('The results name the release of the album its songs are copies of, and link to it', async () => {
    await card.root.click();
    await expect(coverLookup.musicBrainzLookupResults).toBeVisible();
    await expect(coverLookup.musicBrainzLookupResults).toContainText('1 matched, 0 not matched.');
    const result = coverLookup.musicBrainzLookupResult(UNMATCHED);
    await expect(result).toHaveCount(1);
    await expect(result).toContainText(`MBID ${release.slice(0, 8)}…${release.slice(-4)}`);
    await expect(result).toHaveAttribute('data-open-musicbrainz-url', `https://musicbrainz.org/release/${release}`);
    await expect(onlyLooseTracks).toHaveCount(0);
  });
  expect((await readMatchAndExceptions({ artist: ARTIST, album: MATCHED })).match, 'the match picked by hand stays').toBe('release');
});
