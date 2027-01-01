const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const fs = require('node:fs');
const path = require('node:path');
const { mountProblematicFiles } = require('./support/problematicFilesPage.cjs');

// Run-only, never merged: a picture of the gone entry's details at each width.
const PICTURES = path.resolve(__dirname, '../../test-results/playwright-artifacts/components/points-pictures');

// FTC-MBID-081's wording and layout, held still: a listed Loose Tracks entry whose details the server no longer has
// (its file was deleted after the list was read). The real Settings markup, styles and runtime modules run in
// Chrome; the server here lists the entry and answers 404 for its details, as the app does once the file is gone.
const KEY = 'loose-gone-entry';
const FOLDER = 'Fixture Root/Gone Loose Entry';
const REASONS = ['Broken Files', 'Missing artist'];

function installLibrary({ key, folder, reasons }) {
  const entry = { key, name: 'Loose Tracks', album_artist: '', loose_track_folder_path: folder,
    problem_reasons: reasons, detail_loaded: false };
  window.library = { details: [] };
  window.fetch = async (input) => {
    const url = new URL(String(input?.url || input), location.href);
    const respond = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
    if (url.pathname === '/utilities/problematic-files/detail') {
      window.library.details.push(url.searchParams.get('album_key'));
      return respond({ ok: false, error: 'Problematic album not found.' }, 404);
    }
    if (url.pathname === '/utilities/problematic-files') {
      if (url.searchParams.get('artists') === 'true') return respond({ complete: true, has_more: false, items: [] });
      return respond({ complete: true, has_more: false, items: [entry], problem_reason_types: reasons });
    }
    return respond({});
  };
}

async function openGoneEntry(page) {
  const errors = await mountProblematicFiles(page, installLibrary, { key: KEY, folder: FOLDER, reasons: REASONS });
  await page.evaluate(() => {
    state.utility.activeTab = 'problematic-files';
    openUtilityModal({ forceLoad: true });
  });
  await expect.poll(() => page.evaluate(() => state.utility.loaded)).toBe(true);
  const row = page.locator(`#utility-problematic-list [data-problematic-album-key="${KEY}"]`);
  await expect(row).toBeVisible();
  await row.click();
  await expect(page.locator('#utility-problematic-detail .on-page-alert')).toBeVisible();
  return { errors, row, detail: page.locator('#utility-problematic-detail') };
}

for (const device of [
  { name: 'desktop', viewport: { width: 1280, height: 800 } },
  { name: 'phone', viewport: { width: 390, height: 844 } },
]) {
  test(`${device.name}: a listed entry whose file was deleted opens its details: name, old folder, labels and that it is gone`, async ({ page }) => {
    const { errors, detail } = await openGoneEntry(page);
    await page.setViewportSize(device.viewport);

    const alert = detail.locator('.on-page-alert');
    await expect(alert).toContainText('Entry no longer exists');
    await expect(alert).toContainText('Its files were deleted from disk.');
    await expect(detail.locator('.utility-detail-title')).toHaveText('Loose Tracks');
    await expect(detail.locator('.utility-detail-title button'), 'the name opens nothing').toHaveCount(0);
    await expect(detail).toContainText(FOLDER);
    await expect(detail.locator('.utility-album-problem-labels .alert-label')).toHaveText(REASONS);
    await expect(detail.locator('button'), 'nothing to press').toHaveCount(0);
    await expect(detail).not.toContainText('Unable to load');
    await expect(detail).not.toContainText('Loading');
    // The labels stand above the alert, which keeps clear of them.
    const labels = await detail.locator('.utility-album-problem-labels').boundingBox();
    const box = await alert.boundingBox();
    expect(box.y - (labels.y + labels.height), 'the alert does not touch the labels').toBeGreaterThanOrEqual(8);
    await expect(page.locator('.toast.is-error'), 'no error toast').toHaveCount(0);
    expect(errors).toEqual([]);
    fs.mkdirSync(PICTURES, { recursive: true });
    await page.screenshot({ path: path.join(PICTURES, `gone-entry-${device.name}.png`) });
  });
}

test('selecting a gone entry again asks the server nothing more', async ({ page }) => {
  const { row, detail } = await openGoneEntry(page);
  await row.click();
  await expect(detail.locator('.on-page-alert')).toContainText('Entry no longer exists');
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => window.library.details)).toEqual([KEY]);
  await expect(page.locator('.toast.is-error')).toHaveCount(0);
});
