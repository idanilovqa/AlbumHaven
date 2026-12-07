const { test, expect, expectNoClippedLeading, expectNoHorizontalOverflow, rect, scrollTo } = require('../index.js');

const ROWS = Array.from({ length: 40 }, (_, index) => ({
  key: `album-${index}`,
  cells: { title: `Album number ${index + 1}`, path: `Artist ${index + 1} / Album number ${index + 1} / 01 - Opening track.mp3`, size: `${(index + 1) * 3} MB` },
}));

// A local-overflow table: wide columns scroll inside the table, never the page.
const buildTable = (host) => host.evaluate((root, rows) => {
  root.innerHTML = `<div style="max-height: 320px; overflow-y: auto" data-scroller>${window.buildCompactDataTable({
    ariaLabel: 'Problem files',
    overflow: 'local',
    columns: '220px 560px 90px',
    columnsConfig: [{ key: 'title', label: 'Title' }, { key: 'path', label: 'Path' }, { key: 'size', label: 'Size' }],
    rows,
  })}</div>`;
}, ROWS);

test('a wide CompactDataTable scrolls inside itself and its first column is never clipped', async ({ mount, page }) => {
  await buildTable(await mount('CompactDataTable'));
  const table = page.getByRole('table', { name: 'Problem files' });

  await expect(table.getByRole('row')).toHaveCount(ROWS.length + 1);
  await expectNoHorizontalOverflow(page, page.locator('#sdk-mount'));
  await expectNoClippedLeading(table.getByRole('columnheader', { name: 'Title' }), table);

  const scroller = page.locator('[data-scroller]');
  const landed = await scrollTo(scroller, { top: 10_000 });
  expect(landed.top).toBeGreaterThan(0);
  const lastRow = table.getByRole('row').last();
  await expect(lastRow).toContainText(`Album number ${ROWS.length}`);
  const [rowBox, scrollerBox] = await Promise.all([rect(lastRow), rect(scroller)]);
  expect(rowBox.bottom, 'the last row is fully inside the scroller').toBeLessThanOrEqual(scrollerBox.bottom + 0.5);
});
