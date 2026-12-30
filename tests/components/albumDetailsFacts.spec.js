// The facts below an album's tracks: one order, Release last across the full width, trivia behind one closed fold.
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const lines = (...texts) => texts.map((text) => ({ text }));
const FACTS = {
  lineup: lines('Tomas Vale – vocals, acoustic guitar', 'Petr Sand – drums'),
  guests: lines(...Array.from({ length: 11 }, (_value, index) => `Guest ${index + 1} – violin (3)`)),
  credits: lines('Music: Tomas Vale', 'Recorded at Millpond Studio, Bergen'),
  did_you_know: [{ text: 'The bell was recorded in the harbour.', provider: 'web', url: 'https://pages.example/a', name: 'pages.example' }],
  release: lines('Tidewater Records · TWR 021', '12 March 2004 · Germany · CD'),
};
const ORDER = Object.keys(FACTS);

async function openAlbum(page, { width, listWidth }) {
  await page.setViewportSize({ width, height: 900 });
  await page.setContent(`<html data-appearance-palette="solid-black"><body style="--text:#eee;--muted:#999;margin:0">
    <div id="track-modal"><div id="track-modal-cover"></div>
    <div><div id="track-modal-list" style="width:${listWidth}px"><table><tr><td>Track</td></tr></table></div><div id="footer" hidden></div></div></div></body></html>`);
  await page.addScriptTag({ content: 'window.escapeHtml = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c]));' });
  for (const file of ['button-component.js', 'runtime/gallery-main-components.js', 'runtime/alert-components.js',
    'runtime/compact-data-table.js', 'runtime/album-details-components.js']) await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  for (const file of ['button-component.css', 'runtime/non-album-and-player.css', 'runtime/utilities.css',
    'runtime/album-details-components.css']) await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
}

const show = (page, facts, mobile = false) => page.evaluate(([given, phone]) => syncAlbumDetailsFacts({ key: 'a', facts: given },
  { list: document.getElementById('track-modal-list'), mobile: phone }), [facts, mobile]);
const boxes = (page) => page.locator('[data-album-details-fact]').evaluateAll((nodes) => nodes.map((node) => {
  const { left, right, top, bottom } = node.getBoundingClientRect();
  return { key: node.dataset.albumDetailsFact, left, right, top, bottom, clipped: node.scrollWidth > node.clientWidth };
}));

test('web: two columns below the tracks, Release closes them across the full width whichever facts are missing', async ({ page }) => {
  await openAlbum(page, { width: 1440, listWidth: 640 });
  for (let mix = 1; mix < 2 ** ORDER.length; mix += 1) {
    const wanted = ORDER.filter((_key, index) => mix & (1 << index));
    await show(page, Object.fromEntries(wanted.map((key) => [key, FACTS[key]])));
    const found = await boxes(page);
    expect(found.map((box) => box.key)).toEqual(wanted);
    const track = await page.locator('table').boundingBox();
    for (const box of found) {
      expect(box.top).toBeGreaterThanOrEqual(track.y + track.height);
      expect(box.clipped).toBe(false);
    }
    const release = found.find((box) => box.key === 'release');
    if (!release) continue;
    expect(release.right - release.left).toBeGreaterThan(600);
    for (const box of found) if (box !== release) expect(box.bottom).toBeLessThanOrEqual(release.top - 12);
  }
  await expect(page.locator('#track-modal-cover')).toBeEmpty();
  await show(page, {});
  await expect(page.locator('.album-details-facts')).toHaveCount(0);
});

test('phone: one column that ends the page with Release', async ({ page }) => {
  await openAlbum(page, { width: 390, listWidth: 390 });
  await show(page, FACTS, true);
  const found = await boxes(page);
  expect(found.map((box) => box.key)).toEqual(ORDER);
  found.slice(1).forEach((box, index) => expect(box.top).toBeGreaterThanOrEqual(found[index].bottom));
  expect(found.every((box) => box.right <= 390 && !box.clipped)).toBe(true);
  expect(await page.locator('.album-details-facts').evaluate((node) => node === node.parentElement.lastElementChild)).toBe(true);
});

test('the folds open by mouse and keyboard and stay open when the tracks are drawn again', async ({ page }) => {
  await openAlbum(page, { width: 1440, listWidth: 640 });
  await show(page, FACTS);
  const note = page.getByText('The bell was recorded in the harbour.');
  const know = page.locator('summary', { hasText: 'Did you know' });
  await expect(note).toBeHidden();
  await know.click();
  await expect(note).toBeVisible();
  await expect(page.getByRole('link', { name: 'pages.example' })).toHaveAttribute('href', 'https://pages.example/a');
  await know.press('Enter');
  await expect(note).toBeHidden();
  await know.press('Space');
  await expect(note).toBeVisible();
  await expect(page.getByText('Guest 9 – violin (3)')).toBeHidden();
  await page.locator('summary', { hasText: '3 more' }).click();
  await expect(page.getByText('Guest 11 – violin (3)')).toBeVisible();

  await page.evaluate(() => { document.getElementById('track-modal-list').innerHTML = '<table><tr><td>Track</td></tr></table>'; });
  await show(page, FACTS);
  await expect(note).toBeVisible();
  await expect(page.locator('.album-details-facts')).toHaveCount(1);
  await know.focus();
  await show(page, FACTS);
  await expect(know).toBeFocused();
});
