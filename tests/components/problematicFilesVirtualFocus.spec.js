const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1000, height: 800 });
  await page.setContent(`<button id="before">Before</button>
    <div id="list" style="height:340px;width:320px;overflow:auto"></div>
    <button id="after">After</button>
    <style>#list button { display:block; height:68px; width:100%; box-sizing:border-box; }</style>`);
  await page.addScriptTag({ path: path.resolve(__dirname, '../../music_app/static/js/runtime/problematic-files-virtual-list.js') });
  await page.evaluate(() => {
    window.virtualList = window.ProblematicFilesVirtualList.create({
      list: document.getElementById('list'),
      renderRow: item => `<button data-problematic-album-key="${item.key}">${item.key}</button>`,
    });
    window.virtualList.render(Array.from({ length: 40 }, (_, index) => ({ key: `album-${index}` })), 'album-0');
  });
});

test('scroll and resize retain focused row identity within unchanged and overlapping windows', async ({ page }) => {
  const row = page.locator('[data-problematic-album-key="album-3"]');
  await row.focus();
  const original = await row.elementHandle();
  for (const offset of [1, 68]) {
    await page.locator('#list').evaluate(async (list, offset) => {
      list.scrollTop = offset;
      list.dispatchEvent(new Event('scroll'));
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }, offset);
    await expect(row).toBeFocused();
    expect(await original.evaluate(element => element.isConnected && document.activeElement === element)).toBe(true);
  }
  await page.setViewportSize({ width: 1020, height: 800 });
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  await expect(row).toBeFocused();
  expect(await original.evaluate(element => element.isConnected && document.activeElement === element)).toBe(true);
});

test('native Tab and ShiftTab traverse past the initial window and leave at the true ends', async ({ page }) => {
  await page.locator('#before').focus();
  for (let index = 0; index < 40; index += 1) {
    await page.keyboard.press('Tab');
    await expect(page.locator(`[data-problematic-album-key="album-${index}"]`)).toBeFocused();
  }
  await page.keyboard.press('Tab');
  await expect(page.locator('#after')).toBeFocused();
  for (let index = 39; index >= 0; index -= 1) {
    await page.keyboard.press('Shift+Tab');
    await expect(page.locator(`[data-problematic-album-key="album-${index}"]`)).toBeFocused();
  }
  await page.keyboard.press('Shift+Tab');
  await expect(page.locator('#before')).toBeFocused();
});

test('the list closed while scrolled down opens at its place, with its rows in the first painted frame', async ({ page }) => {
  const seen = await page.evaluate(async () => {
    const list = document.getElementById('list');
    const painted = () => new Promise(resolve => requestAnimationFrame(() => {
      const { port1, port2 } = new MessageChannel();
      port1.onmessage = resolve;
      port2.postMessage(null);
    }));
    const settle = async () => { for (let frame = 0; frame < 4; frame += 1) await painted(); };
    const rowsOnScreen = () => {
      const box = list.getBoundingClientRect();
      return [...list.querySelectorAll('[data-problematic-album-key]')].filter(row => {
        const { top, bottom } = row.getBoundingClientRect();
        return bottom > box.top + 1 && top < box.bottom - 1;
      }).map(row => row.getAttribute('data-problematic-album-key'));
    };
    const open = async () => {
      list.style.display = '';
      window.virtualList.moved();
      const frames = [];
      for (let frame = 0; frame < 4; frame += 1) {
        await painted();
        frames.push({ top: list.scrollTop, rows: rowsOnScreen() });
      }
      return frames;
    };
    list.scrollTop = 20 * 68;
    await settle();
    const stood = { top: list.scrollTop, rows: rowsOnScreen() };
    list.style.display = 'none';
    await settle();
    const opened = await open();
    // Most albums leave the list while it is closed.
    list.style.display = 'none';
    await settle();
    window.virtualList.render(Array.from({ length: 12 }, (_, index) => ({ key: `album-${index}` })), '');
    await settle();
    return { stood, opened, shorter: await open(), height: list.scrollHeight };
  });
  expect(seen.stood).toEqual({ top: 1360, rows: ['album-20', 'album-21', 'album-22', 'album-23', 'album-24'] });
  expect(seen.opened).toEqual(seen.opened.map(() => seen.stood));
  expect(seen.height).toBe(12 * 68);
  const end = { top: 12 * 68 - 340, rows: ['album-7', 'album-8', 'album-9', 'album-10', 'album-11'] };
  expect(seen.shorter).toEqual(seen.shorter.map(() => end));
});

test('a strip that scrolls sideways, closed while scrolled on, keeps its rows and opens at its place', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const seen = await page.evaluate(async () => {
    document.getElementById('list').insertAdjacentHTML('afterend', `<div id="strip"></div>
      <style>#strip { display: flex; gap: 8px; width: 320px; overflow-x: auto; }
        #strip > * { flex: none; } #strip button { width: 240px; height: 68px; box-sizing: border-box; }</style>`);
    const strip = document.getElementById('strip');
    const virtualList = window.ProblematicFilesVirtualList.create({
      list: strip,
      renderRow: item => `<button data-problematic-album-key="${item.key}">${item.key}</button>`,
    });
    virtualList.render(Array.from({ length: 800 }, (_, index) => ({ key: `album-${index}` })), '');
    const painted = () => new Promise(resolve => requestAnimationFrame(() => {
      const { port1, port2 } = new MessageChannel();
      port1.onmessage = resolve;
      port2.postMessage(null);
    }));
    const settle = async () => { for (let frame = 0; frame < 4; frame += 1) await painted(); };
    const rows = () => [...strip.querySelectorAll('[data-problematic-album-key]')];
    const keys = () => rows().map(row => row.getAttribute('data-problematic-album-key'));
    const look = () => {
      const box = strip.getBoundingClientRect();
      return { left: strip.scrollLeft, rows: rows().filter(row => {
        const { left, right } = row.getBoundingClientRect();
        return right > box.left + 1 && left < box.right - 1;
      }).length, mounted: keys() };
    };
    strip.scrollLeft = 3000;
    await settle();
    const stood = look();
    const watch = new MutationObserver(() => {});
    watch.observe(strip, { childList: true });
    strip.style.display = 'none';
    await settle();
    virtualList.sync();
    const closed = { mounted: keys(), changes: watch.takeRecords().length };
    strip.style.display = '';
    virtualList.moved();
    const opened = [];
    for (let frame = 0; frame < 4; frame += 1) {
      await painted();
      opened.push(look());
    }
    return { axis: strip.dataset.problematicVirtualAxis, stood, closed, opened, changes: watch.takeRecords().length };
  });
  expect(seen.axis).toBe('horizontal');
  expect(seen.stood.left).toBe(3000);
  expect(seen.stood.rows).toBeGreaterThan(0);
  expect(seen.closed, 'no row comes or goes while it is closed').toEqual({ mounted: seen.stood.mounted, changes: 0 });
  expect(seen.opened).toEqual(seen.opened.map(() => seen.stood));
  expect(seen.changes, 'nor when it opens').toBe(0);
});
