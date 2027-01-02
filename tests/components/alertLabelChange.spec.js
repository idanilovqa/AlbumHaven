const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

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
    // Two lines at most: two line heights inside the pill's own padding and border (the padding centres one line).
    const twoLines = await pill.evaluate((node) => {
      const style = getComputedStyle(node);
      return ['paddingTop', 'paddingBottom', 'borderTopWidth', 'borderBottomWidth']
        .reduce((total, name) => total + parseFloat(style[name]), 2 * parseFloat(style.lineHeight));
    });
    expect(pillBox.height).toBeLessThanOrEqual(twoLines + 0.5);
  });
}

// A label's outline closely encloses its text: no label wraps on a wide screen, and the chip ends within its
// padding of the text. On a phone narrower than a label, it wraps inside its container and never overflows.
for (const { name, width, cell } of [{ name: 'desktop', width: 1280, cell: 120 }, { name: 'mobile', width: 375, cell: 343 }]) {
  test(`AlertLabel: the chip hugs its text and never overflows its container (${name})`, async ({ page }) => {
    const texts = ['MBID: Missing CD', 'MBID: Edition missing on MusicBrainz', 'File split suggested',
      'Sample label: a long invented text that is wider than a phone screen'];
    await page.setViewportSize({ width, height: 600 });
    await page.setContent(`<!doctype html><html><body style="margin:0;background:#111;color:#ddd;font:14px system-ui">
      <div style="padding:16px">${texts.map(() => `<div class="cell" style="width:${cell}px;margin-bottom:8px"></div>`).join('')}</div>
      </body></html>`);
    await page.addStyleTag({ path: path.join(staticRoot, 'css', 'runtime/alert-components.css') });
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime', 'alert-components.js') });
    const measured = await page.evaluate((list) => [...document.querySelectorAll('.cell')].map((cellNode, index) => {
      cellNode.innerHTML = window.AlertComponent.buildAlertLabelHtml({ severity: 'warning', message: list[index] });
      const chip = cellNode.firstElementChild;
      const range = document.createRange();
      range.selectNodeContents(chip);
      const lines = [...range.getClientRects()];
      const box = chip.getBoundingClientRect();
      const style = getComputedStyle(chip);
      const inner = box.right - parseFloat(style.paddingRight) - parseFloat(style.borderRightWidth);
      return { lines: new Set(lines.map((line) => Math.round(line.top))).size,
        slack: inner - Math.max(...lines.map((line) => line.right)), overflow: box.right - cellNode.getBoundingClientRect().right };
    }), texts);
    if (name === 'desktop') {
      for (const label of measured) {
        expect(label.lines).toBe(1);
        expect(Math.abs(label.slack)).toBeLessThanOrEqual(0.5);
      }
    } else {
      // Only the longest label is wider than a phone; every other one keeps one line and hugs its text.
      for (const label of measured.slice(0, 3)) {
        expect(label.lines).toBe(1);
        expect(Math.abs(label.slack)).toBeLessThanOrEqual(0.5);
      }
      for (const label of measured) expect(label.overflow).toBeLessThanOrEqual(0.5);
    }
  });
}

// A pill's text sits on its center line: as much space above its capital letters as below their baseline, inside
// the border, in a change (where the pill wraps to two lines at most) and on its own, at the desktop and the mobile
// size. The font's ascent box is not the measure: its ascent and descent differ by font. The baseline is read from
// the text's own line box and the font's ascent, without adding an element: one inside a pill is a flex item.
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
        const context = document.createElement('canvas').getContext('2d');
        context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const metrics = context.measureText('H');
        const range = document.createRange();
        range.selectNodeContents(pill);
        const baseline = range.getClientRects()[0].top + metrics.fontBoundingBoxAscent;
        const cap = metrics.actualBoundingBoxAscent;
        return { above: baseline - cap - (box.top + parseFloat(style.borderTopWidth)),
                 below: box.bottom - parseFloat(style.borderBottomWidth) - baseline };
      });
      expect(Math.abs(insets.above - insets.below), `${selector} ${JSON.stringify(insets)}`).toBeLessThanOrEqual(1);
    }
  });
}
