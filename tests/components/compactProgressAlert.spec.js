const path = require('node:path');
const { test, expect } = require('@playwright/test');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

// A compact OnPageAlert with progress keeps the compact shape: its title and progress label share one line, the
// bar runs under both, and the box holds only that content and its padding (no empty space below or to the right).
test('a compact alert with progress puts its title and label on one line over its bar, with no dead space', async ({ page }) => {
  await page.setViewportSize({ width: 1100, height: 300 });
  await page.setContent(`<!doctype html><html><body style="margin:0;padding:24px;background:#000;color:#eee;
    --muted:#aaa;--text:#eee;font-family:system-ui,sans-serif"><div id="host" style="width:990px"></div></body></html>`);
  await page.addStyleTag({ path: path.join(staticRoot, 'css/runtime/alert-components.css') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/alert-components.js') });
  await page.evaluate(() => {
    document.getElementById('host').innerHTML = AlertComponent.buildOnPageAlertHtml({
      severity: 'info', role: 'status', flat: true, className: 'on-page-alert--compact',
      title: 'Updating suggestions', progress: { label: '1,240 of 14,000 albums', value: 9 },
    });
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
      bar: box(node.querySelector('progress')),
      // Padding plus border on each side.
      edge: { top: parseFloat(style.paddingTop) + parseFloat(style.borderTopWidth),
        right: parseFloat(style.paddingRight) + parseFloat(style.borderRightWidth),
        bottom: parseFloat(style.paddingBottom) + parseFloat(style.borderBottomWidth) },
    };
  });
  const { alert: box, icon, title, label, bar, edge } = geometry;

  // Title and label on one line, label after the title.
  expect(Math.abs(title.top - label.top)).toBeLessThanOrEqual(2);
  expect(label.left).toBeGreaterThan(title.right);
  // The bar runs under both, from the title's start to the label's end.
  expect(bar.top).toBeGreaterThanOrEqual(Math.max(title.bottom, label.bottom) - 0.5);
  expect(Math.abs(bar.left - title.left)).toBeLessThanOrEqual(0.5);
  expect(Math.abs(bar.right - label.right)).toBeLessThanOrEqual(1);
  // As tall as the compact alert's icon (or its content, if taller) and its edges; as wide as its content.
  const content = Math.max(icon.height, bar.bottom - Math.min(title.top, label.top));
  expect(box.height).toBeLessThanOrEqual(content + edge.top + edge.bottom + 0.5);
  expect(box.right - label.right).toBeLessThanOrEqual(edge.right + 0.5);
  expect(icon.height).toBe(28);
});
