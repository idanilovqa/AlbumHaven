import { expect, test } from '../support/baseFixtures.js';
import { seedMusicBrainzCorrections } from '../helpers/musicbrainzCorrectionsFixture.js';

// The Edits Queue's filter, through the real UI: a queue of several kinds, two of them short ones of three applied
// changes each. A state and a section chosen in the menu list exactly those changes, in Grouped and in Flat, with the
// numbers the menu showed; "Undo all shown" undoes those and no other; they are then found under "Undone"; and
// clearing the filter lists the whole queue again, as a reload does.
const CHOSEN = { kind: 'spacing', name: 'Spacing only' };
const OTHER = { kind: 'punctuation', name: 'Punctuation and symbols' };
const CHANGES = 3;

test('FTC-MBID-071 the Edits Queue filter lists exactly the changes of the chosen state and section with the numbers its menu shows, in Grouped and Flat; Undo all shown undoes only those, which are then listed under Undone; Clear filter lists the whole queue again, and so does a reload of the page', { tag: '@area:tag-edit' }, async ({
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
  const badges = (label) => Array.from({ length: CHANGES }, () => label);

  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('edits-queue');
  await utilityEditsQueueActions.waitForFirstChanges();
  const kindsListed = await tab.kindGroups.count();
  expect(kindsListed, 'the queue lists several kinds').toBeGreaterThan(2);

  let undoneBefore = 0;
  await stepLogger.step('The menu offers the states and the sections, each with its number', async () => {
    await utilityEditsQueueActions.openFilter();
    undoneBefore = await utilityEditsQueueActions.readFilterNumber('Undone');
    expect(await utilityEditsQueueActions.readFilterNumber('Applied'), 'the applied changes').toBeGreaterThan(2 * CHANGES);
    expect(await utilityEditsQueueActions.readFilterNumber('Approval needed'), 'the waiting changes').toBeGreaterThan(0);
    expect(await utilityEditsQueueActions.readFilterNumber(CHOSEN.name)).toBe(CHANGES);
    expect(await utilityEditsQueueActions.readFilterNumber(OTHER.name)).toBe(CHANGES);
  });

  await stepLogger.step('A state and a section list exactly their changes, and the menu stays open between the picks', async () => {
    await utilityEditsQueueActions.pickFilter('Applied');
    await expect(tab.filterMenu, 'a pick leaves the menu open for the next one').toBeVisible();
    await utilityEditsQueueActions.pickFilter(CHOSEN.name);
    expect(await utilityEditsQueueActions.readFilterNumber('Applied'), 'the state counts within the chosen section').toBe(CHANGES);
    await utilityEditsQueueActions.closeFilter();
    await expect(tab.rows).toHaveCount(CHANGES, { timeout: 30000 });
    await expect(tab.kindRows(CHOSEN.kind)).toHaveCount(CHANGES);
    await expect(tab.kindGroups, 'no other kind is listed').toHaveCount(1);
    await expect(tab.stateBadges).toHaveText(badges('Applied'));
    await expect(tab.filteredLine).toContainText(`Applied · ${CHOSEN.name}`);
    await expect(tab.filteredLine).toContainText(`${CHANGES} changes.`);
  });

  await stepLogger.step('Flat lists the same changes under the filter', async () => {
    await utilityEditsQueueActions.switchView('Flat');
    await expect(tab.rows).toHaveCount(CHANGES, { timeout: 30000 });
    await expect(tab.stateBadges).toHaveText(badges('Applied'));
    await expect(tab.filteredLine).toContainText(`Applied · ${CHOSEN.name}`);
    await utilityEditsQueueActions.switchView('Grouped');
    await expect(tab.kindRows(CHOSEN.kind)).toHaveCount(CHANGES, { timeout: 30000 });
  });

  await stepLogger.step('Undo all shown undoes the listed changes, which leave the list of the applied ones', async () => {
    await expect(tab.undoSelectionButton).toHaveText('Undo all shown');
    await tab.undoSelectionButton.click();
    await expect(tab.rows).toHaveCount(0, { timeout: 120000 });
    await expect(tab.decidingProgress).toHaveCount(0, { timeout: 120000 });
  });

  await stepLogger.step('They are listed under Undone, with that number in the menu', async () => {
    await utilityEditsQueueActions.openFilter();
    await utilityEditsQueueActions.pickFilter('Applied');
    await utilityEditsQueueActions.pickFilter('Undone');
    expect(await utilityEditsQueueActions.readFilterNumber('Undone')).toBe(CHANGES);
    expect(await utilityEditsQueueActions.readFilterNumber('Applied'), 'none of the section is applied any more').toBe(0);
    await utilityEditsQueueActions.closeFilter();
    await expect(tab.kindRows(CHOSEN.kind)).toHaveCount(CHANGES, { timeout: 30000 });
    await expect(tab.rows).toHaveCount(CHANGES);
    await expect(tab.stateBadges).toHaveText(badges('Undone'));
    await expect(tab.filteredLine).toContainText(`Undone · ${CHOSEN.name}`);
  });

  await stepLogger.step('Clear filter lists the whole queue again, and the other section kept its applied changes', async () => {
    await tab.filterClearButton.click();
    await expect(tab.filteredLine).toHaveCount(0);
    await expect(tab.kindGroups).toHaveCount(kindsListed, { timeout: 30000 });
    await tab.kindSummary(OTHER.kind).scrollIntoViewIfNeeded();
    await expect(tab.kindRows(OTHER.kind)).toHaveCount(CHANGES, { timeout: 30000 });
    await expect(tab.kindGroup(OTHER.kind).locator('[data-cdt-column="actions"] .ui-status-badge')).toHaveText(badges('Applied'));
    await utilityEditsQueueActions.openFilter();
    expect(await utilityEditsQueueActions.readFilterNumber(OTHER.name)).toBe(CHANGES);
    expect(await utilityEditsQueueActions.readFilterNumber('Undone')).toBe(undoneBefore + CHANGES);
    await utilityEditsQueueActions.closeFilter();
  });

  await stepLogger.step('A filter is not kept over a reload: the page opens on the whole queue', async () => {
    await utilityEditsQueueActions.openFilter();
    await utilityEditsQueueActions.pickFilter('Undone');
    await utilityEditsQueueActions.closeFilter();
    await expect(tab.filteredLine).toContainText('Undone');
    await page.reload();
    await galleryActions.waitForGalleryReady();
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await utilityEditsQueueActions.waitForFirstChanges();
    await expect(tab.filteredLine).toHaveCount(0);
    await expect(tab.kindGroups).toHaveCount(kindsListed, { timeout: 30000 });
  });
});
