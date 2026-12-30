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

// Evidence only: what the entry looks like in the app on a PC and, in a tab of its own, at 390 px, in Solid Black.
async function pictures(page, name) {
  const folder = path.resolve('test-results/playwright-artifacts/pictures');
  mkdirSync(folder, { recursive: true });
  const before = page.viewportSize();
  await applyFixtureAppearance(page, { palette_id: 'black', panel_index: 0 });
  for (const [width, height] of [[1440, 900]]) {
    await page.setViewportSize({ width, height });
    await page.waitForTimeout(600);
    await page.screenshot({ path: path.join(folder, `write-run-${name}-${width}.png`) });
  }
  await page.setViewportSize(before);
  await page.waitForTimeout(600);
  const entry = await page.locator('[data-utility-log-history-id][aria-current="true"]').getAttribute('data-utility-log-history-id');
  const phone = await page.context().newPage();
  try {
    await phone.setViewportSize({ width: 390, height: 844 });
    await phone.goto(new URL(`/?mobile_page=utilities&utility_tab=log-history&utility_detail=${encodeURIComponent(entry)}`, page.url()).href);
    const detail = phone.locator('#utility-problematic-detail');
    await expect(detail.locator('.console-log__line')).toHaveCount(1, { timeout: 60_000 });
    await expect(detail.locator('[data-log-history-undo] :is(button, .ui-status-badge)')).toBeVisible({ timeout: 30_000 });
    await expect(phone.getByRole('heading', { name: 'Just a sec' })).toBeHidden({ timeout: 60_000 });
    await applyFixtureAppearance(phone, { palette_id: 'black', panel_index: 0 });
    await phone.waitForTimeout(600);
    await phone.screenshot({ path: path.join(folder, `write-run-app-${name}-390.png`) });
    const [wide, room] = await detail.locator('.console-log__lines').evaluate((node) => [node.scrollWidth, node.clientWidth]);
    console.log(`[write-run-phone] ${name}: the log line is ${wide} px wide in ${room} px`);
    expect(wide).toBeLessThanOrEqual(room);
  } finally {
    await phone.close();
  }
}

// Evidence only: the queue in the app, header and player with it, in Solid Black: on a PC, and in a tab of its own at 390 px,
// where the page, the toolbar and the table must have one ground.
async function queuePictures(page, name) {
  const folder = path.resolve('test-results/playwright-artifacts/pictures');
  mkdirSync(folder, { recursive: true });
  const before = page.viewportSize();
  await applyFixtureAppearance(page, { palette_id: 'black', panel_index: 0 });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.waitForTimeout(600);
  await page.screenshot({ path: path.join(folder, `edits-queue-app-${name}-1440.png`) });
  await page.setViewportSize(before);
  const phone = await page.context().newPage();
  try {
    await phone.setViewportSize({ width: 390, height: 844 });
    await phone.goto(new URL('/?mobile_page=utilities&utility_tab=edits-queue', page.url()).href);
    await expect(phone.getByRole('heading', { name: 'Just a sec' })).toBeHidden({ timeout: 60_000 });
    const rows = phone.locator('#utility-problematic-detail [data-edits-queue-row]');
    await expect(rows.first()).toBeVisible({ timeout: 60_000 });
    await applyFixtureAppearance(phone, { palette_id: 'black', panel_index: 0 });
    await phone.waitForTimeout(600);
    const shot = await phone.screenshot({ path: path.join(folder, `edits-queue-app-${name}-390.png`) });
    const tones = await phone.evaluate(async (held) => {
      const image = await createImageBitmap(new Blob([Uint8Array.from(atob(held), (letter) => letter.charCodeAt(0))]));
      const canvas = document.createElement('canvas');
      Object.assign(canvas, { width: image.width, height: image.height });
      const drawing = canvas.getContext('2d', { willReadFrequently: true });
      drawing.drawImage(image, 0, 0);
      const at = (x, y) => [...drawing.getImageData(Math.round(x), Math.round(y), 1, 1).data].slice(0, 3).join(',');
      const box = (selector) => document.querySelector(selector).getBoundingClientRect();
      const [surface, bar] = [box('.shell-main-surface'), box('.edits-queue-controls')];
      const listed = [...document.querySelectorAll('.compact-data-table-row + [data-edits-queue-row]')].map((row) => row.getBoundingClientRect());
      const row = listed.find(({ top, bottom }) => top > bar.bottom + 4 && bottom < window.innerHeight);
      const free = new Set();
      for (let y = Math.ceil(bar.top); y < Math.floor(bar.bottom); y += 1) {
        const line = new Set();
        for (let x = Math.ceil(bar.left); x < Math.floor(bar.right) - 1; x += 1) line.add(at(x, y));
        if (line.size === 1) free.add([...line][0]);
      }
      return { page: at(surface.left + 3, bar.bottom + 6), toolbar: [...free], table: row && at(row.left + 4, row.top + 4),
        lines: row && [-2, -1, 0, 1, 2].map((off) => at(row.left + 4, row.top + off)) };
    }, shot.toString('base64'));
    console.log(`[edits-queue-phone] ${name}: ${JSON.stringify(tones)}`);
    expect.soft(tones.toolbar, 'the toolbar on the page\'s ground').toEqual([tones.page]);
    expect.soft(tones.table, 'the table on the page\'s ground').toBe(tones.page);
  } finally {
    await phone.close();
  }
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
    const written = await utilityLogHistoryActions.readVisibleHistoryText();
    expect(written).toContain('4 changes written to 2 albums.');
    expect(written).not.toContain('Files: 0');
    await expect(page.getByRole('button', { name: 'Undo this write', exact: true })).toBeEnabled({ timeout: 60_000 });
    await pictures(page, 'ready');
    await utilityLogHistoryActions.undoSelectedWrite({ timeout: 120_000 });
    await pictures(page, 'undone');
    expect(await readAllTitles()).toEqual([TAGGED, TAGGED]);
    expect(await utilityLogHistoryActions.readVisibleHistoryText()).toContain('4 changes put back.');
    await utilityLogHistoryActions.expectNoNewActivityNotice();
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

  // Evidence only: a row in every state.
  await stepLogger.step('Pictures of the queue with a written, a waiting, an approved and an undone row, then an applied one', async () => {
    await trackModalActions.close();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.expectLoaded();
    const queue = utilityEditsQueueActions;
    const [written, waiting, approved, undone] = fixtures.flatMap(({ album }) => RELEASED.map((released) => ['case', album, released]));
    for (const change of [written, waiting, approved]) await queue.redoChange(...change);
    await queue.writeToFilesAndWait();
    for (const change of [written, waiting, approved]) await queue.expectChangeState(...change, 'Written', { timeout: 60_000 });
    for (const change of [waiting, approved]) await queue.undoWrittenChange(...change, 'Undo write', 'Waiting');
    await queue.approveChange(...approved);
    await queue.expectChangeState(...approved, 'Approved');
    await queuePictures(page, 'states');
    await queue.redoChange(...undone);
    await queuePictures(page, 'applied');
  });
});
