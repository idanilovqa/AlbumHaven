const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const albums = Array.from({ length: 40 }, (_, index) => ({ key: `album-${index}` }));

// The Problematic Files list as the desktop dialog (a list that scrolls itself) and the phone page (a list
// that moves with the page) draw it.
async function mountList(page, scrollsItself) {
  await page.setContent(`<meta name="viewport" content="width=device-width, initial-scale=1"><div style="height:120px">Header</div>
    <div id="list" style="${scrollsItself ? 'height:340px;overflow:auto' : ''};width:320px"></div>
    <style>body { margin: 0 } #list button { display:block; height:68px; width:100%; box-sizing:border-box; }
      #list button.is-active { outline: 2px solid; }</style>`);
  await page.addScriptTag({ path: path.resolve(__dirname, '../../music_app/static/js/runtime/problematic-files-virtual-list.js') });
  await page.evaluate((items) => {
    window.virtualList = window.ProblematicFilesVirtualList.create({
      list: document.getElementById('list'),
      renderRow: (item, selected) => `<button class="${selected ? 'is-active' : ''}" data-problematic-album-key="${item.key}">${item.key}</button>`,
    });
    window.virtualList.render(items, '');
  }, albums);
}

const settle = page => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));

async function visibleRows(page) {
  // parity-check: allow-read-only-measurement-evaluate -- read the on-screen rows and their positions
  return page.locator('[data-problematic-album-key]').evaluateAll(rows => rows
    .map(row => ({ key: row.getAttribute('data-problematic-album-key'), top: Math.round(row.getBoundingClientRect().top) }))
    .filter(row => row.top >= 0 && row.top < window.innerHeight));
}

for (const device of [
  { name: 'desktop', viewport: { width: 1000, height: 800 }, scrollsItself: true },
  { name: 'phone', viewport: { width: 390, height: 844 }, scrollsItself: false, hasTouch: true },
]) {
  test.describe(device.name, () => {
    test.use({ viewport: device.viewport, hasTouch: Boolean(device.hasTouch), isMobile: Boolean(device.hasTouch) });

    test('the selected album leaving mid-list selects nothing and keeps the rows above where they were', async ({ page }) => {
      await mountList(page, device.scrollsItself);
      // The desktop list scrolls itself; the phone list moves with the page.
      const readScroll = () => page.evaluate(own => (own ? document.getElementById('list').scrollTop : window.scrollY), device.scrollsItself);
      await page.evaluate(own => (own ? document.getElementById('list').scrollTo(0, 680) : window.scrollTo(0, 680)), device.scrollsItself);
      await settle(page);
      await page.evaluate(items => window.virtualList.render(items, 'album-13'), albums);
      await settle(page);
      const scrollTop = await readScroll();
      expect(scrollTop).toBe(680);
      const before = await visibleRows(page);
      expect(before.map(row => row.key)).toContain('album-13');

      // The album's problem is fixed: it leaves the list and nothing is selected.
      await page.evaluate(items => window.virtualList.render(items.filter(item => item.key !== 'album-13'), ''), albums);
      await settle(page);

      expect(await readScroll()).toBe(scrollTop);
      await expect(page.locator('[data-problematic-album-key].is-active')).toHaveCount(0);
      const after = await visibleRows(page);
      const above = before.filter(row => Number(row.key.split('-')[1]) < 13);
      expect(above.length).toBeGreaterThan(0);
      expect(after.slice(0, above.length)).toEqual(above);
      expect(after.map(row => row.key)).not.toContain('album-13');
    });
  });
}
