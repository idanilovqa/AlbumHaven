import { expect, test } from '../support/baseFixtures.js';
import { GalleryRegressions } from '../poms/galleryRegressions.js';
import {
  INTERVIEW_ALBUM,
  LIBRARY_WIDE_LOOSE_TRACKS as LIBRARY_WIDE,
  RARITY_ALBUM,
  RARITY_ARTIST,
  RARITY_TRACK,
  RARITY_YEAR,
} from '../helpers/looseTracksScenario.js';

// Text the app shows highlights with the mouse and copies: gallery cards, Album Details and track rows. Rows that a
// press, hold or drag selects (Loose Tracks, the Edits Queue) keep those gestures where the press starts off the text,
// and a click still opens or selects what it did.

// Drags with real mouse events from the first character of `text` to its last, inside `scope`.
async function dragAcross(ui, scope, text) {
  const { page } = ui;
  const box = await ui.textSpan(scope, text);
  expect(box, `"${text}" is drawn`).not.toBeNull();
  await page.mouse.move(box.x0, box.y);
  await page.mouse.down();
  for (let step = 1; step <= 8; step += 1) await page.mouse.move(box.x0 + ((box.x1 - box.x0) * step) / 8, box.y);
  await page.mouse.up();
}

const selectedText = async ui => (await ui.selection()).trim();

// A point on a row's own space, right of its title text.
async function offTextPoint(ui, row) {
  const rowBox = await row.boundingBox();
  return { x: await ui.titleTextRight(row) + 24, y: rowBox.y + rowBox.height / 2 };
}

test.describe('Selectable text on the web', () => {
  test.use({ viewport: { width: 1440, height: 960 } });

  test('FTC-TEXT-SELECT-001 gallery cards, Album Details and Loose Tracks rows highlight and copy their text while clicks, holds and row drags still work', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    context,
    galleryActions,
    page,
    stepLogger,
    trackModalActions,
  }) => {
    const ui = new GalleryRegressions(page);
    const { albumCard } = galleryActions.galleryPage;
    const cardFor = album => albumCard.cards.filter({ hasText: album }).first();
    await stepLogger.step('Gallery: the card title, artist and track count highlight; none opens the album', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      const card = cardFor(RARITY_ALBUM);
      await expect(card).toBeVisible();
      for (const text of ['Track Rarity', RARITY_ARTIST, '1 track']) {
        await dragAcross(ui, card, text);
        expect(await selectedText(ui), `gallery "${text}"`).toBe(text);
      }
      await expect(trackModalActions.trackModal.dialog).toBeHidden();
    });

    await stepLogger.step('Gallery: a click on the card title still opens Album Details', async () => {
      const card = cardFor(RARITY_ALBUM);
      // The track count is still highlighted; the click itself lets it go.
      await card.locator(albumCard.titleButtonSelector).click();
      expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(1);
    });

    await stepLogger.step('Album Details: the header and a track row\'s title and length highlight, and Ctrl+C copies them', async () => {
      const modal = trackModalActions.trackModal.dialog;
      await dragAcross(ui, trackModalActions.trackModal.header, RARITY_ALBUM);
      expect(await selectedText(ui)).toBe(RARITY_ALBUM);
      const row = trackModalActions.trackModal.trackRows.first();
      const length = String(await ui.duration(row).innerText()).trim();
      expect(length).toMatch(/^\d+:\d\d$/);
      for (const text of [await ui.title(row).innerText(), length]) {
        await dragAcross(ui, row, text.trim());
        expect(await selectedText(ui)).toBe(text.trim());
      }
      await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: new URL(page.url()).origin });
      await page.keyboard.press('Control+C');
      // parity-check: allow-read-only-measurement-evaluate -- read the clipboard after the real native copy gesture
      expect((await page.evaluate(() => navigator.clipboard.readText())).trim()).toBe(length);
      await expect(modal).toBeVisible();
      await trackModalActions.close();
    });

    const { artistPageSettings } = artistPageSettingsActions;
    const rowByTitle = title => artistPageSettings.nonAlbumTrackRowByTitle(title);
    // The Interviews in the order the page lists them, after the one rarity; the first eight are on screen.
    const interview = index => artistPageSettings.nonAlbumTrackRows.nth(index + 1);
    const interviewTitleSpan = index => ui.textSpan(interview(index), `${INTERVIEW_ALBUM} Track`);
    const selectedRows = artistPageSettings.selectedNonAlbumTrackRows;

    await stepLogger.step('Loose Tracks: a row title highlights without selecting the row, also across rows', async () => {
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLibraryWideLooseTracksRoute(LIBRARY_WIDE);
      await dragAcross(ui, rowByTitle(RARITY_TRACK), RARITY_TRACK);
      expect(await selectedText(ui)).toBe(RARITY_TRACK);
      await expect(selectedRows).toHaveCount(0);

      // On the title's own line: the middle of the two-line title cell is the space above its credit line.
      const from = await interviewTitleSpan(2);
      const to = await interviewTitleSpan(3);
      await page.mouse.move(from.x0, from.y);
      await page.mouse.down();
      await page.mouse.move(to.x0 + 40, to.y, { steps: 10 });
      await page.mouse.up();
      expect(await selectedText(ui)).toMatch(new RegExp(`^${INTERVIEW_ALBUM} Track \\d+[\\s\\S]+Rarity`));
      await expect(selectedRows).toHaveCount(0);
    });

    await stepLogger.step('Loose Tracks: a hold selects a row, a click adds one, a drag off the text selects a range', async () => {
      // The titles above are still highlighted, as they are for a user.
      const held = await offTextPoint(ui, interview(0));
      await page.mouse.move(held.x, held.y);
      await page.mouse.down();
      await page.waitForTimeout(800);
      await page.mouse.up();
      await expect(selectedRows).toHaveCount(1);
      await expect(interview(0)).toHaveClass(/album-track-table__row--selected/);

      // With a selection, a click on another row's text adds that row.
      const title = await interviewTitleSpan(1);
      await page.mouse.click(title.x0 + 4, title.y);
      await expect(selectedRows).toHaveCount(2);
      await expect(interview(1)).toHaveClass(/album-track-table__row--selected/);

      await artistPageSettings.clearNonAlbumSelectionButton.click();
      await expect(selectedRows).toHaveCount(0);

      const start = await offTextPoint(ui, interview(4));
      const end = await offTextPoint(ui, interview(7));
      const highlighted = await selectedText(ui);
      await page.mouse.move(start.x, start.y);
      await page.mouse.down();
      await page.mouse.move(end.x, end.y, { steps: 12 });
      await page.mouse.up();
      await expect(selectedRows).toHaveCount(4);
      for (const index of [4, 5, 6, 7]) {
        await expect(interview(index)).toHaveClass(/album-track-table__row--selected/);
      }
      // The row drag highlights no text.
      expect(await selectedText(ui)).toBe(highlighted);
    });
  });
});
