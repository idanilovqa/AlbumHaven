const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const repositoryRoot = path.join(__dirname, '..', '..');
const css = (file) => path.join(repositoryRoot, 'music_app/static/css', file);
const js = (file) => path.join(repositoryRoot, 'music_app/static/js', file);

// A line of a track row that its box cuts off names itself in the app's HoverLabel; a line that fits shows none.
const LONG = 'Symphony No. 9 in E minor, Op. 95 “From the New World”: I. Adagio – Allegro molto, played through to the last bar';

test('a cut title or second line of a track row shows its whole text in the HoverLabel; a line that fits shows none', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.setContent('<html><body style="margin:24px;background:#101a29;color:#e6eef6;--panel:#1b2636;--muted:#9aa7b6;--border:#34445a"><div id="list" style="width:420px"></div></body></html>');
  for (const file of ['button-component.css', 'runtime/alert-components.css', 'runtime/compact-data-table.css', 'runtime/album-track-table.css', 'runtime/hover-label.css']) {
    await page.addStyleTag({ path: css(file) });
  }
  await page.evaluate(() => {
    window.escapeHtml = (value) => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');
    window.formatTrackDuration = (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
  });
  await page.addScriptTag({ path: js('button-component.js') });
  for (const file of ['alert-components.js', 'compact-data-table.js', 'player-track-source.js', 'album-track-table.js', 'hover-label.js']) {
    await page.addScriptTag({ path: js(`runtime/${file}`) });
  }
  await page.evaluate((long) => {
    document.getElementById('list').innerHTML = buildAlbumTrackTableHtml({ idPrefix: 'hover', density: 'compact', groups: [{ tracks: [
      { path: 'a', title: long, trackNumber: 1, durationSeconds: 200 },
      { path: 'b', title: 'Adagio', titleTranslation: long, trackNumber: 2, durationSeconds: 200 },
      { path: 'c', title: 'Largo', titleTranslation: 'Slow', trackNumber: 3, durationSeconds: 200 }] }] });
  }, LONG);
  const label = page.locator('.hover-label');
  const rows = page.locator('.album-track-table__row');
  await rows.nth(0).locator('.album-track-table__title').hover();
  await expect(label).toBeVisible();
  await expect(label).toHaveText(LONG);
  await rows.nth(1).locator('.album-track-table__translation').hover();
  await expect(label).toHaveText(LONG);
  // Lines that fit: neither the short title above a cut second line, nor a short second line.
  await rows.nth(2).locator('.album-track-table__translation').hover();
  await expect(label).toBeHidden();
  await rows.nth(2).locator('.album-track-table__title').hover({ position: { x: 4, y: 4 } });
  await expect(label).toBeHidden();
  // Never the browser's own tooltip on these lines.
  await expect(page.locator('.album-track-table__title[title], .album-track-table__translation[title], .album-track-table__secondary[title]')).toHaveCount(0);
});
