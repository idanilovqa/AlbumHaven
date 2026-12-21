const path = require('node:path');
const { test, expect } = require('@playwright/test');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

// An edit shown as old value → new value: the muted old value, the arrow and the AlertLabel pill share one
// vertical center line, at the table cell's body size and at the mobile size.
for (const { name, width, fontSize } of [{ name: 'desktop', width: 1280, fontSize: 14 }, { name: 'mobile', width: 390, fontSize: 13 }]) {
  test(`AlertLabel change: old value, arrow and new-value pill share one center line (${name})`, async ({ page }) => {
    await page.setViewportSize({ width, height: 400 });
    await page.setContent(`<!doctype html><html><body style="margin:0;background:#111;color:#ddd;font:${fontSize}px system-ui">
      <div id="cell" style="padding:12px"></div></body></html>`);
    await page.addStyleTag({ path: path.join(staticRoot, 'css', 'runtime/alert-components.css') });
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', 'alert-components.js') });
    await page.evaluate(() => {
      document.getElementById('cell').innerHTML = window.AlertComponent.buildAlertLabelChangeHtml({
        from: 'Distant Harbour (Remastered)', to: 'Distant Harbour' });
    });

    const change = page.locator('#cell .alert-label-change');
    await expect(change.locator('.alert-label-change__from')).toHaveText('Distant Harbour (Remastered)');
    await expect(change.locator('.alert-label--info')).toHaveText('Distant Harbour');
    await expect(change.locator('.alert-label-change__arrow')).toHaveAttribute('aria-hidden', 'true');
    const centers = await change.evaluate((root) => ['.alert-label-change__from', '.alert-label-change__arrow', '.alert-label']
      .map((selector) => {
        const box = root.querySelector(selector).getBoundingClientRect();
        return box.top + box.height / 2;
      }));
    expect(Math.max(...centers) - Math.min(...centers)).toBeLessThanOrEqual(1);
  });
}

test('AlertLabel change escapes both values', async ({ page }) => {
  await page.setContent('<!doctype html><html><body><div id="cell"></div></body></html>');
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', 'alert-components.js') });
  const html = await page.evaluate(() => window.AlertComponent.buildAlertLabelChangeHtml({ from: '<b>a</b>', to: 'x & y' }));
  expect(html).toContain('&lt;b&gt;a&lt;/b&gt;');
  expect(html).toContain('x &amp; y');
});

// Elements never overlap: a long new value wraps to at most two lines inside its
// cell, the full value in its tooltip, and never runs under the row's actions.
for (const { name, width } of [{ name: 'desktop', width: 1280 }, { name: 'mobile', width: 390 }]) {
  test(`AlertLabel change: a long new value stays within two lines and clear of the actions (${name})`, async ({ page }) => {
    const long = 'Fixture Jukebox feat. Aubrey Example, Sara Sample, Ariana Fixture & Sarah Example';
    await page.setViewportSize({ width, height: 400 });
    await page.setContent(`<!doctype html><html><body style="margin:0;background:#111;color:#ddd;font:14px system-ui">
      <div style="display:grid;grid-template-columns:minmax(0,1fr) 150px;gap:12px;width:${Math.min(width, 560)}px;padding:12px">
        <div id="cell" style="min-width:0"></div><div id="actions"><button>Approve</button> <button>Undo</button></div>
      </div></body></html>`);
    await page.addStyleTag({ path: path.join(staticRoot, 'css', 'runtime/alert-components.css') });
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', 'alert-components.js') });
    await page.evaluate((to) => {
      document.getElementById('cell').innerHTML = window.AlertComponent.buildAlertLabelChangeHtml({ from: 'Ice Sample', to });
    }, long);

    const pill = page.locator('#cell .alert-label');
    await expect(pill).toHaveAttribute('title', long);
    const [pillBox, cellBox, actionsBox] = await Promise.all(['#cell .alert-label', '#cell', '#actions']
      .map((selector) => page.locator(selector).boundingBox()));
    expect(pillBox.x + pillBox.width).toBeLessThanOrEqual(cellBox.x + cellBox.width + 0.5);
    expect(pillBox.x + pillBox.width).toBeLessThanOrEqual(actionsBox.x);
    const lineHeight = await pill.evaluate((node) => parseFloat(getComputedStyle(node).lineHeight));
    expect(pillBox.height).toBeLessThanOrEqual(2 * lineHeight + 8);
  });
}

// A pill's text sits on its center line: as much space above its capital letters as below their baseline, inside
// the border, in a change (where the pill wraps to two lines at most) and on its own, at the desktop and the mobile
// size. The font's ascent box is not the measure: its ascent and descent differ by font.
for (const { name, width, fontSize } of [{ name: 'desktop', width: 1280, fontSize: 14 }, { name: 'mobile', width: 390, fontSize: 13 }]) {
  test(`AlertLabel: the text has equal space above and below it, in a change and alone (${name})`, async ({ page }) => {
    await page.setViewportSize({ width, height: 400 });
    await page.setContent(`<!doctype html><html><body style="margin:0;background:#111;color:#ddd;font:${fontSize}px system-ui">
      <div id="change" style="padding:12px"></div><div id="alone" style="padding:12px"></div></body></html>`);
    await page.addStyleTag({ path: path.join(staticRoot, 'css', 'runtime/alert-components.css') });
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', 'alert-components.js') });
    await page.evaluate(() => {
      document.getElementById('change').innerHTML = window.AlertComponent.buildAlertLabelChangeHtml({
        from: 'In a shared folder', to: 'Its own folder, as track 07' });
      document.getElementById('alone').innerHTML = window.AlertComponent.buildAlertLabelHtml({
        severity: 'info', message: 'Its own folder, as track 07' });
    });

    for (const selector of ['#change .alert-label', '#alone .alert-label']) {
      await expect(page.locator(selector)).toHaveText('Its own folder, as track 07');
      const insets = await page.locator(selector).evaluate((pill) => {
        const style = getComputedStyle(pill);
        const box = pill.getBoundingClientRect();
        const probe = document.createElement('span');
        probe.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline';
        pill.prepend(probe);
        const baseline = probe.getBoundingClientRect().top;
        probe.remove();
        const context = document.createElement('canvas').getContext('2d');
        context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const cap = context.measureText('H').actualBoundingBoxAscent;
        return { above: baseline - cap - (box.top + parseFloat(style.borderTopWidth)),
                 below: box.bottom - parseFloat(style.borderBottomWidth) - baseline };
      });
      expect(Math.abs(insets.above - insets.below), `${selector} ${JSON.stringify(insets)}`).toBeLessThanOrEqual(1);
    }
  });
}
