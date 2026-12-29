import { expect, test } from '../support/baseFixtures.js';
import {
  ORIGINAL_SCRIPT, removeOriginalScriptAlbumFixture, seedOriginalScriptAlbumFixture,
} from '../helpers/originalScriptAlbumFixture.js';
import { CorrectedTrackValues } from '../poms/correctedTrackValues.js';
import { LatinForms } from '../poms/latinForms.js';

// An album tagged in Latin letters whose artist, title and first song are shown in their original script: each keeps
// its Latin form beside it, and a search by either writing finds the album.
test('FTC-MBID-017 a name and titles corrected to their original script keep their Latin forms beside them, and search finds the album by both', { tag: '@area:album-details' },
  async ({ galleryActions, page, searchToolbarActions, stepLogger, trackModalActions }) => {
    test.setTimeout(300000);
    const { artist, song, songLatin, tagArtist, title, titleLatin } = ORIGINAL_SCRIPT;
    const latin = new LatinForms(page);
    const tracks = new CorrectedTrackValues(page);
    // The card's title holds its Latin form too, once the application has stored it.
    const card = () => galleryActions.galleryPage.albumCard.cards.filter({ hasText: title });
    try {
      const { tagSong, tagTitle } = await seedOriginalScriptAlbumFixture();
      await stepLogger.step('The card shows the artist with the tag\'s name in parentheses, and the title\'s reading', async () => {
        // Opened again until the application's background step has stored the title's reading.
        await expect(async () => {
          await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(tagArtist)}`);
          await galleryActions.waitForGalleryReady();
          await expect(card()).toHaveCount(1, { timeout: 5000 });
          await expect(latin.cardTitle(card())).toHaveText(titleLatin, { timeout: 5000 });
        }).toPass({ timeout: 180000, intervals: [5000] });
        await expect(latin.cardTitle(card())).toBeVisible();
        await expect(latin.cardArtist(card())).toHaveText(`${artist} (${tagArtist})`);
        await expect(latin.cardArtist(card())).toBeVisible();
      });
      await stepLogger.step('Album Details keeps the artist\'s Latin name and the song\'s reading', async () => {
        await card().locator('.album-title-button').click();
        await trackModalActions.waitForLoadedSummary();
        await expect(latin.detailsArtistName(artist)).toBeVisible();
        await expect(latin.detailsArtistName(artist)).toHaveAttribute('title', tagArtist);
        const row = tracks.rowShowing(song);
        await expect(row).toHaveCount(1);
        await expect(latin.trackTitle(row)).toBeVisible();
        await expect(latin.trackTitle(row)).toHaveText(songLatin);
        await expect(tracks.rowShowing(tagSong), 'the tag title is not shown').toHaveCount(0);
        await trackModalActions.close();
      });
      for (const query of [artist, tagArtist, title, tagTitle]) {
        await stepLogger.step(`A search for "${query}" finds the album`, async () => {
          await searchToolbarActions.search(query, { submitWithEnter: true });
          await searchToolbarActions.waitForQuery(query);
          await expect(card()).toHaveCount(1, { timeout: 30000 });
          await expect(card()).toBeVisible();
        });
      }
    } finally {
      await removeOriginalScriptAlbumFixture();
    }
  });
