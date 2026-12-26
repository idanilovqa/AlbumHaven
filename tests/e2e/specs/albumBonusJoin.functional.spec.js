// FTC-MBID-034/035: an album that holds only the bonus songs of another album's edition is joined to that album
// (the bonus-only join, migration 0484), through the real UI.
// - 034: after the join the artist's gallery shows one album, and Album Details lists the main album's songs and
//   the bonus songs together; a reload and a full rescan keep it joined.
// - 035: Log History holds one entry for the join naming the bonus files, its Undo gives the bonus album its songs
//   back, and a full rescan does not join them again.
// No file is moved by a join: the fixture's files stay in their two folders throughout.
import { randomUUID } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import {
  BONUS_JOIN_BONUS, BONUS_JOIN_MAIN, createBonusJoinFixture, recordBonusJoin, removeBonusJoinFixture,
} from '../helpers/bonusJoinFixture.js';
import { rememberRecentCoverMissesExcept } from '../helpers/rescanCoverPassScope.js';

const tag = { tag: '@area:album-details' };
let fixture = null;
let coverPassScope = null;

async function rescan(galleryActions, appBarActions) {
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
}

test.beforeEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  await managedAppLifecycle.stop();
  try {
    fixture = await createBonusJoinFixture(`E2E Bonus Join ${randomUUID().replaceAll('-', '')}`);
  } finally {
    await managedAppLifecycle.restart();
  }
  // Each rescan's cover lookup searches only this case's own albums.
  coverPassScope = await rememberRecentCoverMissesExcept({ trackPathPrefixes: [fixture.owner] });
  await rescan(galleryActions, appBarActions);
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  const scope = coverPassScope;
  coverPassScope = null;
  try {
    await managedAppLifecycle.stop();
    try {
      if (fixture) await removeBonusJoinFixture(fixture);
    } finally {
      fixture = null;
      await managedAppLifecycle.restart();
    }
    await rescan(galleryActions, appBarActions);
  } finally {
    if (scope) await scope.restore();
  }
});

// The artist's gallery and Album Details, read from the screen.
function artistAlbums({ page, galleryActions }) {
  const mobile = new MobileLayoutPage(page);
  const open = async () => {
    await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(fixture.artist)}`);
    await galleryActions.waitForGalleryReady();
  };
  return {
    open,
    // The artist's cards are exactly these albums, each with these songs in Album Details.
    async expectAlbums(albums, { timeout = 30000 } = {}) {
      await expect(async () => {
        await open();
        await expect(mobile.galleryCardTitles).toHaveText(albums.map(album => album.title), { timeout: 5000 });
      }).toPass({ timeout });
      await expect(mobile.galleryContextName).toHaveText(fixture.artist);
      for (const album of albums) {
        await mobile.galleryCards.getByRole('button', { name: album.title, exact: true }).click();
        await expect(mobile.albumDetails).toBeVisible({ timeout: 60000 });
        await expect(mobile.albumRows).toHaveCount(album.songs.length, { timeout: 60000 });
        for (const song of album.songs) await expect(mobile.albumRows.filter({ hasText: song })).toHaveCount(1);
        await page.keyboard.press('Escape');
        await expect(mobile.albumDetails).toBeHidden();
      }
    },
  };
}

const APART = [BONUS_JOIN_MAIN, BONUS_JOIN_BONUS];
const JOINED = [{ title: BONUS_JOIN_MAIN.title, songs: [...BONUS_JOIN_MAIN.songs, ...BONUS_JOIN_BONUS.songs] }];

async function expectFilesInTheirFolders() {
  for (const album of APART) {
    const names = (await fs.readdir(path.join(fixture.owner, album.title))).filter(name => name.endsWith('.mp3')).sort();
    expect(names).toEqual(album.songs.map((_song, index) => `${String(index + 1).padStart(2, '0')}.mp3`));
  }
}

test('FTC-MBID-034 a bonus disc joins its album: one card, one song list, kept by a reload and a rescan', tag,
  async ({ page, galleryActions, appBarActions, stepLogger }) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    await stepLogger.step('Before the join the artist has two albums, each with its own songs', () => albums.expectAlbums(APART));
    await stepLogger.step('The join is decided, and the next scan lets the app apply it', async () => {
      await recordBonusJoin(fixture);
      await rescan(galleryActions, appBarActions);
    });
    await stepLogger.step('One album is left, and Album Details lists the album songs and the bonus songs', async () => {
      await albums.expectAlbums(JOINED, { timeout: 180000 });
    });
    await stepLogger.step('A reload keeps the one album', async () => {
      await page.reload();
      await albums.expectAlbums(JOINED);
    });
    await stepLogger.step('A full rescan keeps the one album, and no file left its folder', async () => {
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(JOINED);
      await expectFilesInTheirFolders();
    });
  });

test('FTC-MBID-035 Log History names the joined bonus files, and its Undo gives the bonus album its songs back for good', tag,
  async ({ page, galleryActions, appBarActions, settingsModalAppBarActions, utilityTabBarActions, utilityLogHistoryActions, stepLogger }) => {
    test.setTimeout(600000);
    const albums = artistAlbums({ page, galleryActions });
    const history = utilityLogHistoryActions.utilityLogHistoryTab;
    await stepLogger.step('The join is decided and applied: one album is left', async () => {
      await recordBonusJoin(fixture);
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(JOINED, { timeout: 180000 });
    });
    await stepLogger.step('Log History holds the join, naming the album and the bonus files by name only', async () => {
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('log-history');
      await utilityLogHistoryActions.waitForReady();
      await utilityLogHistoryActions.selectEntryByAction('Bonus songs joined to album', { timeout: 60000 });
      await expect(history.activeListItem).toHaveCount(1);
      await expect(history.detail).toContainText(BONUS_JOIN_MAIN.title);
      await expect(history.detail).toContainText(`File names: ${BONUS_JOIN_BONUS.files.join(', ')}`);
      await expect(history.detail).not.toContainText(fixture.owner);
      await expect(history.undoWrite).toBeEnabled({ timeout: 60000 });
    });
    await stepLogger.step('Undo is recorded on the entry', async () => {
      await history.undoWrite.click();
      await expect(history.undoneBadge).toBeVisible({ timeout: 60000 });
      await expect(history.undoWrite).toHaveCount(0);
    });
    await stepLogger.step('The bonus album is back with exactly its own songs, and the main album with its own', async () => {
      await albums.expectAlbums(APART, { timeout: 120000 });
    });
    await stepLogger.step('A full rescan does not join them again, and no file left its folder', async () => {
      await rescan(galleryActions, appBarActions);
      await albums.expectAlbums(APART);
      await expectFilesInTheirFolders();
    });
  });
