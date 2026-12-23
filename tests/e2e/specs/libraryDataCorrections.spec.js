import { expect, test } from '../support/baseFixtures.js';
import { SettingsIntegrations } from '../poms/settingsIntegrations.js';
import {
  createUnreadableCreditFixture,
  readFixtureTrackArtists,
  removeUnreadableCreditFixture,
} from '../helpers/unreadableCreditFixture.js';

const UNREADABLE_REASON = 'Track artist unreadable — using album artist';

let ownedFixture;

test.beforeEach(async ({ appBarActions, galleryActions, managedAppLifecycle }) => {
  await managedAppLifecycle.stop();
  try {
    ownedFixture = await createUnreadableCreditFixture();
  } finally {
    await managedAppLifecycle.restart();
  }
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
});

test.afterEach(async ({ appBarActions, galleryActions, librarySettingsActions, managedAppLifecycle, settingsModalAppBarActions }) => {
  try {
    // The setting belongs to the whole library: always leave it at its default.
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await librarySettingsActions.open();
    await librarySettingsActions.chooseDataCorrectionsMode('Display only');
    await librarySettingsActions.save();
    await settingsModalAppBarActions.closeSettings();
    await appBarActions.waitForScanAndCoverRefreshIdle();
    if (ownedFixture) await removeUnreadableCreditFixture(ownedFixture);
    ownedFixture = null;
    await appBarActions.triggerFullRescanAndWait();
    await appBarActions.waitForScanAndCoverRefreshIdle();
  } finally {
    ownedFixture = null;
    await managedAppLifecycle.stop();
    await managedAppLifecycle.restart();
  }
});

async function expectAlbumUnderOwner({ galleryActions, navigationPanelActions, searchToolbarActions }) {
  const owner = ownedFixture.ownerName;
  await galleryActions.goto('/');
  await galleryActions.waitForGalleryReady();
  await searchToolbarActions.search(ownedFixture.album, { submitWithEnter: true });
  await navigationPanelActions.waitForSidebarSelection(owner);
  await galleryActions.waitForSelectedArtistGallery(owner, { queryValue: ownedFixture.album });
  expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(owner);
  await expect.poll(() => galleryActions.readAlbumCardCount({ artist: owner, album: ownedFixture.album }),
    { message: 'the album is shown under its readable album artist', timeout: 15000 }).toBe(1);
  const artists = await navigationPanelActions.readRuntimeSidebarArtistNames();
  expect(artists).toContain(owner);
  expect(artists).not.toContain('??');
}

async function readProblematicAlbum({ settingsModalAppBarActions, utilityTabBarActions, utilityProblematicFilesActions }) {
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('problematic-files');
  await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
  await utilityProblematicFilesActions.search(ownedFixture.album);
  await utilityProblematicFilesActions.waitForSearchResults(ownedFixture.album);
  const summary = await utilityProblematicFilesActions.selectAlbumByTitle(ownedFixture.album);
  return { summary, rows: await utilityProblematicFilesActions.readDetectedTrackRows() };
}

test(
  'FTC-LIBRARY-CORRECTIONS-001 an unreadable track artist shows the album artist, is a problem, and Write in tags fixes the tags',
  { tag: '@area:tag-edit' },
  async ({
    page, galleryActions, librarySettingsActions, navigationPanelActions, searchToolbarActions,
    settingsModalAppBarActions, stepLogger, utilityLogHistoryActions, utilityProblematicFilesActions, utilityTabBarActions,
  }) => {
    test.setTimeout(600000);
    const browse = { galleryActions, navigationPanelActions, searchToolbarActions };
    const problems = { settingsModalAppBarActions, utilityTabBarActions, utilityProblematicFilesActions };
    const unreadable = ownedFixture.files.map(() => ['??']);
    const corrected = ownedFixture.files.map(() => [ownedFixture.ownerName]);

    await stepLogger.step('Display only: the album sits under its readable artist and no "??" artist exists', async () => {
      await expectAlbumUnderOwner(browse);
      expect(await readFixtureTrackArtists(ownedFixture)).toEqual(unreadable);
    });

    await stepLogger.step('Problematic Files flags every file with the unreadable track artist', async () => {
      const { summary, rows } = await readProblematicAlbum(problems);
      expect(summary.problemReasons).toContain(UNREADABLE_REASON);
      expect(rows.map((row) => row.filename).sort()).toEqual(ownedFixture.files.map((file) => file.filename).sort());
      expect(rows.every((row) => row.reasons.includes(UNREADABLE_REASON))).toBe(true);
      await settingsModalAppBarActions.closeSettings();
    });

    await stepLogger.step('Library settings shows Library Data Corrections as its last section, Display only chosen', async () => {
      await settingsModalAppBarActions.openSettings();
      await librarySettingsActions.open();
      expect(await librarySettingsActions.readDataCorrections()).toEqual({
        heading: 'Library data corrections',
        description: 'Corrects text metadata across your whole library.',
        options: [
          { label: 'Display only', checked: true, disabled: false },
          { label: 'Write in tags', checked: false, disabled: false },
        ],
        lastSection: true,
      });
      expect(await readFixtureTrackArtists(ownedFixture)).toEqual(unreadable);
    });

    // Diagnostic order: History opens before the writer records the entry, so the page must offer new activity.
    await stepLogger.step('Write in tags, saved, History opened at once: the entry is not listed yet', async () => {
      await librarySettingsActions.chooseDataCorrectionsMode('Write in tags');
      await librarySettingsActions.save();
      await utilityTabBarActions.openTab('log-history');
      await utilityLogHistoryActions.waitForReady();
      expect(await utilityLogHistoryActions.readVisibleHistoryText()).not.toContain(ownedFixture.album);
    });

    await stepLogger.step('The app writes the album artist into each file', async () => {
      await expect.poll(() => readFixtureTrackArtists(ownedFixture),
        { message: 'the corrected track artist is written into every file', timeout: 300000, intervals: [5000] }).toEqual(corrected);
    });

    await stepLogger.step('History records the automatic correction like any tag edit', async () => {
      let refreshes = 0;
      await expect.poll(async () => {
        if (await utilityLogHistoryActions.utilityLogHistoryTab.newActivityNotice.isVisible()) {
          refreshes += 1;
          stepLogger.note(`New activity notice shown; pressing Refresh (${refreshes})`);
        }
        return utilityLogHistoryActions.readHistoryTextTakingNewActivity();
      }, { message: 'History lists the corrected album', timeout: 60000 }).toContain(ownedFixture.album);
      stepLogger.note(`History lists the album after ${refreshes} Refresh press(es)`);
      expect(refreshes, 'the entry came through the page offering new activity').toBeGreaterThan(0);
      await settingsModalAppBarActions.closeSettings();
    });

    await stepLogger.step('The setting is kept, the album still shows under its artist, and the problem is gone', async () => {
      await settingsModalAppBarActions.openSettings();
      await librarySettingsActions.open();
      expect((await librarySettingsActions.readDataCorrections()).options.map((option) => option.checked)).toEqual([false, true]);
      await settingsModalAppBarActions.closeSettings();
      await expectAlbumUnderOwner(browse);
      // The album keeps its other problem (it has no cover art), so it stays listed without this one.
      await utilityProblematicFilesActions.waitForServerListing(ownedFixture.album, (items) => (
        items.length === 1 && !(items[0].problem_reasons || []).includes(UNREADABLE_REASON)
      ));
      const { summary, rows } = await readProblematicAlbum(problems);
      expect(summary.problemReasons).not.toContain(UNREADABLE_REASON);
      expect(rows.filter((row) => row.reasons.includes(UNREADABLE_REASON))).toEqual([]);
      await settingsModalAppBarActions.closeSettings();
    });

    // Owner (SETTINGS-CORRECTIONS-RESET): another Library settings save, after a reload, must not put the
    // corrections back to Display only.
    await stepLogger.step('Another Library settings save after a reload keeps Write in tags', async () => {
      const integrations = new SettingsIntegrations(page);
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await librarySettingsActions.open();
      await librarySettingsActions.save();
      expect((await integrations.readSettings()).metadata_corrections).toBe('write_tags');
      await settingsModalAppBarActions.closeSettings();
      await settingsModalAppBarActions.openSettings();
      await librarySettingsActions.open();
      expect((await librarySettingsActions.readDataCorrections()).options.map((option) => option.checked)).toEqual([false, true]);
      await settingsModalAppBarActions.closeSettings();
    });
  },
);
