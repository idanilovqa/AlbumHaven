const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');

// A full-span row attached to the row above reads as that row's sub-line: no divider between them (the divider
// comes after the pair), its content indented from the row's left edge, and an elbow joining them on the left.
test('CompactDataTable attached row: no divider above it, indented content, a connector from the row above', async ({ page }) => {
  await page.setViewportSize({ width: 1000, height: 400 });
  await page.setContent(`<!doctype html><html><body style="margin:0;padding:24px;background:#111;color:#ddd;font:14px system-ui">
    <div id="host" style="width:800px"></div></body></html>`);
  await page.addStyleTag({ path: path.join(staticRoot, 'css', 'runtime/compact-data-table.css') });
  await page.addScriptTag({ content: 'window.escapeHtml = (value) => String(value ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\\"": "&quot;" }[c]));' });
  await page.addScriptTag({ path: path.join(staticRoot, 'js', 'runtime/compact-data-table.js') });
  await page.evaluate(() => {
    document.getElementById('host').innerHTML = window.buildCompactDataTable({
      ariaLabel: 'Changes', frame: 'outline',
      columnsConfig: [{ key: 'artist', label: 'Artist' }, { key: 'track', label: 'Track' }],
      rows: [{ key: 'a', cells: { artist: 'Harbor Lights', track: '4 · Quay at Dusk' } },
             { key: 'a:move', fullSpanContent: '<span id="sub">Move to</span>', attached: true },
             { key: 'b', cells: { artist: 'Harbor Lights', track: '5 · Low Tide' } }],
    });
  });

  await expect(page.locator('#sub')).toHaveText('Move to');
  const geometry = await page.evaluate(() => {
    const [above, attached, after] = ['a', 'a:move', 'b'].map((key) => document.querySelector(`[data-cdt-row-key="${key}"]`));
    const connector = getComputedStyle(attached, '::before');
    const firstCell = above.querySelector('[role="cell"]').getBoundingClientRect();
    return {
      dividerAbove: getComputedStyle(attached).borderTopWidth, dividerAfter: getComputedStyle(after).borderTopWidth,
      indent: document.getElementById('sub').getBoundingClientRect().left - firstCell.left,
      connector: { content: connector.content, left: connector.borderLeftWidth, bottom: connector.borderBottomWidth,
                   top: parseFloat(connector.top), x: attached.getBoundingClientRect().left + parseFloat(connector.left),
                   width: parseFloat(connector.width) },
      cellLeft: firstCell.left, subLeft: document.getElementById('sub').getBoundingClientRect().left,
    };
  });
  expect(geometry.dividerAbove).toBe('0px');
  expect(geometry.dividerAfter).toBe('1px');
  expect(geometry.indent).toBeGreaterThanOrEqual(16);
  expect(geometry.connector).toMatchObject({ content: '""', left: '1px', bottom: '1px', top: 0 });
  // The elbow starts under the row's first cell and ends before the indented content.
  expect(geometry.connector.x).toBeGreaterThanOrEqual(geometry.cellLeft);
  expect(geometry.connector.x + geometry.connector.width).toBeLessThanOrEqual(geometry.subLeft);
});
