import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { createLibraryRootsFixture } from '../helpers/libraryRootsFixture.js';
import { readGeneratedMp3AlbumTags } from '../helpers/physicalTagHelpers.js';

const RENAMED_TASK = 'fixture-history-missing-renamed';
const SPLIT_TASK = 'fixture-history-missing-split';
const DELETED_TASK = 'fixture-history-missing-deleted';
const MAIN_ALBUM = 'Folder Expansion Main Album';
const UPDATED_ALBUM = 'Notification Current Release';
const FESTIVAL_ALBUM = 'Folder Expansion Festival Album';

test('FTC-COVERS-044 saved notification tracks recover missing identity history without duplicating cards', { tag: ['@area:tag-edit', '@area:cover-providers'] }, async ({
  coverLookupActions, galleryActions, tagEditorActions, trackModalActions, stepLogger,
}) => {
  test.setTimeout(180_000);
  const lookup = coverLookupActions.coverLookup;
  let originalOrder;
  const expectCurrentDetails = async (album) => {
    const summary = await trackModalActions.waitForInteractiveSummary();
    expect(summary.title).toBe(`Compilation Signal Lead • ${album} • 2026`);
    expect(summary.trackRows).toBe(14);
    const firstRow = trackModalActions.trackModal.trackRows.first();
    await expect(firstRow.getByText('Main 01', { exact: true })).toBeVisible();
    const [rowBox, titleBox, dialogBox] = await Promise.all([
      firstRow.boundingBox(), trackModalActions.trackModal.title.boundingBox(),
      trackModalActions.trackModal.dialog.boundingBox(),
    ]);
    expect(rowBox).not.toBeNull();
    expect(titleBox).not.toBeNull();
    expect(dialogBox).not.toBeNull();
    expect(rowBox.y).toBeGreaterThanOrEqual(titleBox.y + titleBox.height);
    expect(rowBox.y + rowBox.height).toBeLessThanOrEqual(dialogBox.y + dialogBox.height);
  };

  await stepLogger.step('Show both recoverable historical cards and exclude the deleted release', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await coverLookupActions.openDrawer();
    await coverLookupActions.waitForDrawerOpen();
    await expect(lookup.drawerBadge).toHaveText('2');
    await expect(lookup.taskOpenButtons).toHaveCount(2);
    await expect(lookup.taskCardById(RENAMED_TASK)).toBeVisible();
    await expect(lookup.taskCardById(SPLIT_TASK)).toBeVisible();
    await expect(lookup.taskCardById(DELETED_TASK)).toHaveCount(0);
    originalOrder = await coverLookupActions.readVisibleTaskIds();
    expect(new Set(originalOrder)).toEqual(new Set([RENAMED_TASK, SPLIT_TASK]));
  });

  await stepLogger.step('Open the renamed album through its saved tracks and edit its current title', async () => {
    await coverLookupActions.openTaskById(RENAMED_TASK);
    await coverLookupActions.waitForModalResultsReady();
    await expect(lookup.albumDetailsLink).toHaveText(MAIN_ALBUM);
    await lookup.albumDetailsLink.click();
    await expect(lookup.modal).toBeHidden();
    await expect(lookup.drawer).toBeVisible();
    await expectCurrentDetails(MAIN_ALBUM);
    await trackModalActions.openTagEditor();
    await tagEditorActions.waitForOpen({ expectedTrackCount: 14 });
    await tagEditorActions.selectAllTracks();
    await tagEditorActions.setAlbumName(UPDATED_ALBUM);
    expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
    const tags = await readGeneratedMp3AlbumTags({
      artist: 'Folder Expansion Lead', album: 'Folder Expansion Release/CD 1 - Main',
    });
    expect(tags).toHaveLength(14);
    for (const track of tags) expect(track.albumValues).toEqual([UPDATED_ALBUM]);
    await trackModalActions.closeIfOpen();
    await expect(lookup.drawer).toBeVisible();
    await expect(lookup.drawerBadge).toHaveText('2');
    expect(await coverLookupActions.readVisibleTaskIds()).toEqual(originalOrder);
    await coverLookupActions.openTaskById(RENAMED_TASK);
    await coverLookupActions.waitForModalResultsReady();
    await expect(lookup.albumDetailsLink).toHaveText(UPDATED_ALBUM);
    await coverLookupActions.closeModal();
  });

  await stepLogger.step('Keep the split card and require a visible release choice before opening details', async () => {
    await coverLookupActions.openTaskById(SPLIT_TASK);
    await coverLookupActions.waitForCurrentReleaseChoices([UPDATED_ALBUM, FESTIVAL_ALBUM]);
    await coverLookupActions.chooseCurrentRelease(UPDATED_ALBUM);
    await expect(lookup.albumDetailsLink).toHaveText(UPDATED_ALBUM);
    await lookup.albumDetailsLink.click();
    await expectCurrentDetails(UPDATED_ALBUM);
    await trackModalActions.closeIfOpen();
    await expect(lookup.drawer).toBeVisible();
    await expect(lookup.drawerBadge).toHaveText('2');
    await expect(lookup.taskOpenButtons).toHaveCount(2);
    await expect(lookup.taskCardById(DELETED_TASK)).toHaveCount(0);
    expect(await coverLookupActions.readVisibleTaskIds()).toEqual(originalOrder);
    for (const taskId of originalOrder) {
      await expect(lookup.taskStatusById(taskId)).not.toHaveText(/art chosen/i);
    }
  });
});

const EDITION_ARTIST = 'Roots Editions Artist';
const SEPARATE_ALBUM = 'Roots Editions Album';
const SHARED_ALBUM = 'Roots Shared Editions';
const TWO_DISC_ALBUM = 'Roots TwoDisc Album';
const MERGE_ALBUM = 'Roots Merge Album';
const MERGE_EXTRA_ALBUM = 'Roots Merge Album Extra';
const PALETTE = {
  red: [255, 0, 0], blue: [0, 0, 255], green: [0, 128, 0], gold: [255, 215, 0], orange: [255, 165, 0], purple: [128, 0, 128],
};
const editionTracks = (album, year, prefix = '') => [1, 2].map(trackNumber => ({
  file: `${prefix}${year} - 0${trackNumber}.mp3`, album, year, title: `${album} ${year} Song ${trackNumber}`, trackNumber,
}));

// The palette colour nearest to the average of a displayed, decoded cover.
async function readCoverColor(image) {
  await expect(image).toBeVisible();
  // parity-check: allow-read-only-measurement-evaluate -- wait until the cover image has decoded
  await expect.poll(() => image.evaluate((element) => element.complete && element.naturalWidth > 0)).toBe(true);
  // parity-check: allow-read-only-measurement-evaluate -- average the decoded cover's pixels on an offscreen canvas
  const average = await image.evaluate((element) => {
    const canvas = new OffscreenCanvas(32, 32);
    const context = canvas.getContext('2d', { willReadFrequently: true });
    context.drawImage(element, 0, 0, 32, 32);
    const data = Array.from(context.getImageData(0, 0, 32, 32).data);
    return [0, 1, 2].map((channel) => data.filter((_value, index) => index % 4 === channel)
      .reduce((total, value) => total + value, 0) / (data.length / 4));
  });
  return Object.entries(PALETTE).map(([name, rgb]) => [name, rgb.reduce((total, value, channel) => total + (value - average[channel]) ** 2, 0)])
    .sort((left, right) => left[1] - right[1])[0][0];
}

// Owner journey J-C (E2E backfill, 2026-12-05).
// SMALL-11 / ID-018: two editions are two cards with their own tracks, whether in separate folders or one.
// COV-005 (owner Q11): changing one edition's cover changes only that edition, "even if they sit in different
// folders": both the separate-folder and the shared-folder case, on the card, in Album Details and after reload.
// NEW-002 / REC-005 / INT-011: a two-disc album lists the local art of both disc folders with no storage warning.
// ID-020 / ID-005 / LIB-008 (owner Q4): after a merge the gallery opens the current combined release directly,
// with every track and its chosen cover, never a split chooser and never Unknown Artist / Unknown Album.
test('FTC-COVERS-063 editions keep their own covers in separate and shared folders, a two-disc album lists both discs art, and a merged release opens with its tracks and chosen cover', { tag: ['@area:cover-providers', '@area:album-details'] }, async ({
  coverLookupActions, galleryActions, libraryRootsActions, stepLogger, tagEditorActions, trackModalActions,
}) => {
  test.setTimeout(480_000);
  const { albumCard } = galleryActions.galleryPage;
  const { trackModal } = trackModalActions;
  const lookup = coverLookupActions.coverLookup;
  let before;
  let fixture;
  const openArtist = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(EDITION_ARTIST)}`);
    await galleryActions.waitForGalleryReady();
  };
  const cardCover = (album, year) => albumCard.cardByIdentity(EDITION_ARTIST, album, year)
    .locator(albumCard.coverImageWithinCardSelector).first();
  const openDetails = async (album, year, trackCount) => {
    await galleryActions.selectAlbumDetailsByIdentity({ artist: EDITION_ARTIST, album, year: String(year) });
    const summary = await trackModalActions.waitForInteractiveSummary();
    expect(summary.title).toBe(`${EDITION_ARTIST} • ${album} • ${year}`);
    expect(summary.trackRows).toBe(trackCount);
    await expect(trackModal.splitChooser).toHaveCount(0);
  };
  const expectCovers = async (expected) => {
    for (const [album, year, color] of expected) {
      await expect.poll(() => readCoverColor(cardCover(album, year)), { timeout: 60_000 }).toBe(color);
    }
  };
  const saveLocalCover = async (album, year, trackCount, name, localCount) => {
    await openDetails(album, year, trackCount);
    await trackModalActions.openCoverLookup();
    await coverLookupActions.waitForModalReady();
    await expect(lookup.localCoverCards).toHaveCount(localCount);
    await coverLookupActions.selectLocalCoverByNameAndSave(name);
    // A successful Save dismisses Cover Lookup by itself (UI-012).
    await expect(lookup.modal).toBeHidden({ timeout: 60_000 });
    await expect.poll(() => readCoverColor(trackModal.detailedCoverImage), { timeout: 60_000 }).toBe('green');
    await trackModalActions.closeIfOpen();
  };
  try {
    await stepLogger.step('Save a Hoard root with editions in separate and shared folders, a two-disc album and a merge pair', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      const hoard = fixture.root('Roots E2E Editions Hoard');
      const folder = (name, tracks, images) => fixture.folder({ directory: path.join(hoard, name), artist: EDITION_ARTIST, tracks, images });
      await folder(`${SEPARATE_ALBUM} (2002)`, editionTracks(SEPARATE_ALBUM, 2002), [{ file: 'front.png', color: 'red' }]);
      await folder(`${SEPARATE_ALBUM} (2014)`, editionTracks(SEPARATE_ALBUM, 2014),
        [{ file: 'front.png', color: 'blue' }, { file: 'alt.png', color: 'green' }]);
      await folder(SHARED_ALBUM, [...editionTracks(SHARED_ALBUM, 2003), ...editionTracks(SHARED_ALBUM, 2013)],
        [{ file: 'front.png', color: 'red' }, { file: 'alt.png', color: 'green' }]);
      await folder(TWO_DISC_ALBUM, [1, 2].flatMap(disc => [1, 2].map(trackNumber => ({
        file: `CD${disc}/0${trackNumber}.mp3`, album: TWO_DISC_ALBUM, year: 2008, title: `Disc ${disc} Song ${trackNumber}`,
        trackNumber, discTag: `${disc}/2`,
      }))), [{ file: 'CD1/front.png', color: 'orange' }, { file: 'CD2/front.png', color: 'purple' }]);
      await folder(MERGE_ALBUM, editionTracks(MERGE_ALBUM, 2010), [{ file: 'front.png', color: 'gold' }, { file: 'alt.png', color: 'green' }]);
      await folder(MERGE_EXTRA_ALBUM, editionTracks(MERGE_EXTRA_ALBUM, 2010, 'Extra '), []);
      await libraryRootsActions.chooseRoot('Hoard', path.basename(hoard));
      await libraryRootsActions.saveAndIndex();
      await openArtist();
      await galleryActions.waitForAlbumVisible(MERGE_EXTRA_ALBUM, { timeout: 60_000 });
    });

    await stepLogger.step('SMALL-11: each edition is its own card with its own two tracks', async () => {
      for (const [album, year] of [[SEPARATE_ALBUM, 2002], [SEPARATE_ALBUM, 2014], [SHARED_ALBUM, 2003], [SHARED_ALBUM, 2013]]) {
        await expect.poll(() => galleryActions.readAlbumIdentityCardCount({ artist: EDITION_ARTIST, album, year }), {
          timeout: 30_000,
          message: `${album} (${year}) is one card; the gallery shows ${JSON.stringify(await albumCard.cards.allInnerTexts())}`,
        }).toBe(1);
        await openDetails(album, year, 2);
        expect(await trackModalActions.readTrackTitles()).toEqual([1, 2].map(number => `${album} ${year} Song ${number}`));
        await expect(trackModal.duplicateSourceTabs).toHaveCount(0);
        await trackModalActions.close();
      }
      await expectCovers([[SEPARATE_ALBUM, 2002, 'red'], [SEPARATE_ALBUM, 2014, 'blue'], [SHARED_ALBUM, 2003, 'red'], [SHARED_ALBUM, 2013, 'red']]);
    });

    await stepLogger.step('COV-005, separate folders: a new 2014 cover leaves the 2002 edition red', async () => {
      await saveLocalCover(SEPARATE_ALBUM, 2014, 2, 'alt.png', 2);
      await expectCovers([[SEPARATE_ALBUM, 2014, 'green'], [SEPARATE_ALBUM, 2002, 'red']]);
      await openDetails(SEPARATE_ALBUM, 2002, 2);
      expect(await readCoverColor(trackModal.detailedCoverImage)).toBe('red');
      await trackModalActions.close();
    });

    await stepLogger.step('COV-005, one shared folder: a new 2013 cover leaves the 2003 edition red', async () => {
      await saveLocalCover(SHARED_ALBUM, 2013, 2, 'alt.png', 2);
      await expectCovers([[SHARED_ALBUM, 2013, 'green'], [SHARED_ALBUM, 2003, 'red']]);
      await openDetails(SHARED_ALBUM, 2003, 2);
      expect(await readCoverColor(trackModal.detailedCoverImage)).toBe('red');
      await trackModalActions.close();
    });

    await stepLogger.step('COV-005 after reload: every edition keeps the cover it showed', async () => {
      await openArtist();
      await expectCovers([[SEPARATE_ALBUM, 2002, 'red'], [SEPARATE_ALBUM, 2014, 'green'], [SHARED_ALBUM, 2003, 'red'], [SHARED_ALBUM, 2013, 'green']]);
    });

    await stepLogger.step('NEW-002: the two-disc album lists the art of both disc folders with no storage warning', async () => {
      await openDetails(TWO_DISC_ALBUM, 2008, 4);
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalReady();
      await expect(lookup.localCoverCards).toHaveCount(2);
      await expect(lookup.modalBody).not.toContainText('Local artwork storage is unavailable');
      await expect(lookup.sectionTitles.filter({ hasText: /^LOCAL/ })).toHaveText('LOCAL · 2 images');
      const colors = [];
      for (let index = 0; index < 2; index += 1) {
        await expect(lookup.localCoverPreview(index)).not.toHaveClass(/has-load-error|is-loading/, { timeout: 30_000 });
        colors.push(await readCoverColor(lookup.localCoverPreviewImage(index)));
      }
      expect(colors.sort()).toEqual(['orange', 'purple']);
      await coverLookupActions.closeModal();
      await trackModalActions.closeIfOpen();
    });

    await stepLogger.step('ID-020 / ID-005: a merged release opens from the gallery with every track and its chosen cover', async () => {
      await saveLocalCover(MERGE_ALBUM, 2010, 2, 'alt.png', 2);
      await openDetails(MERGE_EXTRA_ALBUM, 2010, 2);
      await trackModalActions.openTagEditor();
      await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
      await tagEditorActions.selectAllTracks();
      await tagEditorActions.setAlbumName(MERGE_ALBUM);
      expect((await tagEditorActions.applyAndWaitForSavedFiles()).save_task_status).toBe('completed');
      await tagEditorActions.closeIfOpen();
      await trackModalActions.closeIfOpen();
      await openArtist();
      await galleryActions.waitForAlbumHidden(MERGE_EXTRA_ALBUM, { timeout: 60_000 });
      expect(await galleryActions.readAlbumIdentityCardCount({ artist: EDITION_ARTIST, album: MERGE_ALBUM, year: 2010 })).toBe(1);
      await openDetails(MERGE_ALBUM, 2010, 4);
      await expect(trackModal.dialog).not.toContainText('Unknown Artist');
      await expect(trackModal.dialog).not.toContainText('Unknown Album');
      expect(await readCoverColor(trackModal.detailedCoverImage)).toBe('green');
      await trackModalActions.close();
      await expectCovers([[MERGE_ALBUM, 2010, 'green']]);
    });
  } finally {
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});
