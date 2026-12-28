// FTC-MBID-062: a list on MusicBrainz names an album, not an edition of it. Of two local editions of one listed album
// the list shows the one nearest to the original release, through the real UI: one in the tree, one card in the
// list's gallery and in the search by the list's name. The other edition is a tab of its Album Details, which names
// no list there. When the shown edition's files leave the library, the other one takes its place in the list.
import { randomUUID } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { TrackModal } from '../poms/trackModal.js';
import { createBonusJoinFixture, removeBonusJoinFixture } from '../helpers/bonusJoinFixture.js';
import { rememberRecentCoverMissesExcept } from '../helpers/rescanCoverPassScope.js';
import { listEditions, NORTH_EDITION, removeListedEditions, SOUTH_EDITION } from '../helpers/seriesEditionsFixture.js';
import { expectSeriesTreeAnswers } from '../helpers/seriesTreeFixture.js';

let fixture = null;
let list = null;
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
    fixture = await createBonusJoinFixture(`E2E Bonus Join ${randomUUID().replaceAll('-', '')}`,
      { main: NORTH_EDITION, bonus: SOUTH_EDITION });
  } finally {
    await managedAppLifecycle.restart();
  }
  // The rescan's cover lookup searches only this case's own albums.
  coverPassScope = await rememberRecentCoverMissesExcept({ trackPathPrefixes: [fixture.owner] });
  await rescan(galleryActions, appBarActions);
});

test.afterEach(async ({ managedAppLifecycle, galleryActions, appBarActions }) => {
  const scope = coverPassScope;
  coverPassScope = null;
  try {
    if (list) await removeListedEditions(list);
    list = null;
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

test('FTC-MBID-062 a list shows one edition of a listed album, the one nearest to the original, and the other after its files left', { tag: '@area:series' },
  async ({ appBarActions, galleryActions, managedAppLifecycle, navigationPanelActions, page, searchToolbarActions, stepLogger }) => {
    test.setTimeout(600000);
    list = await listEditions(fixture.artist);
    const mobile = new MobileLayoutPage(page);
    const modal = new TrackModal(page);
    const panel = navigationPanelActions.navigationPanel;
    const listRow = panel.seriesTreeItems.filter({ hasText: list.name });
    const expectSongs = async (edition) => {
      await expect(mobile.albumRows).toHaveCount(edition.songs.length, { timeout: 60000 });
      for (const song of edition.songs) {
        await expect(mobile.albumRows.filter({ has: page.getByText(song, { exact: true }) })).toHaveCount(1);
      }
    };
    const listLink = mobile.albumFeaturedInLine.getByRole('button', { name: list.name, exact: true });
    const openList = async (edition) => {
      await galleryActions.goto('/albums');
      await galleryActions.waitForGalleryReady();
      await expectSeriesTreeAnswers(page, expect);
      await navigationPanelActions.setArtistTreeFolded(false);
      await navigationPanelActions.revealLibraryViewButton(panel.seriesViewButton);
      await panel.seriesViewButton.click();
      await expect(listRow).toBeVisible({ timeout: 60000 });
      // The tree counts one album of the list.
      await expect.poll(async () => (await listRow.innerText()).replace(list.name, '').trim()).toBe('1');
      await listRow.click();
      await expect(mobile.galleryBar).toHaveAttribute('data-gallery-context-kind', 'series', { timeout: 60000 });
      await expect(mobile.galleryContextName).toHaveText(list.name);
      await expect(mobile.galleryCards).toHaveCount(1, { timeout: 60000 });
      await expect(mobile.galleryCardTitles).toHaveText([edition.title]);
      await expect(mobile.galleryCards.first()).toBeInViewport();
      await expect.poll(async () => (await mobile.readGalleryHeaderLayout()).subLine).toMatch(/(?:^|\D)1 album(?!s)/u);
    };
    const openAlbum = async (edition) => {
      await mobile.galleryCardTitles.first().click();
      await expect(mobile.albumDetails).toBeVisible({ timeout: 60000 });
      await expectSongs(edition);
      await expect(listLink).toBeVisible();
    };

    await stepLogger.step('The list holds one album: the edition with the original release\'s songs', () => openList(NORTH_EDITION));
    await stepLogger.step('Its Album Details names the list; the other edition is a tab with its own songs and no list', async () => {
      await openAlbum(NORTH_EDITION);
      await expect(modal.releaseTabs).toHaveCount(2);
      const shown = await modal.releaseTabs.evaluateAll((tabs) => tabs.findIndex((tab) => tab.getAttribute('aria-selected') === 'true'));
      await modal.releaseTabs.nth(1 - shown).click();
      await expectSongs(SOUTH_EDITION);
      await expect(mobile.albumFeaturedInLine).toHaveCount(0);
      await modal.releaseTabs.nth(shown).click();
      await expectSongs(NORTH_EDITION);
      await expect(listLink).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(mobile.albumDetails).toBeHidden();
    });
    await stepLogger.step('A search by the list\'s name finds that edition alone', async () => {
      await searchToolbarActions.search(list.name, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(list.name);
      await expect(mobile.galleryCardTitles).toHaveText([NORTH_EDITION.title], { timeout: 60000 });
    });
    await stepLogger.step('The shown edition\'s files leave the library: the list shows the other edition, and its page names the list', async () => {
      await managedAppLifecycle.stop();
      try {
        await fs.rm(path.join(fixture.owner, NORTH_EDITION.title), { recursive: true });
      } finally {
        await managedAppLifecycle.restart();
      }
      await rescan(galleryActions, appBarActions);
      await openList(SOUTH_EDITION);
      await openAlbum(SOUTH_EDITION);
    });
  });
