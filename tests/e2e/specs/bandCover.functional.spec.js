// FTC-MBID-026/027: a covered track names the band the song is from, through the real UI.
// - In Album Details a track whose matched recording covers another band's song shows "(<band> cover)" after its
//   title, on the title's line and dimmed. The title itself stays as tagged. That the row grows no taller is
//   measured in tests/components/albumTrackTable.spec.js, against the same row without the band.
// - No cover text for a band playing its own song, for a cover whose original band cannot be told, or for a
//   recording that is no cover.
// - The same on a phone's Album Details page.
import { expect, test } from '../support/baseFixtures.js';
import { BandCover } from '../poms/bandCover.js';
import {
  BAND_COVER_ARTIST, ORIGINAL_BAND, removeBandCoverFixture, seedBandCoverFixture,
} from '../helpers/bandCoverFixture.js';

const tag = { tag: '@area:album-details' };
const ARTIST_URL = `/?surface=albums&artist=${encodeURIComponent(BAND_COVER_ARTIST)}`;
const COVER_TEXT = `(${ORIGINAL_BAND} cover)`;

// The report keeps a picture of the row in its page and one of the row alone, also when the case passes: the files of a
// passed case are not uploaded, its attachments are.
async function picture(page, bandCover, testInfo, name) {
  await bandCover.coveredRows.scrollIntoViewIfNeeded();
  await testInfo.attach(`band-cover-${name}.png`, { body: await page.screenshot(), contentType: 'image/png' });
  await testInfo.attach(`band-cover-${name}-row.png`, {
    body: await bandCover.coveredRows.screenshot(), contentType: 'image/png',
  });
}

async function expectOneCoveredTrack(bandCover, seeded, { wraps = false } = {}) {
  const covered = bandCover.coveredRows;
  await expect(bandCover.credits, 'only the cover of another band\'s song is named').toHaveCount(1);
  await expect(bandCover.credits).toHaveText(COVER_TEXT);
  await expect(bandCover.credits).toBeVisible();
  await expect(covered).toHaveCount(1);

  const read = await bandCover.readCoveredRow(covered);
  expect(read.title, 'the title stays as tagged').toBe(seeded.covered);
  expect(read.credit).toBe(COVER_TEXT);
  const [first] = read.creditLines;
  if (wraps) {
    // The phone's line is too short for both: the band goes on below the title's first line, whether the title
    // itself fills that line or runs on beside the band.
    expect(read.creditLines.at(-1).top, 'the line wraps').toBeGreaterThan(read.titleBox.top + 4);
  } else {
    expect(read.creditLines, 'on one line').toHaveLength(1);
    expect(first.left, 'the band follows the title').toBeGreaterThanOrEqual(read.titleBox.right);
    expect(first.top, 'on the title\'s line').toBeLessThan(read.titleBox.bottom);
    expect(first.bottom).toBeGreaterThan(read.titleBox.top);
  }
  expect(read.creditColor, 'dimmed against the title').not.toBe(read.titleColor);
  // The title's own box cuts off what does not fit it.
  for (const line of read.creditLines) {
    expect(line.left, 'whole, not cut off').toBeGreaterThanOrEqual(read.titleCell.left);
    expect(line.right, 'whole, not cut off').toBeLessThanOrEqual(read.titleCell.right + 0.5);
    expect(line.bottom, 'whole, not cut off').toBeLessThanOrEqual(read.titleCell.bottom + 0.5);
    expect(line.top, 'inside its row').toBeGreaterThanOrEqual(read.row.top);
    expect(line.bottom, 'inside its row').toBeLessThanOrEqual(read.row.bottom);
  }

  // The other seeded tracks show their plain titles and nothing else.
  for (const [why, title] of [['its own band\'s song', seeded.ownSong],
    ['an original band that cannot be told', seeded.undetermined], ['a recording that is no cover', seeded.noCover]]) {
    const row = bandCover.rowShowing(title);
    await expect(row, `${why}: the row shows its title`).toHaveCount(1);
    await expect(bandCover.creditsIn(row), why).toHaveCount(0);
    await expect(row).not.toContainText('cover)');
  }
}

test.describe('FTC-MBID-026 desktop band cover', () => {
  test('FTC-MBID-026 Album Details names the original band after a covered track\'s title, dimmed, and after no other title', tag,
    async ({ galleryActions, page, stepLogger, trackModalActions }, testInfo) => {
      test.setTimeout(300000);
      const bandCover = new BandCover(page);
      try {
        const seeded = await seedBandCoverFixture();
        await stepLogger.step('Open the album whose release holds the seeded covers', async () => {
          await galleryActions.goto(ARTIST_URL);
          await galleryActions.waitForGalleryReady();
          await galleryActions.waitForAlbumVisible(seeded.album);
          await galleryActions.clickAlbumDetailsByAlbumName(seeded.album);
          await trackModalActions.waitForLoadedSummary();
        });
        await stepLogger.step('Only the cover of another band\'s song names its band, after the title, dimmed', async () => {
          await expectOneCoveredTrack(bandCover, seeded);
          await picture(page, bandCover, testInfo, 'desktop');
        });
      } finally {
        await removeBandCoverFixture();
      }
    });
});

test.describe('FTC-MBID-027 phone band cover', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-MBID-027 a phone\'s Album Details page names the original band after a covered track\'s title, dimmed, and after no other title', tag,
    async ({ galleryActions, page, stepLogger, trackModalActions }, testInfo) => {
      test.setTimeout(300000);
      const bandCover = new BandCover(page);
      try {
        const seeded = await seedBandCoverFixture();
        await stepLogger.step('Open the album whose release holds the seeded covers', async () => {
          await galleryActions.goto(`${ARTIST_URL}&gallery_display=cards`);
          await galleryActions.waitForAlbumVisible(seeded.album, { timeout: 60000 });
          await galleryActions.clickAlbumDetailsByAlbumName(seeded.album);
          await trackModalActions.waitForLoadedSummary();
        });
        await stepLogger.step('Only the cover of another band\'s song names its band, after the title, dimmed', async () => {
          await expectOneCoveredTrack(bandCover, seeded, { wraps: true });
          await picture(page, bandCover, testInfo, 'phone');
        });
      } finally {
        await removeBandCoverFixture();
      }
    });
});
