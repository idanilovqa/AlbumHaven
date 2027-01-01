import { expect, test } from '../support/baseFixtures.js';
import {
  CREDITED_OTHERWISE, removeCreditedOtherwiseArtistFixture, seedCreditedOtherwiseArtistFixture,
} from '../helpers/creditedOtherwiseArtistFixture.js';
import { GalleryArtistNames } from '../poms/galleryArtistNames.js';

// An artist whose albums are all shown under another name, with no MusicBrainz artist of its own: the gallery's
// header and the heading over its cards read the name the cards show, a search by the tag's name still finds the
// albums, and the artist list keeps the tag's name.
test('FTC-MBID-084 the header and the heading over an artist\'s cards read the name the cards show, and a search by the tag\'s name still finds them', { tag: '@area:gallery-search' },
  async ({ galleryActions, page, searchToolbarActions, stepLogger }) => {
    test.setTimeout(300000);
    const { credited, tagArtist } = CREDITED_OTHERWISE;
    const names = new GalleryArtistNames(page);
    try {
      const { albums, title } = await seedCreditedOtherwiseArtistFixture();
      const expectCardsNamed = async () => {
        await expect(names.card(title)).toBeVisible({ timeout: 30000 });
        await expect(names.cardArtist(names.card(title))).toHaveText(credited);
      };
      await stepLogger.step('The artist\'s own page: every card, the header and any heading read the shown name', async () => {
        await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(tagArtist)}`);
        await galleryActions.waitForGalleryReady();
        await expectCardsNamed();
        await expect(names.cards, 'every album of the artist is here').toHaveCount(albums);
        await expect(names.cardArtists.filter({ hasText: credited }), 'every card reads the shown name').toHaveCount(albums);
        await expect(names.header).toHaveText(credited);
        await expect(names.header).toBeVisible();
        await expect(names.headingsNamed(tagArtist), 'no heading reads the tag\'s name').toHaveCount(0);
        // The artist list is not renamed: its entry keeps the tag's name.
        await expect(names.listEntries(tagArtist).first()).toBeVisible();
        await expect(names.listEntries(credited)).toHaveCount(0);
      });
      await stepLogger.step('A search by the tag\'s name finds the albums, under the shown name', async () => {
        await searchToolbarActions.search(tagArtist, { submitWithEnter: true });
        // The search toolbar's own settled check expects every heading to read its tag's name, so the address is
        // awaited here and the cards below.
        await expect.poll(() => new URL(page.url()).searchParams.get('q'), { timeout: 30000 }).toBe(tagArtist);
        await expectCardsNamed();
        await expect(names.header, 'the header does not read the tag\'s name').not.toHaveText(tagArtist);
        await expect(names.headingsNamed(tagArtist), 'no heading reads the tag\'s name').toHaveCount(0);
        // The place that names the artist over the found cards, the header or a heading, reads the shown name.
        console.log(`[search names] ${JSON.stringify({ header: await names.header.allTextContents(), headings: await names.headings.allTextContents(), kind: await page.locator('[data-gallery-bar-instance="gallery"]').getAttribute('data-gallery-context-kind') })}`);
        await expect(names.header.filter({ hasText: credited }).or(names.headingsNamed(credited)).first()).toBeVisible();
      });
      await stepLogger.step('A search by the shown name finds them too', async () => {
        await searchToolbarActions.search(credited, { submitWithEnter: true });
        await expect.poll(() => new URL(page.url()).searchParams.get('q'), { timeout: 30000 }).toBe(credited);
        await expectCardsNamed();
      });
    } finally {
      await removeCreditedOtherwiseArtistFixture();
    }
  });
