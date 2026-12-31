const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// The playing row's spectrum (.album-track-table__spectrum in album-track-table.css) is a light that runs around the
// row's 2px edge only. The owner saw it cross the row and asked for the look of 573410452 back, under a visual test
// that stops the animation on fixed frames. Each case pauses every animation through the Web Animations API at 0%,
// 25%, 50% and 75% of the period, compares the row with its baseline, and proves from the pixels that the light never
// reaches inside the 2px ring or outside the row: on a phone at the table's largest pinch size too, in both themes.
const staticRoot = path.join(__dirname, '..', '..', 'music_app', 'static');
const FRAMES = [0, 0.25, 0.5, 0.75];
const THEMES = {
  dark: { page: '#080d16', ink: '#f3f6fa', card: '#101a29', accent: '#55c7ff' },
  light: { page: '#f4f6fa', ink: '#18202c', card: '#ffffff', accent: '#1f6fd1' },
};
const SCALES = [{ name: 'unscaled', pinch: null }, { name: 'pinch-1.6', pinch: 1.6 }];
// A pixel the spectrum changes by more than this in any channel counts as lit; softer edges are antialiasing.
const LIT_CHANNEL_DELTA = 12;

async function mountPlayingRow(page, { theme, pinch, movable = false }) {
  const colors = THEMES[theme];
  await page.setViewportSize({ width: 560, height: 260 });
  // The phone page outlet is where the pinch size applies (#mobile-page-outlet .album-track-table { zoom }).
  const host = '<div id="host" style="width: 420px"></div>';
  await page.setContent(`<!doctype html><html data-appearance-mode="${theme}"><head><style>
      :root { --appearance-accent: ${colors.accent}; --appearance-card: ${colors.card}; --appearance-ink: ${colors.ink}; --panel: ${colors.card}; --text: ${colors.ink}; }
      * { box-sizing: border-box; }
      body { margin: 0; padding: 32px; background: ${colors.page}; color: ${colors.ink}; font: 14px Arial, sans-serif; }
    </style></head><body>${pinch ? `<div id="mobile-page-outlet">${host}</div>` : host}</body></html>`);
  if (pinch) await page.evaluate(scale => document.documentElement.style.setProperty('--album-track-table-scale', String(scale)), pinch);
  for (const file of ['runtime/base-layout.css', 'button-component.css', 'runtime/compact-data-table.css', 'runtime/album-track-table.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, 'css', file) });
  }
  await page.addScriptTag({ content: "function escapeHtml(value) { return String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('\"', '&quot;'); }" });
  for (const file of ['button-component.js', 'runtime/compact-data-table.js', 'runtime/player-track-source.js', 'runtime/album-track-table.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, 'js', file) });
  }
  // saved-lists.js draws a playlist row's handle.
  if (movable) await page.addScriptTag({ content: `function songGripHtml() { return '<button type="button" class="album-track-table__grip" data-move-song aria-label="Move"><svg viewBox="0 0 24 24"></svg></button>'; }` });
  await page.locator('#host').evaluate((element, isMovable) => {
    element.innerHTML = buildAlbumTrackTableHtml({ movable: isMovable, groups: [{ tracks: [
      { path: 'thin.flac', title: 'Thin Low Sine', trackNumber: 1, duration: '0:10', isCurrent: true, isPlaying: true },
      { path: 'bright.flac', title: 'Bright Thick High', trackNumber: 2, duration: '0:10' },
    ] }], totalLength: '20s' });
  }, movable);
  const row = page.locator('[data-track-row-path="thin.flac"]');
  await expect(row.locator('.album-track-table__spectrum')).toBeVisible();
  return row;
}

// Stops every animation on the page at the same point of its period, so screenshots repeat exactly.
async function freezeAnimations(page, fraction) {
  const turns = await page.evaluate((at) => document.getAnimations().map((animation) => {
    animation.pause();
    animation.currentTime = at * animation.effect.getComputedTiming().duration;
    return animation.animationName;
  }), fraction);
  expect(turns).toEqual(['album-track-perimeter-spectrum', 'album-track-perimeter-spectrum']);
}

// The row's border box, the region around it, and its content box inside the ring, in CSS pixels of the page.
async function rowGeometry(row) {
  return row.evaluate((element) => {
    const box = element.getBoundingClientRect();
    const spectrum = element.querySelector('.album-track-table__spectrum');
    const zoom = Number(getComputedStyle(element.closest('.album-track-table')).zoom) || 1;
    const ring = parseFloat(getComputedStyle(spectrum).paddingTop) * zoom;
    return { left: box.left, top: box.top, right: box.right, bottom: box.bottom, ring };
  });
}

// Pixels of `clip` that the spectrum lights: the frame with the spectrum shown against the same frame without it.
async function litSpectrumPixels(page, row, clip) {
  const spectrum = row.locator('.album-track-table__spectrum');
  const shown = await page.screenshot({ clip, animations: 'allow' });
  await spectrum.evaluate((element) => { element.style.visibility = 'hidden'; });
  const hidden = await page.screenshot({ clip, animations: 'allow' });
  await spectrum.evaluate((element) => { element.style.removeProperty('visibility'); });
  return page.evaluate(async ({ shownPng, hiddenPng, threshold }) => {
    const decode = async (base64) => {
      const bitmap = await createImageBitmap(await (await fetch(`data:image/png;base64,${base64}`)).blob());
      const canvas = new OffscreenCanvas(bitmap.width, bitmap.height);
      const context = canvas.getContext('2d');
      context.drawImage(bitmap, 0, 0);
      return context.getImageData(0, 0, bitmap.width, bitmap.height);
    };
    const [on, off] = await Promise.all([decode(shownPng), decode(hiddenPng)]);
    const lit = [];
    for (let index = 0; index < on.data.length; index += 4) {
      const delta = Math.max(...[0, 1, 2].map(channel => Math.abs(on.data[index + channel] - off.data[index + channel])));
      if (delta > threshold) lit.push([(index / 4) % on.width, Math.floor(index / 4 / on.width)]);
    }
    return lit;
  }, { shownPng: shown.toString('base64'), hiddenPng: hidden.toString('base64'), threshold: LIT_CHANNEL_DELTA });
}

// Lit pixels that are not on the row's 2px ring: inside its content box, or outside its border box.
async function strayLight(page, row) {
  const geometry = await rowGeometry(row);
  const margin = 24;
  const clip = { x: geometry.left - margin, y: geometry.top - margin, width: geometry.right - geometry.left + 2 * margin, height: geometry.bottom - geometry.top + 2 * margin };
  const lit = await litSpectrumPixels(page, row, clip);
  // One pixel of give at each boundary for antialiasing.
  const outside = lit.filter(([x, y]) => x + clip.x < geometry.left - 1 || x + clip.x > geometry.right + 1
    || y + clip.y < geometry.top - 1 || y + clip.y > geometry.bottom + 1);
  const inner = { left: geometry.left + geometry.ring + 1, top: geometry.top + geometry.ring + 1, right: geometry.right - geometry.ring - 1, bottom: geometry.bottom - geometry.ring - 1 };
  const inside = lit.filter(([x, y]) => x + clip.x > inner.left && x + clip.x < inner.right && y + clip.y > inner.top && y + clip.y < inner.bottom);
  return { lit: lit.length, inside: inside.length, outside: outside.length };
}

test('the spectrum ring takes the standard exclude composite in every engine', async ({ page }) => {
  const row = await mountPlayingRow(page, { theme: 'dark', pinch: null });
  // The legacy -webkit-mask shorthand resets the composite; declared after the standard mask it left Firefox with
  // `add` (it has no `xor`), which shows both whole gradients across the row instead of a 2px ring.
  await expect(row.locator('.album-track-table__spectrum')).toHaveCSS('mask-composite', 'exclude, exclude');
});

test('the stray-light check finds a spectrum that fills the row', async ({ page }) => {
  // The owner's streak, as an engine that keeps `add` renders it: the check must report it, or its passes prove nothing.
  const row = await mountPlayingRow(page, { theme: 'dark', pinch: null });
  await row.locator('.album-track-table__spectrum').evaluate((element) => { element.style.maskComposite = 'add'; });
  await freezeAnimations(page, 0.25);
  const light = await strayLight(page, row);
  expect(light.inside).toBeGreaterThan(50);
});

test("a playlist row's spectrum runs around the whole row, not around its number and handle", async ({ page }) => {
  // Owner, 12-31: the handle had given the number's cell a position, and the light ran around that cell.
  const row = await mountPlayingRow(page, { theme: 'dark', pinch: null, movable: true });
  const [rowBox, light, grip, play] = await Promise.all([
    row, row.locator('.album-track-table__spectrum'), row.locator('.album-track-table__grip'), row.locator('.album-track-table__play'),
  ].map(part => part.boundingBox()));
  expect(light).toEqual(rowBox);
  for (const fraction of FRAMES) {
    await freezeAnimations(page, fraction);
    expect(await strayLight(page, row), `frame ${fraction}`).toMatchObject({ inside: 0, outside: 0 });
  }
  expect(grip.x).toBeGreaterThanOrEqual(rowBox.x);
  expect(grip.x + grip.width).toBeLessThanOrEqual(play.x + 1);
  expect(grip.height).toBe(rowBox.height);
});

for (const theme of Object.keys(THEMES)) for (const scale of SCALES) {
  test(`playing spectrum stays on the row's 2px edge at fixed frames: ${theme}, ${scale.name}`, async ({ page }) => {
    const row = await mountPlayingRow(page, { theme, pinch: scale.pinch });
    if (scale.pinch) await expect(page.locator('.album-track-table')).toHaveCSS('zoom', String(scale.pinch));
    for (const fraction of FRAMES) {
      await freezeAnimations(page, fraction);
      const light = await strayLight(page, row);
      expect(light.lit, `frame ${fraction}: the spectrum lights its ring`).toBeGreaterThan(0);
      expect(light.inside, `frame ${fraction}: no spectrum light inside the row's 2px ring`).toBe(0);
      expect(light.outside, `frame ${fraction}: no spectrum light outside the row`).toBe(0);
      await expect(row).toHaveScreenshot(`playing-spectrum-${theme}-${scale.name}-frame-${Math.round(fraction * 100)}.png`, { animations: 'allow' });
    }
  });
}
