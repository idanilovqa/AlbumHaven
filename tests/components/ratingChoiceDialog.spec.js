// The rating choice dialog as Delete folder and Combine open it: the shared form dialog with wide NavigationTree
// items. Matches the approved pictures at 390 px and on a desktop: long names end in an ellipsis, a folder is cut
// at its start so its end stays readable, every rating shows whole, and Keep rating waits for a pick.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const repositoryRoot = path.resolve(__dirname, '../..');
const longAlbum = 'The Unfinished Correspondence of Evening Lanterns (Deluxe Anniversary Edition)';
const longArtist = 'Marguerite Valentina Example-Lindqvist & The Northern Harbour Ensemble';
const copies = [
  { ref: 'copy-0', rating: 9, album: longAlbum, artist: longArtist, tracks: 12,
    folder: `Main Library\\${longArtist}\\2011 - ${longAlbum}` },
  { ref: 'copy-1', rating: 5, album: longAlbum, artist: longArtist, tracks: 12,
    folder: `New Arrivals\\Downloads\\${longAlbum} [FLAC]` },
  { ref: 'copy-2', rating: 10, album: longAlbum, artist: longArtist, tracks: 1, cover_ref: null,
    folder: `Hoard\\Imported\\${longAlbum} (copy 2)` },
];

async function openDialog(page, width) {
  const modal = fs.readFileSync(path.join(repositoryRoot, 'music_app/templates/partials/app-form-modal.html'), 'utf8')
    .replace(/{%[^]*?%}|{{[^]*?}}/g, '');
  const itemTemplate = fs.readFileSync(path.join(repositoryRoot, 'music_app/templates/components/navigation-tree-item.html'), 'utf8');
  await page.setViewportSize({ width, height: 844 });
  await page.setContent(`<!doctype html><html><body class="library-page">
    <script id="navigation-tree-item-template" type="text/plain">${itemTemplate}</script>${modal}</body></html>`);
  for (const stylesheet of ['runtime/base-layout.css', 'dialog-component.css', 'runtime/utilities.css',
    'runtime/album-artbox-and-gallery-card.css', 'navigation-tree.css', 'appearance-backgrounds.css', 'button-component.css']) {
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css', stylesheet) });
  }
  for (const script of ['button-component.js', 'navigation-tree.js', 'runtime/markup-format-helpers.js',
    'runtime/album-artbox.js', 'runtime/browser-dialog-helpers.js', 'runtime/rating-choice-dialog.js']) {
    await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js', script) });
  }
  // The album's cover through the shared artbox; the image itself is an inline picture.
  await page.evaluate(payload => {
    const picture = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8"><rect width="8" height="8" fill="#38a"/></svg>');
    window.buildUtilityAlbumArtbox = (_album, { label }) => buildAlbumArtboxHtml({ state: 'ready', label,
      coverHtml: `<img class="utility-detail-cover-image" src="${picture}" alt="${escapeHtml(label)}">` });
    window.chosen = chooseRatingToKeep(payload, { album: { name: payload.copies[0].album } });
  }, { error: 'rating_choice_required', ratings_ref: 'rc1.1.spec',
    message: 'These copies have different ratings. Choose the rating to keep.', copies });
  return page.getByRole('dialog', { name: 'Choose which rating to keep', exact: true });
}

for (const width of [390, 1280]) {
  test(`the rating choice at ${width} px cuts long names, keeps each rating whole and waits for a pick`, async ({ page }) => {
    const dialog = await openDialog(page, width);
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText('These copies have different ratings. Choose the rating to keep.')).toBeVisible();
    const keep = dialog.getByRole('button', { name: 'Keep rating', exact: true });
    await expect(keep).toBeDisabled();

    const rows = dialog.locator('[data-rating-choice]');
    await expect(rows).toHaveCount(3);
    const box = await dialog.boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(width);
    for (const [index, copy] of copies.entries()) {
      const row = rows.nth(index);
      const rowBox = await row.boundingBox();
      expect(rowBox.x + rowBox.width).toBeLessThanOrEqual(box.x + box.width + 0.5);
      // Album and artist end in an ellipsis on one line.
      for (const selector of ['.utility-list-item-title', '.utility-list-item-subtitle']) {
        const line = await row.locator(selector).evaluate(node => ({
          cut: node.scrollWidth > node.clientWidth, ellipsis: getComputedStyle(node).textOverflow,
          wraps: getComputedStyle(node).whiteSpace !== 'nowrap' }));
        expect(line).toEqual({ cut: true, ellipsis: 'ellipsis', wraps: false });
      }
      // The folder is cut at its start: its end, the folder's own name, stays readable.
      const folder = await row.locator('.navigation-tree-detail__path').evaluate(node => ({
        text: node.textContent, fits: node.scrollWidth <= node.clientWidth }));
      expect(folder.fits).toBe(true);
      expect(folder.text.startsWith('…')).toBe(true);
      expect(copy.folder.endsWith(folder.text.slice(1))).toBe(true);
      await expect(row.locator('.navigation-tree-detail__lead')).toHaveText(`${copy.tracks} ${copy.tracks === 1 ? 'track' : 'tracks'}`);
      // The rating is never cut.
      const rating = row.locator('.navigation-tree-rating');
      await expect(rating).toHaveText(`★${copy.rating}/10`);
      const ratingBox = await rating.evaluate(node => node.scrollWidth <= node.clientWidth);
      expect(ratingBox).toBe(true);
    }
    // The edition-style copy without a cover shows the missing-cover box; the others the album's cover.
    await expect(rows.nth(2).locator('.album-artbox--missing')).toHaveCount(1);
    await expect(rows.nth(0).locator('img.utility-detail-cover-image')).toHaveCount(1);

    await rows.nth(1).click();
    await expect(rows.nth(1)).toHaveClass(/is-selected/);
    await expect(rows.nth(0)).not.toHaveClass(/is-selected/);
    await expect(keep).toBeEnabled();
    await keep.click();
    expect(await page.evaluate(() => window.chosen)).toEqual({ copy_ref: 'copy-1', ratings_ref: 'rc1.1.spec' });
    await expect(dialog).toBeHidden();
  });
}

test('Cancel in the rating choice resolves to nothing', async ({ page }) => {
  const dialog = await openDialog(page, 390);
  await dialog.locator('[data-rating-choice]').first().click();
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
  expect(await page.evaluate(() => window.chosen)).toBeNull();
  await expect(dialog).toBeHidden();
});
