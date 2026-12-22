const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

// LOOSE-SEARCH-CLEAR-01 (owner): after a cleared search the first found track's row blinks exactly twice, slower
// than the earlier three 0.8 s blinks, and then its highlight goes away.
test('the found track row blinks exactly twice, 1.2 s each, and then shows no highlight', async ({ page }) => {
  await page.setContent(`<!doctype html><div class="album-track-table" style="color:#f9fafb;background:#111827;--album-track-accent:#60a5fa">
    <div class="album-track-table__row" data-track-row-path="D:/Loose/found.mp3">Found track</div></div>`);
  await page.addStyleTag({ path: path.join(staticRoot, 'css', 'runtime', 'album-track-table.css') });
  const row = page.locator('[data-track-row-path]');
  const restingBackground = await row.evaluate((element) => getComputedStyle(element).backgroundColor);

  const blinks = await row.evaluate(async (element) => {
    let iterations = 0;
    element.addEventListener('animationiteration', () => { iterations += 1; });
    const ended = new Promise((resolve) => element.addEventListener('animationend', resolve, { once: true }));
    element.classList.add('album-track-table__row--found');
    const [animation] = element.getAnimations();
    const timing = animation.effect.getComputedTiming();
    const startedAt = performance.now();
    await ended;
    return {
      name: animation.animationName,
      iterations: timing.iterations,
      duration: timing.duration,
      endTime: timing.endTime,
      runs: iterations + 1,
      elapsed: performance.now() - startedAt,
    };
  });
  expect(blinks.name).toBe('album-track-table-found');
  expect(blinks.iterations).toBe(2);
  expect(blinks.runs).toBe(2);
  expect(blinks.duration).toBe(1200);
  expect(blinks.endTime).toBe(2400);
  expect(blinks.elapsed).toBeGreaterThanOrEqual(2300);

  // The runtime removes the class when the blinks end; nothing is left highlighted.
  await row.evaluate((element) => element.classList.remove('album-track-table__row--found'));
  expect(await row.evaluate((element) => element.getAnimations().length)).toBe(0);
  expect(await row.evaluate((element) => getComputedStyle(element).backgroundColor)).toBe(restingBackground);
});

test('a redrawn found row continues the same two blinks instead of starting them again', async ({ page }) => {
  await page.setContent(`<!doctype html><div class="album-track-table"><div class="album-track-table__row">Found track</div></div>`);
  await page.addStyleTag({ path: path.join(staticRoot, 'css', 'runtime', 'album-track-table.css') });
  const left = await page.locator('.album-track-table__row').evaluate((element) => {
    element.style.setProperty('animation-delay', '-1000ms');
    element.classList.add('album-track-table__row--found');
    const timing = element.getAnimations()[0].effect.getComputedTiming();
    return timing.endTime - timing.localTime;
  });
  expect(left).toBeCloseTo(1400, 3);
});
