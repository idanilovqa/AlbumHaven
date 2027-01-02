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
  // As keepPlaceBelow does when something above the screen changes its height.
  await page.evaluate(() => { document.getElementById('scroller').scrollTop += 1; });
  await page.waitForTimeout(PAUSE_MS);
  steps.push({ step: 'scrolled 1 px by a script', ...await seen() });
  // Let go outside the window, where a hand that pulls fast may end.
  await page.mouse.move(-40, -40, { steps: 4 });
  steps.push({ step: 'outside the window', ...await seen() });
  await page.mouse.up();
  await page.waitForTimeout(100);
  steps.push({ step: 'let go', ...await seen() });
  console.log(`[held-bar] ${JSON.stringify(steps)}`);

  expect(steps[0].held, 'pressed on its bar').toBe(true);
  expect(steps[1].at, 'the bar did scroll the list').toBeGreaterThan(0);
  expect(steps.slice(1, 4).map(({ held }) => held), 'a pause is no release').toEqual([true, true, true]);
  expect(steps[4].told, 'the scroll by a script has ended').toContain('scrollend');
  expect(steps[4].held, 'nor is the end of a scroll by a script').toBe(true);
  expect(steps[5].held, 'the button is still down').toBe(true);
  expect(steps[6].held, 'let go').toBe(false);
});

test('SCROLL-BAR-HELD: lists of rows of several heights keep their length while the bar is held, and the bar is never moved by the page', async ({ page }) => {
  await page.setContent(`<!doctype html><html><body style="margin:0">
    <div id="scroller" style="width:600px;height:500px;overflow-y:scroll"><div id="first"></div><div id="second"></div></div></body></html>`);
  await page.addScriptTag({ path: LIST });
  const bar = await page.evaluate(() => {
    const scroller = document.getElementById('scroller');
    // Every fifth row takes two lines, and the first of a list is a pixel lower, as a table's without its line above.
    const items = (name) => Array.from({ length: 120 }, (_, index) => ({ key: `${name}-${index}`,
      height: index === 0 ? 36 : index % 5 === 4 ? 58.84375 : 37 }));
    for (const name of ['first', 'second']) {
      const list = ProblematicFilesVirtualList.create({ list: document.getElementById(name), rowStride: 37,
        renderRow: (item) => `<div data-row="${item.key}" style="height:${item.height}px">${item.key}</div>` });
      list.render(items(name), '');
    }
    const { get, set } = Object.getOwnPropertyDescriptor(Element.prototype, 'scrollTop');
    window.scripts = [];
    Object.defineProperty(scroller, 'scrollTop', { configurable: true, get() { return get.call(this); }, set(value) {
      const from = get.call(this);
      set.call(this, value);
      if (get.call(this) !== from) window.scripts.push([from, get.call(this)]);
    } });
    window.lengths = [];
    const look = () => { window.lengths.push(scroller.scrollHeight); window.looking = requestAnimationFrame(look); };
    window.look = look;
    const box = scroller.getBoundingClientRect();
    return { width: scroller.offsetWidth - scroller.clientWidth, right: box.right, top: box.top, height: box.height };
  });
  const x = bar.right - bar.width / 2;
  await page.mouse.move(x, bar.top + 30);
  await page.mouse.down();
  await page.evaluate(() => window.look());
  const shown = [];
  for (const share of [0.5, 1, 0.2, 0.75, 0, 1]) {
    // To the end: past the bar's own, so nothing is left to scroll.
    await page.mouse.move(x, share === 1 ? bar.top + bar.height + 10 : bar.top + 30 + share * (bar.height - 40), { steps: 8 });
    await page.waitForTimeout(150);
    shown.push(await page.evaluate(() => {
      const box = document.getElementById('scroller').getBoundingClientRect();
      return [8, box.height / 2, box.height - 8].filter((at) => !document.elementFromPoint(200, box.top + at)?.closest('[data-row]')).length;
    }));
  }
  const held = await page.evaluate(() => ({ lengths: [...new Set(window.lengths)], scripts: window.scripts,
    end: Math.round(document.getElementById('scroller').getBoundingClientRect().bottom
      - document.querySelector('[data-row="second-119"]').getBoundingClientRect().bottom) }));
  // Let go at the end and, held again, in the middle: what is on screen stays where it is.
  const first = () => page.evaluate(() => {
    const { top } = document.getElementById('scroller').getBoundingClientRect();
    const row = document.elementFromPoint(200, top + 4).closest('[data-row]');
    return { row: row?.getAttribute('data-row'), top: row && row.getBoundingClientRect().top };
  });
  const released = [];
  const letGo = async () => {
    const before = await first();
    await page.mouse.up();
    await page.waitForTimeout(200);
    released.push([before, await first()]);
  };
  await letGo();
  // On the bar's thumb, above its arrow.
  await page.mouse.move(x, bar.top + bar.height - 30);
  await page.mouse.down();
  await page.mouse.move(x, bar.top + bar.height * 0.45, { steps: 8 });
  await page.waitForTimeout(150);
  await letGo();
  console.log(`[held-length] ${JSON.stringify({ ...held, shown, released })}`);
  expect(shown, 'rows fill the area wherever the bar is pulled').toEqual([0, 0, 0, 0, 0, 0]);
  expect(Math.max(...held.lengths) - Math.min(...held.lengths), 'the content keeps its length, but for rounding').toBeLessThanOrEqual(1);
  expect(held.scripts, 'the page scrolls nothing under the hand').toEqual([]);
  expect(released[1][0].row, 'held again, it was pulled to the middle').not.toBe(released[0][1].row);
  for (const [before, after] of released) {
    expect(after.row, 'let go, the first row stays the first').toBe(before.row);
    expect(Math.abs(after.top - before.top), 'and where it was').toBeLessThanOrEqual(1);
  }
  expect(Math.abs(held.end), 'at the end the last row ends the area').toBeLessThanOrEqual(1);
});

test('SCROLL-BAR-HELD: rows that came above the screen while the bar was held are listed at its release, and the rows on screen stay', async ({ page }) => {
  await page.setContent(`<!doctype html><html><body style="margin:0">
    <div id="list" style="width:600px;height:500px;overflow-y:scroll"></div></body></html>`);
  await page.addScriptTag({ path: LIST });
  const bar = await page.evaluate(() => {
    const node = document.getElementById('list');
    window.items = Array.from({ length: 200 }, (_, index) => ({ key: `row-${index}` }));
    window.list = ProblematicFilesVirtualList.create({ list: node,
      renderRow: (item) => `<div data-row="${item.key}" style="height:68px">${item.key}</div>` });
    window.list.render(window.items, '', { ahead: true, pushes: false });
    const box = node.getBoundingClientRect();
    return { width: node.offsetWidth - node.clientWidth, right: box.right, top: box.top, height: box.height };
  });
  const seen = () => page.evaluate(() => {
    const row = document.elementFromPoint(200, 40).closest('[data-row]');
    return { row: row?.getAttribute('data-row'), top: row && Math.round(row.getBoundingClientRect().top),
      length: document.getElementById('list').scrollHeight };
  });
  const x = bar.right - bar.width / 2;
  await page.mouse.move(x, bar.top + 30);
  await page.mouse.down();
  await page.mouse.move(x, bar.top + bar.height / 2, { steps: 8 });
  await page.waitForTimeout(150);
  const held = await seen();
  expect(Number(held.row?.slice(4)), 'pulled into the list').toBeGreaterThan(20);
  await page.evaluate(() => {
    const came = Array.from({ length: 7 }, (_, index) => ({ key: `new-${index}` }));
    window.list.render([...came, ...window.items], '', { ahead: true, pushes: false });
  });
  await page.waitForTimeout(150);
  expect(await seen(), 'held, nothing moves').toEqual(held);
  await page.mouse.up();
  await page.waitForTimeout(200);
  expect(await seen(), 'let go, the seven rows are listed above and the same row stands where it stood')
    .toEqual({ ...held, length: held.length + 7 * 68 });

  // Read again right after the release, the list has more rows above the screen.
  await page.evaluate(() => {
    const came = Array.from({ length: 3 }, (_, index) => ({ key: `later-${index}` }));
    window.list.render([...came, ...Array.from({ length: 7 }, (_, index) => ({ key: `new-${index}` })), ...window.items], '',
      { ahead: true, pushes: false });
  });
  await page.waitForTimeout(150);
  expect(await seen(), 'three more rows come above, and the same row still stands where it stood')
    .toEqual({ ...held, length: held.length + 10 * 68 });
});

test('SCROLL-BAR-HELD: last rows taller than the held list are clipped at its top, and none of them is squeezed', async ({ page }) => {
  await page.setContent(`<!doctype html><html><body style="margin:0">
    <div id="scroller" style="width:600px;height:500px;overflow-y:scroll"><div id="list"></div></div></body></html>`);
  await page.addScriptTag({ path: LIST });
  const bar = await page.evaluate(() => {
    const scroller = document.getElementById('scroller');
    // The list is as long as its first, low rows make it; its last ones are four times as tall, and hide what they
    // cannot show.
    const items = Array.from({ length: 36 }, (_, index) => ({ key: `row-${index}`, height: index < 24 ? 37 : 150 }));
    const list = ProblematicFilesVirtualList.create({ list: document.getElementById('list'), rowStride: 37,
      renderRow: (item) => `<div data-row="${item.key}" data-height="${item.height}" style="overflow:hidden"><div style="height:${item.height}px">${item.key}</div></div>` });
    list.render(items, '');
    const box = scroller.getBoundingClientRect();
    return { width: scroller.offsetWidth - scroller.clientWidth, right: box.right, top: box.top, height: box.height };
  });
  const x = bar.right - bar.width / 2;
  await page.mouse.move(x, bar.top + 30);
  await page.mouse.down();
  await page.mouse.move(x, bar.top + bar.height + 10, { steps: 8 });
  await page.waitForTimeout(150);
  const seen = await page.evaluate(() => {
    const list = document.getElementById('list').getBoundingClientRect();
    const rows = [...document.querySelectorAll('[data-row]')].map((row) => ({ name: row.dataset.row,
      own: Number(row.dataset.height), box: row.getBoundingClientRect() }));
    return { list: list.height, together: rows.reduce((sum, { own }) => sum + own, 0), last: rows.at(-1).name,
      squeezed: rows.filter(({ own, box }) => Math.abs(box.height - own) > 0.5).map(({ name, box }) => [name, box.height]),
      end: rows.at(-1).box.bottom - document.getElementById('scroller').getBoundingClientRect().bottom };
  });
  await page.mouse.up();
  expect(seen.last).toBe('row-35');
  expect(seen.together, 'the mounted rows are taller than the list').toBeGreaterThan(seen.list);
  expect(seen.squeezed, 'every row keeps its own height').toEqual([]);
  expect(Math.abs(seen.end), 'and the last one ends the area').toBeLessThanOrEqual(1);
});
