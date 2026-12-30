import { mkdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import {
  WRITE_UNDO_SONGS,
  WRITE_UNDO_YEAR,
  createWriteUndoFixture,
  matchWriteUndoFixture,
  readWriteUndoTitles,
  removeWriteUndoFixture,
} from '../helpers/editsQueueWriteUndoFixture.js';

// Two albums of real files whose titles one Write to files writes. The write has one entry of its own in Log History,
// and its one Undo puts every file's old tag and every old title back. The app runs with MusicBrainz file writing on
// (the case's app environment). Write to files writes the whole library's changes: the case runs in a job of its own.
const RELEASED = WRITE_UNDO_SONGS.map((song) => song.released);
const TAGGED = WRITE_UNDO_SONGS.map((song) => song.tagged);
let fixtures = [];
const { applyFixtureAppearance } = createRequire(import.meta.url)('../../components/appearanceFixture.js');

// Evidence only: what the entry looks like in the app, on a PC and at 390 px, in Solid Black.
async function pictures(page, name) {
  const folder = path.resolve('test-results/playwright-artifacts/pictures');
  mkdirSync(folder, { recursive: true });
  const before = page.viewportSize();
  await applyFixtureAppearance(page, { palette_id: 'black', panel_index: 0 });
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({ width, height });
    await page.waitForTimeout(600);
    await page.screenshot({ path: path.join(folder, `write-run-${name}-${width}.png`) });
  }
  await page.setViewportSize(before);
  await page.waitForTimeout(600);
}

async function chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, mode) {
  await settingsModalAppBarActions.openSettings();
  await librarySettingsActions.open();
  await librarySettingsActions.chooseDataCorrectionsMode(mode);
  await librarySettingsActions.save();
  await settingsModalAppBarActions.closeSettings();
}

test.afterEach(async ({ appBarActions, galleryActions, librarySettingsActions, managedAppLifecycle, settingsModalAppBarActions }) => {
  if (!fixtures.length) return;
  try {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, 'Display only');
    await appBarActions.waitForScanAndCoverRefreshIdle();
    await managedAppLifecycle.stop();
    for (const fixture of fixtures) await removeWriteUndoFixture(fixture);
  } finally {
    fixtures = [];
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  }
});

test('FTC-MBID-080 a whole Write to files is one entry in Log History, and its one Undo puts every file\'s old tag and every old title back', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  appBarActions,
  galleryActions,
  librarySettingsActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityEditsQueueActions,
  utilityLogHistoryActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(480_000);
  await managedAppLifecycle.stop();
  try {
    for (const title of ['Copper Inlet', 'Willow Pier']) {
      fixtures.push(await createWriteUndoFixture({ caseFolder: 'edits-queue-undo-run', title }));
    }
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
  for (const fixture of fixtures) await matchWriteUndoFixture(fixture);
  await chooseDataCorrections({ librarySettingsActions, settingsModalAppBarActions }, 'Write in tags');
  await appBarActions.waitForScanAndCoverRefreshIdle();
  const readAllTitles = () => Promise.all(fixtures.map(readWriteUndoTitles));
  const expectEveryChange = async (state) => {
    for (const fixture of fixtures) {
      for (const released of RELEASED) {
        await utilityEditsQueueActions.expectChangeState('case', fixture.album, released, state, { timeout: 60_000 });
      }
    }
  };

  await stepLogger.step('Write to files writes the four titles of both albums', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    const toast = await utilityEditsQueueActions.writeToFilesAndWait();
    expect(toast).not.toMatch(/could not be written/u);
    await expect.poll(readAllTitles, { timeout: 60_000 }).toEqual([RELEASED, RELEASED]);
    await expectEveryChange('Written');
  });

  await stepLogger.step('Log History has one entry for the whole write, and its Undo puts all four files back', async () => {
    await utilityTabBarActions.openTab('log-history');
    await utilityLogHistoryActions.waitForReady();
    await utilityLogHistoryActions.selectEntryByAction('MusicBrainz changes written', { timeout: 30_000 });
    expect(await utilityLogHistoryActions.readVisibleHistoryText()).toContain('4 changes written to 2 albums.');
    await expect(page.getByRole('button', { name: 'Undo this write', exact: true })).toBeEnabled({ timeout: 60_000 });
    await pictures(page, 'ready');
    // The progress of a large write, as the server words it; nothing is undone by it.
    let waits = '';
    const undoPath = '**/api/musicbrainz/corrections/history/undo*';
    await page.route(undoPath, (route) => route.fulfill({ json: { state: 'undoing', done: 120, total: 345, ...(waits ? { waits } : {}) } }));
    await page.getByRole('button', { name: 'Undo this write', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Undoing… 120 of 345', exact: true })).toBeVisible();
    await pictures(page, 'going');
    waits = 'Files are being written. The Undo goes on by itself after that.';
    await expect(page.getByText(waits)).toBeVisible({ timeout: 15_000 });
    await pictures(page, 'waits');
    await page.unroute(undoPath);
    await expect(page.getByRole('button', { name: 'Undo this write', exact: true })).toBeEnabled({ timeout: 30_000 });
    await utilityLogHistoryActions.undoSelectedWrite({ timeout: 120_000 });
    await pictures(page, 'undone');
    expect(await readAllTitles()).toEqual([TAGGED, TAGGED]);
    expect(await utilityLogHistoryActions.readVisibleHistoryText()).toContain('4 changes put back.');
    await utilityLogHistoryActions.selectEntryByAction('MusicBrainz changes undone', { timeout: 30_000 });
  });

  await stepLogger.step('The Edits Queue lists each change as Undone, and an album shows its old titles', async () => {
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    await expectEveryChange('Undone');
    await settingsModalAppBarActions.closeSettings();
    const [fixture] = fixtures;
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
    await galleryActions.selectAlbumDetailsByIdentity({ artist: fixture.artist, album: fixture.album, year: WRITE_UNDO_YEAR });
    await trackModalActions.waitForExactAlbumDetails({ title: `${fixture.artist} • ${fixture.album} • ${WRITE_UNDO_YEAR}`,
      trackTitles: TAGGED });
    await expect.poll(() => Promise.all([0, 1].map(async (index) => (await trackModalActions.readTrackCreditAt(index)).title)),
      { timeout: 30_000 }).toEqual(TAGGED);
  });
});
