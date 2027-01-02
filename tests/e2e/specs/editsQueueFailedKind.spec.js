import { expect, test } from '../support/baseFixtures.js';
import { refuseEditsQueueKinds } from '../helpers/editsQueueReadFaults.js';
import { seedMusicBrainzCorrections } from '../helpers/musicbrainzCorrectionsFixture.js';

// Two short kinds under the Edits Queue's long ones, each of three changes, whose rows the page reads after it opened.
// The database refuses the first one's first read, and every read of the other until it is allowed again.
const FAILS_ONCE = 'punctuation';
const KEEPS_FAILING = 'spacing';
const CHANGES = 3;

test('FTC-MBID-063 a kind of the Edits Queue whose read fails once fills in by itself without a message, and one that keeps failing says so in its place with Try again, which brings its changes once they can be read', { tag: '@area:tag-edit' }, async ({
  galleryActions,
  managedAppLifecycle,
  page,
  settingsModalAppBarActions,
  stepLogger,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await managedAppLifecycle.stop();
  try {
    await seedMusicBrainzCorrections({ listedAlbums: 0, syntheticAlbums: 300 });
  } finally {
    await managedAppLifecycle.restart();
  }
  const tab = utilityEditsQueueActions.utilityEditsQueueTab;
  const answers = [];
  page.on('response', (response) => {
    const [, kind] = new URL(response.url()).pathname.match(/\/corrections\/edits\/(\w+)$/u) || [];
    if (kind) answers.push({ kind, status: response.status() });
  });
  const refused = (kind) => answers.filter((answer) => answer.kind === kind && answer.status === 503).length;
  // Counted at once: a message that is shown leaves again by itself.
  const expectNoMessage = async (when) => expect(await tab.toasts.count(), `no message ${when}`).toBe(0);

  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  const faults = await refuseEditsQueueKinds({ [FAILS_ONCE]: 1, [KEEPS_FAILING]: null });
  try {
    await settingsModalAppBarActions.openSettings();
    const loadingLines = await utilityEditsQueueActions.watchLoadingLines();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.waitForFirstChanges();

    await stepLogger.step('The kind refused once shows its changes, and nothing says it failed', async () => {
      await tab.kindSummary(FAILS_ONCE).scrollIntoViewIfNeeded();
      await expect(tab.kindRows(FAILS_ONCE)).toHaveCount(CHANGES, { timeout: 30000 });
      expect(await loadingLines(), 'one text from the click to the last rows').toEqual(['Loading the Edits Queue…']);
      await expectNoMessage('for a read that failed once');
      expect(refused(FAILS_ONCE), 'its first read was refused').toBe(1);
      await expect(tab.kindReadAgainButton(FAILS_ONCE)).toHaveCount(0);
    });

    await stepLogger.step('The kind that keeps failing says so in its place, with Try again', async () => {
      await tab.kindSummary(KEEPS_FAILING).scrollIntoViewIfNeeded();
      await expect(tab.kindReadAgainButton(KEEPS_FAILING)).toBeVisible({ timeout: 30000 });
      await expectNoMessage('for a read that keeps failing');
      await expect(tab.kindGroup(KEEPS_FAILING)).toContainText('These changes could not be loaded.');
      await expect(tab.kindGroup(KEEPS_FAILING).locator(tab.selectors.kindLoading)).toHaveCount(0);
      await expect(tab.kindRows(KEEPS_FAILING)).toHaveCount(0);
      expect(refused(KEEPS_FAILING), 'it was tried once more before that').toBe(2);
    });

    await stepLogger.step('Try again while it still fails says the same again, and no message is shown', async () => {
      await tab.kindReadAgainButton(KEEPS_FAILING).click();
      await expect(tab.kindReadAgainButton(KEEPS_FAILING)).toHaveCount(0);
      await expect(tab.kindReadAgainButton(KEEPS_FAILING)).toBeVisible({ timeout: 30000 });
      await expectNoMessage('for Try again');
      expect(refused(KEEPS_FAILING)).toBe(4);
    });

    await stepLogger.step('Try again once it can be read shows its changes, and the line is gone', async () => {
      await faults.allow(KEEPS_FAILING);
      await tab.kindReadAgainButton(KEEPS_FAILING).click();
      await expect(tab.kindRows(KEEPS_FAILING)).toHaveCount(CHANGES, { timeout: 30000 });
      await expect(tab.kindReadAgainButton(KEEPS_FAILING)).toHaveCount(0);
      await expect(tab.kindGroup(KEEPS_FAILING)).not.toContainText('could not be loaded');
      await expectNoMessage('after it was read');
      await expect(tab.kindRows(FAILS_ONCE), 'the other kind keeps its changes').toHaveCount(CHANGES);
    });
  } finally {
    await faults.remove();
  }
});
