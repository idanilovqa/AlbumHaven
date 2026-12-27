// FTC-MBID-049: a MusicBrainz look up asked for in the album menu runs at once, through the real UI. The menu offers
// one "Search MusicBrainz for the album", for an album that has a match and for one that has none. Its card runs in the
// notification drawer and then shows the result, with no MusicBrainz sync started; a match picked by hand stays.
import { expect, test } from '../support/baseFixtures.js';
import { readMatchAndExceptions, TAG_WARNINGS } from '../helpers/musicbrainzTagWarningsFixture.js';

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
