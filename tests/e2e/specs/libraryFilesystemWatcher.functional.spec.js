import fs from 'node:fs';
import path from 'node:path';
import { expect, test } from '../support/baseFixtures.js';
import {
  awaitChangeJournalPosition,
  createWatchedAlbumFixture,
  resolveWatcherFixtureMediaRoot,
} from '../helpers/libraryFilesystemWatcherFixture.js';
import { removeLegacyIgnoredRepairRule, stageLegacyIgnoredRepairRule } from '../helpers/legacyIgnoredRepairRule.js';
import {
  queryPersistedAlbumIdentity,
  queryPersistedAlbumTrackMetadata,
} from '../helpers/postgresAlbumIdentityHelpers.js';
import { coverPathForReference } from '../helpers/coverReferences.js';
import { recordAlbumCardFrames } from '../helpers/libraryRootFrames.js';
import {
  observeCoverRequests, recordArtboxPictureFrames, recordCoverStackFrames, recordLightboxFrames,
} from '../helpers/albumDetailsArtFrames.js';
import { restartForNextCase } from '../helpers/libraryForNextCase.js';

const ARTIST = 'Watcher Reconciliation Artist';
const TARGET_ALBUM = 'Watcher Reconciliation Album';
const TARGET_YEAR = 2004;
const EARLIER_ALBUM = 'Watcher Earlier Album';
const LATER_ALBUM = 'Watcher Later Album';
const WATCHER_COVER_TARGET = Object.freeze({
  artist: 'Watcher Automatic Cover Artist',
  album: 'Watcher Automatic Cover Album',
  year: '2006',
});
const WATCHER_LOCAL_COVER_TARGET = Object.freeze({
  artist: 'Watcher Local Cover Artist',
  album: 'Watcher Local Cover Album',
  year: '2007',
});

// Owner 2026-12-11: "It should not disappear after save, just be empty like in default state". A second artbox saved
// with no cover stays in Album Details as the empty + Add art box Add another artbox shows: no picture, no cover tools.
async function expectEmptySecondArtbox(albumDetails) {
  const shell = albumDetails.additionalCoverShell;
  await expect(shell).toHaveCount(1);
  await expect(shell).toBeVisible();
  await expect(albumDetails.coverShellAddArtButton(shell)).toBeVisible();
  await expect(albumDetails.coverShellAddArtButton(shell)).toHaveText(/^\+\s*Add art$/);
  await expect(albumDetails.coverShellImages(shell)).toHaveCount(0);
  await expect(albumDetails.coverShellCoverButton(shell)).toHaveCount(0);
  await expect(albumDetails.coverShellQuickSearchButton(shell)).toHaveCount(0);
}

test('FTC-COVERS-034 watcher prefers front-named local art over a larger booklet image', {
  tag: '@area:cover-providers',
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(180000);
  let fixture;
  let originalFailure;

  try {
    await stepLogger.step('Add watched album with front and booklet images', async () => {
      await coverLookupActions.setProviderFixtureMode('automatic-coverless');
      await coverLookupActions.resetProviderFixtureEvidence();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);

      fixture = await createWatchedAlbumFixture({
        ...WATCHER_LOCAL_COVER_TARGET,
        year: Number(WATCHER_LOCAL_COVER_TARGET.year),
        fixtureDirectory: 'watcher-local-cover-ranking',
        createLocalArt: true,
        removeEmbeddedArtwork: true,
        context,
        managedAppLifecycle,
      });

      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
    });

    await stepLogger.step('Show the front-named image without remote lookup', async () => {
      let opened;
      await expect(async () => {
        await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(WATCHER_LOCAL_COVER_TARGET.artist)}`);
        await galleryActions.waitForGalleryReady();
        opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
          WATCHER_LOCAL_COVER_TARGET,
          60000,
        );
        expect(await coverPathForReference(opened.album.cover_ref)).toMatch(/[\\/]front-scan\.jpg$/i);
      }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });

      await trackModalActions.waitForLoadedSummary();
      await expect(trackModalActions.trackModal.detailedCoverImage).toBeVisible();
      await trackModalActions.close();

      const evidence = await coverLookupActions.readProviderFixtureEvidence();
      expect(evidence.apple_search_requests).toBe(0);
      expect(evidence.apple_artwork_requests).toBe(0);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
const DISC_FOLDER_TARGET = Object.freeze({
  artist: 'Watcher Disc Folder Artist',
  album: 'Watcher Disc Folder Album',
  bonusAlbum: 'Watcher Disc Folder Bonus',
  partsAlbum: 'Watcher Named Parts Album',
  year: 2008,
});

test('FTC-COVERS-045 a cover beside the CD folders saves, and the second artbox owns its selection', {
  tag: '@area:cover-providers',
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const lookup = coverLookupActions.coverLookup;
  const albumDetails = trackModalActions.trackModal;
  const mainShell = albumDetails.mainCoverShell;
  const secondShell = albumDetails.additionalCoverShell;
  const artboxMenu = galleryActions.galleryPage.albumCard.contextMenu;
  // Every LOCAL card, including the dimmed ones another artbox holds (those lose their select attribute).
  const localCard = (name) => lookup.localArtCardByName(name);
  const openMainLookup = async () => {
    await albumDetails.coverShellArtbox(mainShell).hover();
    await albumDetails.coverShellLookupButton(mainShell).click();
    await coverLookupActions.waitForModalResultsReady();
  };
  const openSecondLookup = async () => {
    await albumDetails.coverShellArtbox(secondShell).hover();
    await albumDetails.coverShellAdditionalArtboxButton(secondShell).click();
    await coverLookupActions.waitForModalResultsReady();
  };
  const addSecondArtbox = async () => {
    await mainShell.click({ button: 'right' });
    await artboxMenu.getByRole('button', { name: 'Add another artbox', exact: true }).click();
    await albumDetails.coverShellAdditionalArtboxButton(secondShell).click();
    await coverLookupActions.waitForModalResultsReady();
  };
  const saveLookup = async (pathname) => {
    const response = page.waitForResponse((candidate) => candidate.request().method() === 'POST'
      && new URL(candidate.url()).pathname === pathname);
    await lookup.saveRemoteButton.click();
    const saved = await response;
    expect(saved.status(), `${pathname} answered ${saved.status()}`).toBe(200);
    await expect(lookup.modal).toBeHidden();
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add an album holding CD1 whose art sits in the album folder beside CD1 and CD2', async () => {
      await coverLookupActions.setProviderFixtureMode('no-results');
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        artist: DISC_FOLDER_TARGET.artist,
        album: DISC_FOLDER_TARGET.album,
        year: DISC_FOLDER_TARGET.year,
        trackTitles: ['Disc Folder One', 'Disc Folder Two', 'Disc Folder Bonus'],
        discNumbers: [1, 1, 2],
        trackAlbums: [null, null, DISC_FOLDER_TARGET.bonusAlbum],
        createLocalArt: true,
        removeEmbeddedArtwork: true,
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      // Owner (11-09): Последнее Испытание keeps its tracks in "Часть 1".."Часть 4" and cover.jpg above them.
      const partsStatus = await libraryFilesystemWatcherActions.readStatus();
      await fixture.createSiblingAlbum({
        album: DISC_FOLDER_TARGET.partsAlbum,
        year: DISC_FOLDER_TARGET.year,
        trackTitles: ['Named Part One', 'Named Part Two'],
        discNumbers: [1, 2],
        discFolderPrefix: 'Часть ',
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(partsStatus.inventory_mutation_revision);
      await expect(async () => {
        await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(DISC_FOLDER_TARGET.album)}`);
        await galleryActions.waitForGalleryReady();
        await galleryActions.selectAlbumDetailsByIdentityAndReadPayload({
          artist: DISC_FOLDER_TARGET.artist, album: DISC_FOLDER_TARGET.album, year: String(DISC_FOLDER_TARGET.year),
        }, 60000);
      }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });
    });

    // UI-2 (owner, 11-08 evening): the cover outside CD1..CD4 was listed, but saving it said it was outside the
    // album folder and it never became selected.
    await stepLogger.step('UI-2: save the booklet image beside the disc folders; reopening shows it selected, no alert', async () => {
      await openMainLookup();
      await expect(localCard('booklet-page.jpg')).toBeVisible();
      await localCard('booklet-page.jpg').click();
      await expect(localCard('booklet-page.jpg')).toHaveClass(/\bis-active\b/);
      await saveLookup('/utilities/cover-lookup/local-select');
      await expect(page.getByText(/outside the album folder/i)).toHaveCount(0);
      await openMainLookup();
      await expect(localCard('booklet-page.jpg')).toHaveClass(/\bis-active\b/);
      await expect(localCard('booklet-page.jpg')).toHaveAttribute('data-cover-lookup-local-active', '1');
      await expect(lookup.modal.getByText(/outside the album folder/i)).toHaveCount(0);
    });

    // Q72 (owner): the lookup opened above stays open while files come and go on disk, in a disc folder and beside them.
    await stepLogger.step('Q72: the open lookup shows an added picture and drops a deleted one, and keeps both choices', async () => {
      const image = path.join(fixture.albumDirectory, 'front-scan.jpg');
      const added = [
        path.join(fixture.albumDirectory, 'added-beside.jpg'),
        path.join(path.dirname(fixture.tracks[0].path), 'added-in-disc.jpg'),
      ];
      for (const file of added) {
        fs.copyFileSync(image, file);
        await expect(localCard(path.basename(file)), 'an added picture appears by itself').toBeVisible({ timeout: 45000 });
        await expect(localCard('booklet-page.jpg'), 'the saved cover stays marked').toHaveClass(/\bis-active\b/);
      }
      await localCard('front-scan.jpg').click();
      await expect(localCard('front-scan.jpg')).toHaveClass(/\bis-active\b/);
      for (const file of added) {
        fs.rmSync(file);
        await expect(localCard(path.basename(file)), 'a deleted picture leaves by itself').toHaveCount(0, { timeout: 45000 });
        await expect(localCard('front-scan.jpg'), 'the unsaved choice stays highlighted').toHaveClass(/\bis-active\b/);
      }
      await localCard('booklet-page.jpg').click();
      await expect(localCard('booklet-page.jpg')).toHaveClass(/\bis-active\b/);
      await coverLookupActions.closeModal();
    });

    // UI-14 (owner, 11-08 evening): the second artbox's own lookup frames its saved art in blue, deselecting it and
    // saving empties the box, and the album cover's lookup greys that art with the hover text.
    await stepLogger.step('UI-14: give the second artbox the front image through its own lookup', async () => {
      await addSecondArtbox();
      await expect(localCard('booklet-page.jpg')).toHaveClass(/\bis-disabled\b/);
      await localCard('front-scan.jpg').click();
      await expect(localCard('front-scan.jpg')).toHaveClass(/\bis-active\b/);
      await saveLookup('/utilities/cover-lookup/additional-artwork');
      await expect(albumDetails.coverShellCoverButton(secondShell)).toBeVisible();
    });

    await stepLogger.step('UI-14: the second artbox lookup frames its saved art; deselect and Save empties the box and keeps it', async () => {
      await openSecondLookup();
      const saved = localCard('front-scan.jpg');
      await expect(saved).toHaveClass(/\bis-active\b/);
      await expect(lookup.artCardCheck(saved)).toBeVisible();
      await saved.click();
      await expect(saved).not.toHaveClass(/\bis-active\b/);
      await expect(lookup.saveRemoteButton).toBeEnabled();
      await saveLookup('/utilities/cover-lookup/additional-artwork/remove');
      await expectEmptySecondArtbox(albumDetails);
    });

    await stepLogger.step('UI-14: art in the second artbox is greyed in the album cover lookup with its hover text', async () => {
      await albumDetails.coverShellAddArtButton(secondShell).click();
      await coverLookupActions.waitForModalResultsReady();
      await localCard('front-scan.jpg').click();
      await saveLookup('/utilities/cover-lookup/additional-artwork');
      await openMainLookup();
      const held = localCard('front-scan.jpg');
      await expect(held).toHaveClass(/\bis-disabled\b/);
      await expect(held).toHaveAttribute('aria-disabled', 'true');
      await expect(held).toHaveAttribute('title', 'Deselect cover in the second artbox first');
      // The held card is disabled, so a pick is a no-op: it stays unselected and the album cover keeps its art.
      await expect(held).toBeDisabled();
      await expect(held).not.toHaveClass(/\bis-active\b/);
      await expect(localCard('booklet-page.jpg')).toHaveClass(/\bis-active\b/);
      await coverLookupActions.closeModal();
    });

    // Owner (11-09): with part folders named "Часть N" the save failed as outside the album folder, and the open
    // Album Details never showed the cover the gallery had already taken.
    await stepLogger.step('Named part folders: the cover above them saves and the open Album Details shows it', async () => {
      await page.keyboard.press('Escape');
      await expect(async () => {
        await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(DISC_FOLDER_TARGET.partsAlbum)}`);
        await galleryActions.waitForGalleryReady();
        await galleryActions.selectAlbumDetailsByIdentityAndReadPayload({
          artist: DISC_FOLDER_TARGET.artist, album: DISC_FOLDER_TARGET.partsAlbum, year: String(DISC_FOLDER_TARGET.year),
        }, 60000);
      }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });
      await openMainLookup();
      await localCard('booklet-page.jpg').click();
      await saveLookup('/utilities/cover-lookup/local-select');
      await expect(page.getByText(/outside the album folder/i)).toHaveCount(0);
      const detailsCover = albumDetails.coverShellImage(mainShell);
      await expect(detailsCover).toBeVisible();
      // booklet-page.jpg is solid red and front-scan.jpg solid navy: the decoded Album Details art must be the red one.
      await expect.poll(() => albumDetails.readCoverImageTone(detailsCover), { timeout: 15000 }).toBe('booklet');
      await openMainLookup();
      await expect(localCard('booklet-page.jpg')).toHaveClass(/\bis-active\b/);
      await coverLookupActions.closeModal();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const TWO_ARTBOX_TARGET = Object.freeze({
  artist: 'Watcher Two Artbox Artist',
  album: 'Watcher Two Artbox Album',
  year: 2010,
});
const FIRST_ARTBOX_ART = ['first-a.jpg', 'first-b.jpg', 'first-c.jpg'];
const SECOND_ARTBOX_ART = 'second-art.jpg';
const SPARE_ART = ['spare-a.jpg', 'front-scan.jpg', 'booklet-page.jpg'];

// Owner report 2026-12-05: with a three-cover ordered selection in the first artbox and an image in the second,
// the first artbox's Cover Look Up showed one selected cover numbered 3 and greyed everything else, and the second
// artbox's lookup greyed every image. Each artbox lists every image it can select; the first numbers its saved
// covers 1-3 and greys the rest only while three are selected; the second greys only the first artbox's images.
test('FTC-COVERS-063 each artbox Cover Look Up shows its own selection; the second greys only the first artbox images', {
  tag: '@area:cover-providers',
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const lookup = coverLookupActions.coverLookup;
  const albumDetails = trackModalActions.trackModal;
  const mainShell = albumDetails.mainCoverShell;
  const secondShell = albumDetails.additionalCoverShell;
  const artboxMenu = galleryActions.galleryPage.albumCard.contextMenu;
  const card = (name) => lookup.localArtCardByName(name);
  const cardLabel = (name) => lookup.artCardActionLabelWithin(card(name));
  const openMainLookup = async () => {
    await albumDetails.coverShellArtbox(mainShell).hover();
    await albumDetails.coverShellLookupButton(mainShell).click();
    await coverLookupActions.waitForModalResultsReady();
  };
  const openSecondLookup = async () => {
    await albumDetails.coverShellArtbox(secondShell).hover();
    await albumDetails.coverShellAdditionalArtboxButton(secondShell).click();
    await coverLookupActions.waitForModalResultsReady();
  };
  const listedNames = () => lookup.artCardNames.allTextContents();
  const greyedNames = () => lookup.greyedArtCardNames.allTextContents();
  const expectNumbered = async (name, number) => {
    await expect(card(name)).toBeVisible();
    await expect(card(name)).toHaveClass(/\bis-active\b/);
    await expect(lookup.artCardCheck(card(name))).toHaveText(String(number));
    await expect(cardLabel(name)).toHaveText(`Selected ${number}`);
    await expect(card(name)).toHaveCSS('opacity', '1');
  };
  const expectGreyed = async (name, label) => {
    await expect(card(name)).toBeVisible();
    await expect(card(name)).toHaveAttribute('aria-disabled', 'true');
    await expect(card(name)).toHaveCSS('opacity', '0.38');
    await expect(lookup.artCardCheck(card(name))).toHaveCount(0);
    await expect(cardLabel(name)).toHaveText(label);
  };
  const expectSelectable = async (name) => {
    await expect(card(name)).toBeVisible();
    await expect(card(name)).not.toHaveAttribute('aria-disabled', /.*/);
    await expect(card(name)).toHaveCSS('opacity', '1');
    await expect(cardLabel(name)).toHaveText('Select');
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add an album with seven distinct local images', async () => {
      await coverLookupActions.setProviderFixtureMode('no-results');
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        ...TWO_ARTBOX_TARGET,
        trackTitles: ['Two Artbox One', 'Two Artbox Two'],
        createLocalArt: true,
        localArtNames: [...FIRST_ARTBOX_ART, SECOND_ARTBOX_ART, 'spare-a.jpg'],
        removeEmbeddedArtwork: true,
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await expect(async () => {
        await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(TWO_ARTBOX_TARGET.album)}`);
        await galleryActions.waitForGalleryReady();
        await galleryActions.selectAlbumDetailsByIdentityAndReadPayload({
          ...TWO_ARTBOX_TARGET, year: String(TWO_ARTBOX_TARGET.year),
        }, 60000);
      }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });
      await trackModalActions.waitForLoadedSummary();
    });

    await stepLogger.step('Save an ordered selection of three covers in the first artbox', async () => {
      await openMainLookup();
      await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[0])).click();
      await expect(card(FIRST_ARTBOX_ART[0])).toHaveClass(/\bis-active\b/);
      // Holding the selected cover turns on numbered selection; the next picks join it in order.
      const name = lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[0]));
      const box = await name.boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down();
      await expect(lookup.artCardCheck(card(FIRST_ARTBOX_ART[0]))).toHaveText('1', { timeout: 5000 });
      await page.mouse.up();
      for (const art of FIRST_ARTBOX_ART.slice(1)) await lookup.artCardNameWithin(card(art)).click();
      for (const [index, art] of FIRST_ARTBOX_ART.entries()) await expectNumbered(art, index + 1);
      const saved = page.waitForResponse((response) => response.request().method() === 'PUT'
        && /\/albums\/\d+\/selected-covers$/.test(new URL(response.url()).pathname));
      // Owner 2026-12-07: after a save the artbox loaded the full original for a long time, then showed one cover
      // before showing the saved stack again.
      const savedCoverImages = [];
      const recordSavedCoverImage = (request) => {
        const url = new URL(request.url());
        if (url.pathname === '/cover' && url.searchParams.has('selection_id')) savedCoverImages.push(url);
      };
      page.on('request', recordSavedCoverImage);
      await lookup.saveRemoteButton.click();
      expect((await saved).status()).toBe(200);
      await expect(lookup.modal).toBeHidden();
      const stack = albumDetails.coverShellCoverStack(mainShell);
      await expect(stack).toHaveAttribute('data-album-details-cover-count', '3');
      for (let sample = 0; sample < 12; sample += 1) {
        await expect(stack, 'the saved stack never falls back to an older selection').toHaveAttribute(
          'data-album-details-cover-count', '3', { timeout: 250 },
        );
        await page.waitForTimeout(250);
      }
      page.off('request', recordSavedCoverImage);
      expect(savedCoverImages.length, 'the artbox shows the saved covers').toBeGreaterThan(0);
      // Owner 2026-12-12, "Approve changes" and "allowed" (95f4fd659): Album Details preloads the viewer's full size of
      // this album's front cover and of its rear covers. Those originals, and no other, may be fetched after the save.
      const frontSource = await albumDetails.coverShellCoverButton(mainShell).first().getAttribute('data-cover-src');
      const frontOriginal = new URL(frontSource, page.url());
      expect(frontOriginal.searchParams.has('size'), 'the front cover opens at full size').toBe(false);
      const albumId = frontOriginal.searchParams.get('album_id');
      const rearSelections = new Set();
      for (const rear of await albumDetails.coverShellCoverStackRears(mainShell).all()) {
        rearSelections.add(await rear.getAttribute('data-album-details-cover-selection'));
      }
      expect(rearSelections.size, 'the saved stack holds two rear covers').toBe(2);
      for (const url of savedCoverImages) {
        if (url.searchParams.get('size') === '480') continue;
        const frontPreload = `${url.pathname}${url.search}` === `${frontOriginal.pathname}${frontOriginal.search}`;
        const rearPreload = !url.searchParams.has('size') && url.searchParams.get('album_id') === albumId
          && rearSelections.has(url.searchParams.get('selection_id'));
        expect(
          frontPreload || rearPreload,
          `${url.search} is a display-size preview, or the viewer preload of this album's front or rear covers`,
        ).toBe(true);
      }
    });

    await stepLogger.step('First artbox: its three covers show 1-3 and the rest grey only while three are selected', async () => {
      await openMainLookup();
      for (const [index, art] of FIRST_ARTBOX_ART.entries()) await expectNumbered(art, index + 1);
      const listed = await listedNames();
      for (const art of [...FIRST_ARTBOX_ART, SECOND_ARTBOX_ART, ...SPARE_ART]) expect(listed).toContain(art);
      for (const art of [SECOND_ARTBOX_ART, ...SPARE_ART]) await expectGreyed(art, 'Select');
      // Two selected: nothing else is greyed.
      await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[2])).click();
      await expectNumbered(FIRST_ARTBOX_ART[0], 1);
      await expectNumbered(FIRST_ARTBOX_ART[1], 2);
      await expect.poll(greyedNames).toEqual([]);
      for (const art of [FIRST_ARTBOX_ART[2], SECOND_ARTBOX_ART, ...SPARE_ART]) await expectSelectable(art);
      await coverLookupActions.closeModal();
    });

    await stepLogger.step('Second artbox: only the first artbox images grey; it takes another image', async () => {
      await mainShell.click({ button: 'right' });
      await artboxMenu.getByRole('button', { name: 'Add another artbox', exact: true }).click();
      await albumDetails.coverShellAdditionalArtboxButton(secondShell).click();
      await coverLookupActions.waitForModalResultsReady();
      for (const art of FIRST_ARTBOX_ART) await expectGreyed(art, 'In the first artbox');
      for (const art of [SECOND_ARTBOX_ART, ...SPARE_ART]) await expectSelectable(art);
      await lookup.artCardNameWithin(card(SECOND_ARTBOX_ART)).click();
      await expect(card(SECOND_ARTBOX_ART)).toHaveClass(/\bis-active\b/);
      const saved = page.waitForResponse((response) => response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/cover-lookup/additional-artwork');
      await lookup.saveRemoteButton.click();
      expect((await saved).status()).toBe(200);
      await expect(lookup.modal).toBeHidden();
      await expect(albumDetails.coverShellCoverButton(secondShell)).toBeVisible();
    });

    await stepLogger.step('Second artbox reopened: its image is selected, only first artbox images are greyed', async () => {
      await openSecondLookup();
      await expect(card(SECOND_ARTBOX_ART)).toHaveClass(/\bis-active\b/);
      // Its own selection (owner 2026-12-05), never a number from the first artbox; one cover is the checkmark in
      // either artbox (owner 2026-12-11: the same Cover Look Up rules).
      await expect(lookup.artCardCheck(card(SECOND_ARTBOX_ART))).toHaveText('✓');
      await expect(cardLabel(SECOND_ARTBOX_ART)).toHaveText('Selected');
      for (const art of FIRST_ARTBOX_ART) await expectGreyed(art, 'In the first artbox');
      for (const art of SPARE_ART) await expectSelectable(art);
      // Anything else greyed is the album cover file the first artbox shows (its cover.jpg copy), never other art.
      const greyed = await greyedNames();
      for (const name of greyed) expect([...FIRST_ARTBOX_ART, 'cover.jpg']).toContain(name);
      await expect(lookup.selectionLimitedArtCards).toHaveCount(0);
      await coverLookupActions.closeModal();
    });

    await stepLogger.step('First artbox reopened: still 1-3, the second artbox image held there, the rest at the limit', async () => {
      await openMainLookup();
      for (const [index, art] of FIRST_ARTBOX_ART.entries()) await expectNumbered(art, index + 1);
      await expectGreyed(SECOND_ARTBOX_ART, 'In the second artbox');
      for (const art of SPARE_ART) await expectGreyed(art, 'Select');
      await coverLookupActions.closeModal();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

// Owner report 2026-12-11 (Dragonland - Holy War, second artbox with one cover): its Cover Look Up ran on other rules.
// A long press did not turn its cover into a single checkmark, and in numbered mode a click replaced the "1" instead
// of adding up to three covers. Owner: "Yes, up to 3 covers"; both artboxes are the same Cover Look Up.
const SAME_RULES_TARGET = Object.freeze({ artist: 'Watcher Same Rules Artist', album: 'Same Rules Two Artboxes', year: 2012 });
// The scan makes the cover-named image the album cover (covers.find_cover_image), so Cover Look Up opens with it
// ticked; step one saves another image as the first artbox's cover (owner 2026-12-11, "3b"), and the scan's cover
// is then the spare.
const SAME_RULES_SCANNED = 'first-cover.jpg';
const SAME_RULES_FIRST = 'first-art.jpg';
const SAME_RULES_SECOND = ['second-a.jpg', 'second-b.jpg', 'second-c.jpg'];
const SAME_RULES_SPARE = SAME_RULES_SCANNED;

test('FTC-COVERS-073 both artboxes take the same long press, up to three numbered covers, unticking, save and their own stack', {
  tag: '@area:cover-providers',
}, async ({
  context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, page, stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const lookup = coverLookupActions.coverLookup;
  const albumDetails = trackModalActions.trackModal;
  const mainShell = albumDetails.mainCoverShell;
  const secondShell = albumDetails.additionalCoverShell;
  const artboxMenu = galleryActions.galleryPage.albumCard.contextMenu;
  const card = (name) => lookup.localArtCardByName(name);
  const click = (name) => lookup.artCardNameWithin(card(name)).click();
  const openSecondLookup = async () => {
    await albumDetails.coverShellArtbox(secondShell).hover();
    await albumDetails.coverShellAdditionalArtboxButton(secondShell).click();
    await coverLookupActions.waitForModalResultsReady();
  };
  const savedSecondArtbox = () => page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname.startsWith('/utilities/cover-lookup/additional-artwork'));
  // Owner 2026-12-11: stepping one artbox never changes the other. The other keeps the very picture element it showed,
  // at its address, decoded and shown, at the click and once the shuffle settles (stepping the second artbox swapped,
  // blanked and reloaded the album cover).
  const watchFrontPicture = async (shell) => {
    const image = albumDetails.coverShellFrontImage(shell);
    return { handle: await image.elementHandle(), src: await image.getAttribute('src') };
  };
  const readFrontPicture = (shell, watched) => albumDetails.coverShellFrontImage(shell)
    // parity-check: allow-read-only-measurement-evaluate -- read the other artbox's shown picture and whether it is the watched one
    .evaluateAll((images, original) => images.map((image) => ({
      watched: image === original,
      src: image.getAttribute('src'),
      decoded: image.isConnected && image.complete && image.naturalWidth > 0,
      loading: Boolean(image.closest('.track-modal-cover-visual')?.classList.contains('is-loading')),
    })), watched.handle);
  const allDecoded = (pictures) => pictures
    // parity-check: allow-read-only-measurement-evaluate -- read whether every picture has decoded
    .evaluateAll((images) => images.length > 0 && images.every((image) => image.complete && image.naturalWidth > 0));
  const stepKeepsOtherArtbox = async ({ stepped, other, watched, steps }) => {
    const stack = albumDetails.coverShellCoverStack(stepped);
    const kept = [{ watched: true, src: watched.src, decoded: true, loading: false }];
    for (const [direction, activeIndex] of steps) {
      await albumDetails.coverShellArtbox(stepped).hover();
      await albumDetails.coverShellCoverStackStep(stepped, direction).click();
      expect(await readFrontPicture(other, watched), `step ${direction} to cover ${activeIndex + 1}, at the click`).toEqual(kept);
      await expect(stack).toHaveAttribute('data-album-details-cover-active-index', String(activeIndex));
      await expect(stack).not.toHaveClass(/\bis-shuffling\b/, { timeout: 5000 });
      expect(await readFrontPicture(other, watched), `step ${direction} to cover ${activeIndex + 1}, settled`).toEqual(kept);
    }
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add an album with five distinct local images and save one album cover', async () => {
      await coverLookupActions.setProviderFixtureMode('no-results');
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        ...SAME_RULES_TARGET,
        trackTitles: ['Same Rules One', 'Same Rules Two'],
        localArtNames: [SAME_RULES_FIRST, ...SAME_RULES_SECOND, SAME_RULES_SPARE],
        removeEmbeddedArtwork: true,
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await expect(async () => {
        await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(SAME_RULES_TARGET.album)}`);
        await galleryActions.waitForGalleryReady();
        await galleryActions.selectAlbumDetailsByIdentityAndReadPayload({
          ...SAME_RULES_TARGET, year: String(SAME_RULES_TARGET.year),
        }, 60000);
      }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });
      await trackModalActions.waitForLoadedSummary();
      await albumDetails.coverShellArtbox(mainShell).hover();
      await albumDetails.coverShellLookupButton(mainShell).click();
      await coverLookupActions.waitForModalResultsReady();
      await coverLookupActions.expectArtCardCheckmarked(card(SAME_RULES_SCANNED));
      await click(SAME_RULES_FIRST);
      await coverLookupActions.expectArtCardCheckmarked(card(SAME_RULES_FIRST));
      await coverLookupActions.expectArtCardUnselected(card(SAME_RULES_SCANNED));
      const chosenRef = await card(SAME_RULES_FIRST).getAttribute('data-select-local-cover');
      await lookup.saveRemoteButton.click();
      await expect(lookup.modal).toBeHidden();
      // The album cover shows the chosen image, decoded.
      await expect(albumDetails.coverShellFrontImage(mainShell)).toHaveAttribute('src', new RegExp(`/cover/${chosenRef}(?:[?#]|$)`));
      await expect.poll(() => allDecoded(albumDetails.coverShellFrontImage(mainShell))).toBe(true);
    });

    await stepLogger.step('Second artbox: one chosen cover saves and reopens as the checkmark', async () => {
      await mainShell.click({ button: 'right' });
      await artboxMenu.getByRole('button', { name: 'Add another artbox', exact: true }).click();
      await albumDetails.coverShellAdditionalArtboxButton(secondShell).click();
      await coverLookupActions.waitForModalResultsReady();
      await click(SAME_RULES_SECOND[0]);
      await coverLookupActions.expectArtCardCheckmarked(card(SAME_RULES_SECOND[0]));
      const saved = savedSecondArtbox();
      await lookup.saveRemoteButton.click();
      expect((await saved).status()).toBe(200);
      await expect(lookup.modal).toBeHidden();
      await expect(albumDetails.coverShellCoverButton(secondShell)).toBeVisible();
      await openSecondLookup();
      await coverLookupActions.expectArtCardCheckmarked(card(SAME_RULES_SECOND[0]));
    });

    await stepLogger.step('Second artbox: a long press numbers its cover 1 and another long press makes it the checkmark again', async () => {
      await coverLookupActions.longPressArtCard(card(SAME_RULES_SECOND[0]), '1');
      await coverLookupActions.expectArtCardNumbered(card(SAME_RULES_SECOND[0]), 1);
      await coverLookupActions.longPressArtCard(card(SAME_RULES_SECOND[0]), '✓');
      await coverLookupActions.expectArtCardCheckmarked(card(SAME_RULES_SECOND[0]));
      for (const name of [...SAME_RULES_SECOND.slice(1), SAME_RULES_SPARE]) {
        await coverLookupActions.expectArtCardUnselected(card(name));
      }
    });

    await stepLogger.step('Second artbox in numbered mode: clicks add 2 and 3, a fourth waits, unticking renumbers', async () => {
      await coverLookupActions.longPressArtCard(card(SAME_RULES_SECOND[0]), '1');
      await click(SAME_RULES_SECOND[1]);
      await click(SAME_RULES_SECOND[2]);
      for (const [index, name] of SAME_RULES_SECOND.entries()) {
        await coverLookupActions.expectArtCardNumbered(card(name), index + 1);
      }
      await expect(card(SAME_RULES_SPARE)).toHaveClass(/\bis-selection-limited\b/);
      await expect(card(SAME_RULES_SPARE)).toHaveAttribute('aria-disabled', 'true');
      await click(SAME_RULES_SECOND[1]);
      await coverLookupActions.expectArtCardUnselected(card(SAME_RULES_SECOND[1]));
      await coverLookupActions.expectArtCardNumbered(card(SAME_RULES_SECOND[2]), 2);
      await expect(card(SAME_RULES_SPARE)).not.toHaveClass(/\bis-selection-limited\b/);
      await click(SAME_RULES_SECOND[1]);
      await coverLookupActions.expectArtCardNumbered(card(SAME_RULES_SECOND[1]), 3);
    });

    const savedOrder = [SAME_RULES_SECOND[0], SAME_RULES_SECOND[2], SAME_RULES_SECOND[1]];
    await stepLogger.step('Second artbox: Save keeps the three numbered covers in order', async () => {
      const saved = savedSecondArtbox();
      await lookup.saveRemoteButton.click();
      const response = await saved;
      expect(response.status()).toBe(200);
      expect((await response.json()).additional_artworks.map((artwork) => artwork.position)).toEqual([1, 2, 3]);
      await expect(lookup.modal).toBeHidden();
      await openSecondLookup();
      for (const [index, name] of savedOrder.entries()) await coverLookupActions.expectArtCardNumbered(card(name), index + 1);
      await expect(lookup.artCardActionLabelWithin(card(SAME_RULES_FIRST))).toHaveText('In the first artbox');
    });

    await stepLogger.step('Second artbox: its three covers stack like the album cover\'s and browse only its own', async () => {
      // Owner 2026-12-11: the second artbox shows its saved covers in the same stack and browses them, never the
      // first artbox's covers.
      await coverLookupActions.closeModal();
      const stack = albumDetails.coverShellCoverStack(secondShell);
      await expect(stack).toHaveAttribute('data-album-details-cover-count', '3');
      await expect(stack).toHaveAttribute('data-album-details-cover-active-index', '0');
      await expect(albumDetails.coverShellCoverStackRears(secondShell)).toHaveCount(2);
      await expect(albumDetails.coverShellCoverStack(mainShell)).toHaveCount(0);
      const mainFront = albumDetails.coverShellCoverButton(mainShell);
      const mainSrc = await mainFront.getAttribute('data-cover-preview-src');
      const shownSrc = () => albumDetails.coverShellCoverButton(secondShell).getAttribute('data-cover-preview-src');
      const shown = [await shownSrc()];
      await albumDetails.coverShellArtbox(secondShell).hover();
      await albumDetails.coverShellCoverStackStep(secondShell, 1).click();
      await expect(stack).toHaveAttribute('data-album-details-cover-active-index', '1');
      await expect(stack).not.toHaveClass(/\bis-shuffling\b/, { timeout: 5000 });
      shown.push(await shownSrc());
      await albumDetails.clickCoverStackRear(
        stack.getByRole('button', { name: `Show cover 3 of 3 for ${SAME_RULES_TARGET.album}`, exact: true }));
      await expect(stack).toHaveAttribute('data-album-details-cover-active-index', '2');
      await expect(stack).not.toHaveClass(/\bis-shuffling\b/, { timeout: 5000 });
      shown.push(await shownSrc());
      expect(new Set(shown).size, 'the second artbox shows each of its three covers in turn').toBe(3);
      expect(shown, 'it never shows the first artbox cover').not.toContain(mainSrc);
      await albumDetails.coverShellCoverStackStep(secondShell, -1).click();
      await expect(stack).not.toHaveClass(/\bis-shuffling\b/, { timeout: 5000 });
      await expect(stack).toHaveAttribute('data-album-details-cover-active-index', '1');
      await expect(mainFront).toHaveAttribute('data-cover-preview-src', mainSrc);
      await expect(albumDetails.coverShellCoverStackRearPictures(secondShell)).toHaveCount(2);
    });

    await stepLogger.step('Second artbox: stepping it forward and back never changes, blanks or reloads the one-cover album cover', async () => {
      // Every second-artbox picture has decoded, so each of its rear cards can come forward at once.
      await expect.poll(() => allDecoded(albumDetails.coverShellCoverStackRearPictures(secondShell))).toBe(true);
      await expect.poll(() => allDecoded(albumDetails.coverShellFrontImage(mainShell))).toBe(true);
      await stepKeepsOtherArtbox({
        stepped: secondShell,
        other: mainShell,
        watched: await watchFrontPicture(mainShell),
        steps: [[1, 2], [1, 0], [-1, 2], [-1, 1], [-1, 0], [1, 1]],
      });
      await expect(albumDetails.coverShellCoverStack(mainShell)).toHaveCount(0);
      await openSecondLookup();
    });

    await stepLogger.step('Second artbox: with only the pressed number left, a long press checkmarks it, and unticking it empties the artbox, which stays', async () => {
      await click(savedOrder[1]);
      await click(savedOrder[2]);
      await coverLookupActions.expectArtCardNumbered(card(savedOrder[0]), 1);
      await coverLookupActions.longPressArtCard(card(savedOrder[0]), '✓');
      await coverLookupActions.expectArtCardCheckmarked(card(savedOrder[0]));
      await click(savedOrder[0]);
      await coverLookupActions.expectArtCardUnselected(card(savedOrder[0]));
      const saved = savedSecondArtbox();
      await lookup.saveRemoteButton.click();
      expect((await saved).status()).toBe(200);
      await expect(lookup.modal).toBeHidden();
      await expectEmptySecondArtbox(albumDetails);
    });

    await stepLogger.step('First artbox: the same long press and numbered clicks', async () => {
      await albumDetails.coverShellArtbox(mainShell).hover();
      await albumDetails.coverShellLookupButton(mainShell).click();
      await coverLookupActions.waitForModalResultsReady();
      await coverLookupActions.expectArtCardCheckmarked(card(SAME_RULES_FIRST));
      await coverLookupActions.longPressArtCard(card(SAME_RULES_FIRST), '1');
      await click(SAME_RULES_SECOND[0]);
      await click(SAME_RULES_SECOND[1]);
      await coverLookupActions.expectArtCardNumbered(card(SAME_RULES_FIRST), 1);
      await coverLookupActions.expectArtCardNumbered(card(SAME_RULES_SECOND[0]), 2);
      await coverLookupActions.expectArtCardNumbered(card(SAME_RULES_SECOND[1]), 3);
      await expect(card(SAME_RULES_SPARE)).toHaveClass(/\bis-selection-limited\b/);
      await lookup.saveRemoteButton.click();
      await expect(lookup.modal).toBeHidden();
      await expect(albumDetails.coverShellCoverStack(mainShell)).toHaveAttribute('data-album-details-cover-count', '3');
    });

    await stepLogger.step('First artbox: stepping its three covers never changes, blanks or reloads a one-cover second artbox', async () => {
      await albumDetails.coverShellAddArtButton(secondShell).click();
      await coverLookupActions.waitForModalResultsReady();
      await click(SAME_RULES_SECOND[2]);
      await coverLookupActions.expectArtCardCheckmarked(card(SAME_RULES_SECOND[2]));
      const saved = savedSecondArtbox();
      await lookup.saveRemoteButton.click();
      expect((await saved).status()).toBe(200);
      await expect(lookup.modal).toBeHidden();
      await expect(albumDetails.coverShellCoverStack(secondShell)).toHaveCount(0);
      await expect.poll(() => allDecoded(albumDetails.coverShellCoverStackRearPictures(mainShell))).toBe(true);
      await expect.poll(() => allDecoded(albumDetails.coverShellFrontImage(secondShell))).toBe(true);
      await stepKeepsOtherArtbox({
        stepped: mainShell,
        other: secondShell,
        watched: await watchFrontPicture(secondShell),
        steps: [[1, 1], [1, 2], [-1, 1], [-1, 0], [-1, 2], [1, 0]],
      });
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

// Owner long-press rules (2026-12-09) in the first artbox's Cover Look Up. Each case owns an album of distinct local
// images; the gallery lists the largest first, so the last name here is the first card on the page.
const LONG_PRESS_ART = ['press-a.jpg', 'press-b.jpg', 'press-c.jpg', 'press-d.jpg'];

async function withOwnedLookupAlbum(fixtures, { album }, scenario) {
  const {
    context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
    trackModalActions,
  } = fixtures;
  const target = { artist: 'Watcher Long Press Artist', album, year: 2011 };
  const lookup = coverLookupActions.coverLookup;
  const mainShell = trackModalActions.trackModal.mainCoverShell;
  const openLookup = async () => {
    await trackModalActions.trackModal.coverShellArtbox(mainShell).hover();
    await trackModalActions.trackModal.coverShellLookupButton(mainShell).click();
    await coverLookupActions.waitForModalResultsReady();
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step(`Add an album with ${LONG_PRESS_ART.length} distinct local images and open its Cover Look Up`, async () => {
      await coverLookupActions.setProviderFixtureMode('no-results');
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        ...target,
        trackTitles: [`${album} One`, `${album} Two`],
        localArtNames: LONG_PRESS_ART,
        removeEmbeddedArtwork: true,
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await expect(async () => {
        await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(album)}`);
        await galleryActions.waitForGalleryReady();
        await galleryActions.selectAlbumDetailsByIdentityAndReadPayload({ ...target, year: String(target.year) }, 60000);
      }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });
      await trackModalActions.waitForLoadedSummary();
      await openLookup();
    });
    const names = (await lookup.artCardNames.allTextContents()).filter((name) => LONG_PRESS_ART.includes(name));
    expect(names, 'every image of the album has its card').toHaveLength(LONG_PRESS_ART.length);
    await expect(lookup.artCardNameWithin(lookup.firstSelectableArtCard)).toHaveText(names[0]);
    await scenario({ cards: names.map((name) => lookup.localArtCardByName(name)), names, openLookup });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
}

// Owner report 2026-12-09: with 1 and 2 selected and 1 not the first cover, deselecting 2 and long-pressing 1 unticked
// 1 and put the checkmark on the first cover of the page. The pressed cover gets the checkmark, as it got its number.
test('FTC-COVERS-064 long-pressing the only number left checkmarks that cover, never the first cover on the page', {
  tag: '@area:cover-providers',
}, async ({
  context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, page, stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(180000);
  const lookup = coverLookupActions.coverLookup;
  await withOwnedLookupAlbum({
    context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
    trackModalActions,
  }, { album: 'Watcher Long Press Last Number' }, async ({ cards, names, openLookup }) => {
    const [first, , one] = cards;
    await stepLogger.step('Number a cover that is not first as 1 and the first cover as 2', async () => {
      await lookup.artCardNameWithin(one).click();
      await coverLookupActions.expectArtCardCheckmarked(one);
      await coverLookupActions.longPressArtCard(one, '1');
      await lookup.artCardNameWithin(first).click();
      await coverLookupActions.expectArtCardNumbered(one, 1);
      await coverLookupActions.expectArtCardNumbered(first, 2);
    });

    await stepLogger.step('Deselect 2, then long-press 1: only 1 is selected, with a checkmark', async () => {
      await lookup.artCardNameWithin(first).click();
      await coverLookupActions.expectArtCardUnselected(first);
      await coverLookupActions.expectArtCardNumbered(one, 1);
      await coverLookupActions.longPressArtCard(one, '✓');
      await coverLookupActions.expectArtCardCheckmarked(one);
      await coverLookupActions.expectArtCardUnselected(first);
      await expect(lookup.activeArtCards).toHaveCount(1);
    });

    await stepLogger.step('Save, reopen: the long-pressed cover is the saved one', async () => {
      const saved = page.waitForResponse((response) => response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/cover-lookup/local-select');
      await lookup.saveRemoteButton.click();
      const response = await saved;
      expect(response.status()).toBe(200);
      expect((await response.json()).ok).toBe(true);
      await expect(lookup.modal).toBeHidden();
      await openLookup();
      await coverLookupActions.expectArtCardCheckmarked(lookup.localArtCardByName(names[2]));
      await coverLookupActions.expectArtCardUnselected(lookup.localArtCardByName(names[0]));
      await expect(lookup.activeArtCards).toHaveCount(1);
      await coverLookupActions.closeModal();
    });
  });
});

test('FTC-COVERS-064 a long press with no cover selected numbers the pressed cover', {
  tag: '@area:cover-providers',
}, async ({
  context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(180000);
  const lookup = coverLookupActions.coverLookup;
  await withOwnedLookupAlbum({
    context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
    trackModalActions,
  }, { album: 'Watcher Long Press From None' }, async ({ cards, names }) => {
    await stepLogger.step('One click on the cover ticked when Cover Look Up opens unticks it', async () => {
      // Owner 2026-11-16: clicking the only ticked cover unticks it, the album's current cover included.
      await expect(lookup.activeArtCards).toHaveCount(1);
      const opening = cards[names.indexOf(await lookup.artCardNameWithin(lookup.activeArtCards.first()).textContent())];
      await coverLookupActions.expectArtCardCheckmarked(opening);
      await lookup.artCardNameWithin(opening).click();
      await coverLookupActions.expectArtCardUnselected(opening);
      await expect(lookup.activeArtCards).toHaveCount(0);
    });
    await stepLogger.step('Long-press a cover: numbered mode starts with it as 1', async () => {
      await coverLookupActions.longPressArtCard(cards[1], '1');
      await coverLookupActions.expectArtCardNumbered(cards[1], 1);
      await expect(lookup.activeArtCards).toHaveCount(1);
    });
  });
});

test('FTC-COVERS-064 a long press on the checkmarked cover numbers it', {
  tag: '@area:cover-providers',
}, async ({
  context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(180000);
  const lookup = coverLookupActions.coverLookup;
  await withOwnedLookupAlbum({
    context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
    trackModalActions,
  }, { album: 'Watcher Long Press Checkmarked' }, async ({ cards }) => {
    await stepLogger.step('Checkmark a cover, then long-press it: it becomes 1', async () => {
      await lookup.artCardNameWithin(cards[2]).click();
      await coverLookupActions.expectArtCardCheckmarked(cards[2]);
      await coverLookupActions.longPressArtCard(cards[2], '1');
      await coverLookupActions.expectArtCardNumbered(cards[2], 1);
      await expect(lookup.activeArtCards).toHaveCount(1);
    });
  });
});

test('FTC-COVERS-064 a long press on another cover numbers it and unselects the checkmarked one', {
  tag: '@area:cover-providers',
}, async ({
  context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(180000);
  const lookup = coverLookupActions.coverLookup;
  await withOwnedLookupAlbum({
    context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
    trackModalActions,
  }, { album: 'Watcher Long Press Another' }, async ({ cards }) => {
    await stepLogger.step('Checkmark a cover, then long-press another: only the pressed one is selected, as 1', async () => {
      await lookup.artCardNameWithin(cards[1]).click();
      await coverLookupActions.expectArtCardCheckmarked(cards[1]);
      await coverLookupActions.longPressArtCard(cards[3], '1');
      await coverLookupActions.expectArtCardNumbered(cards[3], 1);
      await coverLookupActions.expectArtCardUnselected(cards[1]);
      await expect(lookup.activeArtCards).toHaveCount(1);
    });
  });
});

test('FTC-COVERS-064 with every number unselected a long press ends numbered mode and checkmarks the pressed cover', {
  tag: '@area:cover-providers',
}, async ({
  context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(180000);
  const lookup = coverLookupActions.coverLookup;
  await withOwnedLookupAlbum({
    context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
    trackModalActions,
  }, { album: 'Watcher Long Press None Left' }, async ({ cards }) => {
    await stepLogger.step('Number two covers, then unselect both', async () => {
      await lookup.artCardNameWithin(cards[1]).click();
      await coverLookupActions.longPressArtCard(cards[1], '1');
      await lookup.artCardNameWithin(cards[2]).click();
      await coverLookupActions.expectArtCardNumbered(cards[2], 2);
      await lookup.artCardNameWithin(cards[1]).click();
      await lookup.artCardNameWithin(cards[2]).click();
      await expect(lookup.activeArtCards).toHaveCount(0);
    });
    await stepLogger.step('Long-press another cover: it is the one checkmark, and clicks choose one cover again', async () => {
      await coverLookupActions.longPressArtCard(cards[3], '✓');
      await coverLookupActions.expectArtCardCheckmarked(cards[3]);
      await expect(lookup.activeArtCards).toHaveCount(1);
      await lookup.artCardNameWithin(cards[0]).click();
      await coverLookupActions.expectArtCardCheckmarked(cards[0]);
      await coverLookupActions.expectArtCardUnselected(cards[3]);
      await expect(lookup.activeArtCards).toHaveCount(1);
    });
  });
});

// Owner 2026-12-09: "the first cover in cover look up sometimes does not respond to the long press".
test('FTC-COVERS-064 the first cover on the page takes a long press like every other cover', {
  tag: '@area:cover-providers',
}, async ({
  context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(180000);
  const lookup = coverLookupActions.coverLookup;
  await withOwnedLookupAlbum({
    context, coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, stepLogger,
    trackModalActions,
  }, { album: 'Watcher Long Press First Cover' }, async ({ cards }) => {
    const [first, other] = cards;
    await stepLogger.step('With another cover checkmarked, long-press the first cover: it becomes 1', async () => {
      await lookup.artCardNameWithin(other).click();
      await coverLookupActions.expectArtCardCheckmarked(other);
      await coverLookupActions.longPressArtCard(first, '1');
      await coverLookupActions.expectArtCardNumbered(first, 1);
      await coverLookupActions.expectArtCardUnselected(other);
    });
    await stepLogger.step('Long-press it again as the only number: it is the checkmarked cover', async () => {
      await coverLookupActions.longPressArtCard(first, '✓');
      await coverLookupActions.expectArtCardCheckmarked(first);
      await expect(lookup.activeArtCards).toHaveCount(1);
    });
    await stepLogger.step('Untick it, then long-press it with no cover selected: it becomes 1', async () => {
      await lookup.artCardNameWithin(first).click();
      await expect(lookup.activeArtCards).toHaveCount(0);
      await coverLookupActions.longPressArtCard(first, '1');
      await coverLookupActions.expectArtCardNumbered(first, 1);
      await expect(lookup.activeArtCards).toHaveCount(1);
    });
  });
});

// A watched album whose first artbox holds an ordered selection of three covers (and, when asked, a second artbox
// with a fourth image), saved through Cover Look Up. Its folder also holds spare images no artbox shows.
async function prepareCoverStackAlbum({
  target, ownedDirectoryName, secondArtbox = false, context, coverLookupActions, galleryActions,
  libraryFilesystemWatcherActions, managedAppLifecycle, page, trackModalActions,
}) {
  const lookup = coverLookupActions.coverLookup;
  const albumDetails = trackModalActions.trackModal;
  const mainShell = albumDetails.mainCoverShell;
  const card = (name) => lookup.localArtCardByName(name);
  await coverLookupActions.setProviderFixtureMode('no-results');
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  const status = await libraryFilesystemWatcherActions.readStatus();
  const fixture = await createWatchedAlbumFixture({
    ...target,
    trackTitles: [`${target.album} One`, `${target.album} Two`],
    createLocalArt: true,
    localArtNames: [...FIRST_ARTBOX_ART, SECOND_ARTBOX_ART, ...SPARE_ART],
    removeEmbeddedArtwork: true,
    ownedDirectoryName,
    context,
    managedAppLifecycle,
  });
  try {
    await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
    await openWatchedAlbumDetails({ target, galleryActions, trackModalActions });
    await albumDetails.coverShellArtbox(mainShell).hover();
    await albumDetails.coverShellLookupButton(mainShell).click();
    await coverLookupActions.waitForModalResultsReady();
    await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[0])).click();
    await expect(card(FIRST_ARTBOX_ART[0])).toHaveClass(/\bis-active\b/);
    // Holding the selected cover turns on numbered selection; the next picks join it in order.
    const box = await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[0])).boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await expect(lookup.artCardCheck(card(FIRST_ARTBOX_ART[0]))).toHaveText('1', { timeout: 5000 });
    await page.mouse.up();
    for (const art of FIRST_ARTBOX_ART.slice(1)) await lookup.artCardNameWithin(card(art)).click();
    for (const [index, art] of FIRST_ARTBOX_ART.entries()) {
      await expect(lookup.artCardCheck(card(art))).toHaveText(String(index + 1));
    }
    const saved = page.waitForResponse((response) => response.request().method() === 'PUT'
      && /\/albums\/\d+\/selected-covers$/.test(new URL(response.url()).pathname));
    await lookup.saveRemoteButton.click();
    expect((await saved).status()).toBe(200);
    await expect(lookup.modal).toBeHidden();
    await expect(albumDetails.coverShellCoverStack(mainShell)).toHaveAttribute('data-album-details-cover-count', '3');
    if (secondArtbox) {
      const secondShell = albumDetails.additionalCoverShell;
      await mainShell.click({ button: 'right' });
      await galleryActions.galleryPage.albumCard.contextMenu
        .getByRole('button', { name: 'Add another artbox', exact: true }).click();
      await albumDetails.coverShellAdditionalArtboxButton(secondShell).click();
      await coverLookupActions.waitForModalResultsReady();
      await lookup.artCardNameWithin(card(SECOND_ARTBOX_ART)).click();
      await expect(card(SECOND_ARTBOX_ART)).toHaveClass(/\bis-active\b/);
      const savedSecond = page.waitForResponse((response) => response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/cover-lookup/additional-artwork');
      await lookup.saveRemoteButton.click();
      expect((await savedSecond).status()).toBe(200);
      await expect(lookup.modal).toBeHidden();
      await expect(albumDetails.coverShellCoverButton(secondShell)).toBeVisible();
    }
    return fixture;
  } catch (error) {
    await fixture.cleanup({ context, managedAppLifecycle, originalFailure: error });
    throw error;
  }
}

async function openWatchedAlbumDetails({ target, galleryActions, trackModalActions }) {
  await expect(async () => {
    await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(target.album)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentityAndReadPayload({ ...target, year: String(target.year) }, 60000);
  }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });
  await trackModalActions.waitForLoadedSummary();
}

const COVER_SHUFFLE_TARGET = Object.freeze({
  artist: 'Watcher Cover Shuffle Artist',
  album: 'Watcher Cover Shuffle Album',
  year: 2011,
});

// Owner 2026-12-09 (Sandbox1): "On multi-cover artbox after a movement of covers and covers settling into new places
// I see a blink on the front cover, as it reloads." Every cover the stack shows keeps its decoded picture through the
// shuffle and after it settles: no cover is ever blank, and no picture the stack already showed loads again.
test('FTC-COVERS-067 a three-cover artbox shuffle settles without blanking or reloading any cover', {
  tag: '@area:cover-providers',
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const albumDetails = trackModalActions.trackModal;
  const mainShell = albumDetails.mainCoverShell;
  const stack = albumDetails.coverShellCoverStack(mainShell);
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Save an ordered selection of three covers in the first artbox', async () => {
      fixture = await prepareCoverStackAlbum({
        target: COVER_SHUFFLE_TARGET, ownedDirectoryName: 'watcher-cover-shuffle', context, coverLookupActions,
        galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, page, trackModalActions,
      });
      await expect(stack).toHaveAttribute('data-album-details-cover-active-index', '0');
      await expect(stack).not.toHaveClass(/\bis-shuffling\b/);
    });

    for (const { direction, from, to, label } of [
      { direction: 1, from: '0', to: '1', label: 'Next' },
      { direction: -1, from: '1', to: '0', label: 'Previous' },
    ]) {
      await stepLogger.step(`${label}: every cover keeps its decoded picture through the shuffle and after it settles`, async () => {
        await expect(stack).toHaveAttribute('data-album-details-cover-active-index', from);
        // Every picture the stack shows has arrived before the shuffle starts.
        await expect.poll(async () => {
          const recorder = await recordCoverStackFrames(albumDetails);
          const { samples } = await recorder.finish();
          const last = samples.at(-1);
          return last.front.decoded && last.rears.length === 2 && last.rears.every((rear) => rear.decoded);
        }, { timeout: 15000 }).toBe(true);
        const coverRequests = observeCoverRequests(page);
        const recorder = await recordCoverStackFrames(albumDetails);
        await albumDetails.coverShellCoverStackStep(mainShell, direction).click();
        await expect(stack).toHaveAttribute('data-album-details-cover-active-index', to);
        await expect(stack).not.toHaveClass(/\bis-shuffling\b/, { timeout: 5000 });
        // A blink after the covers settle would come in the next few frames.
        await page.waitForTimeout(800);
        const { samples, loads, before, after } = await recorder.finish();
        const requests = coverRequests.stop();
        const frames = samples.filter((entry) => entry.source === 'frame');
        expect(frames.length, 'the recorder saw the whole shuffle frame by frame').toBeGreaterThan(30);
        for (const [index, entry] of samples.entries()) {
          const at = `${Math.round(entry.at - samples[0].at)} ms`;
          expect(entry.front.decoded && entry.front.shown, `the front cover shows its picture at ${at}: ${JSON.stringify({
            source: entry.source, activeIndex: entry.activeIndex, front: entry.front, previous: samples[index - 1]?.front,
          })}`).toBe(true);
          expect(entry.partlyDrawn, `no partly drawn image at ${at}`).toEqual([]);
          for (const rear of entry.rears.filter((candidate) => candidate.opacity > 0.01)) {
            expect(rear.decoded, `rear cover ${rear.index} shows its picture at ${at}`).toBe(true);
          }
          for (const ghost of entry.ghosts.filter((candidate) => candidate.opacity > 0.01)) {
            expect(ghost.decoded, `the leaving cover shows its picture at ${at}`).toBe(true);
          }
        }
        // The stack only moves the pictures it shows: none loads again, and none is fetched again.
        expect(loads.filter((load) => load.role !== 'ghost'), 'no stack cover loads its picture again').toEqual([]);
        const shownSources = new Set(samples.flatMap((entry) => [entry.front.src, ...entry.rears.map((rear) => rear.src)]));
        expect(requests.filter((request) => shownSources.has(request.url)), 'no shown picture is fetched again').toEqual([]);
        // The cover that rose shows the picture it showed at the back; the one that left shows its picture at the back.
        expect(after.front, 'the new front cover keeps its picture').toBe(before.rears[to]);
        expect(after.rears[from], 'the cover that went behind keeps its picture').toBe(before.front);
        expect(new Set([after.front, ...Object.values(after.rears)]).size, 'three different pictures').toBe(3);
      });
    }
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const SAVED_COVERS_TARGET = Object.freeze({
  artist: 'Watcher Saved Covers Artist',
  album: 'Watcher Saved Covers Album',
  year: 2013,
});
// After the save is confirmed, the first artbox shows the saved front picture, decoded, within this budget.
const SAVED_COVER_SHOWN_BUDGET_MS = 250;

// Owner 2026-12-09: after selecting two covers in Cover Look Up and clicking Save, Album Details showed the front
// artbox as an empty dark card for a while, then the new cover drawn in from the top over a white box. The artboxes
// show the saved pictures at once, from the pictures Cover Look Up's cards already decoded (or the selection's
// preview), and never an empty card or a partly drawn image.
test('FTC-COVERS-069 a saved two-cover selection shows in the artboxes at once, never blank or partly drawn', {
  tag: ['@area:cover-providers', '@runner-exclusive'],
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const lookup = coverLookupActions.coverLookup;
  const albumDetails = trackModalActions.trackModal;
  const mainShell = albumDetails.mainCoverShell;
  const card = (name) => lookup.localArtCardByName(name);
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Open Cover Look Up on a watched album and number two covers', async () => {
      await coverLookupActions.setProviderFixtureMode('no-results');
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        ...SAVED_COVERS_TARGET,
        trackTitles: [`${SAVED_COVERS_TARGET.album} One`, `${SAVED_COVERS_TARGET.album} Two`],
        createLocalArt: true,
        localArtNames: [...FIRST_ARTBOX_ART, ...SPARE_ART],
        removeEmbeddedArtwork: true,
        ownedDirectoryName: 'watcher-saved-covers',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await openWatchedAlbumDetails({ target: SAVED_COVERS_TARGET, galleryActions, trackModalActions });
      await expect(albumDetails.coverShellCoverButton(mainShell)).toBeVisible();
      await albumDetails.coverShellArtbox(mainShell).hover();
      await albumDetails.coverShellLookupButton(mainShell).click();
      await coverLookupActions.waitForModalResultsReady();
      await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[0])).click();
      await expect(card(FIRST_ARTBOX_ART[0])).toHaveClass(/\bis-active\b/);
      const box = await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[0])).boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down();
      await expect(lookup.artCardCheck(card(FIRST_ARTBOX_ART[0]))).toHaveText('1', { timeout: 5000 });
      await page.mouse.up();
      await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[1])).click();
      await expect(lookup.artCardCheck(card(FIRST_ARTBOX_ART[1]))).toHaveText('2');
    });

    await stepLogger.step('Save: the artboxes show the saved pictures at once, never blank or partly drawn', async () => {
      const recorder = await recordCoverStackFrames(albumDetails);
      const saved = page.waitForResponse((response) => response.request().method() === 'PUT'
        && /\/albums\/\d+\/selected-covers$/.test(new URL(response.url()).pathname));
      await lookup.saveRemoteButton.click();
      expect((await saved).status()).toBe(200);
      await expect(lookup.modal).toBeHidden();
      const stack = albumDetails.coverShellCoverStack(mainShell);
      await expect(stack).toHaveAttribute('data-album-details-cover-count', '2');
      // Until every picture the artboxes show has arrived, and a little after, in case one is drawn again.
      await expect.poll(async () => {
        const probe = await recordCoverStackFrames(albumDetails);
        const last = (await probe.finish()).samples.at(-1);
        return last.front.decoded && last.rears.length === 1 && last.rears[0].decoded;
      }, { timeout: 15000 }).toBe(true);
      await page.waitForTimeout(800);
      const { samples, before, after, savedAt } = await recorder.finish();
      expect(savedAt.length, 'the recorder saw the confirmed save').toBe(1);
      expect(after.front, 'the front artbox now shows the first saved cover').not.toBe(before.front);
      expect(Object.values(after.rears), 'the rear card shows the second saved cover').toHaveLength(1);
      for (const [index, entry] of samples.entries()) {
        const at = `${Math.round(entry.at - savedAt[0])} ms after the save`;
        expect(entry.front.decoded && entry.front.shown, `the front artbox shows a whole picture at ${at}: ${JSON.stringify({
          source: entry.source, activeIndex: entry.activeIndex, front: entry.front, previous: samples[index - 1]?.front,
        })}`).toBe(true);
        expect(entry.partlyDrawn, `no partly drawn image at ${at}`).toEqual([]);
        for (const rear of entry.rears.filter((candidate) => candidate.opacity > 0.01)) {
          expect(rear.decoded && rear.shown, `the rear card shows a whole picture at ${at}`).toBe(true);
        }
      }
      const shownSaved = samples.find((entry) => entry.at >= savedAt[0] && entry.front.tone === after.front
        && entry.front.decoded && entry.front.shown);
      expect(shownSaved, 'the saved front picture shows').toBeTruthy();
      expect(shownSaved.at - savedAt[0], 'the saved front picture shows at once after the save is confirmed')
        .toBeLessThanOrEqual(SAVED_COVER_SHOWN_BUDGET_MS);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const FULL_SIZE_ART_TARGET = Object.freeze({
  artist: 'Watcher Full Size Art Artist',
  album: 'Watcher Full Size Art Album',
  year: 2012,
});
// The full-size viewer shows a preloaded picture fully decoded within this budget of the click (owner 2026-12-09:
// "when I click into full size i don't want to see it being loading long time").
const PRELOADED_FULL_SIZE_ART_BUDGET_MS = 150;

function withoutSize(source, base) {
  const url = new URL(source, base);
  url.searchParams.delete('size');
  return url.href;
}

// Owner 2026-12-09: full-size art opened from Album Details "often loads very slowly"; it must open at once. Album
// Details preloads the full-size picture of each cover its artboxes show (at most four), and nothing else in the
// folder. Clicked before that finishes, the viewer shows the decoded preview at once and then the full picture.
test('FTC-COVERS-068 Album Details art opens full size at once from its preload, and early as its preview', {
  tag: ['@area:cover-providers', '@runner-exclusive'],
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const albumDetails = trackModalActions.trackModal;
  const mainShell = albumDetails.mainCoverShell;
  const secondShell = albumDetails.additionalCoverShell;
  let fixture;
  let originalFailure;
  // The viewer address of each cover the artboxes show: the front cover's, the rear covers', the second artbox's.
  const readShownArt = async () => {
    const triggers = page.locator(albumDetails.artboxArtSelectors.lightboxTrigger);
    const rears = page.locator(albumDetails.artboxArtSelectors.rearImage);
    const base = page.url();
    // parity-check: allow-read-only-measurement-evaluate -- read each artbox's viewer address
    const triggerSources = await triggers.evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-cover-src')));
    // parity-check: allow-read-only-measurement-evaluate -- read each rear cover's preview address
    const rearSources = await rears.evaluateAll((nodes) => nodes.map((node) => node.getAttribute('src')));
    return [...triggerSources.map((source) => new URL(source, base).href), ...rearSources.map((source) => withoutSize(source, base))];
  };
  const isFullSize = (url) => !new URL(url).searchParams.has('size');
  try {
    await stepLogger.step('Save three covers in the first artbox and one in a second artbox', async () => {
      fixture = await prepareCoverStackAlbum({
        target: FULL_SIZE_ART_TARGET, ownedDirectoryName: 'watcher-full-size-art', secondArtbox: true, context,
        coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, page, trackModalActions,
      });
    });

    await stepLogger.step('Opening Album Details preloads the full-size art of its four shown covers, and nothing else', async () => {
      await trackModalActions.close();
      const coverRequests = observeCoverRequests(page);
      await openWatchedAlbumDetails({ target: FULL_SIZE_ART_TARGET, galleryActions, trackModalActions });
      await expect(albumDetails.coverShellCoverStack(mainShell)).toHaveAttribute('data-album-details-cover-count', '3');
      await expect(albumDetails.coverShellCoverButton(secondShell)).toBeVisible();
      const shownArt = await readShownArt();
      expect(new Set(shownArt).size, 'four covers show: three in the first artbox, one in the second').toBe(4);
      await expect.poll(() => coverRequests.requests.filter((request) => isFullSize(request.url)).map((request) => request.url).sort(), {
        timeout: 15000,
      }).toEqual([...shownArt].sort());
      // Idle: nothing more is fetched at full size, so no spare image of the folder is preloaded.
      await page.waitForTimeout(1500);
      const fullSize = coverRequests.stop().filter((request) => isFullSize(request.url)).map((request) => request.url);
      expect(fullSize.sort(), 'only the shown covers are preloaded, each once').toEqual([...shownArt].sort());
    });

    for (const { label, shell } of [{ label: 'front cover', shell: mainShell }, { label: 'second artbox', shell: secondShell }]) {
      await stepLogger.step(`After idle, the ${label} opens full size at once with no new fetch`, async () => {
        const fullSource = new URL(await albumDetails.coverShellCoverButton(shell).getAttribute('data-cover-src'), page.url()).href;
        const coverRequests = observeCoverRequests(page);
        const recorder = await recordLightboxFrames(albumDetails);
        await albumDetails.coverShellCoverButton(shell).click();
        await expect(albumDetails.lightboxImage).toBeVisible();
        // parity-check: allow-read-only-measurement-evaluate -- read the viewer's shown address
        await expect.poll(async () => albumDetails.lightboxImage.evaluate((image) => image.currentSrc)).toBe(fullSource);
        const { clickedAt, samples } = await recorder.finish();
        const requests = coverRequests.stop();
        expect(clickedAt, 'the click on the art was recorded').not.toBeNull();
        const opened = samples.filter((entry) => entry.at >= clickedAt && entry.open);
        const shownFull = opened.find((entry) => entry.imageShown && entry.decoded && entry.src === fullSource);
        expect(shownFull, 'the full-size picture shows decoded').toBeTruthy();
        expect(shownFull.at - clickedAt, 'full size shows within the budget').toBeLessThanOrEqual(PRELOADED_FULL_SIZE_ART_BUDGET_MS);
        expect(opened.filter((entry) => entry.loadingShown || !entry.imageShown), 'never a spinner or an empty viewer').toEqual([]);
        expect(requests.filter((request) => request.url === fullSource), 'the preloaded picture is not fetched again').toEqual([]);
        await trackModalActions.closeCoverLightbox();
      });
    }

    await stepLogger.step('Clicked at once on opening, the viewer shows the preview, then full size, never blank', async () => {
      await trackModalActions.close();
      const coverRequests = observeCoverRequests(page);
      await openWatchedAlbumDetails({ target: FULL_SIZE_ART_TARGET, galleryActions, trackModalActions });
      const trigger = albumDetails.coverShellCoverButton(mainShell);
      const fullSource = new URL(await trigger.getAttribute('data-cover-src'), page.url()).href;
      const recorder = await recordLightboxFrames(albumDetails);
      await trigger.click();
      await expect(albumDetails.lightboxImage).toBeVisible();
      // parity-check: allow-read-only-measurement-evaluate -- read the viewer's decoded address
      await expect.poll(async () => albumDetails.lightboxImage.evaluate(
        (image) => (image.complete && image.naturalWidth > 0 ? image.currentSrc : ''),
      ), { timeout: 15000 }).toBe(fullSource);
      await page.waitForTimeout(300);
      const { clickedAt, samples } = await recorder.finish();
      const requests = coverRequests.stop();
      const opened = samples.filter((entry) => entry.at >= clickedAt && entry.open);
      expect(opened.length).toBeGreaterThan(0);
      for (const entry of opened) {
        const at = `${Math.round(entry.at - clickedAt)} ms`;
        expect(entry.loadingShown, `no spinner at ${at}`).toBe(false);
        expect(entry.imageShown && entry.decoded, `the viewer shows a decoded picture at ${at}`).toBe(true);
      }
      const fullFrom = opened.findIndex((entry) => entry.src === fullSource);
      expect(fullFrom, 'the viewer reaches full size').toBeGreaterThanOrEqual(0);
      expect(opened.slice(fullFrom).every((entry) => entry.src === fullSource), 'full size stays once shown').toBe(true);
      expect(requests.filter((request) => request.url === fullSource).length, 'one fetch of the full-size picture')
        .toBeLessThanOrEqual(1);
      await trackModalActions.closeCoverLightbox();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const RELEASE_SAVE_TARGET = Object.freeze({
  artist: 'Watcher Release Save Artist',
  album: 'Watcher Release Save Album',
  year: 2002,
});
// Two more releases of the same album, so Album Details shows three release tabs.
const RELEASE_SAVE_SIBLING_YEARS = [2003, 2014];

// Every frame from `from`: Album Details stays open on the same release tab with no "album changed" toast, both
// artboxes stay, each shows a decoded picture, and each picture is its cover before or after the save, never a
// blank, a placeholder or another picture; once a picture turns to its cover after the save it stays.
function expectArtboxesSteady(samples, from, { tab, before, after }) {
  const watched = samples.filter((entry) => entry.at >= from);
  expect(watched.length).toBeGreaterThan(0);
  const turned = [false, false];
  for (const entry of watched) {
    const at = `${Math.round(entry.at - from)} ms (${entry.source})`;
    expect(entry.open, `Album Details stays open at ${at}`).toBe(true);
    expect(entry.tab, `the release tab stays at ${at}`).toBe(tab);
    expect(entry.toasts.filter((text) => /album changed/i.test(text)), `no "album changed" alert at ${at}`).toEqual([]);
    expect(entry.artboxes.map((artbox) => artbox.second), `both artboxes show at ${at}`).toEqual([false, true]);
    entry.artboxes.forEach((artbox, index) => {
      const label = index ? 'second artbox' : 'first artbox';
      if (after[index] === '') {
        // The first artbox after removing all its covers: its old picture until the empty artbox replaces it.
        if (!artbox.shown || artbox.tone === '') turned[index] = true;
        else expect(turned[index] ? 'old picture back' : artbox.tone, `${label} at ${at}`).toBe(before[index]);
        return;
      }
      expect(artbox.shown && artbox.decoded, `${label} shows a decoded picture at ${at} (${artbox.src})`).toBe(true);
      expect([before[index], after[index]], `${label} shows its old or new cover at ${at} (${artbox.src})`)
        .toContain(artbox.tone);
      if (artbox.tone === after[index]) turned[index] = true;
      else expect(turned[index], `${label} never goes back to its old cover at ${at}`).toBe(false);
    });
  }
}

// The album's gallery card behind Album Details turns to its new cover once, through the optimistic update: never
// blank, and never drawn again or fetched again when the save completes, the status poll answers or the gallery
// refreshes (owner 2026-12-11: "it got selected in the gallery in the background - and then it reloaded extra time").
// Pending owner approval (2026-12-11, "I still saw art blinking in the gallery after a change of cover"): from Save until
// settled no frame shows a placeholder, a faded picture or a smaller picture than the card showed before the save.
function expectGalleryCardChangesOnce(samples, from, requests) {
  const watched = samples.filter((entry) => entry.at >= from);
  const startWidth = watched[0].card.width;
  const changes = { tone: [], src: [] };
  // After removing all its covers the card ends with no picture: its old picture until then, never back.
  const endsEmpty = !watched.at(-1).card.shown;
  let emptied = false;
  let previous = null;
  for (const entry of watched) {
    const at = `${Math.round(entry.at - from)} ms (${entry.source})`;
    expect(entry.card.present, `the gallery card is there at ${at}`).toBe(true);
    if (endsEmpty && !entry.card.shown) emptied = true;
    else {
      expect(emptied, `the gallery card never shows a picture again once emptied, at ${at}`).toBe(false);
      expect(entry.card.shown && entry.card.decoded, `the gallery card shows a decoded picture at ${at} (${entry.card.src})`)
        .toBe(true);
      expect(entry.card.placeholder, `the gallery card shows no placeholder at ${at}`).toBe(false);
      expect(entry.card.opacity, `the gallery card's picture is fully drawn, not fading in, at ${at} (${entry.card.src})`)
        .toBeGreaterThanOrEqual(0.99);
      expect(entry.card.width, `the gallery card never shows a smaller picture at ${at} (${entry.card.src})`)
        .toBeGreaterThanOrEqual(startWidth);
    }
    if (previous && entry.card.tone !== previous.tone) changes.tone.push(at);
    if (previous && entry.card.src !== previous.src) changes.src.push(`${at}: ${entry.card.src}`);
    previous = entry.card;
  }
  expect(changes.tone.length, `the card's picture changes at most once: ${changes.tone.join(', ')}`).toBeLessThanOrEqual(1);
  expect(changes.src, 'the card is drawn again only for its new cover').toHaveLength(changes.tone.length);
  const production = watched.at(-1).card.production;
  if (production) {
    const fetched = requests.filter((request) => request.url.endsWith(production) || request.url.includes(production));
    expect(fetched.length, `the card's new cover is fetched at most once (${production})`).toBeLessThanOrEqual(1);
  }
}

// Owner 2026-12-11 (Sandbox1, Dragonland - Holy War, three releases, two artboxes): changing the first artbox's
// cover, or removing all its covers, and saving made the second artbox disappear, closed Album Details and showed
// "album changed". "Album details should stay on screen, second artbox should not disappear." And: "There should be
// no blinking when selecting a cover in first or second artbox - not even for a split second".
test('FTC-COVERS-072 a cover save on a two-artbox album with three releases keeps Album Details, its tab and both artboxes', {
  tag: '@area:cover-providers',
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(300000);
  const lookup = coverLookupActions.coverLookup;
  const albumDetails = trackModalActions.trackModal;
  const mainShell = albumDetails.mainCoverShell;
  const secondShell = albumDetails.additionalCoverShell;
  const card = (name) => lookup.localArtCardByName(name);
  const readTones = async () => {
    const recorder = await recordArtboxPictureFrames(albumDetails);
    const { samples } = await recorder.finish();
    return samples.at(-1);
  };
  // Selects in one artbox's Cover Look Up, saves, and checks every frame from the first click to the settled reload.
  const saveSteadily = async ({ open, choose, firstChanges }) => {
    const settled = await readTones();
    const tab = settled.tab;
    expect(tab, 'a release tab is selected').not.toBe('');
    const before = settled.artboxes.map((artbox) => artbox.tone);
    expect(before.every(Boolean), 'both artboxes show a picture before the save').toBe(true);
    await open();
    await coverLookupActions.waitForModalResultsReady();
    const recorder = await recordArtboxPictureFrames(albumDetails, {
      card: { name: RELEASE_SAVE_TARGET.album, year: String(RELEASE_SAVE_TARGET.year) },
    });
    const coverRequests = observeCoverRequests(page);
    // parity-check: allow-read-only-measurement-evaluate -- read the samples' clock
    const startedAt = await page.evaluate(() => performance.now());
    await choose();
    await lookup.saveRemoteButton.click();
    await expect(lookup.modal).toBeHidden();
    // The save's reload and the status refresh after it.
    await expect.poll(async () => (await readTones()).artboxes[0].tone !== before[0], { timeout: 15000 })
      .toBe(firstChanges);
    await page.waitForTimeout(4000);
    const { samples } = await recorder.finish();
    const requests = coverRequests.stop();
    const final = samples.at(-1);
    const after = final.artboxes.map((artbox) => artbox.tone);
    expect(after[1], 'the second artbox keeps its picture').toBe(before[1]);
    expectArtboxesSteady(samples, startedAt, { tab, before, after });
    expectGalleryCardChangesOnce(samples, startedAt, requests);
    await expect(albumDetails.dialog).toBeVisible();
    await expect(albumDetails.coverShellCoverButton(secondShell)).toBeVisible();
    return { tab, after };
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add an album with three releases and open the first in Album Details', async () => {
      await coverLookupActions.setProviderFixtureMode('no-results');
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        ...RELEASE_SAVE_TARGET,
        albumFolderName: `${RELEASE_SAVE_TARGET.album} (${RELEASE_SAVE_TARGET.year})`,
        trackTitles: ['Release Save One', 'Release Save Two'],
        createLocalArt: true,
        localArtNames: [...FIRST_ARTBOX_ART, SECOND_ARTBOX_ART, ...SPARE_ART],
        removeEmbeddedArtwork: true,
        ownedDirectoryName: 'watcher-release-save',
        context,
        managedAppLifecycle,
      });
      for (const year of RELEASE_SAVE_SIBLING_YEARS) {
        await fixture.createSiblingAlbum({
          album: RELEASE_SAVE_TARGET.album, folderName: `${RELEASE_SAVE_TARGET.album} (${year})`, year,
          // The same songs, so the server finds them versions of one album (shares_tracks).
          trackTitles: ['Release Save One', 'Release Save Two'],
        });
      }
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await openWatchedAlbumDetails({ target: RELEASE_SAVE_TARGET, galleryActions, trackModalActions });
      await expect.poll(() => trackModalActions.readReleaseTabLabels(), { timeout: 30000 }).toHaveLength(3);
    });

    await stepLogger.step('Give the second artbox its own cover', async () => {
      await mainShell.click({ button: 'right' });
      await galleryActions.galleryPage.albumCard.contextMenu
        .getByRole('button', { name: 'Add another artbox', exact: true }).click();
      await albumDetails.coverShellAdditionalArtboxButton(secondShell).click();
      await coverLookupActions.waitForModalResultsReady();
      await lookup.artCardNameWithin(card(SECOND_ARTBOX_ART)).click();
      await expect(card(SECOND_ARTBOX_ART)).toHaveClass(/\bis-active\b/);
      await lookup.saveRemoteButton.click();
      await expect(lookup.modal).toBeHidden();
      await expect(albumDetails.coverShellCoverButton(secondShell)).toBeVisible();
      await expect.poll(async () => (await readTones()).artboxes.map((artbox) => Boolean(artbox.tone)), { timeout: 15000 })
        .toEqual([true, true]);
    });

    const openFirstLookup = async () => {
      await albumDetails.coverShellArtbox(mainShell).hover();
      await albumDetails.coverShellLookupButton(mainShell).click();
    };
    await stepLogger.step('Change the first artbox cover and save: nothing closes, blinks or disappears', async () => {
      await saveSteadily({
        open: openFirstLookup,
        choose: async () => {
          await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[1])).click();
          await expect(card(FIRST_ARTBOX_ART[1])).toHaveClass(/\bis-active\b/);
        },
        firstChanges: true,
      });
    });

    // "Remove all its covers" is the stack's explicit no-cover save: the first artbox holds two numbered covers first.
    await stepLogger.step('Number a second cover behind the first artbox cover and save: nothing closes, blinks or disappears', async () => {
      await saveSteadily({
        open: openFirstLookup,
        choose: async () => {
          await coverLookupActions.longPressArtCard(card(FIRST_ARTBOX_ART[1]), '1');
          await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[0])).click();
          await coverLookupActions.expectArtCardNumbered(card(FIRST_ARTBOX_ART[1]), 1);
          await coverLookupActions.expectArtCardNumbered(card(FIRST_ARTBOX_ART[0]), 2);
        },
        firstChanges: false,
      });
    });

    await stepLogger.step('Remove all the first artbox covers and save: nothing closes or disappears', async () => {
      await saveSteadily({
        open: openFirstLookup,
        choose: async () => {
          await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[0])).click();
          await lookup.artCardNameWithin(card(FIRST_ARTBOX_ART[1])).click();
          await expect(lookup.activeArtCards).toHaveCount(0);
        },
        firstChanges: true,
      });
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const VIEWER_ARROWS_TARGET = Object.freeze({
  artist: 'Watcher Viewer Arrows Artist',
  album: 'Watcher Viewer Arrows Album',
  year: 2013,
});
// The phone viewer has no arrows at all (aa5f8caff); there it steps by key or swipe, never past either end.
const VIEWER_WIDTHS = [
  { label: 'desktop', viewport: { width: 1280, height: 800 }, arrows: true },
  { label: 'phone', viewport: { width: 390, height: 844 }, arrows: false },
];

// Owner 2026-12-11 (Sandbox1): "In full size, when user lists album art and arrives at the last one there should be
// no > arrow, the same on the first - no < arrow". Stepping never wraps, so neither does a key.
test('FTC-COVERS-070 the full-size viewer shows no arrow past its first or last cover, on desktop and phone', {
  tag: '@area:cover-providers',
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const albumDetails = trackModalActions.trackModal;
  const cover = (index) => `Album cover ${index} of 3 for ${VIEWER_ARROWS_TARGET.album}`;
  const originalViewport = page.viewportSize();
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Save three covers in the first artbox', async () => {
      fixture = await prepareCoverStackAlbum({
        target: VIEWER_ARROWS_TARGET, ownedDirectoryName: 'watcher-viewer-arrows', context,
        coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, page, trackModalActions,
      });
      await trackModalActions.close();
    });

    for (const { label, viewport, arrows } of VIEWER_WIDTHS) {
      const expectArrows = async (shown) => {
        if (arrows) await trackModalActions.expectCoverLightboxArrows(shown);
        else {
          await expect(albumDetails.lightboxPreviousButton, 'the phone viewer shows no "<"').toBeHidden();
          await expect(albumDetails.lightboxNextButton, 'the phone viewer shows no ">"').toBeHidden();
        }
      };
      const step = async (direction) => {
        if (arrows) await trackModalActions.stepCoverLightbox(direction);
        else await page.keyboard.press(direction < 0 ? 'ArrowLeft' : 'ArrowRight');
      };
      await stepLogger.step(`At ${label} width the first cover has no "<" and the last no ">"`, async () => {
        // The gallery search that opens Album Details runs at desktop width; the viewer opens at the width checked.
        await page.setViewportSize(VIEWER_WIDTHS[0].viewport);
        await openWatchedAlbumDetails({ target: VIEWER_ARROWS_TARGET, galleryActions, trackModalActions });
        await page.setViewportSize(viewport);
        await expect(albumDetails.coverShellCoverStack(albumDetails.mainCoverShell))
          .toHaveAttribute('data-album-details-cover-count', '3');
        await albumDetails.coverShellCoverButton(albumDetails.mainCoverShell).click();
        await expect(albumDetails.lightboxImage).toHaveAttribute('alt', cover(1));
        await expectArrows({ previous: false, next: true });
        await page.keyboard.press('ArrowLeft');
        await expect(albumDetails.lightboxImage, 'the left arrow key does not wrap to the last cover')
          .toHaveAttribute('alt', cover(1));

        await step(1);
        await expect(albumDetails.lightboxImage).toHaveAttribute('alt', cover(2));
        await expectArrows({ previous: true, next: true });
        await step(1);
        await expect(albumDetails.lightboxImage).toHaveAttribute('alt', cover(3));
        await expectArrows({ previous: true, next: false });
        await page.keyboard.press('ArrowRight');
        await expect(albumDetails.lightboxImage, 'the right arrow key does not wrap to the first cover')
          .toHaveAttribute('alt', cover(3));
        await expectArrows({ previous: true, next: false });

        await step(-1);
        await expect(albumDetails.lightboxImage).toHaveAttribute('alt', cover(2));
        await step(-1);
        await expect(albumDetails.lightboxImage).toHaveAttribute('alt', cover(1));
        await expectArrows({ previous: false, next: true });
        await trackModalActions.closeCoverLightbox();
        // The phone page closes through its own Back control: it hides the desktop close button.
        if (arrows) await trackModalActions.close();
        else await trackModalActions.backFromMobilePage();
      });
    }
  } catch (error) {
    originalFailure = error;
  } finally {
    if (originalViewport) await page.setViewportSize(originalViewport);
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const VIEWER_STEPS_TARGET = Object.freeze({
  artist: 'Watcher Viewer Steps Artist',
  album: 'Watcher Viewer Steps Album',
  year: 2014,
});
const VIEWER_STEPS_SIBLINGS = ['Watcher Viewer Steps Second', 'Watcher Viewer Steps Third',
  'Watcher Viewer Steps Fourth', 'Watcher Viewer Steps Fifth'];

// Owner 2026-12-11: "I saw spinners when I were looking at all the dragonland art via < >". An album shows at most
// three covers, so the viewer steps through an artist's gallery: one album's three artbox covers, then four albums
// whose covers no artbox shows. Every step shows a decoded picture (the full size preloaded as the neighbour, else a
// preview scaled up, else the picture before until one decodes); never a spinner or an empty frame.
test('FTC-COVERS-071 stepping through an artist gallery in the full-size viewer never shows a spinner or an empty frame', {
  tag: ['@area:cover-providers', '@runner-exclusive'],
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  navigationPanelActions,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(300000);
  const albumDetails = trackModalActions.trackModal;
  const { artist } = VIEWER_STEPS_TARGET;
  let fixture;
  let originalFailure;
  // parity-check: allow-read-only-measurement-evaluate -- read the viewer's decoded address
  const shownPicture = () => albumDetails.lightboxImage.evaluate((image) => (
    image.complete && image.naturalWidth > 0 ? image.currentSrc : ''));
  const isFullSize = (url) => Boolean(url) && !url.startsWith('blob:') && !new URL(url).searchParams.has('size');
  try {
    await stepLogger.step('Save three covers for one album and add four more albums by the same artist', async () => {
      fixture = await prepareCoverStackAlbum({
        target: VIEWER_STEPS_TARGET, ownedDirectoryName: 'watcher-viewer-steps', context,
        coverLookupActions, galleryActions, libraryFilesystemWatcherActions, managedAppLifecycle, page, trackModalActions,
      });
      await trackModalActions.close();
      const status = await libraryFilesystemWatcherActions.readStatus();
      for (const [index, album] of VIEWER_STEPS_SIBLINGS.entries()) {
        await fixture.createSiblingAlbum({
          album, year: VIEWER_STEPS_TARGET.year + index + 1, trackTitles: [`${album} One`],
        });
      }
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
    });

    await stepLogger.step('Open the first album of the artist gallery in Album Details', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await expect(async () => {
        await navigationPanelActions.selectSidebarArtistByName(artist);
        await navigationPanelActions.waitForSidebarSelection(artist);
        await galleryActions.waitForMinimumAlbumCountByHeading(artist, 5, { timeout: 5000 });
      }).toPass({ timeout: 60000, intervals: [500, 1000, 2000] });
      const [firstAlbum] = await galleryActions.readAlbumNamesByHeading(artist);
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(artist, firstAlbum);
      await trackModalActions.waitForLoadedSummary();
    });

    await stepLogger.step('Step with ">" to the last cover: every step shows a decoded picture at once', async () => {
      const recorder = await recordLightboxFrames(albumDetails);
      await albumDetails.coverShellCoverButton(albumDetails.mainCoverShell).click();
      await expect(albumDetails.lightbox).toBeVisible();
      await expect.poll(async () => isFullSize(await shownPicture()), { timeout: 15000 }).toBe(true);
      const visited = [await albumDetails.lightboxImage.getAttribute('alt')];
      await trackModalActions.expectCoverLightboxArrows({ previous: false, next: true });
      while (await albumDetails.lightboxNextButton.isVisible()) {
        const before = await shownPicture();
        await trackModalActions.stepCoverLightbox(1);
        await expect(albumDetails.lightboxImage).not.toHaveAttribute('alt', visited.at(-1));
        visited.push(await albumDetails.lightboxImage.getAttribute('alt'));
        await expect.poll(async () => {
          const shown = await shownPicture();
          return shown !== before && isFullSize(shown);
        }, { message: `${visited.at(-1)} reaches full size`, timeout: 15000 }).toBe(true);
      }
      const { clickedAt, samples } = await recorder.finish();
      expect(clickedAt, 'the click on the art was recorded').not.toBeNull();
      const opened = samples.filter((entry) => entry.at >= clickedAt && entry.open);
      expect(opened.length).toBeGreaterThan(0);
      for (const entry of opened) {
        const at = `${Math.round(entry.at - clickedAt)} ms`;
        expect(entry.loadingShown, `no spinner at ${at}`).toBe(false);
        expect(entry.imageShown && entry.decoded, `a decoded picture shows at ${at} (${entry.src})`).toBe(true);
      }
      expect(new Set(visited).size, `every cover is visited once: ${visited.join(' | ')}`).toBe(visited.length);
      expect(visited.length, 'three artbox covers and four albums no artbox shows').toBeGreaterThanOrEqual(7);
      await trackModalActions.expectCoverLightboxArrows({ previous: true, next: false });
      await trackModalActions.closeCoverLightbox();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const SPLIT_CHOOSER_TARGET = Object.freeze({
  artist: 'Watcher Split Chooser Artist',
  album: 'Watcher Split Chooser Album',
  splitAlbum: 'Watcher Split Chooser Part Two',
  year: 2009,
});

test('FTC-COVERS-046 a split notification asks during the running search and keeps the chosen release', {
  tag: '@area:cover-providers',
}, async ({
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const lookup = coverLookupActions.coverLookup;
  const identity = {
    artist: SPLIT_CHOOSER_TARGET.artist, album: SPLIT_CHOOSER_TARGET.album, year: String(SPLIT_CHOOSER_TARGET.year),
  };
  let fixture;
  let originalFailure;
  let taskStarted = false;
  // The notification is named after its album until a release is chosen; the chosen release owns it from then on
  // (owner "Approve changes", 2026-12-12, after 5ba88bf65).
  let notificationAlbum = SPLIT_CHOOSER_TARGET.album;
  try {
    await stepLogger.step('Start a cover search for a watched album and hold its later provider', async () => {
      await coverLookupActions.setProviderFixtureMode('watcher-split-chooser');
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        ...SPLIT_CHOOSER_TARGET,
        trackTitles: ['Split Chooser One', 'Split Chooser Two', 'Split Chooser Three', 'Split Chooser Four'],
        removeEmbeddedArtwork: true,
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await expect(async () => {
        await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(SPLIT_CHOOSER_TARGET.album)}`);
        await galleryActions.waitForGalleryReady();
        await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(identity, 60000);
      }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });
      await trackModalActions.waitForLoadedSummary();
      await trackModalActions.openCoverLookup();
      await coverLookupActions.waitForModalResultsReady();
      await coverLookupActions.holdLaterProviderFixture();
      await coverLookupActions.startSearch();
      taskStarted = true;
      await coverLookupActions.waitForRemoteCandidateCountAtLeast(1, { timeout: 120_000 });
      await coverLookupActions.closeModal();
      await trackModalActions.closeIfOpen();
    });

    await stepLogger.step('Split the album on disk while the search is still running', async () => {
      const status = await libraryFilesystemWatcherActions.readStatus();
      await fixture.retagTrackAlbum(2, SPLIT_CHOOSER_TARGET.splitAlbum);
      await fixture.retagTrackAlbum(3, SPLIT_CHOOSER_TARGET.splitAlbum);
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      const evidence = await coverLookupActions.readProviderFixtureEvidence();
      expect(evidence.later_provider_completed, 'the search is still running').toBe(0);
    });

    // UI-5 point 1 (owner, 11-08 evening): the chooser must show while the search runs, not when it ends.
    await stepLogger.step('UI-5: the notification opens the split chooser while the search is still running', async () => {
      await coverLookupActions.openDrawer();
      // Owner (11-09): Cover Look Up must not show for a moment before the chooser.
      await lookup.startLookupBeforeChooserObservation();
      let frames;
      try {
        await coverLookupActions.openTask(SPLIT_CHOOSER_TARGET.album);
        await expect(lookup.splitReleaseChooser).toBeVisible({ timeout: 10_000 });
        await expect(lookup.splitReleaseChoices).toHaveCount(2);
        frames = await lookup.finishLookupBeforeChooserObservation();
      } finally {
        await lookup.stopLookupBeforeChooserObservation();
      }
      expect(frames.filter((frame) => frame.lookup), JSON.stringify(frames.slice(-20))).toEqual([]);
      const evidence = await coverLookupActions.readProviderFixtureEvidence();
      expect(evidence.later_provider_completed, 'the chooser came before the search finished').toBe(0);
    });

    // UI-5 point 2: once a release is chosen, that's it; Cover Look Up never switches back to the chooser.
    await stepLogger.step('UI-5: the chosen release stays open through search updates, completion and a reopen', async () => {
      await lookup.splitReleaseChoiceByTitle(SPLIT_CHOOSER_TARGET.splitAlbum).click();
      await lookup.splitReleaseOpenButton.click();
      notificationAlbum = SPLIT_CHOOSER_TARGET.splitAlbum;
      await expect(lookup.modal).toBeVisible();
      await expect(lookup.modalSubtitle).toContainText(SPLIT_CHOOSER_TARGET.splitAlbum);
      // Every rendered frame of the window shows Cover Look Up on the chosen release and never the chooser.
      const stays = async (milliseconds) => {
        const frames = await lookup.recordSplitReleaseFrames(milliseconds);
        expect(frames.length).toBeGreaterThan(0);
        expect(frames.filter((frame) => frame.chooserCount !== 0 || !frame.lookupVisible
          || !frame.subtitle.includes(SPLIT_CHOOSER_TARGET.splitAlbum)), JSON.stringify(frames.slice(-20))).toEqual([]);
        await expect(lookup.splitReleaseChooser).toHaveCount(0);
        await expect(lookup.modal).toBeVisible();
        await expect(lookup.modalSubtitle).toContainText(SPLIT_CHOOSER_TARGET.splitAlbum);
      };
      await stays(6000);
      await coverLookupActions.releaseLaterProviderFixture();
      await expect.poll(async () => (await coverLookupActions.readProviderFixtureEvidence()).later_provider_completed,
        { timeout: 60_000 }).toBeGreaterThan(0);
      await stays(6000);
      await coverLookupActions.closeModal();
      await coverLookupActions.openDrawer();
      // The chosen release owns the notification now: it is reopened by that release's title.
      await coverLookupActions.openTask(SPLIT_CHOOSER_TARGET.splitAlbum);
      await expect(lookup.modal).toBeVisible();
      await expect(lookup.modalSubtitle).toContainText(SPLIT_CHOOSER_TARGET.splitAlbum);
      await expect(lookup.splitReleaseChooser).toHaveCount(0);
      await coverLookupActions.closeModal();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    try {
      await coverLookupActions.releaseLaterProviderFixture();
      if (taskStarted) {
        await coverLookupActions.openDrawer();
        await coverLookupActions.clearTask(notificationAlbum);
        await coverLookupActions.closeDrawer();
      }
    } catch (cleanupError) {
      originalFailure = originalFailure || cleanupError;
    }
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

// Version exceptions outlive the media folders, so each run owns uniquely named albums.
const VERSION_RULE_RUN = Date.now().toString(36);
const VERSION_RULE_TARGET = Object.freeze({
  artist: `Watcher Version Rule Artist ${VERSION_RULE_RUN}`,
  album: `Watcher Version Rule Album With A Very Long Twentieth Anniversary Edition Remix Title ${VERSION_RULE_RUN}`,
  year: 2001,
  remasterFolder: 'Watcher Version Rule Remaster',
  remasterYear: 2011,
});

test('FTC-ALBUM-DETAILS-030 marking a separated release as a version again removes its version exception', {
  tag: '@area:album-details',
}, async ({
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  utilityRulesActions,
  utilityTabBarActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const rules = utilityRulesActions.utilityRulesTab;
  const menu = galleryActions.galleryPage.albumCard.contextMenu;
  const exceptionRow = rules.versionExceptionRow(VERSION_RULE_TARGET.album);
  const openVersionExceptions = async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('rules');
    await utilityRulesActions.waitForReady();
    await rules.listItems.filter({ hasText: 'Version exceptions' }).first().click();
    await rules.ruleTitle.filter({ hasText: 'Version exceptions' }).waitFor({ state: 'visible', timeout: 60000 });
  };
  const showAlbum = async () => {
    await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(VERSION_RULE_TARGET.artist)}`);
    await galleryActions.waitForGalleryReady();
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add two same-name releases that share their tracks, so they group as versions', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        artist: VERSION_RULE_TARGET.artist,
        album: VERSION_RULE_TARGET.album,
        year: VERSION_RULE_TARGET.year,
        trackTitles: ['Version Rule One', 'Version Rule Two'],
        removeEmbeddedArtwork: true,
        context,
        managedAppLifecycle,
      });
      await fixture.createSiblingAlbum({
        album: VERSION_RULE_TARGET.album,
        folderName: VERSION_RULE_TARGET.remasterFolder,
        year: VERSION_RULE_TARGET.remasterYear,
        trackTitles: ['Version Rule One', 'Version Rule Two'],
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await expect(async () => {
        await showAlbum();
        // Both releases show as cards; the card's menu offers Separate release once they group as versions.
        await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(VERSION_RULE_TARGET.album)).toHaveCount(2);
        await galleryActions.openAlbumContextMenu(VERSION_RULE_TARGET.album);
        await expect(menu).toContainText('Separate release', { timeout: 1000 });
      }).toPass({ timeout: 60000, intervals: [500, 1000, 2000] });
    });

    await stepLogger.step('Separate release creates a version exception listed in Rules, truncated in its column', async () => {
      await galleryActions.openAlbumContextMenu(VERSION_RULE_TARGET.album);
      await menu.getByRole('button', { name: /^Separate release/ }).first().click();
      await expect(page.getByText('Release separated. The rule is listed in Settings › Rules.')).toBeVisible();
      await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(VERSION_RULE_TARGET.album)).toHaveCount(2);
      await openVersionExceptions();
      await expect(exceptionRow).toHaveCount(1);
      // Owner (11-09): a long name is cut with an ellipsis inside its column instead of running under the Rule text.
      const title = rules.versionExceptionAlbumTitle(exceptionRow);
      const ruleCell = exceptionRow.getByText('Excluded from album version tabs', { exact: true });
      const [titleBox, ruleBox] = await Promise.all([title.boundingBox(), ruleCell.boundingBox()]);
      expect(titleBox.x + titleBox.width).toBeLessThanOrEqual(ruleBox.x);
      // parity-check: allow-read-only-measurement-evaluate -- the long title is clipped with an ellipsis
      expect(await title.evaluate((node) => node.scrollWidth > node.clientWidth
        && getComputedStyle(node).textOverflow === 'ellipsis')).toBe(true);
      await expect(title).toHaveAttribute('title', VERSION_RULE_TARGET.album);
      await settingsModalAppBarActions.closeSettings();
    });

    // Owner (11-09): "I already returned them to be a version, so this rule should have been reverted and removed."
    await stepLogger.step('Mark as a version again removes the exception from Rules', async () => {
      await showAlbum();
      await galleryActions.openAlbumContextMenu(VERSION_RULE_TARGET.album);
      await menu.getByRole('button', { name: 'Mark as a version', exact: true }).click();
      const albumCard = galleryActions.galleryPage.albumCard;
      const dialog = albumCard.versionPickerDialog;
      await expect(dialog).toBeVisible();
      const other = albumCard.versionPickerTargets.first();
      await expect(other).toBeVisible();
      await other.click();
      await albumCard.versionPickerSave.click();
      await expect(dialog).toBeHidden();
      await expect(page.getByText('Album marked as a version.')).toBeVisible();
      await openVersionExceptions();
      await expect(exceptionRow).toHaveCount(0);
      await settingsModalAppBarActions.closeSettings();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const PUNCTUATION_BAND_TARGET = Object.freeze({
  artist: 'Fire',
  trackArtist: 'Fire & Ash',
  album: 'Watcher Punctuation Identity',
  year: 2007,
});
const DISC_SUBTITLE_TARGET = Object.freeze({
  artist: 'Watcher Disc Name Artist',
  album: 'Watcher Pirate Copies',
  year: 2016,
  trackTitles: ['Moscow Opener', 'Moscow Closer', 'Festival Opener', 'Festival Closer'],
  discNumbers: [1, 1, 2, 2],
  discSubtitles: ['Moscow Club 2014', 'Moscow Club 2014', 'V-ROX Festival 2015', 'V-ROX Festival 2015'],
});
const POSSESSIVE_PROJECT_TARGET = Object.freeze({
  artist: "Luca Turilli's Rhapsody",
  baseArtist: 'Rhapsody',
  album: 'Watcher Possessive Project Identity',
  year: 2008,
});
const ARTIST_COLLATION_TARGETS = Object.freeze([
  Object.freeze({ artist: '!Air', album: 'Watcher Collation Air', year: 2009 }),
  Object.freeze({ artist: "I'm with Her", album: 'Watcher Collation Apostrophe', year: 2010 }),
  Object.freeze({ artist: 'IZZ', album: 'Watcher Collation IZZ', year: 2011 }),
  Object.freeze({ artist: "'Til Tuesday", album: 'Watcher Collation Til', year: 2012 }),
]);
const JOINT_CREDIT_TARGET = Object.freeze({
  album: 'Watcher Joint Credit Release',
  displayArtist: 'Jordsjø / Breidablik',
  members: Object.freeze(['Jordsjø', 'Breidablik']),
  year: 2013,
});
const GROUPED_FEATURE_TARGET = Object.freeze({
  artist: 'Feature Credit Owner',
  album: 'Watcher Grouped Feature Credit',
  year: 2014,
  trackTitle: 'Grouped Feature Signal',
  trackArtist: 'Feature Credit Owner / Guest One / Guest Two / Guest One',
});
const FEATURED_OWNERSHIP_TARGETS = Object.freeze([
  Object.freeze({
    artist: 'Belle Stars',
    album: 'Rain Man',
    albumArtist: 'Various Artists',
    isCompilation: true,
    trackArtists: ['Belle Stars', 'Watcher Compilation Performer'],
    year: 1988,
  }),
  Object.freeze({
    artist: 'Ben Del Maestro',
    album: 'The Lord Of The Rings: The Return Of The King',
    albumArtist: 'Various Artists',
    isCompilation: true,
    trackArtists: ['Ben Del Maestro', 'Watcher Compilation Performer'],
    year: 2003,
  }),
  Object.freeze({
    artist: 'Beny Moré',
    album: 'Dexter: Music From The Showtime Original Series',
    albumArtist: 'Various Artists',
    isCompilation: true,
    trackArtists: ['Beny Moré', 'Watcher Compilation Performer'],
    year: 2007,
  }),
  Object.freeze({
    artist: 'Bella Ramsey',
    album: 'Hilda: Season 2 (Original Series Soundtrack)',
    albumArtist: 'Ryan Carlson',
    trackArtists: ['Bella Ramsey', 'RYAN CARLSON.'],
    year: 2020,
  }),
]);

const FEATURED_SECTION_ARTIST = 'Watcher Spirit Composer';
const FEATURED_SECTION_TARGETS = Object.freeze([
  { album: 'Watcher Spirit', folderName: 'Spirit Songs', year: 2002,
    albumArtist: `Watcher Spirit Vocalist / ${FEATURED_SECTION_ARTIST}`,
    trackArtists: ['Watcher Spirit Vocalist', FEATURED_SECTION_ARTIST] },
  { album: 'Watcher Spirit', folderName: 'Spirit Score', year: 2002,
    albumArtist: FEATURED_SECTION_ARTIST,
    trackArtists: [FEATURED_SECTION_ARTIST, FEATURED_SECTION_ARTIST] },
  { album: 'Watcher Later Guest Release', folderName: 'Later Guest', year: 2020,
    albumArtist: 'Watcher Owner A & Watcher Owner B',
    trackArtists: [FEATURED_SECTION_ARTIST, 'Watcher Owner A & Watcher Owner B'] },
  { album: 'Watcher Earlier Guest Release', folderName: 'Earlier Guest', year: 1989,
    albumArtist: 'Various Artists',
    trackArtists: [FEATURED_SECTION_ARTIST, 'Watcher Guest Performer', 'Watcher Compilation Performer'] },
]);

async function viewResponseHasAlbumTrackCount(response, albumName, expectedCount) {
  if (!response.ok() || new URL(response.url()).pathname !== '/view-data') return false;
  const payload = await response.json();
  const pending = payload && typeof payload === 'object' ? [payload] : [];
  let album = null;
  while (pending.length && !album) {
    const value = pending.pop();
    if (value?.name === albumName && ('track_count_preview' in value || 'track_count' in value)) {
      album = value;
      break;
    }
    Object.values(value || {}).forEach((child) => {
      if (child && typeof child === 'object') pending.push(child);
    });
  }
  if (!album) return false;
  const count = Number(album.track_count_preview ?? album.track_count ?? album.tracks?.length ?? -1);
  return count === expectedCount;
}

async function expectFeaturedAlbumOccurrence({
  page,
  galleryActions,
  navigationPanelActions,
  artist,
  album,
}) {
  await expect.poll(
    () => navigationPanelActions.readSidebarArtistLabelCount(artist),
    { timeout: 60000, intervals: [250, 500, 1000] },
  ).toBe(1);
  await navigationPanelActions.selectSidebarArtistByName(artist);
  await navigationPanelActions.waitForSidebarSelection(artist);
  await galleryActions.waitForArtistHeadings([artist]);
  await galleryActions.waitForAlbumVisible(album, 60000);

  const subsectionTitle = await galleryActions.readAlbumSubsectionTitle(artist, album);
  expect(subsectionTitle).toBe('Featured On');
}

async function expectOwnedAlbumOccurrence({
  artist,
  album,
  equivalentArtist,
  galleryActions,
  navigationPanelActions,
  page,
}) {
  await expect.poll(
    () => navigationPanelActions.readSidebarArtistLabelCount(artist),
    { timeout: 60000, intervals: [250, 500, 1000] },
  ).toBe(1);
  await expect.poll(
    () => navigationPanelActions.readSidebarArtistLabelCount(equivalentArtist),
    { timeout: 60000, intervals: [250, 500, 1000] },
  ).toBe(0);
  await navigationPanelActions.selectSidebarArtistByName(artist);
  await navigationPanelActions.waitForSidebarSelection(artist);
  await galleryActions.waitForArtistHeadings([artist]);
  await galleryActions.waitForAlbumVisible(album, 60000);

  expect((await galleryActions.readAlbumNamesByHeading(artist))
    .filter((albumName) => albumName === album)).toHaveLength(1);
  const subsectionTitle = await galleryActions.readAlbumSubsectionTitle(artist, album);
  expect(subsectionTitle).toBeNull();
}

test('FTC-LIBROOTS-016 / 017 / 018 reconciles filesystem changes and confirms missing-album removal', { tag: '@area:album-details' }, async ({
  appBarActions,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  context,
  managedAppLifecycle,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  testArtifacts,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const latencySamples = [];
  let fixture;
  let laterAlbum;
  let originalFailure;
  try {
    await stepLogger.step('Open the production gallery and record the current inventory revision', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
    });
    let status = await libraryFilesystemWatcherActions.readStatus();
    expect(status.scan_in_progress).toBe(false);

    await stepLogger.step('Copy a three-album burst into the watched root without starting a scan', async () => {
      const startedAt = Date.now();
      fixture = await createWatchedAlbumFixture({ artist: ARTIST, album: TARGET_ALBUM, year: TARGET_YEAR, context, managedAppLifecycle });
      await fixture.createSiblingAlbum({
        album: EARLIER_ALBUM,
        year: 2001,
        trackTitles: ['Earlier Signal'],
      });
      laterAlbum = await fixture.createSiblingAlbum({
        album: LATER_ALBUM,
        year: 2009,
        trackTitles: ['Later Signal'],
      });
      status = await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      latencySamples.push({ mutation: 'create-burst', visibleRevisionMs: Date.now() - startedAt });
      expect(status.scan_in_progress).toBe(false);
    });

    await stepLogger.step('Verify Postgres and the year-sorted gallery publish all created albums', async () => {
      await expect.poll(async () => {
        const identity = await queryPersistedAlbumIdentity({ artist: ARTIST, album: TARGET_ALBUM, year: TARGET_YEAR });
        return identity.track_counts;
      }, { timeout: 60000, intervals: [250, 500, 1000] }).toEqual([2]);
      await searchToolbarActions.search(ARTIST, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(ARTIST);
      for (const album of [EARLIER_ALBUM, TARGET_ALBUM, LATER_ALBUM]) {
        await galleryActions.waitForAlbumVisible(album, { timeout: 60000 });
      }
      const titles = (await galleryActions.galleryPage.albumCard.visibleTitles.allTextContents())
        .map((value) => value.trim())
        .filter((value) => [EARLIER_ALBUM, TARGET_ALBUM, LATER_ALBUM].includes(value));
      expect(titles).toEqual([EARLIER_ALBUM, TARGET_ALBUM, LATER_ALBUM]);
    });

    await stepLogger.step('Retag one file externally and load the changed title through Album Details', async () => {
      const startedAt = Date.now();
      const previousRevision = (await libraryFilesystemWatcherActions.readStatus()).inventory_mutation_revision;
      await fixture.renameTrack(1, 'Watcher Retagged Signal');
      status = await libraryFilesystemWatcherActions.waitForRevisionAfter(previousRevision);
      await expect.poll(async () => {
        const tracks = await queryPersistedAlbumTrackMetadata({ artist: ARTIST, album: TARGET_ALBUM });
        return tracks.map((track) => track.title);
      }, { timeout: 60000, intervals: [250, 500, 1000] }).toContain('Watcher Retagged Signal');
      latencySamples.push({ mutation: 'retag', visibleRevisionMs: Date.now() - startedAt });
      await galleryActions.clickAlbumDetailsByAlbumName(TARGET_ALBUM);
      await trackModalActions.waitForReady();
      await expect(trackModalActions.trackModal.trackRowByTitle('Watcher Retagged Signal'))
        .toHaveCount(1, { timeout: 15000 });
      await expect(trackModalActions.trackModal.trackRows).toHaveCount(2);
      await trackModalActions.close();
    });

    await stepLogger.step('Delete one track and reconcile only that file', async () => {
      const startedAt = Date.now();
      await galleryActions.clickAlbumDetailsByAlbumName(TARGET_ALBUM);
      await expect(trackModalActions.trackModal.trackRows).toHaveCount(2);
      const previousRevision = (await libraryFilesystemWatcherActions.readStatus()).inventory_mutation_revision;
      const refreshedView = page.waitForResponse(
        (response) => viewResponseHasAlbumTrackCount(response, TARGET_ALBUM, 1),
        { timeout: 60000 },
      );
      fixture.deleteTrack(0);
      status = await libraryFilesystemWatcherActions.waitForRevisionAfter(previousRevision);
      await refreshedView;
      await expect(galleryActions.galleryPage.albumCard.trackCountByAlbumName(TARGET_ALBUM))
        .toHaveText('1 track', { timeout: 15000 });
      await expect.poll(async () => {
        const tracks = await queryPersistedAlbumTrackMetadata({ artist: ARTIST, album: TARGET_ALBUM });
        return tracks.filter((track) => track.scan_cache_stale !== true).length;
      }, {
        timeout: 60000,
        intervals: [250, 500, 1000],
        message: 'Expected targeted reconciliation to stale the deleted PostgreSQL track file',
      }).toBe(1);
      latencySamples.push({ mutation: 'delete-track', visibleRevisionMs: Date.now() - startedAt });
      const galleryResponse = page.waitForResponse((response) => (
        response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/cover-lookup/gallery'
      ));
      await trackModalActions.openCoverLookup();
      const response = await galleryResponse;
      expect(response.status()).toBe(200);
      await coverLookupActions.waitForModalResultsReady();
      expect(await coverLookupActions.readModalSubtitle()).toContain(TARGET_ALBUM);
      await coverLookupActions.closeModal();
      await trackModalActions.close();
      await galleryActions.clickAlbumDetailsByAlbumName(TARGET_ALBUM);
      await expect(trackModalActions.trackModal.trackRows).toHaveCount(1, { timeout: 15000 });
      await trackModalActions.close();
    });

    await stepLogger.step('Delete the album and keep its missing card in the same year-sorted position', async () => {
      const startedAt = Date.now();
      const previousRevision = (await libraryFilesystemWatcherActions.readStatus()).inventory_mutation_revision;
      fixture.deleteAlbum();
      status = await libraryFilesystemWatcherActions.waitForRevisionAfter(previousRevision);
      await expect(galleryActions.galleryPage.albumCard.artboxByAlbumName(TARGET_ALBUM))
        .toHaveAttribute('data-album-artbox-state', 'missing', { timeout: 60000 });
      latencySamples.push({ mutation: 'delete-album', visibleUiMs: Date.now() - startedAt });
      const titles = (await galleryActions.galleryPage.albumCard.visibleTitles.allTextContents())
        .map((value) => value.trim())
        .filter((value) => [EARLIER_ALBUM, TARGET_ALBUM, LATER_ALBUM].includes(value));
      expect(titles).toEqual([EARLIER_ALBUM, TARGET_ALBUM, LATER_ALBUM]);

      const artbox = galleryActions.galleryPage.albumCard.artboxByAlbumName(TARGET_ALBUM);
      const bounds = await artbox.boundingBox();
      expect(bounds).not.toBeNull();
      expect(Math.abs(bounds.width - bounds.height)).toBeLessThanOrEqual(1);
      const alert = galleryActions.galleryPage.albumCard.missingAlertByAlbumName(TARGET_ALBUM);
      const compactBounds = await alert.root.boundingBox();
      expect(compactBounds).not.toBeNull();
      expect(compactBounds.width).toBeLessThanOrEqual(32);
      await alert.root.hover();
      await expect.poll(async () => (await alert.root.boundingBox())?.width ?? 0).toBeGreaterThan(100);
      await expect(alert.text).toHaveText('Album not found');
    });

    await stepLogger.step('Show the full missing alert, disable unsafe actions, and render no track table', async () => {
      await galleryActions.clickAlbumDetailsByAlbumName(TARGET_ALBUM);
      await expect(trackModalActions.trackModal.missingAlert).toBeVisible({ timeout: 60000 });
      await expect(trackModalActions.trackModal.missingAlert).toContainText('Album details unavailable');
      await expect(trackModalActions.trackModal.albumTrackTable.root).toHaveCount(0);
      await expect(trackModalActions.trackModal.missingEditButton).toBeDisabled();
      await expect(trackModalActions.trackModal.missingFolderButton).toBeDisabled();
    });

    await stepLogger.step('Confirm owner removal and remove the card immediately and durably', async () => {
      const earlierCard = galleryActions.galleryPage.albumCard.cardByAlbumName(EARLIER_ALBUM);
      const targetCard = galleryActions.galleryPage.albumCard.cardByAlbumName(TARGET_ALBUM);
      const laterCard = galleryActions.galleryPage.albumCard.cardByAlbumName(LATER_ALBUM);
      const [earlierBoundsBefore, targetBoundsBefore] = await Promise.all([
        earlierCard.boundingBox(),
        targetCard.boundingBox(),
      ]);
      expect(earlierBoundsBefore).not.toBeNull();
      expect(targetBoundsBefore).not.toBeNull();
      const galleryScrollTopBefore = await galleryActions.galleryPage.readScrollTop();
      const urlBefore = page.url();
      const mainFrameNavigations = [];
      const recordMainFrameNavigation = (frame) => {
        if (frame === page.mainFrame()) mainFrameNavigations.push(frame.url());
      };
      page.on('framenavigated', recordMainFrameNavigation);

      await trackModalActions.trackModal.removeMissingAlbumButton.click();
      await expect(trackModalActions.trackModal.appConfirmDialog.overlay).toBeVisible();
      const removalResponsePromise = page.waitForResponse((response) => {
        const path = new URL(response.url()).pathname;
        return response.request().method() === 'POST'
          && path.startsWith('/api/library/albums/')
          && path.endsWith('/confirm-removal');
      });
      await trackModalActions.trackModal.appConfirmDialog.acceptButton.click();
      const removalResponse = await removalResponsePromise;
      expect(removalResponse.status()).toBe(200);
      await expect(trackModalActions.trackModal.appConfirmDialog.overlay).toBeHidden();
      await expect(trackModalActions.trackModal.dialog).toBeHidden({ timeout: 60000 });
      await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(TARGET_ALBUM)).toHaveCount(0);
      await expect(appBarActions.appBar.errorToasts).toHaveCount(0);

      const remainingTitles = (await galleryActions.galleryPage.albumCard.visibleTitles.allTextContents())
        .map((value) => value.trim())
        .filter((value) => [EARLIER_ALBUM, TARGET_ALBUM, LATER_ALBUM].includes(value));
      expect(remainingTitles).toEqual([EARLIER_ALBUM, LATER_ALBUM]);
      const [earlierBoundsAfter, laterBoundsAfter] = await Promise.all([
        earlierCard.boundingBox(),
        laterCard.boundingBox(),
      ]);
      expect(earlierBoundsAfter).not.toBeNull();
      expect(laterBoundsAfter).not.toBeNull();
      expect(Math.abs(earlierBoundsAfter.x - earlierBoundsBefore.x)).toBeLessThanOrEqual(1);
      expect(Math.abs(earlierBoundsAfter.y - earlierBoundsBefore.y)).toBeLessThanOrEqual(1);
      expect(Math.abs(laterBoundsAfter.x - targetBoundsBefore.x)).toBeLessThanOrEqual(1);
      expect(Math.abs(laterBoundsAfter.y - targetBoundsBefore.y)).toBeLessThanOrEqual(1);
      await expect.poll(() => galleryActions.galleryPage.readScrollTop()).toBe(galleryScrollTopBefore);
      expect(page.url()).toBe(urlBefore);
      expect(mainFrameNavigations).toEqual([]);
      page.off('framenavigated', recordMainFrameNavigation);
      await expect.poll(async () => {
        const identity = await queryPersistedAlbumIdentity({ artist: ARTIST, album: TARGET_ALBUM, year: TARGET_YEAR });
        return identity.album_ids.length;
      }, { timeout: 60000, intervals: [250, 500, 1000] }).toBe(0);
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(TARGET_ALBUM)).toHaveCount(0);
    });

    // Owner rule (2026-11-08, corrected 2026-11-18): only New Arrivals removes an untouched deleted album
    // by itself. These albums are in the Main Library, so after a confirmed removal the next deletion
    // still reconciles live and leaves an "Album not found" card for the owner to confirm.
    await stepLogger.step('Delete an untouched Main Library album after a removal and show its missing card live', async () => {
      await searchToolbarActions.search(ARTIST, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(ARTIST);
      await galleryActions.waitForAlbumVisible(LATER_ALBUM, { timeout: 60000 });
      const previousRevision = (await libraryFilesystemWatcherActions.readStatus()).inventory_mutation_revision;
      fs.rmSync(laterAlbum.albumDirectory, { recursive: true });
      status = await libraryFilesystemWatcherActions.waitForRevisionAfter(previousRevision);
      await expect(galleryActions.galleryPage.albumCard.artboxByAlbumName(LATER_ALBUM))
        .toHaveAttribute('data-album-artbox-state', 'missing', { timeout: 60000 });
      const alert = galleryActions.galleryPage.albumCard.missingAlertByAlbumName(LATER_ALBUM);
      await alert.root.hover();
      await expect(alert.text).toHaveText('Album not found');
      await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(EARLIER_ALBUM)).toHaveCount(1);
      await expect(appBarActions.appBar.errorToasts).toHaveCount(0);
      const identity = await queryPersistedAlbumIdentity({ artist: ARTIST, album: LATER_ALBUM, year: 2009 });
      expect(identity.album_ids).toHaveLength(1);
    });

    // The removed album is gone from Problematic Files too; the album deleted since is listed there as
    // "Album not found", so the search itself is proven to find the artist's missing albums.
    await stepLogger.step('List only the unconfirmed missing album in Problematic Files', async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady();
      await utilityProblematicFilesActions.search(ARTIST);
      await utilityProblematicFilesActions.waitForSearchResults(ARTIST);
      const listedAlbums = async () => (await utilityProblematicFilesActions.readCompleteListItems())
        .map((item) => [TARGET_ALBUM, LATER_ALBUM].find((album) => item.title.includes(album)) || null);
      await expect.poll(async () => (await listedAlbums()).filter(Boolean),
        { timeout: 60000, intervals: [500, 1000, 2000] }).toEqual([LATER_ALBUM]);
      await utilityProblematicFilesActions.selectListItemByIndex((await listedAlbums()).indexOf(LATER_ALBUM));
      expect((await utilityProblematicFilesActions.readSelectedDetailSummary()).problemReasons).toContain('Album not found');
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    testArtifacts.queueJsonAttachment('watcher-latency-samples.json', latencySamples);
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-SEARCH-NAV-029 watcher preserves punctuation-only band identity', {
  tag: '@area:gallery-search',
}, async ({
  appBarActions,
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);

  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add album whose track artist is one punctuation-bearing band', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);

      fixture = await createWatchedAlbumFixture({
        artist: PUNCTUATION_BAND_TARGET.artist,
        trackArtist: PUNCTUATION_BAND_TARGET.trackArtist,
        albumArtist: PUNCTUATION_BAND_TARGET.artist,
        album: PUNCTUATION_BAND_TARGET.album,
        year: PUNCTUATION_BAND_TARGET.year,
        fixtureDirectory: 'watcher-punctuation-identity',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(
        status.inventory_mutation_revision,
      );
    });

    await stepLogger.step('Expose one intact band identity and no punctuation fragment', async () => {
      // The library tree takes a new artist on its next full load, as a reload gives.
      await expect.poll(async () => {
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady();
        return navigationPanelActions.readSidebarArtistLabelCount(
          PUNCTUATION_BAND_TARGET.trackArtist,
        );
      }, { timeout: 60000, intervals: [1000, 2000] }).toBe(1);
      expect(await navigationPanelActions.readSidebarArtistLabelCount('Ash')).toBe(0);

      await searchToolbarActions.search(PUNCTUATION_BAND_TARGET.trackArtist, {
        submitWithEnter: true,
      });
      await searchToolbarActions.waitForQuery(PUNCTUATION_BAND_TARGET.trackArtist);
      await galleryActions.waitForAlbumVisible(PUNCTUATION_BAND_TARGET.album, 60000);
    });

    await stepLogger.step('Keep the identity stable after application restart', async () => {
      await managedAppLifecycle.restart();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await expect.poll(
        () => navigationPanelActions.readSidebarArtistLabelCount(
          PUNCTUATION_BAND_TARGET.trackArtist,
        ),
        { timeout: 60000, intervals: [250, 500, 1000] },
      ).toBe(1);
      expect(await navigationPanelActions.readSidebarArtistLabelCount('Ash')).toBe(0);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-SEARCH-NAV-037 a CD name search finds its album and highlights that disc', {
  tag: '@area:gallery-search',
}, async ({
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const { artist, album, year, trackTitles, discNumbers, discSubtitles } = DISC_SUBTITLE_TARGET;
  const [firstDiscName, secondDiscName] = [discSubtitles[0], discSubtitles.at(-1)];
  const rows = trackModalActions.trackModal.albumTrackTable.rows;

  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add a two-CD album whose second CD has its own name', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);
      fixture = await createWatchedAlbumFixture({
        artist, album, year, trackTitles, discNumbers, discSubtitles,
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
    });

    await stepLogger.step('An unrelated CD name does not find the album', async () => {
      await searchToolbarActions.search('Tallinn Festival 2016', { submitWithEnter: true });
      await searchToolbarActions.waitForQuery('Tallinn Festival 2016');
      await galleryActions.expectAlbumAbsentFromSettledGallery({ artist, album, query: 'Tallinn Festival 2016' });
    });

    await stepLogger.step('Search the second CD name and open the album it finds', async () => {
      await searchToolbarActions.search(secondDiscName, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(secondDiscName);
      await galleryActions.waitForAlbumVisible(album, { timeout: 60000 });
      await galleryActions.clickAlbumDetailsByAlbumName(album);
      await trackModalActions.waitForReady();
    });

    await stepLogger.step('Album Details names both CDs and highlights only the second CD tracks', async () => {
      await expect(trackModalActions.trackModal.albumTrackTable.discHeadings).toHaveText([
        `CD 1 • ${firstDiscName}`,
        `CD 2 • ${secondDiscName}`,
      ]);
      await expect(rows).toHaveCount(trackTitles.length);
      for (const [index, title] of trackTitles.entries()) {
        await expect(trackModalActions.trackModal.trackTitleAt(index)).toContainText(title);
        const row = expect(rows.nth(index));
        await (discNumbers[index] === 2 ? row : row.not).toHaveAttribute('data-track-search-match', 'true');
      }
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

// Owner (2026-11-24): with the second CD far below the first, Album Details opens on the CD the search matched.
test('FTC-SEARCH-NAV-038 a CD name search opens Album Details scrolled to that CD', {
  tag: '@area:gallery-search',
}, async ({
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  const album = 'Watcher Long First CD';
  const firstDiscName = 'Moscow Club 2014';
  const secondDiscName = 'V-ROX Festival 2015';
  const firstDiscTitles = Array.from({ length: 30 }, (_, index) => `Moscow Song ${index + 1}`);
  const secondDiscTitles = ['Festival Opener', 'Festival Second', 'Festival Closer'];
  const trackTitles = [...firstDiscTitles, ...secondDiscTitles];
  const discNumbers = trackTitles.map((_, index) => (index < firstDiscTitles.length ? 1 : 2));
  const discSubtitles = discNumbers.map(disc => (disc === 1 ? firstDiscName : secondDiscName));
  const { trackModal } = trackModalActions;

  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add a two-CD album whose second CD starts below a 30-track first CD', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);
      fixture = await createWatchedAlbumFixture({
        artist: 'Watcher Long Disc Artist', album, year: 2016, trackTitles, discNumbers, discSubtitles,
        context, managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
    });

    await stepLogger.step('Search the second CD name and open the album it finds', async () => {
      await searchToolbarActions.search(secondDiscName, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(secondDiscName);
      await galleryActions.waitForAlbumVisible(album, { timeout: 60000 });
      await galleryActions.clickAlbumDetailsByAlbumName(album);
      await trackModalActions.waitForReady();
      await expect(trackModal.trackRows).toHaveCount(trackTitles.length);
    });

    await stepLogger.step('Album Details shows the matched CD heading and its first matches, unobscured', async () => {
      await expect(trackModal.header).toContainText(album);
      await expect(trackModal.searchMatchDisc).toHaveCount(1);
      // Settled: two reads 500 ms apart agree.
      let placement;
      await expect.poll(async () => {
        const first = await trackModal.readSearchMatchDiscPlacement();
        await page.waitForTimeout(500);
        placement = await trackModal.readSearchMatchDiscPlacement();
        return placement.scrollTop === first.scrollTop && placement.headingTop === first.headingTop;
      }, { timeout: 10000 }).toBe(true);
      expect(placement.headingText).toBe(`CD 2 • ${secondDiscName}`);
      expect(placement.scrollTop).toBeGreaterThan(0);
      expect(placement.headingTop).toBeGreaterThanOrEqual(placement.viewTop);
      // The heading reaches the top of the track area unless the list ends first: a short last CD leaves the
      // list scrolled to its end, with the heading and every match of that CD in view.
      expect(Math.min(placement.headingTop - placement.viewTop, placement.maxScrollTop - placement.scrollTop))
        .toBeLessThanOrEqual(1);
      expect(placement.headingUncovered).toBe(true);
      expect(placement.rows.map(row => row.title)).toEqual(secondDiscTitles.slice(0, 2));
      for (const row of placement.rows) {
        expect(row.top).toBeGreaterThan(placement.headingTop);
        expect(row.bottom).toBeLessThanOrEqual(placement.viewBottom);
        expect(row.uncovered).toBe(true);
      }
      await expect(trackModal.discHeaders.nth(1)).toBeInViewport({ ratio: 1 });
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

// Owner (2026-11-24): Re-scan answers in the Album Details alert and the answer stays there, for an album
// still deleted, one whose drive cannot be reached, and one found again.
test('FTC-LIBROOTS-021 Re-scan answers in the Album Details alert for each outcome', {
  tag: '@area:album-details',
}, async ({
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform !== 'win32', 'The unreachable drive is a dangling Windows junction.');
  test.setTimeout(300000);
  const artist = 'Watcher Rescan Artist';
  const album = 'Watcher Rescan Album';
  const notFound = 'Album must have been deleted or moved out of the library. '
    + 'Add it back to one of the library paths to see it in the app';
  const unreachable = 'Still missing: its drive or network share cannot be reached.';
  const found = 'Album found and restored.';
  const { trackModal } = trackModalActions;
  // The answer outlives the 3.6 s a toast showed it for.
  const expectAnswerStays = async (alertMessage, text) => {
    await expect(alertMessage).toHaveText(text, { timeout: 60000 });
    await expect(trackModal.toastWithText(text)).toHaveCount(0);
    await page.waitForTimeout(4500);
    await expect(alertMessage).toHaveText(text);
  };

  // The folder moves to a stand-in drive outside the library; renaming that drive away unplugs it.
  let fixture;
  let drive;
  let unpluggedDrive;
  let originalFailure;
  try {
    await stepLogger.step('Add an album, then move its folder out of the library', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      let status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        artist, album, year: 2011, context, managedAppLifecycle,
      });
      status = await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      drive = path.join(path.dirname(fixture.mediaRoot), `.watcher-rescan-drive-${process.pid}`);
      unpluggedDrive = `${drive}-unplugged`;
      fs.renameSync(fixture.albumDirectory, drive);
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await searchToolbarActions.search(artist, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(artist);
      await expect(galleryActions.galleryPage.albumCard.artboxByAlbumName(album))
        .toHaveAttribute('data-album-artbox-state', 'missing', { timeout: 60000 });
    });

    await stepLogger.step('Re-scan an album still gone: the alert says it must have been deleted or moved', async () => {
      await galleryActions.clickAlbumDetailsByAlbumName(album);
      await expect(trackModal.missingAlert).toContainText('Album details unavailable', { timeout: 60000 });
      await trackModal.rescanMissingAlbumButton.click();
      await expectAnswerStays(trackModal.missingAlertMessage, notFound);
      await expect(trackModal.missingAlert).toContainText('Album details unavailable');
      await expect(trackModal.rescanMissingAlbumButton).toBeEnabled();
    });

    await stepLogger.step('Re-scan with its drive unreachable: the alert says the drive cannot be reached', async () => {
      // The album folder becomes a junction onto the drive, and the drive is unplugged.
      fs.renameSync(drive, unpluggedDrive);
      fs.symlinkSync(drive, fixture.albumDirectory, 'junction');
      await trackModal.rescanMissingAlbumButton.click();
      await expectAnswerStays(trackModal.missingAlertMessage, unreachable);
      await expect(trackModal.rescanMissingAlbumButton).toBeEnabled();
    });

    await stepLogger.step('Re-scan once the drive is back: the alert says the album was found, and its tracks show', async () => {
      // Plugging the drive back changes nothing the library watcher sees; only the Re-scan finds it.
      fs.renameSync(unpluggedDrive, drive);
      await trackModal.rescanMissingAlbumButton.click();
      await expect(trackModal.rescanFoundAlert).toBeVisible({ timeout: 60000 });
      await expectAnswerStays(trackModal.rescanFoundMessage, found);
      await expect(trackModal.missingAlert).toHaveCount(0);
      await expect(trackModal.trackRows).toHaveCount(2);
      await expect(trackModal.header).toContainText(album);
    });

    await stepLogger.step('Closing Album Details clears the answer', async () => {
      await trackModalActions.close();
      await galleryActions.clickAlbumDetailsByAlbumName(album);
      await expect(trackModal.trackRows).toHaveCount(2, { timeout: 15000 });
      await expect(trackModal.rescanFoundAlert).toHaveCount(0);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture && fs.lstatSync(fixture.albumDirectory, { throwIfNoEntry: false })?.isSymbolicLink()) {
      fs.unlinkSync(fixture.albumDirectory);
    }
    for (const folder of [drive, unpluggedDrive]) if (folder && fs.existsSync(folder)) fs.rmSync(folder, { recursive: true });
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-SEARCH-NAV-030 watcher keeps possessive project identity separate from base artist', {
  tag: '@area:gallery-search',
}, async ({
  appBarActions,
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);

  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add one release containing distinct project and base artist credits', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);

      fixture = await createWatchedAlbumFixture({
        artist: POSSESSIVE_PROJECT_TARGET.artist,
        albumArtist: POSSESSIVE_PROJECT_TARGET.artist,
        album: POSSESSIVE_PROJECT_TARGET.album,
        year: POSSESSIVE_PROJECT_TARGET.year,
        trackTitles: ['Project Signal', 'Base Signal', 'Guest Signal'],
        trackArtists: [
          POSSESSIVE_PROJECT_TARGET.artist,
          POSSESSIVE_PROJECT_TARGET.baseArtist,
          'Watcher Guest Artist',
        ],
        fixtureDirectory: 'watcher-possessive-identity',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(
        status.inventory_mutation_revision,
      );
    });

    await stepLogger.step('Expose separate project and base artist identities', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await expect.poll(
        () => navigationPanelActions.readSidebarArtistLabelCount(
          POSSESSIVE_PROJECT_TARGET.artist,
        ),
        { timeout: 60000, intervals: [250, 500, 1000] },
      ).toBe(1);
      expect(await navigationPanelActions.readSidebarArtistLabelCount(
        POSSESSIVE_PROJECT_TARGET.baseArtist,
      )).toBe(1);

      await searchToolbarActions.search(POSSESSIVE_PROJECT_TARGET.artist, {
        submitWithEnter: true,
      });
      await searchToolbarActions.waitForQuery(POSSESSIVE_PROJECT_TARGET.artist);
      await galleryActions.waitForAlbumVisible(POSSESSIVE_PROJECT_TARGET.album, 60000);
    });

    await stepLogger.step('Keep both identities separate after application restart', async () => {
      await managedAppLifecycle.restart();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await expect.poll(
        () => navigationPanelActions.readSidebarArtistLabelCount(
          POSSESSIVE_PROJECT_TARGET.artist,
        ),
        { timeout: 60000, intervals: [250, 500, 1000] },
      ).toBe(1);
      expect(await navigationPanelActions.readSidebarArtistLabelCount(
        POSSESSIVE_PROJECT_TARGET.baseArtist,
      )).toBe(1);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

for (const apostrophe of ["'", '\u2019']) {
test(`FTC-SEARCH-NAV-032 watcher sorts I${apostrophe}m with Her before IZZ without changing display names`, {
  tag: '@area:gallery-search',
}, async ({
  appBarActions,
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  navigationPanelActions,
  stepLogger,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);

  const collationTargets = ARTIST_COLLATION_TARGETS.map(target => ({
    ...target,
    artist: target.artist === "I'm with Her" ? `I${apostrophe}m with Her` : target.artist,
  }));
  const expectedArtists = collationTargets.map(({ artist }) => artist);
  const targetArtists = new Set(expectedArtists);
  const readTargetOrder = async () => (await navigationPanelActions.readSidebarArtistNames())
    .filter((artist) => targetArtists.has(artist));
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add four watched albums spanning leading and internal punctuation', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);

      const [initial, ...siblings] = collationTargets;
      fixture = await createWatchedAlbumFixture({
        artist: initial.artist,
        trackArtist: initial.artist,
        albumArtist: initial.artist,
        album: initial.album,
        year: initial.year,
        trackTitles: ['Collation Signal'],
        fixtureDirectory: 'watcher-artist-collation',
        ...(apostrophe === '\u2019' ? { ownedDirectoryName: 'watcher-artist-collation-curly' } : {}),
        context,
        managedAppLifecycle,
      });
      // The tree is read on the next page load, so every album must be indexed
      // first: wait for each addition before writing the next.
      let revision = (await libraryFilesystemWatcherActions.waitForRevisionAfter(
        status.inventory_mutation_revision,
      )).inventory_mutation_revision;
      for (const target of siblings) {
        await fixture.createSiblingAlbum({
          album: target.album,
          year: target.year,
          trackTitles: ['Collation Signal'],
          trackArtist: target.artist,
          albumArtist: target.artist,
        });
        revision = (await libraryFilesystemWatcherActions.waitForRevisionAfter(revision))
          .inventory_mutation_revision;
      }
    });

    await stepLogger.step('Ignore leading punctuation for ordering but preserve every display name', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await expect.poll(readTargetOrder, {
        timeout: 60000,
        intervals: [250, 500, 1000],
      }).toEqual(expectedArtists);
    });

    await stepLogger.step('Keep the same collation and display names after restart', async () => {
      await managedAppLifecycle.restart();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await expect.poll(readTargetOrder, {
        timeout: 60000,
        intervals: [250, 500, 1000],
      }).toEqual(expectedArtists);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});
}

test('FTC-SEARCH-NAV-033 watcher projects one joint-credit release under both constituent artists', {
  tag: '@area:gallery-search',
}, async ({
  appBarActions,
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);

  const verifyJointCredit = async () => {
    const sidebarArtists = await navigationPanelActions.readHydratedSidebarArtistNames();
    expect(sidebarArtists).not.toContain(JOINT_CREDIT_TARGET.displayArtist);
    for (const member of JOINT_CREDIT_TARGET.members) expect(sidebarArtists).toContain(member);

    await searchToolbarActions.search(JOINT_CREDIT_TARGET.album, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(JOINT_CREDIT_TARGET.album);
    expect(await navigationPanelActions.readSidebarArtistNameCount(
      JOINT_CREDIT_TARGET.displayArtist,
    )).toBe(0);
    for (const member of JOINT_CREDIT_TARGET.members) {
      expect(await navigationPanelActions.readSidebarArtistNameCount(member)).toBe(1);
      await navigationPanelActions.selectSidebarArtistByName(member);
      await navigationPanelActions.waitForSidebarSelection(member);
      await galleryActions.waitForAlbumVisible(JOINT_CREDIT_TARGET.album);
      expect(await galleryActions.readAlbumCreditByName(JOINT_CREDIT_TARGET.album)).toBe(
        JOINT_CREDIT_TARGET.displayArtist,
      );
      expect(await galleryActions.readAlbumIdentityCardCount({
        artist: member,
        album: JOINT_CREDIT_TARGET.album,
        year: String(JOINT_CREDIT_TARGET.year),
      })).toBe(1);
    }
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add one two-track release with two explicit constituent artists', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);

      fixture = await createWatchedAlbumFixture({
        artist: 'Watcher Joint Credits',
        trackArtist: JOINT_CREDIT_TARGET.members[0],
        albumArtist: 'Various Artists',
        album: JOINT_CREDIT_TARGET.album,
        year: JOINT_CREDIT_TARGET.year,
        trackTitles: ['Northern Signal', 'Wasteland Signal'],
        trackArtists: JOINT_CREDIT_TARGET.members,
        fixtureDirectory: 'watcher-joint-credit',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(
        status.inventory_mutation_revision,
      );
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
    });

    await stepLogger.step('Show one joint-credit album under each member without a synthetic artist', async () => {
      await verifyJointCredit();
      await galleryActions.clickAlbumDetailsByAlbumName(JOINT_CREDIT_TARGET.album);
      await trackModalActions.waitForLoadedSummary();
      await expect(trackModalActions.trackModal.trackRows).toHaveCount(2);
      await trackModalActions.close();
    });

    await stepLogger.step('Keep constituent membership and one release after restart', async () => {
      await managedAppLifecycle.restart();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await verifyJointCredit();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-ALBUM-TRACK-CREDITS-003 groups repeated featured artists under one marker', {
  tag: '@area:album-details',
}, async ({
  appBarActions,
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);

  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add one ordinary release with repeated structured guests', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);

      fixture = await createWatchedAlbumFixture({
        artist: GROUPED_FEATURE_TARGET.artist,
        albumArtist: GROUPED_FEATURE_TARGET.artist,
        album: GROUPED_FEATURE_TARGET.album,
        year: GROUPED_FEATURE_TARGET.year,
        trackTitles: [GROUPED_FEATURE_TARGET.trackTitle],
        trackArtists: [GROUPED_FEATURE_TARGET.trackArtist],
        ownedDirectoryName: 'watcher-grouped-feature-credit',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(
        status.inventory_mutation_revision,
      );
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });

    await stepLogger.step('Render one feat. marker and each guest once', async () => {
      await searchToolbarActions.search(GROUPED_FEATURE_TARGET.album, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(GROUPED_FEATURE_TARGET.album);
      await galleryActions.waitForAlbumVisible(GROUPED_FEATURE_TARGET.album);
      await galleryActions.clickAlbumDetailsByAlbumName(GROUPED_FEATURE_TARGET.album);
      const summary = await trackModalActions.waitForLoadedSummary();
      expect(summary.trackRows).toBe(1);
      expect(await trackModalActions.readTrackCredits(1)).toEqual([{
        rawTitle: GROUPED_FEATURE_TARGET.trackTitle,
        rawArtist: GROUPED_FEATURE_TARGET.trackArtist,
        title: GROUPED_FEATURE_TARGET.trackTitle,
        secondaryArtist: 'feat. Guest One, Guest Two',
      }]);
      await trackModalActions.close();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-SEARCH-NAV-034 keeps empty artist-scoped Non-album tracks disabled after hydration', {
  tag: '@area:gallery-search',
}, async ({
  appBarActions,
  artistPageSettingsActions,
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);

  const artist = 'Watcher Empty Non-album Artist';
  const album = 'Watcher Empty Non-album Release';
  const verifyDisabledState = async () => {
    await searchToolbarActions.search(album, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(album);
    await navigationPanelActions.selectSidebarArtistByName(artist);
    await navigationPanelActions.waitForSidebarSelection(artist);
    await galleryActions.waitForAlbumVisible(album);
    await artistPageSettingsActions.expectNoNonAlbumTracks();
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTracksButton).toHaveAttribute(
      'aria-disabled',
      'true',
    );
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTracksButton).toHaveCSS(
      'cursor',
      'not-allowed',
    );
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTracksButton).toHaveCSS(
      'opacity',
      '0.55',
    );
  };
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add an ordinary album with no loose tracks', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);

      fixture = await createWatchedAlbumFixture({
        artist,
        album,
        year: 2014,
        trackTitles: ['Owned Album Track'],
        fixtureDirectory: 'watcher-empty-non-album',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(
        status.inventory_mutation_revision,
      );
      await appBarActions.waitForScanAndCoverRefreshIdle();
    });

    await stepLogger.step('Keep the empty Non-album tracks action disabled and visibly inactive', async () => {
      await verifyDisabledState();
    });

    await stepLogger.step('Keep the disabled state after restart', async () => {
      await managedAppLifecycle.restart();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await verifyDisabledState();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-SEARCH-NAV-031 watcher keeps soundtrack track artists under Featured On', {
  tag: '@area:gallery-search',
}, async ({
  appBarActions,
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  navigationPanelActions,
  page,
  stepLogger,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(300000);

  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('Add soundtrack releases with distinct album and track artist credits', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);

      const [initial, ...siblings] = FEATURED_OWNERSHIP_TARGETS;
      fixture = await createWatchedAlbumFixture({
        artist: 'Watcher Soundtracks',
        trackArtist: initial.artist,
        albumArtist: initial.albumArtist,
        isCompilation: initial.isCompilation,
        album: initial.album,
        year: initial.year,
        trackTitles: ['Featured Signal', 'Owner Signal'],
        trackArtists: initial.trackArtists,
        fixtureDirectory: 'watcher-featured-ownership',
        context,
        managedAppLifecycle,
      });
      for (const target of siblings) {
        await fixture.createSiblingAlbum({
          album: target.album,
          folderName: target.album.replaceAll(':', ' -'),
          year: target.year,
          trackTitles: ['Featured Signal', 'Owner Signal'],
          trackArtists: target.trackArtists,
          albumArtist: target.albumArtist,
          isCompilation: target.isCompilation,
        });
      }
      for (const target of FEATURED_SECTION_TARGETS) {
        await fixture.createSiblingAlbum({
          ...target,
          trackTitles: ['Composer Signal', 'Release Owner Signal', 'Compilation Guest Signal'].slice(0, target.trackArtists.length),
        });
      }
      await libraryFilesystemWatcherActions.waitForRevisionAfter(
        status.inventory_mutation_revision,
      );
      // The watcher delivers the eight albums one at a time, and the first advance of the revision is only the
      // first of them. The step ends when the tree lists all of them: these two performers are credited on seven,
      // and the eighth is the owned release looked up below. The next step then selects artists in a tree that
      // no album is still arriving in; a press that a tree rebuild lands under has its own test
      // (tests/components/artistTreePressSurvivesRebuild.spec.js).
      const addedAlbums = [...FEATURED_OWNERSHIP_TARGETS, ...FEATURED_SECTION_TARGETS];
      for (const performer of ['Watcher Compilation Performer', FEATURED_SECTION_ARTIST]) {
        await expect.poll(
          () => navigationPanelActions.readSidebarArtistLabelCount(performer),
          { timeout: 60000, intervals: [250, 500, 1000] },
        ).toBe(1);
        await expect.poll(
          () => navigationPanelActions.readSidebarArtistAlbumCount(performer),
          { timeout: 60000, intervals: [250, 500, 1000] },
        ).toBe(addedAlbums.filter(({ trackArtists }) => trackArtists.includes(performer)).length);
      }
      await appBarActions.waitForScanAndCoverRefreshIdle();
      // A compilation has no owning artist row, so only the owned release can be looked up here.
      for (const target of FEATURED_OWNERSHIP_TARGETS.filter(
        ({ albumArtist }) => albumArtist !== 'Various Artists',
      )) {
        await expect.poll(async () => {
          const identity = await queryPersistedAlbumIdentity({
            artist: target.albumArtist,
            album: target.album,
            year: target.year,
          });
          return identity.track_counts;
        }, { timeout: 60000, intervals: [250, 500, 1000] }).toEqual([2]);
      }
    });

    await stepLogger.step('Show every track performer only under Featured On with owner credit intact', async () => {
      for (const target of FEATURED_OWNERSHIP_TARGETS) {
        // An artist view keeps its tree until the next navigation, so return to the library first.
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady();
        await expectFeaturedAlbumOccurrence({
          page,
          galleryActions,
          navigationPanelActions,
          ...target,
        });
      }
      const ownedTarget = FEATURED_OWNERSHIP_TARGETS.at(-1);
      await expectOwnedAlbumOccurrence({
        artist: ownedTarget.albumArtist,
        album: ownedTarget.album,
        equivalentArtist: ownedTarget.trackArtists.at(-1),
        page,
        galleryActions,
        navigationPanelActions,
      });
    });

    await stepLogger.step('Keep distinct Spirit releases owned and all guest releases under one chronological heading', async () => {
      await navigationPanelActions.selectSidebarArtistByName(FEATURED_SECTION_ARTIST);
      await navigationPanelActions.waitForSidebarSelection(FEATURED_SECTION_ARTIST);
      await galleryActions.waitForArtistHeadings([FEATURED_SECTION_ARTIST]);
      await galleryActions.waitForAlbumVisible('Watcher Spirit', 60000);
      await galleryActions.waitForAlbumVisible('Watcher Later Guest Release', 60000);
      await expect.poll(async () => {
        const sections = await galleryActions.readArtistDiscographySections(FEATURED_SECTION_ARTIST);
        return sections.map(({ title, albums }) => ({ title, names: albums.map(({ name }) => name) }));
      }).toEqual([
        { title: null, names: ['Watcher Spirit', 'Watcher Spirit'] },
        { title: 'Featured On', names: ['Watcher Earlier Guest Release', 'Watcher Later Guest Release'] },
      ]);
      const [owned] = await galleryActions.readArtistDiscographySections(FEATURED_SECTION_ARTIST);
      expect(new Set(owned.albums.map(({ key }) => key)).size).toBe(2);
      expect(owned.albums.map(({ subtitle }) => subtitle).join('\n')).toContain(
        `Watcher Spirit Vocalist / ${FEATURED_SECTION_ARTIST}`,
      );
    });

    await stepLogger.step('Keep an album-title search under its selected track performer', async () => {
      const target = FEATURED_OWNERSHIP_TARGETS.at(-1);
      await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(target.album)}`);
      await galleryActions.waitForGalleryReady();
      await expectFeaturedAlbumOccurrence({
        page,
        galleryActions,
        navigationPanelActions,
        ...target,
      });
      await galleryActions.readCurrentProductionVisibleAlbumObservation(
        target.artist,
        [{ album: target.album, year: target.year }],
        { expectedAlbumCount: 1 },
      );
    });

    await stepLogger.step('Keep soundtrack ownership stable after application restart', async () => {
      await managedAppLifecycle.restart();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      for (const target of FEATURED_OWNERSHIP_TARGETS) {
        await expectFeaturedAlbumOccurrence({
          page,
          galleryActions,
          navigationPanelActions,
          ...target,
        });
      }
      const ownedTarget = FEATURED_OWNERSHIP_TARGETS.at(-1);
      await expectOwnedAlbumOccurrence({
        artist: ownedTarget.albumArtist,
        album: ownedTarget.album,
        equivalentArtist: ownedTarget.trackArtists.at(-1),
        page,
        galleryActions,
        navigationPanelActions,
      });
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

test('FTC-COVERS-033 watcher indexes a new album and applies one automatic cover without Full Scan', { tag: '@area:cover-providers' }, async ({
  appBarActions,
  context,
  coverLookupActions,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  let fixture;
  let originalFailure;

  try {
    await stepLogger.step('Add a coverless album to the watched library', async () => {
      await coverLookupActions.setProviderFixtureMode('automatic-coverless');
      await coverLookupActions.resetProviderFixtureEvidence();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);

      fixture = await createWatchedAlbumFixture({
        ...WATCHER_COVER_TARGET,
        year: Number(WATCHER_COVER_TARGET.year),
        removeEmbeddedArtwork: true,
        context,
        managedAppLifecycle,
      });
      const committed = await libraryFilesystemWatcherActions.waitForRevisionAfter(
        status.inventory_mutation_revision,
      );
      expect(committed.scan_in_progress).toBe(false);
      await expect.poll(async () => {
        const identity = await queryPersistedAlbumIdentity({
          ...WATCHER_COVER_TARGET,
          year: Number(WATCHER_COVER_TARGET.year),
        });
        return { albumCount: identity.album_ids.length, trackCounts: identity.track_counts };
      }, { timeout: 60000, intervals: [250, 500, 1000] }).toEqual({
        albumCount: 1,
        trackCounts: [2],
      });
    });

    await stepLogger.step('Apply the automatic cover through the watcher follow-up', async () => {
      await coverLookupActions.waitForAutomaticProviderSearch(
        WATCHER_COVER_TARGET,
      );
      await expect.poll(async () => {
        const evidence = await coverLookupActions.readProviderFixtureEvidence();
        return {
          appleSearchRequests: evidence.apple_search_requests,
          appleArtworkRequests: evidence.apple_artwork_requests,
        };
      }, { timeout: 60000, intervals: [250, 500, 1000] }).toEqual({
        appleSearchRequests: 1,
        appleArtworkRequests: 1,
      });

      let opened;
      await expect(async () => {
        await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(WATCHER_COVER_TARGET.artist)}`);
        await galleryActions.waitForGalleryReady();
        opened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
          WATCHER_COVER_TARGET,
          { timeout: 60000 },
        );
        expect(opened.album.cover_selection_origin).toBe('automatic');
        expect(await coverPathForReference(opened.album.cover_ref)).toMatch(/[\\/]cover\.jpg$/i);
      }).toPass({ timeout: 60000, intervals: [250, 500, 1000] });

      await trackModalActions.waitForLoadedSummary();
      await expect(trackModalActions.trackModal.detailedCoverImage).toBeVisible();
      const coverFiles = fs.readdirSync(fixture.albumDirectory)
        .filter((name) => /^cover\.(?:jpe?g|png|webp)$/i.test(name));
      expect(coverFiles).toEqual(['cover.jpg']);
      fixture.coverReference = opened.album.cover_ref;
      fixture.coverRevision = opened.album.cover_revision;
      await trackModalActions.close();
    });

    await stepLogger.step('Restart without duplicating the projection, lookup, or cover file', async () => {
      await coverLookupActions.resetProviderFixtureEvidence();
      await managedAppLifecycle.restart();
      await appBarActions.waitForScanAndCoverRefreshIdle();
      await galleryActions.goto(`/?surface=albums&q=${encodeURIComponent(WATCHER_COVER_TARGET.artist)}`);
      await galleryActions.waitForGalleryReady();
      const reopened = await galleryActions.selectAlbumDetailsByIdentityAndReadPayload(
        WATCHER_COVER_TARGET,
        { timeout: 60000 },
      );
      expect(reopened.album.cover_selection_origin).toBe('automatic');
      // The same file keeps the same opaque reference across a restart.
      expect(reopened.album.cover_ref).toBe(fixture.coverReference);
      expect(reopened.album.cover_revision).toBe(fixture.coverRevision);
      await trackModalActions.waitForLoadedSummary();
      await expect(trackModalActions.trackModal.detailedCoverImage).toBeVisible();
      await trackModalActions.close();

      const identity = await queryPersistedAlbumIdentity({
        ...WATCHER_COVER_TARGET,
        year: Number(WATCHER_COVER_TARGET.year),
      });
      expect(identity.album_ids).toHaveLength(1);
      expect(identity.track_counts).toEqual([2]);
      expect(fs.readdirSync(fixture.albumDirectory)
        .filter((name) => /^cover\.(?:jpe?g|png|webp)$/i.test(name))).toEqual(['cover.jpg']);
      const evidence = await coverLookupActions.readProviderFixtureEvidence();
      expect(evidence).toMatchObject({
        apple_search_requests: 0,
        apple_artwork_requests: 0,
        apple_search_terms: [],
        manual_page_requests: 0,
        manual_image_requests: 0,
        later_provider_started: 0,
        later_provider_completed: 0,
        musicbrainz_started: 0,
        musicbrainz_queries: [],
        musicbrainz_completed: 0,
        cover_art_archive_requests: 0,
        cover_art_archive_release_ids: [],
        discogs_search_requests: 0,
        discogs_detail_requests: 0,
        candidate_image_requests: 0,
      });
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

// Cyrillic read as cp1251 inside UTF-8: Problematic Files lists the album for its encoding.
const WATCHER_PROBLEM_ALBUM = 'Watcher Р“Р°РјРјР° Live';

test('FTC-UTIL-PROBLEMS-014 a watcher-found problem album appears in the open Problematic Files list without a reload', {
  tag: '@area:problematic-files',
}, async ({
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  let fixture;
  let originalFailure;
  try {
    let documentMarker;
    let status;
    await stepLogger.step('Open Problematic Files on the indexed list', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      expect((await utilityProblematicFilesActions.readCompleteListItems()).map((item) => item.title))
        .not.toContain(WATCHER_PROBLEM_ALBUM);
      // A reload starts a new document, and every document has its own time origin.
      // parity-check: allow-read-only-measurement-evaluate -- proves the document is never reloaded
      documentMarker = await page.evaluate(() => performance.timeOrigin);
      status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);
    });

    await stepLogger.step('The watcher indexes a new album with garbled tags', async () => {
      fixture = await createWatchedAlbumFixture({
        artist: 'Watcher Problem Artist',
        album: WATCHER_PROBLEM_ALBUM,
        albumFolderName: 'Watcher Problem Live',
        year: 2011,
        ownedDirectoryName: 'watcher-problematic-live',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
    });

    await stepLogger.step('The open list shows it, with its reason, in place', async () => {
      // The list is updating live while it is read; a walk that met a change reads again.
      let listed = null;
      let lastWalkError = null;
      await expect.poll(async () => {
        const matches = (await utilityProblematicFilesActions.readCompleteListItems().catch((error) => {
          lastWalkError = error;
          return [];
        })).filter((item) => item.title === WATCHER_PROBLEM_ALBUM);
        listed = matches[0] || null;
        return matches.length;
      }, {
        timeout: 30000, intervals: [500, 1000, 2000],
      }).toBe(1).catch((error) => {
        if (lastWalkError) error.message += `\nLast list walk: ${lastWalkError.message}`;
        throw error;
      });
      expect(listed.meta).toContain('Watcher Problem Artist');
      const detail = await utilityProblematicFilesActions.selectAlbumByTitle(WATCHER_PROBLEM_ALBUM);
      expect(detail.artist).toContain('Watcher Problem Artist');
      expect(detail.problemReasons.length).toBeGreaterThan(0);
      // parity-check: allow-read-only-measurement-evaluate -- same document, no reload
      expect(await page.evaluate(() => performance.timeOrigin)).toBe(documentMarker);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const RULE_GONE_ALBUM = 'Watcher Rule Gone Album';
const LEGACY_RULE_FILE = '01 - Removed Before References.mp3';
const GONE_LINE = (name) => `${name} is no longer in your library. This rule applies to nothing. Revert rule?`;

// Owner (11-24): a rule whose file left the library says so and can be reverted. Two such rules: one made in
// Problematic Files (its file was named, so its reference names it still), and one saved before track
// references for a file since lost, which no reference ever named: it is keyed by its own id, never its path.
test("FTC-UTIL-PROBLEMS-023 A rule whose file left the library is shown as inactive: its row looks disabled (dimmed, with a 'no longer in the library' line), its file name is shown, no path, and Revert rule stays enabled and removes it (it stays gone after a reload)", {
  tag: '@area:problematic-files',
}, async ({
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityRulesActions,
  utilityTabBarActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  let fixture;
  let originalFailure;
  let excluded;
  let legacyKey = '';
  const readRules = async (names) => {
    // Rules keeps what it read while the page is open: a new page reads it again from the server.
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('rules');
    await utilityRulesActions.waitForReady();
    await utilityRulesActions.openProblemExclusions();
    const fileRows = (await utilityRulesActions.readProblemExclusionRows()).file;
    const goneLines = await utilityRulesActions.readTargetGoneLines();
    return Object.fromEntries(names.map((name) => [name, {
      rows: fileRows.filter((row) => row.includes(name)),
      goneLines: goneLines.filter((line) => line.includes(name)),
    }]));
  };
  try {
    await stepLogger.step('A rule saved before track references for a file the library has since lost', async () => {
      // Its folder is the watcher fixture's own, which no file of the library has ever been in.
      const legacyPath = path.join(resolveWatcherFixtureMediaRoot(),
        'cases', 'watcher-rule-gone', 'Legacy Rule Artist', 'Legacy Rule Album', LEGACY_RULE_FILE);
      legacyKey = `${legacyPath}::problem-file::invalid-track-number`;
      await stageLegacyIgnoredRepairRule(legacyKey);
    });

    await stepLogger.step('The watcher indexes an album with one invalid track number', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      expect(status.scan_in_progress).toBe(false);
      fixture = await createWatchedAlbumFixture({
        artist: 'Watcher Rule Gone Artist',
        album: RULE_GONE_ALBUM,
        year: 2012,
        trackTitles: ['Watcher Rule Gone Signal', 'Watcher Rule Kept Signal'],
        trackNumbers: ['A', 2],
        ownedDirectoryName: 'watcher-rule-gone',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
    });

    await stepLogger.step('Problematic Files excludes that file\'s problem', async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.selectAlbumByTitle(RULE_GONE_ALBUM);
      const rows = await utilityProblematicFilesActions.readDetectedTrackRows();
      const withProblems = rows.filter((row) => row.reasons.length);
      expect(withProblems.map(({ filename }) => filename), 'the file with the invalid number has a file problem')
        .toEqual([fixture.tracks[0].filename]);
      [excluded] = withProblems;
      await utilityProblematicFilesActions.selectFileProblem(excluded.filename, excluded.reasons[0]);
      await utilityProblematicFilesActions.openExclusionConfirmation();
      await utilityProblematicFilesActions.confirmExclusion();
      const ruled = (await readRules([excluded.filename]))[excluded.filename];
      expect(ruled.rows).toHaveLength(1);
      expect(ruled.goneLines, 'the file is still in the library').toEqual([]);
      expect((await utilityRulesActions.readExclusionRowLook(excluded.filename)).target.ariaDisabled,
        'a rule whose file is in the library is not inactive').toBeNull();
    });

    await stepLogger.step('The file leaves the library', async () => {
      const previous = (await libraryFilesystemWatcherActions.readStatus()).inventory_mutation_revision;
      fixture.deleteTrack(0);
      await libraryFilesystemWatcherActions.waitForRevisionAfter(previous);
    });

    await stepLogger.step('Rules shows both rules by their file names, says their files are gone, and names no folder', async () => {
      let rules;
      await expect.poll(async () => {
        rules = await readRules([excluded.filename, LEGACY_RULE_FILE]);
        return [rules[excluded.filename].goneLines, rules[LEGACY_RULE_FILE].goneLines];
      }, { timeout: 30000, intervals: [500, 1000, 2000] })
        .toEqual([[GONE_LINE(excluded.filename)], [GONE_LINE(LEGACY_RULE_FILE)]]);
      for (const name of [excluded.filename, LEGACY_RULE_FILE]) {
        expect(rules[name].rows, name).toHaveLength(1);
        expect(rules[name].rows[0]).not.toContain(fixture.mediaRoot);
      }
      expect(rules[excluded.filename].rows[0]).toContain(excluded.reasons[0]);
      for (const name of [excluded.filename, LEGACY_RULE_FILE]) {
        // Owner (12-03): the row looks disabled, as shared disabled controls do; Revert rule stays enabled and as ever.
        const look = await utilityRulesActions.readExclusionRowLook(name);
        expect(look, name).toEqual({
          target: { ariaDisabled: 'true', opacity: '0.38' },
          reason: { ariaDisabled: 'true', opacity: '0.38' },
          action: { ariaDisabled: null, opacity: '1' },
          revertEnabled: true,
          revertAriaDisabled: null,
        });
      }
    });

    await stepLogger.step('Revert rule removes each, and they stay gone when Rules is read again', async () => {
      await utilityRulesActions.revertRuleContaining(LEGACY_RULE_FILE);
      await utilityRulesActions.revertRuleContaining(excluded.filename);
      const empty = { rows: [], goneLines: [] };
      expect(await readRules([excluded.filename, LEGACY_RULE_FILE]))
        .toEqual({ [excluded.filename]: empty, [LEGACY_RULE_FILE]: empty });
      legacyKey = '';
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    // A legacy rule left behind fails the test, beside any failure the scenario already had.
    if (legacyKey) {
      try {
        await removeLegacyIgnoredRepairRule(legacyKey);
      } catch (cleanupFailure) {
        originalFailure = originalFailure
          ? new AggregateError([originalFailure, cleanupFailure], 'Rules scenario and legacy rule cleanup failed.')
          : cleanupFailure;
      }
    }
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

const YEAR_IDENTITY_TARGET = Object.freeze({
  artist: 'Watcher Year Identity Artist',
  album: 'Watcher Year Identity Album',
  year: 2006,
});

// Owner-approved 2026-11-29 (REC-001 / S-ROOT-2): when an external tag editor drops the year from one
// file, the watcher keeps the album as one card with its established year and never shows a second,
// yearless card.
test('FTC-LIBROOTS-025 a retag that drops one file year keeps one album card with its year', {
  tag: '@area:album-details',
}, async ({
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform === 'linux', 'Native library watching is deferred on Linux; use manual Full Rescan.');
  test.setTimeout(240000);
  let fixture;
  let originalFailure;
  try {
    await stepLogger.step('The watcher indexes a two-track album with one year', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        ...YEAR_IDENTITY_TARGET,
        fixtureDirectory: 'watcher-year-identity',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      await searchToolbarActions.search(YEAR_IDENTITY_TARGET.artist, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(YEAR_IDENTITY_TARGET.artist);
      await galleryActions.waitForAlbumVisible(YEAR_IDENTITY_TARGET.album, { timeout: 60000 });
      expect(await galleryActions.readAlbumYearByName(YEAR_IDENTITY_TARGET.album)).toBe('2006');
    });

    await stepLogger.step('Dropping the year from one file keeps one card, with its year and both tracks', async () => {
      const { albumCard } = galleryActions.galleryPage;
      const recording = await recordAlbumCardFrames(albumCard, YEAR_IDENTITY_TARGET.album);
      let frames;
      try {
        const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
        await fixture.retagTrackYear(0, '');
        await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
        await expect(albumCard.trackCountByAlbumName(YEAR_IDENTITY_TARGET.album)).toHaveText('2 tracks', { timeout: 15000 });
      } finally {
        frames = await recording.finish();
      }
      expect(frames.some((frame) => frame.cards === 1)).toBe(true);
      expect(frames.filter((frame) => frame.cards > 1)).toEqual([]);
      expect(await galleryActions.readAlbumYearByName(YEAR_IDENTITY_TARGET.album)).toBe('2006');
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(YEAR_IDENTITY_TARGET.artist, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(YEAR_IDENTITY_TARGET.artist);
      await expect(albumCard.cardByAlbumName(YEAR_IDENTITY_TARGET.album)).toHaveCount(1, { timeout: 60000 });
      expect(await galleryActions.readAlbumYearByName(YEAR_IDENTITY_TARGET.album)).toBe('2006');
      await galleryActions.clickAlbumDetailsByAlbumName(YEAR_IDENTITY_TARGET.album);
      await trackModalActions.waitForReady();
      await expect(trackModalActions.trackModal.trackRows).toHaveCount(2);
      await trackModalActions.close();
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
    else if (originalFailure) throw originalFailure;
  }
});

// Owner decision 2026-12-04: changes made while the app (and its watcher) is down are caught
// up at the next start from the drive's change journal, without the owner starting a scan.
const CATCH_UP_TARGET = Object.freeze({
  artist: 'Watcher Catch Up Artist',
  album: 'Watcher Catch Up Album',
  year: 2009,
  trackTitles: ['Catch Up First Signal', 'Catch Up Second Signal'],
});
const CATCH_UP_RENAMED_TITLE = 'Catch Up Renamed Offline';

test('FTC-LIBROOTS-027 a tag edited while the app is stopped shows after the restart without a scan', {
  tag: '@area:album-details',
}, async ({
  context,
  galleryActions,
  libraryFilesystemWatcherActions,
  managedAppLifecycle,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
  test.skip(process.platform !== 'win32', 'The change-journal catch-up is Windows-only; native library watching is deferred on Linux.');
  test.setTimeout(300000);
  let catchUpTurnedOn = false;
  let fixture;
  let originalFailure;
  const openAlbumTrackTitles = async () => {
    await searchToolbarActions.search(CATCH_UP_TARGET.artist, { submitWithEnter: true });
    await searchToolbarActions.waitForQuery(CATCH_UP_TARGET.artist);
    await galleryActions.waitForAlbumVisible(CATCH_UP_TARGET.album, { timeout: 60000 });
    await galleryActions.clickAlbumDetailsByAlbumName(CATCH_UP_TARGET.album);
    await trackModalActions.waitForReady();
    const titles = await trackModalActions.readTrackTitles();
    await trackModalActions.close();
    return titles;
  };
  try {
    await stepLogger.step('The watcher indexes a two-track album', async () => {
      // Preloaded fixtures run without the catch-up; this scenario turns it on and restores it after.
      catchUpTurnedOn = true;
      await managedAppLifecycle.restart({ changeCatchUp: 'on' });
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      const status = await libraryFilesystemWatcherActions.readStatus();
      fixture = await createWatchedAlbumFixture({
        ...CATCH_UP_TARGET,
        fixtureDirectory: 'watcher-catch-up',
        context,
        managedAppLifecycle,
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(status.inventory_mutation_revision);
      expect(await openAlbumTrackTitles()).toEqual(CATCH_UP_TARGET.trackTitles);
      await awaitChangeJournalPosition(fixture.mediaRoot);
    });

    await stepLogger.step('A title edited outside the app while it is stopped shows after the restart', async () => {
      await managedAppLifecycle.stop();
      await fixture.renameTrack(0, CATCH_UP_RENAMED_TITLE);
      await managedAppLifecycle.restart({ changeCatchUp: 'on' });
      const expected = [CATCH_UP_RENAMED_TITLE, CATCH_UP_TARGET.trackTitles[1]];
      await expect.poll(async () => {
        await galleryActions.goto('/?surface=albums');
        await galleryActions.waitForGalleryReady();
        return openAlbumTrackTitles();
      }, {
        timeout: 120000,
        intervals: [2000, 5000],
        message: 'Expected the start-up catch-up to show the title edited while the app was stopped',
      }).toEqual(expected);
      await page.reload();
      await galleryActions.waitForGalleryReady();
      expect(await openAlbumTrackTitles()).toEqual(expected);
      await expect(galleryActions.galleryPage.albumCard.cardByAlbumName(CATCH_UP_TARGET.album)).toHaveCount(1);
    });
  } catch (error) {
    originalFailure = error;
  } finally {
    try {
      if (fixture) await fixture.cleanup({ context, managedAppLifecycle, originalFailure });
      else if (originalFailure) throw originalFailure;
    } finally {
      if (catchUpTurnedOn) await restartForNextCase(managedAppLifecycle);
    }
  }
});
