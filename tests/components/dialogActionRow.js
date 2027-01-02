const { expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// The phone widths a dialog's action row is checked at.
const PHONES = [{ width: 390, height: 844 }, { width: 360, height: 740 }];

// Every shown action lies between the dialog's content edges, in the order given, with its words whole on one line.
async function expectActionsInsideDialog(dialog, labels) {
  const row = dialog.locator('.confirm-modal-actions');
  await expect(row.locator('button:visible')).toHaveText(labels);
  const { left, right, buttons } = await row.evaluate((element) => {
    const panel = element.closest('.confirm-modal-dialog');
    const box = panel.getBoundingClientRect();
    const style = getComputedStyle(panel);
    return {
      left: box.left + parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft),
      right: box.right - parseFloat(style.borderRightWidth) - parseFloat(style.paddingRight),
      buttons: [...element.querySelectorAll('button')].filter((button) => button.offsetParent).map((button) => {
        const rect = button.getBoundingClientRect();
        return { label: button.textContent.trim(), left: rect.left, right: rect.right, top: rect.top, height: rect.height,
          wordsCut: button.scrollWidth > button.clientWidth };
      }),
    };
  });
  for (const button of buttons) {
    expect(button.left, `${button.label} starts inside the dialog's content`).toBeGreaterThanOrEqual(left - 0.5);
    expect(button.right, `${button.label} ends inside the dialog's content`).toBeLessThanOrEqual(right + 0.5);
    expect(button.wordsCut, `${button.label} shows all its words`).toBe(false);
    expect(button.height, `${button.label} keeps one line`).toBeLessThanOrEqual(36);
  }
  buttons.slice(1).forEach((button, index) => {
    const before = buttons[index];
    expect(button.top > before.top + 1 ? button.top >= before.top + before.height : button.left >= before.right,
      `${button.label} comes after ${before.label} without touching it`).toBe(true);
  });
}

module.exports = { PHONES, expectActionsInsideDialog };
