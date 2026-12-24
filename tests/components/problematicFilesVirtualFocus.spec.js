const { test, expect } = require('./sdk');

async function mountList(mount) {
  const { page, root } = await mount('ProblematicFilesList', { viewport: { width: 1000, height: 800 } });
  await root.evaluate((element) => {
    element.innerHTML = `<button id="before">Before</button>
      <div id="list" style="height:340px;width:320px;overflow:auto"></div>
      <button id="after">After</button>`;
    window.virtualList = window.ProblematicFilesVirtualList.create({
      list: document.getElementById('list'),
      renderRow: item => `<button style="display:block;height:68px;width:100%;box-sizing:border-box" data-problematic-album-key="${item.key}">${item.key}</button>`,
    });
    window.virtualList.render(Array.from({ length: 40 }, (_, index) => ({ key: `album-${index}` })), 'album-0');
  });
  return page;
}

test('scroll and resize retain focused row identity within unchanged and overlapping windows', async ({ mount }) => {
  const page = await mountList(mount);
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

test('native Tab and ShiftTab traverse past the initial window and leave at the true ends', async ({ mount }) => {
  const page = await mountList(mount);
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
