const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const SHORT = "Put in this album's own cover.";
const MIDDLE = "Replaced with this album's own cover from its folder.";
const LONG = 'The lettering reads Amberline, but the title cannot be read at this size. The own cover shows a red bar that this one lacks.';

for (const [name, width] of [['a phone', 366], ['a PC', 1000]]) {
  test(`wrapped compact alerts on ${name} show every word, and their action stands beside the text at the right edge`, async ({ page }) => {
    await page.setViewportSize({ width: width + 24, height: 500 });
    await page.setContent(`<!doctype html><html><body style="margin:0;padding:12px;background:#000;color:#eee;font-family:system-ui,sans-serif">
      <div id="host" style="display:grid;gap:8px"></div></body></html>`);
    await page.addStyleTag({ path: path.join(staticRoot, 'css/runtime/alert-components.css') });
    await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/alert-components.js') });
    const alerts = await page.evaluate((messages) => {
      const action = '<button type="button" style="padding:4px 9px;font-size:12px">Undo</button>';
      document.getElementById('host').innerHTML = messages.map(([message, undo]) => AlertComponent.buildOnPageAlertHtml({
        severity: 'info', role: 'status', compact: 'wrapped', title: 'Cover', message, ...(undo ? { actionsPlacement: 'inline', actionsHtml: action } : {}),
      })).join('');
      return [...document.querySelectorAll('.on-page-alert')].map((node) => {
        const box = (selector) => node.querySelector(selector)?.getBoundingClientRect().toJSON();
        const text = node.querySelector('.on-page-alert__message');
        return { alert: node.getBoundingClientRect().toJSON(), icon: box('.on-page-alert__icon'), title: box('.on-page-alert__title'), text: box('.on-page-alert__message'),
          button: box('button'), cut: text.scrollWidth > text.clientWidth + 1 || text.scrollHeight > text.clientHeight + 1,
          sizes: [getComputedStyle(node.querySelector('.on-page-alert__title')).fontSize, getComputedStyle(text).fontSize, getComputedStyle(node).padding] };
      });
    }, [[SHORT, true], [MIDDLE, true], [LONG, true], [LONG, false]]);

    for (const { alert, icon, title, text, button, cut, sizes } of alerts) {
      expect(cut).toBe(false);
      expect(alert.right).toBeLessThanOrEqual(width + 12.5);
      expect([icon.width, icon.height]).toEqual([28, 28]);
      expect(sizes).toEqual(alerts[0].sizes);
      if (!button) continue;
      expect(button.left).toBeGreaterThanOrEqual(text.right);
      expect(button.top).toBeLessThan(text.bottom);
      // The same distance to the edge in each, and level with the title and the message together.
      expect(Math.abs((alert.right - button.right) - (alerts[0].alert.right - alerts[0].button.right))).toBeLessThanOrEqual(0.5);
      expect(Math.abs((button.top + button.bottom) / 2 - (Math.min(title.top, button.top) + Math.max(text.bottom, button.bottom)) / 2)).toBeLessThanOrEqual(2);
    }
  });
}
