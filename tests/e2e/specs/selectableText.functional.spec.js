import { expect, test } from '../support/baseFixtures.js';
import {
  INTERVIEW_TRACKS,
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
async function dragAcross(page, scope, text) {
  const box = await scope.evaluate((element, wanted) => {
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const start = node.data.indexOf(wanted);
      if (start < 0) continue;
      const range = document.createRange();
      range.setStart(node, start); range.setEnd(node, start + 1);
      const first = range.getBoundingClientRect();
      range.setStart(node, start + wanted.length - 1); range.setEnd(node, start + wanted.length);
      const last = range.getBoundingClientRect();
      return { x0: first.left + 1, x1: last.right - 0.5, y: (first.top + first.bottom) / 2 };
    }
    return null;
  }, text);
  expect(box, `"${text}" is drawn`).not.toBeNull();
  await page.mouse.move(box.x0, box.y);
  await page.mouse.down();
  for (let step = 1; step <= 8; step += 1) await page.mouse.move(box.x0 + ((box.x1 - box.x0) * step) / 8, box.y);
  await page.mouse.up();
}

const selectedText = page => page.evaluate(() => String(document.getSelection()).trim());

// A point on a row's own space, right of its title text.
async function offTextPoint(row) {
  const rowBox = await row.boundingBox();
  const title = await row.locator('.album-track-table__title').evaluate((element) => {
    const range = document.createRange();
    range.selectNodeContents(element);
    return range.getBoundingClientRect().right;
  });
  return { x: title + 24, y: rowBox.y + rowBox.height / 2 };
}

test.describe('Selectable text on the web', () => {
  test.use({ viewport: { width: 1440, height: 960 } });

  test('FTC-TEXT-SELECT-001 gallery cards, Album Details and Loose Tracks rows highlight and copy their text while clicks, holds and row drags still work', { tag: '@area:gallery-search' }, async ({
    artistPageSettingsActions,
    galleryActions,
    page,
    stepLogger,
    trackModalActions,
  }) => {
    await stepLogger.step('Gallery: the card title, artist and track count highlight; none opens the album', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(RARITY_ARTIST)}`);
      await galleryActions.waitForGalleryReady();
      const card = page.locator('#albums-scroll .album-card').filter({ hasText: RARITY_ALBUM }).first();
      await expect(card).toBeVisible();
      for (const text of ['Track Rarity', RARITY_ARTIST, '1 track']) {
        await dragAcross(page, card, text);
        expect(await selectedText(page), `gallery "${text}"`).toBe(text);
      }
      await expect(trackModalActions.trackModal.dialog).toBeHidden();
    });

    await stepLogger.step('Gallery: a click on the card title still opens Album Details', async () => {
      const card = page.locator('#albums-scroll .album-card').filter({ hasText: RARITY_ALBUM }).first();
      await page.evaluate(() => document.getSelection().removeAllRanges());
      await card.locator('.album-title-button').click();
      expect((await trackModalActions.waitForInteractiveSummary()).trackRows).toBe(1);
    });

    await stepLogger.step('Album Details: the header and a track row\'s title and length highlight, and Ctrl+C copies them', async () => {
      const modal = trackModalActions.trackModal.dialog;
      await dragAcross(page, modal.locator('.album-details-header'), RARITY_ALBUM);
      expect(await selectedText(page)).toBe(RARITY_ALBUM);
      const row = modal.locator('[data-track-row-path]').first();
      const length = String(await row.locator('[data-cdt-column="duration"]').innerText()).trim();
      expect(length).toMatch(/^\d+:\d\d$/);
      for (const text of [await row.locator('.album-track-table__title').innerText(), length]) {
        await dragAcross(page, row, text.trim());
        expect(await selectedText(page)).toBe(text.trim());
      }
      await page.evaluate(() => {
        window.__copiedText = '';
        document.addEventListener('copy', () => { window.__copiedText = String(document.getSelection()); }, { once: true, capture: true });
      });
      await page.keyboard.press('Control+C');
      expect(await page.evaluate(() => String(window.__copiedText || '').trim())).toBe(length);
      await expect(modal).toBeVisible();
      await trackModalActions.close();
    });

    const rowByTitle = title => page.locator('[data-track-row-path]').filter({
      has: page.locator('.album-track-table__title', { hasText: new RegExp(`^${title}$`) }),
    });
    const selectedRows = page.locator('[data-track-row-path].album-track-table__row--selected');

    await stepLogger.step('Loose Tracks: a row title highlights without selecting the row, also across rows', async () => {
      await artistPageSettingsActions.openLibraryWideNonAlbumTracks();
      await artistPageSettingsActions.expectLibraryWideLooseTracksRoute(LIBRARY_WIDE);
      await dragAcross(page, rowByTitle(RARITY_TRACK), RARITY_TRACK);
      expect(await selectedText(page)).toBe(RARITY_TRACK);
      await expect(selectedRows).toHaveCount(0);

      const from = rowByTitle(INTERVIEW_TRACKS[2]).locator('.album-track-table__title');
      const to = rowByTitle(INTERVIEW_TRACKS[3]).locator('.album-track-table__title');
      const a = await from.boundingBox();
      const b = await to.boundingBox();
      await page.mouse.move(a.x + 2, a.y + a.height / 2);
      await page.mouse.down();
      await page.mouse.move(b.x + 40, b.y + b.height / 2, { steps: 10 });
      await page.mouse.up();
      expect(await selectedText(page)).toMatch(new RegExp(`^${INTERVIEW_TRACKS[2]}[\\s\\S]+Rarity`));
      await expect(selectedRows).toHaveCount(0);
    });

    await stepLogger.step('Loose Tracks: a hold selects a row, a click adds one, a drag off the text selects a range', async () => {
      await page.evaluate(() => document.getSelection().removeAllRanges());
      const held = await offTextPoint(rowByTitle(INTERVIEW_TRACKS[0]));
      await page.mouse.move(held.x, held.y);
      await page.mouse.down();
      await page.waitForTimeout(800);
      await page.mouse.up();
      await expect(selectedRows).toHaveCount(1);
      await expect(rowByTitle(INTERVIEW_TRACKS[0])).toHaveClass(/album-track-table__row--selected/);

      // With a selection, a click on another row's text adds that row.
      const title = await rowByTitle(INTERVIEW_TRACKS[1]).locator('.album-track-table__title').boundingBox();
      await page.mouse.click(title.x + 4, title.y + title.height / 2);
      await expect(selectedRows).toHaveCount(2);
      await expect(rowByTitle(INTERVIEW_TRACKS[1])).toHaveClass(/album-track-table__row--selected/);

      await page.locator('[data-clear-non-album-track-selection="1"]').click();
      await expect(selectedRows).toHaveCount(0);

      const start = await offTextPoint(rowByTitle(INTERVIEW_TRACKS[4]));
      const end = await offTextPoint(rowByTitle(INTERVIEW_TRACKS[7]));
      await page.mouse.move(start.x, start.y);
      await page.mouse.down();
      await page.mouse.move(end.x, end.y, { steps: 12 });
      await page.mouse.up();
      await expect(selectedRows).toHaveCount(4);
      for (const index of [4, 5, 6, 7]) {
        await expect(rowByTitle(INTERVIEW_TRACKS[index])).toHaveClass(/album-track-table__row--selected/);
      }
      expect(await selectedText(page)).toBe('');
    });
  });
});
