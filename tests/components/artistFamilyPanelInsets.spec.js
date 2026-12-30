const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Everything in the Artist Family panel starts and ends on the same two lines: the header, the switch row and the
// list's rows, whether or not the list scrolls. The row's two switches share one line: the first starts it, the
// last ends it. Inside a row the trailing element is as far from the row's end as
// the row's first element is from its start.
const root = path.resolve(__dirname, '../..');
const origin = 'http://artist-family-panel-insets.test';
const template = fs.readFileSync(path.join(root, 'music_app/templates/index.html'), 'utf8');
const start = template.indexOf('<aside class="artist-family-panel"');
const panel = template.slice(start, template.indexOf('</aside>', start) + '</aside>'.length)
  .replace(/{%[^]*?%}|{{[^]*?}}/g, '').replace(' hidden>', '>').replace('class="artist-family-panel"', 'class="artist-family-panel is-open"');

const row = (index) => `<div class="ui-filter-pill ui-filter-pill--static ui-filter-pill--detailed ui-filter-pill--clipped artist-family-panel__artist">`
  + `<span class="ui-filter-pill__text"><span class="ui-filter-pill__label artist-family-panel__name">Band ${index} with a long name that is cut</span>`
  + `<span class="ui-filter-pill__detail">Ada Birk: member, since 1999</span></span><a class="ui-external-link" data-trailing href="https://musicbrainz.org/">MB</a></div>`;

async function open(page, { width, rows }) {
  await page.setViewportSize({ width, height: 700 });
  await page.route(`${origin}/`, (route) => route.fulfill({
    contentType: 'text/html',
    body: `<!doctype html><html data-appearance-mode="dark"><body style="margin:0;--app-bar-height:56px;--player-height:80px">${panel}</body></html>`,
  }));
  await page.goto(`${origin}/`);
  for (const file of ['runtime/base-layout.css', 'scrollbar.css', 'button-component.css', 'gallery-main.css', 'mobile-layout.css']) {
    await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
  }
  await page.evaluate(({ html, count }) => {
    document.querySelector('[data-gallery-family-panel-body]').innerHTML = Array.from({ length: count }, (_, index) => html.replace('Band 0', `Band ${index}`)).join('');
  }, { html: row(0), count: rows });
  return page.evaluate(() => {
    const box = (selector) => document.querySelector(selector).getBoundingClientRect();
    const body = document.querySelector('[data-gallery-family-panel-body]');
    const first = box('.artist-family-panel__artist');
    return {
      scrolls: body.scrollHeight > body.clientHeight,
      heading: box('.artist-family-panel__heading'), first,
      toggle: box('#artist-family-combine-similar'), lastToggle: box('#artist-family-all-albums'),
      startGap: box('.artist-family-panel__artist .ui-filter-pill__text').left - first.left,
      endGap: first.right - box('.artist-family-panel__artist [data-trailing]').right,
      height: first.height,
    };
  });
}

test('a switch of the panel has its knob as far from the track\'s end when on as from its start when off', async ({ page }) => {
  await open(page, { width: 1280, rows: 2 });
  await page.addStyleTag({ content: '.gallery-switch__knob { transition: none !important; }' });
  const gaps = await page.evaluate(() => ['#artist-family-combine-similar', '#artist-family-all-albums'].map((id) => {
    const element = document.querySelector(id);
    const control = element.matches('[aria-checked]') ? element : element.closest('[aria-checked]');
    const box = (selector) => control.querySelector(selector).getBoundingClientRect();
    control.setAttribute('aria-checked', 'false');
    const off = box('.gallery-switch__knob').left - box('.gallery-switch__track').left;
    control.setAttribute('aria-checked', 'true');
    return { off, on: box('.gallery-switch__track').right - box('.gallery-switch__knob').right };
  }));
  for (const gap of gaps) expect(Math.abs(gap.on - gap.off)).toBeLessThanOrEqual(0.5);
});

for (const width of [1280, 390]) {
  test(`a switch has no fill under the pointer, pressed or focused, and the keyboard's focus is the shared line at ${width}px`, async ({ page }) => {
    await open(page, { width, rows: 2 });
    for (const file of ['runtime/trigger-anchor.css', 'appearance-backgrounds.css']) {
      await page.addStyleTag({ path: path.join(root, 'music_app/static/css', file) });
    }
    // Beside the panel's two, one in a menu, whose other buttons do fill.
    await page.evaluate(() => {
      document.documentElement.dataset.appearancePalette = 'solid-black';
      document.documentElement.style.setProperty('--appearance-interaction-outline', 'rgb(85, 199, 255)');
      document.body.insertAdjacentHTML('afterbegin', '<div class="gallery-anchored-menu is-open" style="position:fixed;top:0;left:0;width:200px;z-index:99999">'
        + '<button class="gallery-switch" id="menu-switch" type="button" role="switch" aria-checked="false"><span>Hoard</span><span class="gallery-switch__track"><span class="gallery-switch__knob"></span></span></button></div>');
    });
    const look = (locator) => locator.evaluate((node) => {
      const style = getComputedStyle(node);
      return { fill: style.backgroundColor, line: style.outlineStyle === 'none' ? 'none' : style.outlineColor, focused: node.matches(':focus-visible') };
    });
    const plain = { fill: 'rgba(0, 0, 0, 0)', line: 'none', focused: false };
    const switches = ['#menu-switch', '#artist-family-combine-similar', '#artist-family-all-albums'].map((id) => page.locator(id));
    for (const control of switches) {
      await page.keyboard.press('Tab');
      expect(await look(control)).toEqual({ fill: plain.fill, line: 'rgb(85, 199, 255)', focused: true });
    }
    for (const control of switches) {
      await control.hover();
      expect((await look(control)).fill).toBe(plain.fill);
      await page.mouse.down();
      expect(await look(control)).toEqual(plain);
      await page.mouse.up();
    }
  });
  for (const rows of [2, 40]) {
    test(`the family panel has one inset at ${width}px with ${rows} rows`, async ({ page }) => {
      const seen = await open(page, { width, rows });
      expect(seen.scrolls).toBe(rows === 40);
      expect(Math.abs(seen.lastToggle.right - seen.first.right)).toBeLessThanOrEqual(1);
      expect(seen.lastToggle.top).toBe(seen.toggle.top);
      expect(seen.lastToggle.left).toBeGreaterThan(seen.toggle.right);
      expect(Math.abs(seen.heading.right - seen.first.right)).toBeLessThanOrEqual(1);
      expect(Math.abs(seen.toggle.left - seen.first.left)).toBeLessThanOrEqual(1);
      expect(Math.abs(seen.heading.left - seen.first.left)).toBeLessThanOrEqual(1);
      expect(Math.abs(seen.startGap - seen.endGap)).toBeLessThanOrEqual(1);
      expect(seen.height).toBe(60);
    });
  }
}
