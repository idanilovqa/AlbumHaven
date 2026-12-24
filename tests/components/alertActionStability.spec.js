const { test, expect } = require('./sdk');

test('alert removal action stays in place when hovered and accepts an edge click', async ({ mount }) => {
  const { page, root } = await mount('OnPageAlert');
  await root.evaluate((element) => {
    element.innerHTML = buildOnPageAlertHtml({
      severity: 'warning',
      message: 'Album files are missing.',
      actionsHtml: ButtonComponent.renderButton({ label: 'Remove from library' }),
    }) + '<output id="result"></output>';
    document.querySelector('button').addEventListener('click', () => {
      document.querySelector('#result').textContent = 'Removal requested';
    });
  });
  const button = page.getByRole('button', { name: 'Remove from library', exact: true });
  const before = await button.boundingBox();
  await button.hover();
  expect(await button.boundingBox()).toEqual(before);
  const edge = await button.evaluate(node => ({
    x: node.clientWidth / 2, y: node.clientHeight - 1,
  }));
  await button.click({ position: edge });
  await expect(page.locator('#result')).toHaveText('Removal requested');
});

test('bare lightbox close has no pointer outline and retains its keyboard focus ring', async ({ mount }) => {
  const { page } = await mount('ActionButton', { fixture: 'ActionButton/lightbox' });
  await page.locator('#image-lightbox').evaluate((element) => { element.hidden = false; });
  const close = page.getByRole('button', { name: 'Close full-screen cover', exact: true });
  await expect(close).toHaveCSS('outline-style', 'none');
  await page.keyboard.press('Tab');
  await expect(close).toBeFocused();
  await expect(close).toHaveCSS('outline-style', 'solid');
  await expect(close).toHaveCSS('outline-width', '2px');
});
