import { expect, test } from '../support/baseFixtures.js';
import { AppBarActions } from '../actions/index.js';
import { AppBar } from '../poms/index.js';

const ARTIST = 'Mastodon';
// An album whose media files exist, so a full rescan keeps its tracks indexed. The case owns its database and
// media copy, so the rarities it marks through Edit Tags stay with it.
const ALBUM = 'Crack The Skye Fixture 07';
const YEAR = '2009';
const NOTE = 'Still indexing loose tracks, so more may appear.';

async function expectNoteBelowTable(artistPageSettings) {
  const note = artistPageSettings.looseTracksPartialNote;
  await expect(note).toHaveCount(1);
  await expect(note).toBeVisible();
  await expect(note).toHaveText(NOTE);
  const [noteBox, tableBox] = await Promise.all([
    note.boundingBox(),
    artistPageSettings.nonAlbumTracksHostTrackTable.boundingBox(),
  ]);
  expect(noteBox.y).toBeGreaterThanOrEqual(tableBox.y + tableBox.height - 1);
}

test('FTC-LOOSE-SCAN-NOTE-001 Loose Tracks notes that a running scan may add tracks and drops the note when it ends', { tag: '@area:gallery-search' }, async ({
  artistPageSettingsActions,
  freshBrowserSession,
  galleryActions,
  page,
  stepLogger,
  tagEditorActions,
  trackModalActions,
}) => {
  test.setTimeout(420000);
  const { artistPageSettings } = artistPageSettingsActions;
  const note = artistPageSettings.looseTracksPartialNote;
  let markedTrackCount = 0;
  await stepLogger.step('Mark every track of the album a Non-album rarity through Edit Tags', async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    markedTrackCount = await tagEditorActions.markAlbumAsNonAlbumRarities({
      artist: ARTIST, album: ALBUM, year: YEAR, galleryActions, trackModalActions,
    });
  });
  // Scans are started from a second tab, as a background scan would be, so this page stays on Loose Tracks.
  const other = await freshBrowserSession.create();
  await other.page.goto('/?surface=albums');
  const otherAppBar = new AppBarActions(new AppBar(other.page, test.info()));
  const runFullRescan = async (whileRunning = async () => {}) => {
    await otherAppBar.triggerFullRescanAndWaitForBusy();
    await whileRunning();
    await otherAppBar.waitForIncrementalScanComplete({ timeout: 300000 });
  };
  // A first full scan settles the store with the marked album's tracks loose before the no-scan check.
  await stepLogger.step('A first scan keeps the marked album as loose tracks', async () => {
    await runFullRescan();
  });
  await stepLogger.step('No scan and a complete store: library-wide Loose Tracks shows no note', async () => {
    await galleryActions.goto('/?surface=albums');
    await galleryActions.waitForGalleryReady();
    await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRows.first()).toBeVisible();
    await expect(note).toHaveCount(0);
  });
  // A document reload would give the page a new time origin.
  // parity-check: allow-read-only-measurement-evaluate -- read the current document's time origin
  const documentTimeOrigin = await page.evaluate(() => performance.timeOrigin);
  await stepLogger.step('A scan runs: the note appears below the open table, and goes when it ends', async () => {
    await runFullRescan(async () => {
      await expectNoteBelowTable(artistPageSettings);
      await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRows.first()).toBeVisible();
    });
    await expect(note).toHaveCount(0, { timeout: 30000 });
    await expect(artistPageSettingsActions.artistPageSettings.nonAlbumTrackRows.first()).toBeVisible();
    // parity-check: allow-read-only-measurement-evaluate -- the page kept the same document through the scan
    expect(await page.evaluate(() => performance.timeOrigin)).toBe(documentTimeOrigin);
    await artistPageSettingsActions.closeNonAlbumTracks();
  });
  await stepLogger.step("An artist's Loose Tracks show the note while a scan runs and drop it after", async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
    await galleryActions.waitForGalleryReady();
    await artistPageSettingsActions.openNonAlbumTracks(markedTrackCount);
    await expect(note).toHaveCount(0);
    await runFullRescan(() => expectNoteBelowTable(artistPageSettings));
    await expect(note).toHaveCount(0, { timeout: 30000 });
  });
});
