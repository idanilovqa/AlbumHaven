import { randomUUID } from 'node:crypto';
import { expect, test } from '../support/baseFixtures.js';
import {
  CREDIT_ALBUM,
  LONG_GUEST,
  LONG_TITLE_ALBUM,
  NAMED_DISC_ALBUM,
  NAMED_DISC_SUBTITLE,
  SHORT_GUEST,
  createAlbumDetailsOwnerFixture,
  removeAlbumDetailsOwnerFixture,
} from '../helpers/albumDetailsOwnerFixture.js';
import { displayedDurationSeconds, summaryLineSeconds } from '../helpers/displayedDuration.js';

const NAMED_DISC_LABEL = `CD 2 • ${NAMED_DISC_SUBTITLE}`;
const PHONE = { width: 390, height: 844 };

let ownedFixture;

test.beforeEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  await managedAppLifecycle.stop();
  try {
    // The credit repeats this name, and the short credit must fit beside the Rating, Plays and Love columns.
    ownedFixture = await createAlbumDetailsOwnerFixture(`E2E Album Details ${randomUUID().slice(0, 8)}`);
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  await managedAppLifecycle.stop();
  try {
    if (ownedFixture) await removeAlbumDetailsOwnerFixture(ownedFixture);
  } finally {
    ownedFixture = null;
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
});

test('FTC-ALBUM-DETAILS-041 Album Details gives a named second disc its own length in disc-tag order, keeps a long title on one line without moving Close, and pans only overflowing track credits', { tag: '@area:album-details' }, async ({
  galleryActions,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.setTimeout(300000);
  const table = trackModalActions.trackModal.albumTrackTable;
  const albumCard = galleryActions.galleryPage.albumCard;
  const openAlbum = async (album) => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ownedFixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.waitForAlbumVisible(album);
    await galleryActions.clickAlbumDetailsByAlbumName(album);
    await trackModalActions.waitForLoadedSummary();
  };
  let creditHeader;
  let creditRowsAtOpen = [];

  await stepLogger.step('ID-011 / S-AD-1: each disc closes with its own length, then one Total Length', async () => {
    await openAlbum(NAMED_DISC_ALBUM);
    const sequence = await table.readSequence();
    // REC-005: the disc tags, not the folder names ("A - Second Disc" sorts first), order the discs.
    expect(sequence.map((item) => (item.kind === 'row' ? `row:${item.title}` : `${item.kind}:${item.text.replace(/: .*$/u, '')}`))).toEqual([
      'heading:CD 1', 'row:Stigar One', 'row:Stigar Two', 'total:CD 1 Length',
      `heading:${NAMED_DISC_LABEL}`, 'row:Paths One', 'row:Paths Two', `total:${NAMED_DISC_LABEL} Length`,
      'total:Total Length',
    ]);
    const rows = sequence.filter((item) => item.kind === 'row').map((row) => displayedDurationSeconds(row.length));
    const [firstLine, secondLine, totalLine] = sequence.filter((item) => item.kind === 'total').map((item) => item.text);
    const first = summaryLineSeconds(firstLine, 'CD 1 Length');
    const second = summaryLineSeconds(secondLine, `${NAMED_DISC_LABEL} Length`);
    const total = summaryLineSeconds(totalLine, 'Total Length');
    expect(first).toBeGreaterThan(0);
    expect(second).toBeGreaterThan(0);
    // Displayed rows are rounded to whole seconds, so each disc matches its rows to within a second per row.
    expect(Math.abs(first - (rows[0] + rows[1]))).toBeLessThanOrEqual(2);
    expect(Math.abs(second - (rows[2] + rows[3]))).toBeLessThanOrEqual(2);
    expect(Math.abs(total - (first + second))).toBeLessThanOrEqual(1);
    await expect(table.mainTotal).toHaveCount(0);
    await expect(table.bonusTotal).toHaveCount(0);
    await trackModalActions.close();
  });

  await stepLogger.step('S-AD-1: a single-disc album shows only its Total Length', async () => {
    await openAlbum(CREDIT_ALBUM);
    expect(await trackModalActions.readDiscGroupPresentation()).toMatchObject({ headers: [] });
    const totals = (await trackModalActions.readDiscGroupPresentation()).totals;
    expect(totals).toHaveLength(1);
    expect(totals[0]).toMatch(/^Total Length: /u);
    creditHeader = await trackModalActions.trackModal.readHeaderGeometry();
    creditRowsAtOpen = await table.readRowPlacement();
  });

  await stepLogger.step('INT-036: only the overflowing featured-artist credit pans, and reduced motion stops it', async () => {
    // The gallery copy renders at once; the credits arrive with the album's own details.
    await expect.poll(async () => (await table.readCreditMotion()).filter((credit) => (
      credit.text.includes(LONG_GUEST) || credit.text.includes(SHORT_GUEST))).length).toBe(2);
    const rows = await table.readRowPlacement();
    expect(rows.map((row) => row.path), 'rows keep their order').toEqual(creditRowsAtOpen.map((row) => row.path));
    rows.forEach((row, index) => {
      expect(Math.abs(row.top - creditRowsAtOpen[index].top), `row ${index + 1} top (px)`).toBeLessThanOrEqual(0.5);
      expect(Math.abs(row.height - creditRowsAtOpen[index].height), `row ${index + 1} height (px)`).toBeLessThanOrEqual(0.5);
    });
    const credits = await table.readCreditMotion();
    const long = credits.find((credit) => credit.text.includes(LONG_GUEST));
    const short = credits.find((credit) => credit.text.includes(SHORT_GUEST));
    expect(long, 'the long featured-artist credit is shown on its track row').toBeTruthy();
    expect(short, 'the short featured-artist credit is shown on its track row').toBeTruthy();
    expect(long).toMatchObject({ overflows: true, overflowingClass: true, animationName: 'running-line-pan' });
    expect(long.running).toBeGreaterThan(0);
    expect(short).toMatchObject({ overflows: false, overflowingClass: false, animationName: 'none', running: 0 });
    await page.emulateMedia({ reducedMotion: 'reduce' });
    try {
      await expect.poll(async () => (await table.readCreditMotion()).find((credit) => credit.text.includes(LONG_GUEST)))
        .toMatchObject({ animationName: 'none', running: 0 });
    } finally {
      await page.emulateMedia({ reducedMotion: null });
    }
    await trackModalActions.close();
  });

  await stepLogger.step('UI-008 / S-AD-4: a long title stays on one clipped line; the header and Close keep their size', async () => {
    await openAlbum(LONG_TITLE_ALBUM);
    const header = await trackModalActions.trackModal.readHeaderGeometry();
    expect(header.title).toEqual({ clipped: true, ellipsis: 'ellipsis', lineBoxes: 1 });
    expect(Math.abs(header.header.height - creditHeader.header.height), 'header height (px)').toBeLessThanOrEqual(1);
    expect(Math.abs(header.close.width - creditHeader.close.width), 'Close width (px)').toBeLessThanOrEqual(0.5);
    expect(Math.abs(header.close.height - creditHeader.close.height), 'Close height (px)').toBeLessThanOrEqual(0.5);
    expect(header.close.left).toBeGreaterThanOrEqual(header.dialog.left);
    expect(header.close.right).toBeLessThanOrEqual(header.dialog.right);
    await trackModalActions.close();
    const [longCard, shortCard] = await Promise.all([
      albumCard.readTitleFit(LONG_TITLE_ALBUM),
      albumCard.readTitleFit(CREDIT_ALBUM),
    ]);
    expect(longCard.insideCard, 'the long title stays inside its card').toBe(true);
    expect(longCard.cardWidth).toBe(shortCard.cardWidth);
    expect(longCard.cardHeight).toBe(shortCard.cardHeight);
  });

  await stepLogger.step('UI-13: on a phone each disc length and the total keep the label and number on one line', async () => {
    const desktop = page.viewportSize();
    await page.setViewportSize(PHONE);
    try {
      await openAlbum(NAMED_DISC_ALBUM);
      const lines = await table.readSummaryLineBoxes();
      expect(lines.map((line) => line.text.replace(/: .*$/u, ''))).toEqual(['CD 1 Length', `${NAMED_DISC_LABEL} Length`, 'Total Length']);
      for (const line of lines) expect(line, line.text).toMatchObject({ lineBoxes: 1, overflows: false });
    } finally {
      // The fixture cleanup reopens the desktop gallery; a phone viewport would open phone Home instead.
      await page.setViewportSize(desktop);
    }
  });
});
