// FTC-MBID-037/0BB: a correction shown in place of a tag behaves as the text on screen, through the real UI.
// - FTC-MBID-037: a search that matched a track marks that track's row in Album Details when the row shows a
//   corrected title, typed without the correction's accents and typed with them. No other row is marked.
// - FTC-MBID-038: a track whose corrected artist adds a guest shows "feat. <guest>" on its credit line though its
//   tag names the album artist alone. Each credited name is a name of its own, guests joined by "&" or "," too: one
//   with a gallery opens it, one the library does not hold is text marked "Not in your library". The other tracks
//   show no line.
import { expect, test } from '../support/baseFixtures.js';
import { CorrectedTrackValues } from '../poms/correctedTrackValues.js';
import {
  CORRECTED_VALUES_ARTIST, OUTSIDE_GUEST, removeCorrectedTrackValuesFixture, seedCorrectedTrackValuesFixture,
} from '../helpers/correctedTrackValuesFixture.js';

const tag = { tag: '@area:album-details' };
const ARTIST_URL = `/?surface=albums&artist=${encodeURIComponent(CORRECTED_VALUES_ARTIST)}`;

test('FTC-MBID-037 a search marks the Album Details row that shows a corrected title, typed with and without its accents', tag,
  async ({ galleryActions, page, searchToolbarActions, stepLogger, trackModalActions }) => {
    test.setTimeout(300000);
    const corrected = new CorrectedTrackValues(page);
    try {
      const seeded = await seedCorrectedTrackValuesFixture();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      for (const [how, query] of [['without the accents', seeded.accentTag], ['with the accents', seeded.accented]]) {
        await stepLogger.step(`Search the track ${how}, open its album and find its row marked`, async () => {
          await searchToolbarActions.search(query, { submitWithEnter: true });
          await searchToolbarActions.waitForQuery(query);
          await galleryActions.waitForAlbumVisible(seeded.album);
          await galleryActions.clickAlbumDetailsByAlbumName(seeded.album);
          await trackModalActions.waitForLoadedSummary();

          const row = corrected.rowShowing(seeded.accented);
          await expect(row, 'the row shows the corrected title, not the tag').toHaveCount(1);
          await expect(corrected.rowShowing(seeded.accentTag), 'the tag title is not shown').toHaveCount(0);
          await expect(row).toHaveAttribute('data-track-search-match', 'true');
          await expect(row).toHaveClass(/album-track-table__row--search-match/);
          await expect(row).toBeVisible();
          await expect(corrected.matchedRows, 'no other track of the album matched').toHaveCount(1);
          await expect(corrected.rowShowing(seeded.guestTrack)).not.toHaveClass(/album-track-table__row--search-match/);
          await trackModalActions.close();
        });
      }
    } finally {
      await removeCorrectedTrackValuesFixture();
    }
  });

test('FTC-MBID-038 a corrected artist\'s guest shows as a "feat." line under the track, each name its own link or text', tag,
  async ({ galleryActions, page, stepLogger, trackModalActions }) => {
    test.setTimeout(300000);
    const corrected = new CorrectedTrackValues(page);
    try {
      const seeded = await seedCorrectedTrackValuesFixture();
      await stepLogger.step('Open the album whose tracks hold the seeded corrections', async () => {
        await galleryActions.goto(ARTIST_URL);
        await galleryActions.waitForGalleryReady();
        await galleryActions.waitForAlbumVisible(seeded.album);
        await galleryActions.clickAlbumDetailsByAlbumName(seeded.album);
        await trackModalActions.waitForLoadedSummary();
      });
      await stepLogger.step('Guests joined by "&" are a "feat." line of two names: a link, and text for the one outside the library', async () => {
        const row = corrected.rowShowing(seeded.guestTrack);
        await expect(row).toHaveCount(1);
        const line = corrected.creditLine(row);
        await expect(line).toBeVisible();
        await expect(line).toHaveText(`feat. ${seeded.guest} & ${OUTSIDE_GUEST}`);
        await expect(corrected.creditLink(row, seeded.guest)).toBeVisible();
        await expect(corrected.creditLink(row, seeded.guest)).toHaveAttribute('data-open-artist', seeded.guest);
        await expect(corrected.creditOutsideLibrary(row, OUTSIDE_GUEST)).toBeVisible();
        await expect(corrected.creditLink(row, OUTSIDE_GUEST)).toHaveCount(0);
        await expect(corrected.creditLink(row, `${seeded.guest} & ${OUTSIDE_GUEST}`), 'never one joined name').toHaveCount(0);
        const place = await corrected.readCreditPlace(row);
        expect(place.credit.bottom, 'not above the title').toBeGreaterThanOrEqual(place.title.bottom - 0.5);
        expect(place.credit.bottom, 'inside its row').toBeLessThanOrEqual(place.row.bottom + 0.5);
        expect(place.credit.right).toBeLessThanOrEqual(place.row.right + 0.5);
      });
      await stepLogger.step('Names joined by "," and "&" are three names: two links and one text', async () => {
        const row = corrected.rowShowing(seeded.threeNamesTrack);
        await expect(corrected.creditLine(row)).toHaveText(`${seeded.guest}, ${seeded.secondGuest} & ${OUTSIDE_GUEST}`);
        await expect(corrected.creditLink(row, seeded.guest)).toBeVisible();
        await expect(corrected.creditLink(row, seeded.secondGuest)).toBeVisible();
        await expect(corrected.creditLink(row, seeded.secondGuest)).toHaveAttribute('data-open-artist', seeded.secondGuest);
        await expect(corrected.creditOutsideLibrary(row, OUTSIDE_GUEST)).toBeVisible();
        // The corrected title's track credits nobody: its tag names the album artist alone.
        await expect(corrected.creditLine(corrected.rowShowing(seeded.accented))).toHaveCount(0);
      });
      await stepLogger.step('The guest\'s name opens the guest\'s gallery', async () => {
        await corrected.creditLink(corrected.rowShowing(seeded.guestTrack), seeded.guest).click();
        await galleryActions.waitForSelectedArtistGallery(seeded.guest);
      });
    } finally {
      await removeCorrectedTrackValuesFixture();
    }
  });
