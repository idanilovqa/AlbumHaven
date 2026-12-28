import { randomUUID } from 'node:crypto';
import { expect, test } from '../support/baseFixtures.js';
import { SaveCardFrames } from '../poms/saveCardFrames.js';
import { GalleryStructureFrames } from '../poms/galleryStructureFrames.js';
import { expectShownWithinBudgetAndKept } from '../helpers/editTagsFrameExpectations.js';
import {
  albumFilenames, createSaveCardsFixture, makeFixtureFilesUnwritable, makeFixtureFilesWritable, readFixtureFileStamps,
  removeSaveCardsFixture,
} from '../helpers/saveCardsFixture.js';
import {
  holdFoldDecision, holdFoldDecisionThenOutdateIt, holdSaveBeforeMediaWrite, holdStructuralSavePersistence,
} from '../helpers/structuralSavePollWindowHelpers.js';
import { rescanForNextCase } from '../helpers/libraryForNextCase.js';

// Owner, 2026-11-22: cards change 150 ms after the Save click, with 200 ms of grace.
const BUDGET_MS = 150 + 200;
const SAVE_PATH = '**/utilities/edit-tags';
const SAVED_NOTICE = /^Saved changes to \d+ tracks? in “.+”\.$/u;
const RUNNING_NOTICE = /^Updating \d+ tracks? in “.+”\.$/u;
const TWIN = 'Twin Release';
// After TWIN by name: a scan numbers albums by name, and an equal-size fold keeps the older album's card.
const OTHER = 'Unrelated Release';
const NEW = 'Brand New Release';
// Album keys keep accents while duplicate identities fold them: this name folds into TWIN.
const COPY = 'Twin Réléase';

let ownedFixture;
let persistenceGate;
let saveGate;
let decisionGate;

async function rescan({ galleryActions, appBarActions }) {
  await galleryActions.goto();
  await galleryActions.waitForGalleryReady();
  await appBarActions.triggerFullRescanAndWait();
  await appBarActions.waitForScanAndCoverRefreshIdle();
}

async function openLibrary(fixtures, albums) {
  await fixtures.managedAppLifecycle.stop();
  try {
    ownedFixture = await createSaveCardsFixture(`E2E Save Cards ${randomUUID().replaceAll('-', '')}`, albums);
  } finally {
    await fixtures.managedAppLifecycle.restart();
  }
  await rescan(fixtures);
  await openArtist(fixtures.galleryActions);
}

async function openArtist(galleryActions) {
  await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ownedFixture.artist)}`);
  await galleryActions.waitForGalleryReady();
}

test.afterEach(async ({ galleryActions, appBarActions }) => {
  await decisionGate?.dispose();
  decisionGate = null;
  await saveGate?.dispose();
  saveGate = null;
  await persistenceGate?.dispose();
  persistenceGate = null;
  try {
    if (ownedFixture) await removeSaveCardsFixture(ownedFixture);
  } finally {
    ownedFixture = null;
  }
  // No restart: the functional app's cover-cache seeder refuses to start over a folded pair of albums.
  await rescanForNextCase({ galleryActions, appBarActions });
});

async function holdSave() {
  saveGate = await holdSaveBeforeMediaWrite();
}

// A fast click: the confirmation is clicked as soon as it can be, never after the decision.
async function clickSave({ page, galleryActions, tagEditorActions }, album, edit, { copyIndex, holdOnceOpen } = {}) {
  await galleryActions.openAlbumTagEditorFromContextMenu(album);
  if (copyIndex === undefined) {
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectAllTracks();
  } else {
    // With the pair's marker, the folded card lists one copy; naming its files proves which.
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    await tagEditorActions.selectTracksByFilenames(albumFilenames(copyIndex));
  }
  // Only now: album details read the table these holds lock, so a hold taken earlier keeps the editor shut.
  if (holdOnceOpen) decisionGate = await holdOnceOpen();
  await edit(tagEditorActions);
  const frames = new SaveCardFrames(page);
  await frames.start();
  const { tagEditor } = tagEditorActions;
  await tagEditor.applyButton.click();
  await tagEditor.confirmButton.click();
  return frames;
}

// A Full Rescan marks more albums than a request evaluates inline, so a scanned pair's marker follows
// the index's background pass: a precondition here, not what any of these cases is about.
async function waitForSeededPair(galleryActions, album = TWIN) {
  const { albumCard } = galleryActions.galleryPage;
  await expect.poll(async () => {
    await openArtist(galleryActions);
    return albumCard.duplicateMarkerByAlbumName(album).count();
  }, { timeout: 60000, intervals: [1000, 2000, 5000] }).toBe(1);
}

const renameTo = album => actions => actions.setAlbumName(album);

// Shown within the budget, and never anything else in a later frame; returns when it was first shown.
async function expectFromTheClick(frames, albums, { within = BUDGET_MS, note = '' } = {}) {
  const wanted = JSON.stringify([...albums].sort());
  const shows = frame => JSON.stringify(frame.albums) === wanted;
  await expect.poll(async () => (await frames.read()).at(-1)?.at ?? 0).toBeGreaterThan(within + 500);
  const seen = await frames.read();
  const first = seen.findIndex(shows);
  expect(first, `No frame showed ${wanted}; the last showed ${JSON.stringify(seen.at(-1)?.albums)}.`)
    .toBeGreaterThanOrEqual(0);
  expect(seen[first].at, `The cards changed too long after the Save click.${note}`).toBeLessThanOrEqual(within);
  expect(seen.slice(first).filter(frame => !shows(frame)), 'A later frame went back on the change.').toEqual([]);
  return seen[first].at;
}

async function finishSave(page) {
  const response = page.waitForResponse(SAVE_PATH);
  await saveGate.release();
  saveGate = null;
  const saved = await response;
  expect((await saved.json()).save_task_status).toBe('completed');
}

async function expectKeptThroughCompletion(frames, page, albums, options) {
  await expectFromTheClick(frames, albums, options);
  await finishSave(page);
  await expectFromTheClick(frames, albums, options);
  await frames.stop();
}

test.describe('Cards change at Save', () => {
  test.describe.configure({ timeout: 240000 });

  test("FTC-TAGS-034 Save removes an album's card within 350 ms of the click, while the files are still being written, when no second album remains", { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [TWIN, OTHER]);
    await holdSave();
    const frames = await clickSave({ page, galleryActions, tagEditorActions }, OTHER, renameTo(TWIN));
    await expectKeptThroughCompletion(frames, page, [TWIN]);
  });

  test("FTC-TAGS-035 Save shows a new or renamed album's card within 350 ms of the click, while the files are still being written", { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [TWIN, OTHER]);
    await holdSave();
    // SAVED-ON-ACCEPT (owner, 11-24): the card's track count is right from its first frame, and the save says
    // Saved when the server accepts it.
    const structure = new GalleryStructureFrames(page);
    await structure.start();
    const notices = await tagEditorActions.tagEditor.startRepairAlertLifecycleObservation();
    const frames = await clickSave({ page, galleryActions, tagEditorActions }, OTHER, renameTo(NEW));
    await expectKeptThroughCompletion(frames, page, [TWIN, NEW]);
    const cardCounts = frame => frame.sections.flatMap(({ blocks }) => blocks.flatMap(({ albums }) => albums))
      .sort(([left], [right]) => left.localeCompare(right));
    expectShownWithinBudgetAndKept((await structure.stop()).frames,
      frame => JSON.stringify(cardCounts(frame)) === JSON.stringify([[NEW, 2], [TWIN, 2]]), 'Both cards with 2 tracks');
    await expect(tagEditorActions.tagEditor.repairAlertMessage).toHaveText(SAVED_NOTICE);
    // UI-001: the save is acknowledged while it runs, then says Saved.
    const shown = (await notices.finish()).filter(sample => sample.visible && sample.shown).map(({ text }) => text);
    const saving = shown.findIndex(text => RUNNING_NOTICE.test(text));
    expect(saving, `The save was never acknowledged while it ran: ${JSON.stringify(shown)}`).toBeGreaterThanOrEqual(0);
    expect(shown.slice(saving).some(text => SAVED_NOTICE.test(text)), 'The save never said Saved.').toBe(true);
  });

  test('FTC-TAGS-036 A copy that a save folds into another album leaves the gallery at Save, and no frame shows both cards afterwards', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [TWIN, OTHER]);
    await holdSave();
    const frames = await clickSave({ page, galleryActions, tagEditorActions }, OTHER, renameTo(COPY));
    await expectKeptThroughCompletion(frames, page, [TWIN]);
    await expect(galleryActions.galleryPage.albumCard.duplicateMarkerByAlbumName(TWIN)).toBeVisible();
  });

  test('FTC-TAGS-037 A copy that a save unfolds gets its own card at Save', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [TWIN, COPY]);
    await waitForSeededPair(galleryActions);
    await expect(galleryActions.galleryPage.albumCard.cards).toHaveCount(1);
    await holdSave();
    const frames = await clickSave({ page, galleryActions, tagEditorActions }, TWIN, renameTo(NEW), { copyIndex: 0 });
    // The seed stores the pair as one album, so the copy left behind keeps that album and its stored title.
    await expectKeptThroughCompletion(frames, page, [NEW, TWIN]);
  });

  test('FTC-TAGS-038 Clicking Save before the fold is decided still updates every other card at once; only the fold follows, when its decision arrives', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [TWIN, OTHER]);
    await holdSave();
    const frames = await clickSave({ page, galleryActions, tagEditorActions }, OTHER, renameTo(COPY), {
      holdOnceOpen: holdFoldDecision,
    });
    await expectFromTheClick(frames, [TWIN, COPY]);
    const decidedAt = (await frames.read()).at(-1).at;
    await decisionGate.release();
    decisionGate = null;
    await expectKeptThroughCompletion(frames, page, [TWIN], { within: decidedAt + BUDGET_MS });
  });

  test('FTC-TAGS-039 A failed fold decision is shown readably, an outdated one is asked again, and neither waits for the save to finish to change cards', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [TWIN, OTHER, 'Third Release']);
    const { foldUncheckedNotice, repairAlertMessage } = tagEditorActions.tagEditor;
    const cardTitles = async () => (await galleryActions.galleryPage.albumCard.cards.locator(
      galleryActions.galleryPage.albumCard.titleButtonSelector,
    ).allTextContents()).map(name => name.trim()).sort();
    for (const [album, renamed, holdDecision, outdated, afterSave, owner] of [
      // Never answered: the decision's own time limit fails it. Once written, the saved copy folds into TWIN.
      [OTHER, COPY, holdFoldDecision, false, [TWIN, 'Third Release'], TWIN],
      // Outdated once while decided, then answered by the re-ask: the pair folds before the save is written.
      // The renamed album is the older of the equal-size pair, so the library keeps its card (hosted run
      // 46234986735: the save's committed folds put Twin Release and its copy into Twin Rélease).
      ['Third Release', 'Twin Rélease', holdFoldDecisionThenOutdateIt, true, ['Twin Rélease'], 'Twin Rélease'],
    ]) {
      await holdSave();
      const before = await cardTitles();
      const frames = await clickSave({ page, galleryActions, tagEditorActions }, album, renameTo(renamed), {
        holdOnceOpen: holdDecision,
      });
      // The copy keeps its card: nothing can say yet that it folds.
      await expectFromTheClick(frames, before.map(name => name.trim()).map(name => (name === album ? renamed : name)));
      if (outdated) {
        // Owner (2026-12-11, "Approve"): a commit landing while the fold is decided is asked about once
        // more, so the copy folds when that answer arrives, with no warning.
        // The other writer's change is made now, so the release after decidedAt is only its COMMIT.
        await decisionGate.prepare();
        const decidedAt = (await frames.read()).at(-1).at;
        const { committedAt } = await decisionGate.release();
        decisionGate = null;
        // Information only (run 51282626774): where the commit fell between the click and the change.
        const note = ` Save click ${await frames.clickedAtWallClock()}, decidedAt ${decidedAt.toFixed(1)} ms, `
          + `the release committed ${committedAt} (Postgres clock).`;
        const shownAt = await expectFromTheClick(frames, afterSave, { within: decidedAt + BUDGET_MS, note });
        // Information only, on a pass too, so repeated runs show how close each came to the budget.
        const margin = { decidedAtMs: decidedAt, shownAfterDecidedMs: shownAt - decidedAt, budgetMs: BUDGET_MS, committedAt };
        test.info().annotations.push({ type: 'fold-outdated-margin', description: JSON.stringify(margin) });
        console.log(`[fold-outdated-margin] ${JSON.stringify(margin)}`);
        await expect(foldUncheckedNotice).toHaveCount(0);
      } else {
        await expect(foldUncheckedNotice).toBeVisible();
        await decisionGate.dispose();
        decisionGate = null;
      }
      // The held save is still running, and its alert still says so.
      await expect(repairAlertMessage).toHaveText(RUNNING_NOTICE);
      await finishSave(page);
      // Owner (2026-11-29): once the save is written, its copy folds into its original at once, without a reload.
      const savedAt = (await frames.read()).at(-1).at;
      await expectFromTheClick(frames, afterSave, { within: savedAt + BUDGET_MS });
      await expect(galleryActions.galleryPage.albumCard.duplicateMarkerByAlbumName(owner)).toBeVisible();
      expect(await cardTitles()).toEqual([...afterSave].sort());
      await frames.stop();
    }
  });

  test('FTC-TAGS-040 A failed save puts cards, counts, markers and the artist tree back, and says why', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [TWIN, COPY]);
    const { albumCard } = galleryActions.galleryPage;
    const readCount = async () => (
      await galleryActions.galleryPage.readProductionVisibleAlbumObservation(ownedFixture.artist, [TWIN, COPY, NEW])
    ).albumCount;
    const movedArtist = `${ownedFixture.artist} moved`;
    const treeEntry = galleryActions.galleryPage.sidebarArtistEntriesNamed(movedArtist);
    await waitForSeededPair(galleryActions);
    await expect(albumCard.cards).toHaveCount(1);
    await expect(albumCard.duplicateMarkerByAlbumName(TWIN)).toBeVisible();
    const countBefore = await readCount();
    await makeFixtureFilesUnwritable(ownedFixture);
    await holdSave();
    const frames = await clickSave({ page, galleryActions, tagEditorActions }, TWIN, async (actions) => {
      // Both credits: an album still credited to the selected artist keeps a card in its view.
      await actions.setArtist(movedArtist);
      await actions.setAlbumArtist(movedArtist);
    }, { copyIndex: 0 });
    // The copy left behind keeps the stored album and its title.
    await expectFromTheClick(frames, [TWIN]);
    await expect(treeEntry).toBeVisible();

    const failed = page.waitForResponse(SAVE_PATH);
    await saveGate.release();
    saveGate = null;
    await failed;
    await expect(albumCard.cards).toHaveCount(1);
    await expect(albumCard.cardByAlbumName(TWIN)).toBeVisible();
    await expect(albumCard.duplicateMarkerByAlbumName(TWIN)).toBeVisible();
    await expect(treeEntry).toHaveCount(0);
    expect(await readCount()).toBe(countBefore);
    await expect(tagEditorActions.tagEditor.repairAlert).toBeVisible();
    await expect(tagEditorActions.tagEditor.repairAlert).toContainText(/read.only|permission|denied|could ?n.t (write|save)/iu);
    // E2: the failure links to Log History.
    await expect(tagEditorActions.tagEditor.repairAlertLogHistory).toBeVisible();
    // FAILED-SAVE-GALLERY / SMALL-EDITTAGS-DELAYED-FAILURE (owner): for 10 s after the failure, without a reload, the
    // album never re-splits in any frame, the tree never regains the moved artist and the editor never reopens.
    await tagEditorActions.expectEditorStaysClosed({ forMs: 10000 });
    await expectFromTheClick(frames, [TWIN]);
    await frames.stop();
    await expect(treeEntry).toHaveCount(0);
    expect(await readCount()).toBe(countBefore);
    await makeFixtureFilesWritable(ownedFixture);
  });

  test('FTC-TAGS-041 A page opened during a save shows the edited albums as the save will leave them', { tag: ['@area:tag-edit', '@runner-exclusive'] }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [TWIN, OTHER]);
    persistenceGate = await holdStructuralSavePersistence();
    const frames = await clickSave({ page, galleryActions, tagEditorActions }, OTHER, renameTo(COPY));
    await expectFromTheClick(frames, [TWIN]);
    const opened = await page.context().newPage();
    try {
      await opened.goto(page.url());
      const cards = opened.locator(galleryActions.galleryPage.albumCard.cardSelector);
      await expect(cards).toHaveCount(1);
      await expect(cards.first()).toContainText(TWIN);
      await expect(cards.filter({ hasText: OTHER })).toHaveCount(0);
    } finally {
      await opened.close();
      await persistenceGate.release();
      persistenceGate = null;
    }
  });

  test('FTC-TAGS-042 Save keeps the selected artist and gallery position while cards appear and disappear', { tag: '@area:tag-edit' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    const fillers = Array.from({ length: 24 }, (_, index) => `Filler ${String(index).padStart(2, '0')}`);
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [...fillers, TWIN, OTHER]);
    const { albumCard, galleryScroll } = galleryActions.galleryPage;
    await albumCard.cardByAlbumName(TWIN).scrollIntoViewIfNeeded();
    const selected = new URL(page.url()).searchParams.get('artist');
    // parity-check: allow-read-only-measurement-evaluate -- read the Gallery's scroll position
    const readPosition = () => galleryScroll.evaluate(element => element.scrollTop);
    const position = await readPosition();
    expect(position).toBeGreaterThan(0);
    await holdSave();
    await clickSave({ page, galleryActions, tagEditorActions }, TWIN, renameTo('A Renamed Release'));
    const expectKept = async () => {
      expect(new URL(page.url()).searchParams.get('artist')).toBe(selected);
      expect(Math.abs(await readPosition() - position)).toBeLessThanOrEqual(2);
    };
    await expect(albumCard.cardByAlbumName(TWIN)).toHaveCount(0, { timeout: BUDGET_MS });
    await expectKept();
    await finishSave(page);
    await expectKept();
  });

  // LIB-007 / SMALL-DUPLICATE-PAIR / FTC-TAGS-033 (owner, 11-01..11-15): two scanned copies of one release whose
  // album tags differ only in letter case and accents are one card with the Duplicate files marker, before and
  // after a reload; each copy keeps its own album tag, and showing them as one never rewrites a file.
  test('FTC-TAGS-055 two scanned copies whose album tags differ only in case and accents show as one card with the Duplicate files marker and keep their own tags', { tag: '@area:tag-edit' }, async ({
    page, managedAppLifecycle, galleryActions, appBarActions, tagEditorActions,
  }) => {
    const upper = "Non Al Denaro Non All'amore Nè Al Cielo";
    const lower = "Non al denaro non all'amore né al cielo";
    await openLibrary({ managedAppLifecycle, galleryActions, appBarActions }, [upper, lower]);
    const stamps = await readFixtureFileStamps(ownedFixture);
    const { albumCard } = galleryActions.galleryPage;
    await expect.poll(async () => {
      await openArtist(galleryActions);
      return albumCard.duplicateMarkers.count();
    }, { message: 'The scanned pair is one card with the marker.', timeout: 60000, intervals: [1000, 2000, 5000] }).toBe(1);
    for (const reload of [false, true]) {
      if (reload) {
        await page.reload();
        await galleryActions.waitForGalleryReady();
      }
      await expect(albumCard.cards).toHaveCount(1);
      await expect(albumCard.duplicateMarkers).toHaveCount(1);
    }
    const [shown] = await albumCard.visibleTitles.allTextContents();
    await galleryActions.openAlbumTagEditorFromContextMenu(shown.trim());
    await tagEditorActions.waitForOpen({ expectedTrackCount: 2 });
    // The card lists one copy; its files and its own album tag, exactly as tagged.
    const files = (await tagEditorActions.readSummary()).trackFilenames;
    const copyIndex = JSON.stringify(files) === JSON.stringify(albumFilenames(0)) ? 0 : 1;
    expect(files).toEqual(albumFilenames(copyIndex));
    await tagEditorActions.selectAllTracks();
    expect((await tagEditorActions.readEditableValues(['album'])).album).toBe([upper, lower][copyIndex]);
    await tagEditorActions.close();
    expect(await readFixtureFileStamps(ownedFixture), 'Showing the pair as one card rewrote a file.').toEqual(stamps);
  });
});
