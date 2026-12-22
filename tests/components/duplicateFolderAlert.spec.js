const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

// Owner (2026-12-07): the duplicate album files alert keeps its text only; each copy's tab carries a small folder
// icon without an outline or number and the Problematic Files "!", inside one chip as tall as the plain tab.
test('duplicate copy tabs carry a small folder and Problematic Files icon inside one chip as tall as the plain tab', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1100, height: 400 });
  await page.setContent(`<!doctype html><html><body style="margin:0;padding:24px;background:#101a29;color:#eef3fa;
    --border:#2b3a4f;--muted:#a9b6c8;--text:#eef3fa;font-family:system-ui,sans-serif">
    <div id="host" style="width:640px"><div id="alert"></div><div class="track-modal-duplicate-tabs" id="tabs"></div></div>
    </body></html>`);
  for (const file of ['css/button-component.css', 'css/runtime/alert-components.css', 'css/runtime/track-modal-and-lightbox.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, file) });
  }
  await page.addScriptTag({ content: 'window.escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll("\\"", "&quot;");' });
  for (const file of ['js/button-component.js', 'js/runtime/alert-components.js', 'js/runtime/player-track-source.js', 'js/runtime/album-track-table.js', 'js/runtime/album-details-components.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, file) });
  }
  await page.evaluate(() => {
    document.getElementById('alert').innerHTML = AlertComponent.buildOnPageAlertHtml({
      severity: 'warning', title: 'Duplicate album files', message: 'Album seems to have duplicate files:',
    });
    document.getElementById('tabs').innerHTML = buildDuplicateCopyTabsHtml([
      { folder_path: 'C:/Music/Band/Album', copy_format: 'FLAC', tracks: [{ path: 'ref-1' }] },
      { folder_path: 'D:/Mirror/Singer/Album', copy_format: 'MP3', tracks: [{ path: 'ref-2' }] },
    ], { activeIndex: 1, albumKey: 'band-card', canOpenFolders: true });
  });

  await expect(page.locator('#alert button')).toHaveCount(0);
  const chips = page.locator('.track-modal-duplicate-copy');
  await expect(chips).toHaveCount(2);
  await expect(page.locator('.track-modal-duplicate-tab')).toHaveText(['Copy 1 · FLAC', 'Copy 2 · MP3']);

  for (let index = 0; index < 2; index += 1) {
    const chip = chips.nth(index);
    const tab = chip.locator('.track-modal-duplicate-tab');
    const folder = chip.getByRole('button', { name: `Open Copy ${index + 1} folder` });
    const problem = chip.getByRole('button', { name: `Open Copy ${index + 1} in Problematic Files` });
    await expect(folder).toBeVisible();
    await expect(problem).toBeVisible();
    await expect(folder.locator('.action-button__badge')).toHaveCount(0);
    const [chipBox, tabBox, folderBox, problemBox] = await Promise.all([chip, tab, folder, problem].map((locator) => locator.boundingBox()));
    // Tab, folder, "!" in one row, all inside the chip's outline.
    expect(folderBox.x).toBeGreaterThanOrEqual(tabBox.x + tabBox.width - 0.5);
    expect(problemBox.x).toBeGreaterThanOrEqual(folderBox.x + folderBox.width - 0.5);
    for (const box of [tabBox, folderBox, problemBox]) {
      expect(box.x).toBeGreaterThanOrEqual(chipBox.x);
      expect(box.x + box.width).toBeLessThanOrEqual(chipBox.x + chipBox.width + 0.5);
      expect(box.y).toBeGreaterThanOrEqual(chipBox.y);
      expect(box.y + box.height).toBeLessThanOrEqual(chipBox.y + chipBox.height + 0.5);
    }
    // The folder icon has no outline or fill of its own.
    const folderStyle = await folder.evaluate((node) => {
      const style = getComputedStyle(node);
      return { border: style.borderTopColor, background: style.backgroundColor, outline: style.outlineStyle };
    });
    expect(folderStyle).toEqual({ border: 'rgba(0, 0, 0, 0)', background: 'rgba(0, 0, 0, 0)', outline: 'none' });

    // As tall as the plain tab: the chip without its icons keeps the same height.
    const heights = await chip.evaluate((node) => {
      const withIcons = node.getBoundingClientRect().height;
      const plain = node.cloneNode(true);
      plain.querySelectorAll('button:not(.track-modal-duplicate-tab)').forEach((button) => button.remove());
      node.after(plain);
      const plainHeight = plain.getBoundingClientRect().height;
      plain.remove();
      return { withIcons, plainHeight };
    });
    expect(heights.withIcons).toBe(heights.plainHeight);
  }

  // Keyboard order within each chip: tab, folder, "!".
  await page.locator('.track-modal-duplicate-tab').first().focus();
  const order = [];
  for (let step = 0; step < 3; step += 1) {
    order.push(await page.evaluate(() => document.activeElement.getAttribute('aria-label') || document.activeElement.textContent.trim()));
    await page.keyboard.press('Tab');
  }
  expect(order).toEqual(['Copy 1 · FLAC', 'Open Copy 1 folder', 'Open Copy 1 in Problematic Files']);
  await page.locator('body').click({ position: { x: 5, y: 5 } });
  await page.locator('#host').screenshot({ path: testInfo.outputPath('duplicate-copy-tabs.png') });
});

// Owner (2026-12-09): hovering the text part of a copy's label shows no outline or fill of its own; only the chip
// itself is drawn. The app's shared appearance hover rules are loaded, with a palette, as on a real page.
test('hovering a duplicate copy label draws no fill or outline on its text part', async ({ page }) => {
  await page.setViewportSize({ width: 800, height: 200 });
  await page.setContent(`<!doctype html><html data-appearance-palette="default"><body style="margin:0;padding:24px;background:#101a29;color:#eef3fa;
    --border:#2b3a4f;--muted:#a9b6c8;--text:#eef3fa;--appearance-control:#3a4a60;--appearance-line:#8899aa;font-family:system-ui,sans-serif">
    <div class="track-modal-duplicate-tabs" id="tabs"></div></body></html>`);
  for (const file of ['css/button-component.css', 'css/runtime/track-modal-and-lightbox.css', 'css/appearance-backgrounds.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, file) });
  }
  await page.addScriptTag({ content: 'window.escapeHtml = (value) => String(value ?? "");' });
  for (const file of ['js/button-component.js', 'js/runtime/alert-components.js', 'js/runtime/player-track-source.js', 'js/runtime/album-track-table.js', 'js/runtime/album-details-components.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, file) });
  }
  await page.evaluate(() => {
    document.getElementById('tabs').innerHTML = buildDuplicateCopyTabsHtml([
      { folder_path: 'C:/Music/A', tracks: [{ path: 'ref-1' }] },
      { folder_path: 'D:/Music/A', tracks: [{ path: 'ref-2' }] },
    ], { activeIndex: 1, albumKey: 'k', canOpenFolders: true });
  });
  const tab = page.locator('.track-modal-duplicate-tab').nth(1);
  const look = () => tab.evaluate((node) => {
    const style = getComputedStyle(node);
    return { background: style.backgroundColor, border: style.borderTopWidth, shadow: style.boxShadow, outline: style.outlineStyle };
  });
  const before = await look();
  await tab.hover();
  expect(await look()).toEqual(before);
  expect(before.background).toBe('rgba(0, 0, 0, 0)');
});
