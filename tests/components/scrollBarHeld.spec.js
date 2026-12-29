const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// When the lists take a scroll bar as held and as let go (problematic-files-virtual-list.js): rows that arrive while
// it is held wait for its release. The bar is the browser's own, pressed and pulled by the mouse; Playwright hides
// scroll bars unless told otherwise.
test.use({
  launchOptions: async ({ launchOptions }, use) => use({ ...launchOptions, ignoreDefaultArgs: ['--hide-scrollbars'] }),
  viewport: { width: 800, height: 600 },
});
const LIST = path.resolve(__dirname, '../../music_app/static/js/runtime/problematic-files-virtual-list.js');
const PAUSE_MS = 700;

test('SCROLL-BAR-HELD: a scroll bar held by the mouse and stopped is still held, until the button is let go', async ({ page }) => {
  await page.setContent(`<!doctype html><html><body style="margin:0">
    <div id="scroller" style="width:600px;height:500px;overflow-y:scroll"><div id="list" style="height:9000px"></div></div></body></html>`);
  await page.addScriptTag({ path: LIST });
  const bar = await page.evaluate(() => {
    const scroller = document.getElementById('scroller');
    window.told = [];
    for (const type of ['pointerdown', 'pointerup', 'pointercancel', 'scrollend']) {
      window.addEventListener(type, () => window.told.push(type), true);
    }
    const box = scroller.getBoundingClientRect();
    return { width: scroller.offsetWidth - scroller.clientWidth, right: box.right, top: box.top, height: box.height };
  });
  expect(bar.width, 'the list shows its scroll bar').toBeGreaterThan(0);
  const x = bar.right - bar.width / 2;
  const seen = () => page.evaluate(() => ({ held: ProblematicFilesVirtualList.barHeld(document.getElementById('list')),
    at: Math.round(document.getElementById('scroller').scrollTop), told: window.told.splice(0) }));

  await page.mouse.move(x, bar.top + 30);
  await page.mouse.down();
  const steps = [{ step: 'pressed', ...await seen() }];
  // Pulled and stopped, the button still down, as a hand looking for a place does.
  for (const share of [0.3, 0.6, 0.45]) {
    await page.mouse.move(x, bar.top + 30 + share * (bar.height - 60), { steps: 6 });
    await page.waitForTimeout(PAUSE_MS);
    steps.push({ step: `stopped at ${share}`, ...await seen() });
  }
  await page.mouse.up();
  await page.waitForTimeout(100);
  steps.push({ step: 'let go', ...await seen() });
  await page.mouse.move(x - 200, bar.top + 200);
  await page.waitForTimeout(100);
  steps.push({ step: 'moved on', ...await seen() });
  console.log(`[held-bar] ${JSON.stringify(steps)}`);

  expect(steps[0].held, 'pressed on its bar').toBe(true);
  expect(steps[1].at, 'the bar did scroll the list').toBeGreaterThan(0);
  expect(steps.slice(1, 4).map(({ held }) => held), 'a pause is no release').toEqual([true, true, true]);
  expect(steps[5].held, 'let go').toBe(false);
});
