// Focus and keyboard assertions driven by real key presses.
const { expect } = require('@playwright/test');

// Presses Tab from the top of the document until focus leaves the page, comes back to a stop it
// already reached, or `limit` stops are seen. Returns the stops, described, in order.
async function tabOrder(page, { limit = 50 } = {}) {
  await page.evaluate(() => {
    document.activeElement?.blur();
    window.componentSdk.tabStops = [];
  });
  for (let index = 0; index < limit; index += 1) {
    await page.keyboard.press('Tab');
    const added = await page.evaluate(() => {
      const element = document.activeElement;
      const { tabStops } = window.componentSdk;
      if (!element || element === document.body || tabStops.includes(element)) return false;
      tabStops.push(element);
      return true;
    });
    if (!added) break;
  }
  return page.evaluate(() => window.componentSdk.tabStops.map((element) => window.componentSdk.describe(element)));
}

// Every visible, enabled control inside `scope` is a Tab stop. A native control counts even with
// tabindex="-1" (that is the defect this catches); another element counts when it opts in to Tab.
async function expectEveryVisibleControlReachable(page, scope = page.locator('#sdk-mount')) {
  await tabOrder(page);
  const unreachable = await scope.evaluate((root) => [...root.querySelectorAll('a[href], button, input, select, textarea, [tabindex], [contenteditable="true"]')]
    .filter((element) => element.matches('a[href], button, input, select, textarea') || element.tabIndex >= 0)
    .filter((element) => element.getClientRects().length && !element.disabled && getComputedStyle(element).visibility !== 'hidden')
    .filter((element) => !window.componentSdk.tabStops.includes(element))
    .map((element) => window.componentSdk.describe(element)));
  expect(unreachable, 'visible controls Tab never reaches').toEqual([]);
}

// After `action` (closing a menu, a dialog, a panel), focus is back on `target`.
async function expectReturnTo(target, action) {
  await action();
  await expect(target, 'focus returns to the element that opened the surface').toBeFocused();
}

module.exports = { expectEveryVisibleControlReachable, expectReturnTo, tabOrder };
