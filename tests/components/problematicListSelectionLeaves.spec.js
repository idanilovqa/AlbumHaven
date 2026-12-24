const { test, expect } = require('./sdk');

const albums = Array.from({ length: 40 }, (_, index) => ({ key: `album-${index}` }));

// The Problematic Files list in the app's own Settings: the desktop dialog, whose list scrolls itself, and the
// phone page, whose list moves with the page.
async function mountList(mount, { viewport, scrollsItself, hasTouch = false }) {
  const { page } = await mount('ProblematicFilesList', {
    fixture: 'ProblematicFilesList/settings', viewport, browserContext: { hasTouch, isMobile: hasTouch },
  });
  await page.evaluate(({ items, own }) => {
    const modal = document.getElementById('utility-modal');
    modal.classList.toggle('is-mobile-page', !own);
    modal.dataset.activeTab = 'problematic-files';
    modal.dataset.mobileUtilityView = 'list';
    modal.hidden = false;
    if (!own) {
      // The phone opens Settings as a page: the dialog moves into the page outlet, which scrolls.
      const outlet = document.getElementById('mobile-page-outlet');
      outlet.dataset.mobilePageKind = 'utilities';
      outlet.hidden = false;
      outlet.append(modal);
      document.getElementById('mobile-page-header').hidden = false;
      document.getElementById('shell-main-surface').classList.add('has-mobile-page');
    }
    const list = document.getElementById('utility-problematic-list');
    // A row and the gap under it make the list's 68px step.
    const rowHeight = 68 - Number.parseFloat(getComputedStyle(list).rowGap || '0');
    window.virtualList = window.ProblematicFilesVirtualList.create({
      list,
      renderRow: (item, selected) => `<button style="display:block;flex:none;height:${rowHeight}px;width:100%;box-sizing:border-box" class="${selected ? 'is-active' : ''}" data-problematic-album-key="${item.key}">${item.key}</button>`,
    });
    window.virtualList.render(items, '');
    // What the user scrolls to move the list: itself, or the nearest thing around it that scrolls.
    window.listScroller = list;
    const scrolls = element => /auto|scroll/.test(getComputedStyle(element).overflowY) && element.scrollHeight > element.clientHeight;
    while (window.listScroller && !scrolls(window.listScroller)) window.listScroller = window.listScroller.parentElement;
    window.listScroller ||= document.scrollingElement;
  }, { items: albums, own: scrollsItself });
  expect(await page.evaluate(() => window.listScroller.id === 'utility-problematic-list'), 'the list scrolls itself').toBe(scrollsItself);
  return page;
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
    test('the selected album leaving mid-list selects nothing and keeps the rows above where they were', async ({ mount }) => {
      const page = await mountList(mount, device);
      const readScroll = () => page.evaluate(() => window.listScroller.scrollTop);
      // The list's own start: on the phone page a header stands above it.
      await page.evaluate(() => window.listScroller.scrollTo(0, 680));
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
