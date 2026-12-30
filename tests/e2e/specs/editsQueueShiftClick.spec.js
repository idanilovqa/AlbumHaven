import { expect, test } from '../support/baseFixtures.js';
import {
  addLaterShiftClickChange,
  countShiftClickUndone,
  describeShiftClickChange,
  waitForLaterShiftClickChangeSearchable,
  createShiftClickFixture,
  removeShiftClickFixture,
  seedShiftClickChanges,
  waitForShiftClickChanges,
} from '../helpers/editsQueueShiftClickFixture.js';

// A Shift-click over a kind the page has read in part, through the real UI. The queue reads 50 changes of a kind at a
// time, so most of the first kind is unread when the range ends in the kind below. The numbers below are the whole
// queue's: the case runs in a job of its own.
const LONG = 330;
const FIRST = 2;
const DESELECTED = 5;
const UNREAD = 200;
const LAST = 3;
// From the first one held to the end of its kind, and the first ones of the kind below.
const SELECTED = LONG - FIRST + 1 + LAST;
let fixture = null;

test.afterEach(async ({ galleryActions, managedAppLifecycle }) => {
  if (!fixture) return;
  try {
    await managedAppLifecycle.stop();
    await removeShiftClickFixture(fixture);
  } finally {
    fixture = null;
    await managedAppLifecycle.restart();
    await galleryActions.goto();
    await galleryActions.waitForGalleryReady();
  }
});

test('FTC-MBID-052 a Shift-click across two kinds takes the changes the page has not read: Undo names their number, shows its progress and undoes each, and leaves a deselected change and one that came later as they are', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
  galleryActions,
  managedAppLifecycle,
  settingsModalAppBarActions,
  stepLogger,
  utilityEditsQueueActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420_000);
  await managedAppLifecycle.stop();
  try {
    fixture = createShiftClickFixture({ long: LONG });
    await seedShiftClickChanges(fixture);
  } finally {
    await managedAppLifecycle.restart();
  }
  await waitForShiftClickChanges(fixture);
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  const queue = utilityEditsQueueActions;
  const capitals = (number) => queue.changeRow('case', fixture.capitals(number).album, fixture.capitals(number).released);
  const spacing = (number) => queue.changeRow('spacing', fixture.spacing(number).album, fixture.spacing(number).released);

  await stepLogger.step('A row held in the long kind and a Shift-click in the kind below select everything between them', async () => {
    await settingsModalAppBarActions.openSettings();
    await utilityTabBarActions.openTab('edits-queue');
    await queue.expectLoaded();
    await queue.waitForUsable('case', { timeout: 120000 });
    expect(await queue.readKindSummary('case'), 'the long kind holds the seeded changes alone').toMatch(new RegExp(`(?<!\\d)${LONG}(?!\\d)`));
    await queue.holdToSelect(capitals(FIRST));
    await queue.expectSelectedCount(1);
    await queue.wheelToEnd(1);
    await queue.clickToSelect(spacing(LAST), { modifiers: ['Shift'] });
    await queue.expectSelectedCount(SELECTED);
    await queue.expectSelected(spacing(LAST), true);
    await queue.expectSelected(spacing(LAST + 1), false);
  });

  await stepLogger.step('A click takes one change out of the selection, and a change arrives after the page was read', async () => {
    await queue.wheelToEnd(-1);
    await queue.expectSelected(capitals(FIRST - 1), false);
    await queue.expectSelected(capitals(DESELECTED), true);
    await queue.clickToSelect(capitals(DESELECTED));
    await queue.expectSelected(capitals(DESELECTED), false);
    await queue.expectSelectedCount(SELECTED - 1);
    await addLaterShiftClickChange(fixture, UNREAD);
  });

  await stepLogger.step('Undo shows its progress over the changes the page had not read', async () => {
    const unread = await queue.undoSelectionWithProgress();
    expect(unread, 'the long kind was read in part').toBeGreaterThan(0);
    expect(unread, 'the changes that were read are not counted again').toBeLessThanOrEqual(LONG - 50);
    expect(await countShiftClickUndone(fixture), 'every selected change is undone, and no other').toBe(SELECTED - 1);
  });

  await stepLogger.step('The queue shows each selected change Undone; the one before, the deselected and the later one stay Applied', async () => {
    // A change the queue does not show fails with what the page lists and what the library holds of it.
    const expectState = async (kind, change, state) => {
      try {
        await queue.expectChangeState(kind, change.album, change.released, state);
      } catch (error) {
        const tab = queue.utilityEditsQueueTab;
        // parity-check: allow-read-only-measurement-evaluate -- describes what the page lists, for the failure's message
        const listed = await tab.tables.evaluate((tables, { kindGroup, kindLoading, row }) => ({
          inert: tables.hasAttribute('inert'),
          kinds: [...tables.querySelectorAll(kindGroup)].map((group) => (
            `${group.dataset.editsQueueKindGroup} ${group.querySelectorAll(row).length}`
            + `${group.querySelector(kindLoading) ? ' loading' : ''}`)),
          text: tables.innerText.slice(0, 600),
        }), tab.selectors).catch((failure) => `unreadable: ${failure.message}`);
        const stored = await describeShiftClickChange(fixture, change.album).catch((failure) => `unreadable: ${failure.message}`);
        throw new Error(`${error.message}\nSearch "${await tab.searchInput.inputValue().catch(() => '?')}" lists `
          + `${JSON.stringify(listed)}\nThe library holds: ${stored}`);
      }
    };
    await expectState('case', fixture.capitals(FIRST - 1), 'Applied');
    await expectState('case', fixture.capitals(FIRST), 'Undone');
    await expectState('case', fixture.capitals(DESELECTED), 'Applied');
    await waitForLaterShiftClickChangeSearchable(fixture, UNREAD);
    await queue.search(fixture.capitals(UNREAD).album);
    await expectState('case', fixture.capitals(UNREAD), 'Undone');
    await expectState('case', fixture.later(UNREAD), 'Applied');
    await queue.search(fixture.capitals(LONG).album);
    await expectState('case', fixture.capitals(LONG), 'Undone');
    await queue.search(fixture.spacing(LAST).album);
    await expectState('spacing', fixture.spacing(LAST), 'Undone');
    await queue.search(fixture.spacing(LAST + 1).album);
    await expectState('spacing', fixture.spacing(LAST + 1), 'Applied');
  });
});
