// A panel opened at a trigger stays at it in every painted frame while the side bar folds, the window changes its width
// or the page above it grows. One list holds every such panel (anchoredPanelsFixture.js).
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { ANCHORED_PANELS, NOT_AT_A_TRIGGER, findPanelOwners, mountAnchoredPanels } = require('./anchoredPanelsFixture.js');

// Records where trigger, panel and join are in each frame: read by a ResizeObserver created after the app's own, so
// after everything that places the panel in that frame, and right before the paint.
async function recordFrames(page, { trigger: triggerSelector, panel: openPanel, beside: besideSelector }) {
  await page.evaluate(({ trigger, panel: panelSelector, beside }) => {
    const anchor = document.querySelector(trigger), surface = document.querySelector(panelSelector);
    const probe = document.createElement('div');
    probe.style.cssText = 'position:fixed;left:0;top:0;height:1px;width:1px;visibility:hidden';
    document.body.append(probe);
    const box = (element) => { const { left, right, top, bottom, width } = readBox(element); return { left, right, top, bottom, width }; };
    window.frames = [];
    const observer = new ResizeObserver(() => {
      const line = getComputedStyle(surface, '::after'), style = getComputedStyle(surface);
      const length = name => Number.parseFloat(surface.style.getPropertyValue(`--trigger-anchor-${name}`));
      window.frames.push({ trigger: box(anchor), beside: box(beside ? document.querySelector(beside) : anchor), panel: box(surface),
        shown: !surface.hidden && surface.isConnected,
        join: { from: Number.parseFloat(style.borderLeftWidth) + Number.parseFloat(line.left) + length('left'), width: length('width'), line: length('line') } });
    });
    observer.observe(probe);
    let wide = false, running = true;
    const next = () => { if (!running) return; wide = !wide; probe.style.width = wide ? '2px' : '1px'; sampleFrame(next); };
    sampleFrame(next);
    window.stopRecording = () => { running = false; observer.disconnect(); probe.remove(); return window.frames; };
  }, { trigger: triggerSelector, panel: openPanel, beside: besideSelector });
}

function expectPanelAtTrigger(frames, panel) {
  const offset = ({ trigger, beside, panel: box }) => ({ x: panel.side ? box[panel.side] - beside[panel.side] : 0, y: box.top - trigger.bottom,
    height: box.top - trigger.top });
  const start = offset(frames[0]);
  expect(Math.abs(start.x), `${panel.name} opens at its trigger`).toBeLessThanOrEqual(12);
  frames.forEach((frame, index) => {
    const at = offset(frame), where = `${panel.name}, frame ${index} of ${frames.length}`;
    expect(frame.shown, `${where}: open`).toBe(true);
    expect(Math.abs(at.x - start.x), `${where}: beside its trigger`).toBeLessThanOrEqual(1);
    expect(Math.abs(at.y - start.y), `${where}: under its trigger`).toBeLessThanOrEqual(1);
    if (panel.sameWidth) expect(Math.abs(frame.panel.width - frame.trigger.width), `${where}: as wide as its trigger`).toBeLessThanOrEqual(1);
    if (!panel.joined) return;
    const { from, width, line } = frame.join;
    expect(Math.abs(frame.panel.left + from - (frame.trigger.left + line)), `${where}: the outline opens at the trigger`).toBeLessThanOrEqual(1);
    expect(Math.abs(width - (frame.trigger.width - 2 * line)), `${where}: the outline opens as wide as the trigger`).toBeLessThanOrEqual(1);
  });
}

const settled = page => page.evaluate(() => new Promise((resolve) => {
  const running = () => document.getAnimations().some(({ playState, effect }) => playState === 'running' && Number.isFinite(effect.getComputedTiming().endTime));
  const wait = () => (running() ? sampleFrame(wait) : sampleFrame(() => sampleFrame(() => sampleFrame(resolve))));
  sampleFrame(wait);
}));

const MOVEMENTS = [
  { name: 'folds', moves: panel => !panel.fixedByFold, run: page => page.evaluate(() => { document.documentElement.style.setProperty('--compact-rail-width', '64px'); }) },
  { name: 'unfolds', moves: panel => !panel.fixedByFold, run: page => page.evaluate(() => { document.documentElement.style.setProperty('--compact-rail-width', '320px'); }) },
  { name: 'window narrows', resizes: true, moves: () => false, run: page => page.setViewportSize({ width: 1380, height: 900 }) },
  { name: 'page above grows at once', moves: () => true, run: page => page.evaluate(() => { document.getElementById('notice').style.height = '30px'; }) },
];

for (const panel of ANCHORED_PANELS) {
  test(`${panel.name} stays at its trigger in every frame while the side bar folds, the window narrows and the page shifts`, async ({ page }) => {
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await mountAnchoredPanels(page);
    await page.evaluate(() => { document.documentElement.style.setProperty('--compact-rail-width', '320px'); });
    const open = async () => { await page.evaluate(`(${panel.open})()`); await settled(page); };
    await open();
    for (const movement of MOVEMENTS) {
      await test.step(movement.name, async () => {
        if (movement.resizes && panel.closesOnResize) {
          await movement.run(page);
          await expect(page.locator(panel.panel)).toBeHidden();
          await open();
          return;
        }
        await recordFrames(page, panel);
        await page.evaluate(() => new Promise(resolve => sampleFrame(() => sampleFrame(resolve))));
        await movement.run(page);
        await settled(page);
        const frames = await page.evaluate(() => stopRecording());
        const travel = Math.max(...frames.map(({ trigger }) => Math.hypot(trigger.left - frames[0].trigger.left, trigger.top - frames[0].trigger.top)));
        if (movement.moves(panel)) expect(travel, 'the trigger itself moves').toBeGreaterThan(20);
        expectPanelAtTrigger(frames, panel);
      });
    }
    expect(errors).toEqual([]);
  });
}

test('an open panel costs no frame and no layout read while nothing moves, and nothing follows once it is closed', async ({ page }) => {
  await mountAnchoredPanels(page);
  await page.evaluate(() => {
    // A spinner on the page never ends: it must not keep the panel's frames running.
    const spinner = document.createElement('i');
    spinner.id = 'spinner';
    document.getElementById('row').append(spinner);
  });
  const idle = () => page.evaluate(() => new Promise((resolve) => {
    const from = [frameRequests, layoutReads];
    setTimeout(() => resolve([frameRequests - from[0], layoutReads - from[1]]), 400);
  }));
  await page.evaluate(() => { openRecentSearchPopover(); });
  await settled(page);
  await page.evaluate(() => { document.getElementById('spinner').className = 'fixture-spinner'; });
  await settled(page);
  expect(await idle()).toEqual([0, 0]);

  await page.evaluate(() => { document.documentElement.style.setProperty('--compact-rail-width', '64px'); });
  await settled(page);
  expect(await idle(), 'the frames end with the fold').toEqual([0, 0]);

  const closed = await page.evaluate(() => {
    closeGalleryMainSurface(false);
    const from = [frameRequests, layoutReads];
    document.documentElement.style.setProperty('--compact-rail-width', '320px');
    return new Promise(resolve => setTimeout(() => resolve([frameRequests - from[0], layoutReads - from[1]]), 700));
  });
  expect(closed, 'a fold with no panel open').toEqual([0, 0]);
});

test('every panel the scripts place at a trigger is in the list above', () => {
  const { owners, places } = findPanelOwners();
  const listed = key => new Set(ANCHORED_PANELS.map(panel => panel[key]).filter(Boolean));
  expect([...owners].sort(), 'who hands a panel to the shared follower').toEqual([...listed('owner')].sort());
  expect([...places].filter(place => !NOT_AT_A_TRIGGER[place]).sort(), 'who sets a panel\'s position').toEqual([...listed('places')].sort());
});
