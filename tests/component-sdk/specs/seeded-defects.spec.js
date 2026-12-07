// Each SDK check must fail on a real defect seeded into a mounted component. A check that passes
// here would also pass a broken component.
const {
  test, expect, expectAnchored, expectEveryVisibleControlReachable, expectLines, expectNoClippedLeading,
  expectNoHorizontalOverflow, expectReturnTo, expectStableDuring, expectTruncated, expectUnobscured,
} = require('../index.js');

const MESSAGE = 'Album Haven could not reach the library folder. Check that the drive is connected, then try again.';
const mountAlert = (mount) => mount('OnPageAlert', { macro: 'on_page_alert', kwargs: { message: MESSAGE, severity: 'warning' } });
const mountButton = (mount, kwargs = {}) => mount('Button', { macro: 'ui_button', kwargs: { label: 'Open filters', ...kwargs } });

test('expectUnobscured fails when a layer covers part of the alert', async ({ mount, page }) => {
  const host = await mountAlert(mount);
  await host.evaluate((root) => {
    const alert = root.querySelector('.on-page-alert').getBoundingClientRect();
    root.insertAdjacentHTML('beforeend', `<div class="seeded-cover" style="position: fixed; left: ${alert.left}px; top: ${alert.top}px; width: ${alert.width / 2}px; height: ${alert.height}px; background: red"></div>`);
  });
  await expect(expectUnobscured(page.getByRole('alert'))).rejects.toThrow(/div\.seeded-cover/);
});

test('expectLines fails when the alert message wraps', async ({ mount, page }) => {
  await mountAlert(mount);
  await page.locator('#sdk-mount').evaluate((root) => { root.style.width = '320px'; });
  await expect(expectLines(page.locator('.on-page-alert__message'), 1)).rejects.toThrow(/rendered text lines/);
});

test('expectTruncated tells a cut-off Button label from one that fits', async ({ mount, page }) => {
  await mountButton(mount, { label: 'Rescan every library folder and rebuild the gallery' });
  const label = page.locator('.ui-button__content');
  await page.getByRole('button').evaluate((button) => { button.style.maxWidth = '120px'; button.style.overflow = 'hidden'; });
  await label.evaluate((content) => { content.style.display = 'block'; content.style.overflow = 'hidden'; content.style.textOverflow = 'ellipsis'; });
  await expectTruncated(label);
  await expect(expectTruncated(label, false)).rejects.toThrow(/fits its box/);
});

test('expectNoHorizontalOverflow fails when a table column pushes past the viewport', async ({ mount, page }) => {
  const host = await mount('CompactDataTable');
  await host.evaluate((root) => {
    root.innerHTML = window.buildCompactDataTable({
      ariaLabel: 'Seeded', columns: '900px 900px', columnsConfig: [{ key: 'a', label: 'A' }, { key: 'b', label: 'B' }], rows: [{ key: 'one', cells: { a: 'a', b: 'b' } }],
    });
  });
  await expect(expectNoHorizontalOverflow(page)).rejects.toThrow(/\[role=cell\].* ends at \d+ > \d+/);
});

test('expectNoClippedLeading fails when the first column starts before its container', async ({ mount, page }) => {
  const host = await mount('CompactDataTable');
  await host.evaluate((root) => {
    root.innerHTML = window.buildCompactDataTable({ ariaLabel: 'Seeded', columnsConfig: [{ key: 'a', label: 'Title' }], rows: [{ key: 'one', cells: { a: 'a' } }] });
    root.querySelector('.compact-data-table-header').style.marginLeft = '-24px';
  });
  const table = page.getByRole('table', { name: 'Seeded' });
  await expect(expectNoClippedLeading(table.getByRole('columnheader', { name: 'Title' }), table)).rejects.toThrow(/leading \(left\) edge/);
});

test('expectAnchored fails when the panel opens with a gap below its trigger', async ({ mount, page }) => {
  const host = await mountButton(mount);
  await host.evaluate((root) => {
    const button = root.querySelector('button').getBoundingClientRect();
    root.insertAdjacentHTML('beforeend', `<div class="seeded-panel" style="position: fixed; left: ${button.left}px; top: ${button.bottom + 6}px; width: 200px; height: 80px"></div>`);
  });
  await expectAnchored(page.getByRole('button'), page.locator('.seeded-panel'), { tolerance: 8 });
  await expect(expectAnchored(page.getByRole('button'), page.locator('.seeded-panel'))).rejects.toThrow(/panel top meets trigger bottom/);
});

test('expectStableDuring fails when an action shifts the Button', async ({ mount, page }) => {
  await mountButton(mount);
  const button = page.getByRole('button');
  await expectStableDuring(button, () => button.hover());
  await expect(expectStableDuring(button, () => page.locator('#sdk-mount').evaluate((root) => { root.style.paddingTop = '40px'; })))
    .rejects.toThrow(/distinct element boxes/);
});

test('expectEveryVisibleControlReachable fails when a Button is taken out of the Tab order', async ({ mount, page }) => {
  await mountButton(mount, { attributes: { tabindex: '-1' } });
  await expect(expectEveryVisibleControlReachable(page)).rejects.toThrow(/Open filters/);
});

test('expectReturnTo fails when closing a surface leaves focus elsewhere', async ({ mount, page }) => {
  const host = await mountButton(mount);
  await host.evaluate((root) => root.insertAdjacentHTML('beforeend', '<div class="seeded-panel" tabindex="-1">Panel</div>'));
  const trigger = page.getByRole('button');
  await trigger.focus();
  await expectReturnTo(trigger, () => trigger.focus());
  await expect(expectReturnTo(trigger, () => page.locator('.seeded-panel').focus())).rejects.toThrow(/focus returns/);
});

test.describe('strict mounts', () => {
  test.fail(true, 'Seeded: the backend fixture must fail a test whose request has no scripted response.');
  test('an unscripted request fails the test', async ({ mount, backend, page }) => {
    await mountButton(mount);
    expect(await page.evaluate(() => fetch('/api/unscripted').then((response) => response.status))).toBe(501);
    expect(backend.unmatched()).toEqual(['GET /api/unscripted']);
  });
});

test.describe('page errors', () => {
  test.fail(true, 'Seeded: the backend fixture must fail a test whose page throws.');
  test('an uncaught page error fails the test', async ({ mount, page }) => {
    await mountButton(mount);
    await page.evaluate(() => setTimeout(() => { throw new Error('seeded page error'); }));
    await page.waitForTimeout(50);
  });
});
