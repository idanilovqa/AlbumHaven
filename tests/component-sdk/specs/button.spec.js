const { test, expect, expectEveryVisibleControlReachable, expectLines, expectUnobscured, rect } = require('../index.js');

const computed = (locator) => locator.evaluate((element) => {
  const style = getComputedStyle(element);
  return { color: style.color, background: style.backgroundColor, border: style.borderTopColor, radius: style.borderTopLeftRadius };
});

test('the Jinja ui_button and ButtonComponent.renderButton draw the same Button', async ({ mount, page }) => {
  const host = await mount('Button', { macro: 'ui_button', kwargs: { label: 'Save changes', variant: 'primary', class_name: 'from-template' } });
  await host.evaluate((root) => root.insertAdjacentHTML('beforeend', window.ButtonComponent.renderButton({ label: 'Save changes', variant: 'primary', className: 'from-script' })));
  const [template, script] = [page.locator('.from-template'), page.locator('.from-script')];

  const [templateBox, scriptBox] = await Promise.all([rect(template), rect(script)]);
  expect(scriptBox.width).toBe(templateBox.width);
  expect(scriptBox.height).toBe(templateBox.height);
  expect(await computed(script)).toEqual(await computed(template));
});

test('a Button is unobscured, keeps its label on one line, and is a Tab stop', async ({ mount, page }) => {
  await mount('Button', { macro: 'ui_button', kwargs: { label: 'Rescan the whole library now', variant: 'secondary' } });
  const button = page.getByRole('button', { name: 'Rescan the whole library now' });

  await expectUnobscured(button);
  await expectLines(button.locator('.ui-button__content'), 1);
  await expectEveryVisibleControlReachable(page);
});
