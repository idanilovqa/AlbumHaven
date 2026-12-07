const { test, expect, expectNoHorizontalOverflow, expectUnobscured, rect } = require('../index.js');

const MESSAGE = 'Album Haven could not reach the library folder. Check that the drive is connected, then try again.';

test('the Jinja on_page_alert and buildOnPageAlertHtml draw the same alert', async ({ mount, page }) => {
  const host = await mount('OnPageAlert', { macro: 'on_page_alert', kwargs: { message: MESSAGE, severity: 'warning', title: 'Library offline' } });
  await host.evaluate((root, message) => root.insertAdjacentHTML('beforeend', window.buildOnPageAlertHtml({ message, severity: 'warning', title: 'Library offline' })), MESSAGE);
  const [template, script] = [page.locator('.on-page-alert').first(), page.locator('.on-page-alert').last()];

  for (const part of ['', ' .on-page-alert__icon', ' .on-page-alert__title', ' .on-page-alert__message']) {
    const [fromTemplate, fromScript] = await Promise.all([rect(template.locator(`:scope${part}`)), rect(script.locator(`:scope${part}`))]);
    expect({ width: fromScript.width, height: fromScript.height }, `size of .on-page-alert${part}`).toEqual({ width: fromTemplate.width, height: fromTemplate.height });
  }
});

test('an OnPageAlert wraps its message inside the viewport and nothing covers it', async ({ mount, page }) => {
  await mount('OnPageAlert', { macro: 'on_page_alert', kwargs: { message: MESSAGE, severity: 'error', title: 'Library offline' } });
  const alert = page.getByRole('alert');

  await expect(alert.locator('.on-page-alert__title')).toHaveText('Library offline');
  await expect(alert.locator('.on-page-alert__message')).toHaveText(MESSAGE);
  await expectUnobscured(alert.locator('.on-page-alert__message'));
  await expectNoHorizontalOverflow(page);
});
