import { expect, test } from '../support/baseFixtures.js';
import { seedMusicBrainzCorrections } from '../helpers/musicbrainzCorrectionsFixture.js';

// The header of an Edits Queue section, through the real UI: a short section below others, so both its header and its
// changes are on screen while it closes and opens.
const KIND = 'spacing';
const NAME = 'Spacing only';
const CHANGES = 3;

test('FTC-UTIL-PROBLEMS-051 a section of the Edits Queue has its chevron left of its name, and closes and opens by mouse and keyboard without moving its header', { tag: '@area:tag-edit' }, async ({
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
  const header = tab.kindSummary(KIND);
  const rows = tab.kindRows(KIND);
  let open;
  const expectInPlace = async (step) => {
    const now = await utilityEditsQueueActions.readKindHeader(KIND);
    for (const part of ['header', 'title']) {
      for (const side of ['x', 'y']) {
        expect(Math.abs(now[part][side] - open[part][side]), `${step}: the ${part} stays in place (${side})`).toBeLessThanOrEqual(1);
      }
    }
  };
  const chevronTurn = async () => (await utilityEditsQueueActions.readKindHeader(KIND)).chevron.turned;

  await stepLogger.step('The queue lists an open section with its changes', async () => {
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.waitForFirstChanges();
    await expect.poll(async () => (await utilityEditsQueueActions.readOpenKinds()).filter(({ loading }) => loading).length,
      { message: 'every open section has its changes', timeout: 60000 }).toBe(0);
    await utilityEditsQueueActions.wheelUntilOnScreen(header);
    await expect(tab.kindTitle(KIND)).toHaveText(NAME);
    await expect(header).toHaveAttribute('aria-expanded', 'true');
    await expect(rows).toHaveCount(CHANGES);
  });

  await stepLogger.step('The chevron stands left of the name, beside it', async () => {
    open = await utilityEditsQueueActions.readKindHeader(KIND);
    expect(open.chevron.content, 'a chevron is drawn').toContain('\u203A');
    expect(open.chevron.width).toBeGreaterThan(0);
    expect(open.chevron.gap, 'the chevron ends before the name starts').toBeGreaterThanOrEqual(0);
    expect(open.chevron.gap, 'they stand side by side, not at the two ends of the line').toBeLessThanOrEqual(16);
  });

  await stepLogger.step('A click closes the section: its changes go, the chevron turns, and the header stays in place', async () => {
    await header.click();
    await expect(header).toHaveAttribute('aria-expanded', 'false');
    await expect(rows.filter({ visible: true })).toHaveCount(0);
    await expect.poll(chevronTurn).not.toBe(open.chevron.turned);
    await expectInPlace('closed by a click');
  });

  await stepLogger.step('Enter on the header opens it again with the same changes, in the same place', async () => {
    await header.focus();
    await page.keyboard.press('Enter');
    await expect(header).toHaveAttribute('aria-expanded', 'true');
    await expect(rows.filter({ visible: true })).toHaveCount(CHANGES);
    await expect.poll(chevronTurn).toBe(open.chevron.turned);
    await expectInPlace('opened by Enter');
  });

  await stepLogger.step('Space closes it too, and a click opens it', async () => {
    await page.keyboard.press('Space');
    await expect(header).toHaveAttribute('aria-expanded', 'false');
    await expect(rows.filter({ visible: true })).toHaveCount(0);
    await expectInPlace('closed by Space');
    await header.click();
    await expect(header).toHaveAttribute('aria-expanded', 'true');
    await expect(rows.filter({ visible: true })).toHaveCount(CHANGES);
    await expectInPlace('opened by a click');
  });
});
