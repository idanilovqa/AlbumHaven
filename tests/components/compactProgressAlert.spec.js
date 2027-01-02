const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

// A compact OnPageAlert with progress keeps the compact height and is as wide as the table it sits above: its title
// and progress label share one line at the left and the bar runs the full inner width under them.
test('a compact alert with progress is as wide as the table below it, its label on one line over a full-width bar', async ({ page }) => {
  await page.setViewportSize({ width: 1100, height: 300 });
  await page.setContent(`<!doctype html><html><body style="margin:0;padding:24px;background:#000;color:#eee;
    --muted:#aaa;--text:#eee;font-family:system-ui,sans-serif"><div id="host" style="width:990px"></div></body></html>`);
  for (const file of ['css/runtime/alert-components.css', 'css/runtime/compact-data-table.css']) {
    await page.addStyleTag({ path: path.join(staticRoot, file) });
  }
  await page.addScriptTag({ content: 'window.escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll("\\"", "&quot;");' });
  for (const file of ['js/runtime/alert-components.js', 'js/runtime/compact-data-table.js']) {
    await page.addScriptTag({ path: path.join(staticRoot, file) });
  }
  await page.evaluate(() => {
    document.getElementById('host').innerHTML = `<div>${AlertComponent.buildOnPageAlertHtml({
      severity: 'info', role: 'status', flat: true, className: 'on-page-alert--compact',
      title: 'Updating suggestions', progress: { label: '1,240 of 14,000 albums', value: 9 },
    })}</div>${buildCompactDataTable({ id: 'queue', ariaLabel: 'Changes', columns: 'minmax(0,1fr) minmax(0,2fr)',
      columnsConfig: [{ key: 'album', label: 'Album' }, { key: 'change', label: 'Change' }],
      rows: [{ key: 'one', cells: { album: 'Night Ferry', change: 'Lantern Sng → Lantern Song' } }] })}`;
  });

  const alert = page.locator('.on-page-alert');
  const geometry = await alert.evaluate((node) => {
    const box = (element) => element.getBoundingClientRect();
    const range = document.createRange();
    const label = node.querySelector('.on-page-alert__progress');
    range.selectNodeContents(label.firstChild);
    const style = getComputedStyle(node);
    return {
      alert: box(node), icon: box(node.querySelector('.on-page-alert__icon')),
      title: box(node.querySelector('.on-page-alert__title')), label: range.getBoundingClientRect(),
      bar: box(node.querySelector('progress')), table: box(document.getElementById('queue')),
      // Padding plus border on each side.
      edge: { top: parseFloat(style.paddingTop) + parseFloat(style.borderTopWidth),
        right: parseFloat(style.paddingRight) + parseFloat(style.borderRightWidth),
        bottom: parseFloat(style.paddingBottom) + parseFloat(style.borderBottomWidth) },
    };
  });
  const { alert: box, icon, title, label, bar, table, edge } = geometry;

  // Title and label on one line, label after the title.
  expect(Math.abs(title.top - label.top)).toBeLessThanOrEqual(2);
  expect(label.left).toBeGreaterThan(title.right);
  // Exactly as wide as the table below it.
  await expect(page.locator('#queue [role="cell"]').first()).toHaveText('Night Ferry');
  expect(table.width).toBeGreaterThan(900);
  expect(Math.abs(box.left - table.left)).toBeLessThanOrEqual(0.5);
  expect(Math.abs(box.width - table.width)).toBeLessThanOrEqual(0.5);
  // The bar runs under the line, from the title's start to the box's inner edge.
  expect(bar.top).toBeGreaterThanOrEqual(Math.max(title.bottom, label.bottom) - 0.5);
  expect(Math.abs(bar.left - title.left)).toBeLessThanOrEqual(0.5);
  expect(Math.abs(bar.right - (box.right - edge.right))).toBeLessThanOrEqual(0.5);
  // The title and label stay at the left.
  expect(label.right).toBeLessThan(box.left + box.width / 2);
  // The compact height: the icon (or its content, if taller) and its edges.
  const content = Math.max(icon.height, bar.bottom - Math.min(title.top, label.top));
  expect(box.height).toBeLessThanOrEqual(content + edge.top + edge.bottom + 0.5);
  expect(icon.height).toBe(28);
  // The bar shows how far it is: 9% of it stands out from the rest.
  const shot = (await alert.locator('progress').screenshot()).toString('base64');
  const brightness = await page.evaluate(async (base64) => {
    const bitmap = await createImageBitmap(await (await fetch(`data:image/png;base64,${base64}`)).blob());
    const context = new OffscreenCanvas(bitmap.width, bitmap.height).getContext('2d');
    context.drawImage(bitmap, 0, 0);
    return [0.04, 0.14, 0.9].map((part) => context.getImageData(Math.round(bitmap.width * part), Math.floor(bitmap.height / 2), 1, 1).data[1]);
  }, shot);
  expect(brightness[0]).toBeGreaterThan(brightness[1] + 100);
  expect(brightness[2]).toBe(brightness[1]);
});

for (const [name, width] of [['a phone', 390], ['desktop', 1100]]) {
  test(`a compact alert on ${name} can hold its progress label at the right edge, the title at the left and the bar below both`, async ({ page }) => {
    await page.setViewportSize({ width, height: 200 });
    await page.setContent(`<!doctype html><html><body style="margin:0;padding:16px;background:#000;color:#eee;
      --muted:#aaa;--text:#eee;font-family:system-ui,sans-serif"><div id="host"></div></body></html>`);
    await page.addStyleTag({ path: path.join(staticRoot, 'css/runtime/alert-components.css') });
    await page.addScriptTag({ content: 'window.escapeHtml = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll("\\"", "&quot;");' });
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/alert-components.js') });
    await page.evaluate(() => {
      document.getElementById('host').innerHTML = AlertComponent.buildOnPageAlertHtml({
        severity: 'info', role: 'status', flat: true, className: 'on-page-alert--compact',
        title: 'Approving changes', progress: { label: '1,000 out of 4,000', value: 25, labelAtEnd: true } });
    });
    const { title, label, bar, inner } = await page.locator('.on-page-alert').evaluate((node) => {
      const range = document.createRange();
      range.selectNodeContents(node.querySelector('.on-page-alert__progress').firstChild);
      const style = getComputedStyle(node);
      return { title: node.querySelector('.on-page-alert__title').getBoundingClientRect(), label: range.getBoundingClientRect(),
        bar: node.querySelector('progress').getBoundingClientRect(),
        inner: node.getBoundingClientRect().right - parseFloat(style.paddingRight) - parseFloat(style.borderRightWidth) };
    });
    await expect(page.locator('.on-page-alert__progress')).toHaveText('1,000 out of 4,000');
    expect(Math.abs(title.top - label.top)).toBeLessThanOrEqual(2);
    expect(Math.abs(label.right - inner)).toBeLessThanOrEqual(0.5);
    expect(label.left).toBeGreaterThan(title.right);
    expect(bar.top).toBeGreaterThanOrEqual(Math.max(title.bottom, label.bottom) - 0.5);
    expect(Math.abs(bar.left - title.left)).toBeLessThanOrEqual(0.5);
    expect(Math.abs(bar.right - inner)).toBeLessThanOrEqual(0.5);
  });
}
