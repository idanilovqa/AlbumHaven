const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const SUFFIX = '/2021 - Harbor Lights - Harbor Field';

// PathInput's suffix: dim text drawn inline right after the typed text (the placeholder when empty), on the same
// text line, following typing, deleting and pasting, with no hover effect.
async function field(page, { value = 'X:/Library', suffix = SUFFIX, css = '' } = {}) {
  await page.setViewportSize({ width: 900, height: 300 });
  await page.setContent(`<!doctype html><html><body style="margin:0;padding:24px;background:#000;color:#ddd;font:14px system-ui">
    <div id="host" style="width:620px"></div><style>${css}</style></body></html>`);
  await page.addStyleTag({ path: path.join(staticRoot, 'css', 'button-component.css') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js', 'button-component.js') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js', 'path-input.js') });
  await page.evaluate(({ value, suffix }) => {
    const host = document.getElementById('host');
    host.innerHTML = window.AlbumHavenPathInput.render({ value, placeholder: 'Folder to hold the album folder',
      ariaLabel: 'Folder to hold the album folder', canBrowse: true, suffix: { text: suffix, editable: true } });
    window.AlbumHavenPathInput.bindSuffix(host.querySelector('.ui-path-input'));
  }, { value, suffix });
  return page.locator('#host input');
}

// The typed text's right edge (the placeholder's when empty), from the input's own font, and the suffix's left edge.
const edges = (page) => page.evaluate(() => {
  const input = document.querySelector('#host input');
  const style = getComputedStyle(input);
  const context = document.createElement('canvas').getContext('2d');
  context.font = style.font;
  const text = input.value || input.placeholder;
  const box = input.getBoundingClientRect();
  const right = box.left + parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft)
    + context.measureText(text).width - input.scrollLeft;
  return { right, suffix: document.querySelector('[data-path-input-suffix]').getBoundingClientRect().left };
});

test('PathInput suffix starts where the typed text ends, while typing, deleting and pasting, and after the placeholder', async ({ page }) => {
  const input = await field(page);
  await expect(page.locator('[data-path-input-suffix]')).toHaveText(SUFFIX);
  let at = await edges(page);
  expect(Math.abs(at.suffix - at.right), JSON.stringify(at)).toBeLessThanOrEqual(1);

  await input.click();
  await page.keyboard.press('End');
  await page.keyboard.type('/Soundtracks');
  await expect(input).toHaveValue('X:/Library/Soundtracks');
  at = await edges(page);
  expect(Math.abs(at.suffix - at.right), JSON.stringify(at)).toBeLessThanOrEqual(1);

  for (let index = 0; index < 'Soundtracks'.length; index += 1) await page.keyboard.press('Backspace');
  at = await edges(page);
  expect(Math.abs(at.suffix - at.right), JSON.stringify(at)).toBeLessThanOrEqual(1);

  await page.evaluate(() => {
    const element = document.querySelector('#host input');
    element.value = `${element.value}Pasted Folder`;
    element.dispatchEvent(new Event('input', { bubbles: true }));
  });
  at = await edges(page);
  expect(Math.abs(at.suffix - at.right), JSON.stringify(at)).toBeLessThanOrEqual(1);

  await input.fill('');
  await expect(input).toHaveValue('');
  at = await edges(page);
  expect(Math.abs(at.suffix - at.right), JSON.stringify(at)).toBeLessThanOrEqual(1);
});

test('PathInput suffix has no hover fill, underline or colour change, and shows the text cursor', async ({ page }) => {
  await field(page);
  const suffix = page.locator('[data-path-input-suffix]');
  const look = () => suffix.evaluate((node) => {
    const style = getComputedStyle(node);
    return { color: style.color, opacity: style.opacity, background: style.backgroundColor,
             decoration: style.textDecorationLine, cursor: style.cursor };
  });
  const before = await look();
  await suffix.hover();
  const hovered = await look();
  expect(hovered).toEqual(before);
  expect(hovered).toMatchObject({ background: 'rgba(0, 0, 0, 0)', decoration: 'none', cursor: 'text' });
});

// The ink of the typed text and of the suffix, drawn in one colour for the test, lies on the same rows: one text
// line, one baseline and centre, empty or not, focused or not.
async function inkRows(page) {
  const box = await page.locator('#host .ui-path-input__field').boundingBox();
  const png = (await page.screenshot({ clip: box })).toString('base64');
  return page.evaluate(async ({ png }) => {
    const image = new Image();
    image.src = `data:image/png;base64,${png}`;
    await image.decode();
    const canvas = document.createElement('canvas');
    canvas.width = image.width;
    canvas.height = image.height;
    const context = canvas.getContext('2d');
    context.drawImage(image, 0, 0);
    const field = document.querySelector('#host .ui-path-input__field').getBoundingClientRect();
    const split = document.querySelector('[data-path-input-suffix]').getBoundingClientRect().left - field.left;
    const rows = (from, to) => {
      const { data } = context.getImageData(Math.round(from), 0, Math.round(to - from), canvas.height);
      let top = null; let bottom = null;
      for (let y = 0; y < canvas.height; y += 1) {
        for (let x = 0; x < Math.round(to - from); x += 1) {
          if (data[(y * Math.round(to - from) + x) * 4] > 128) { top ??= y; bottom = y; break; }
        }
      }
      return [top, bottom];
    };
    return { typed: rows(12, split - 1), suffix: rows(split + 1, Math.min(canvas.width, split + 60)) };
  }, { png });
}

test('PathInput suffix sits on the typed text\'s line: same baseline and centre, empty or not, focused or not', async ({ page }) => {
  const css = `.ui-path-input input, .ui-path-input input::placeholder { color: #fff !important; caret-color: transparent; }
    .ui-path-input__suffix { color: #fff !important; opacity: 1 !important; }
    .ui-path-input { background: #000 !important; border-color: #000 !important; }`;
  const input = await field(page, { value: 'HHHH', suffix: 'HHHH', css });
  const unfocused = await inkRows(page);
  expect(unfocused.typed[0], JSON.stringify(unfocused)).not.toBeNull();
  expect(unfocused.suffix, JSON.stringify(unfocused)).toEqual(unfocused.typed);
  await input.click();
  await page.keyboard.press('End');
  const focused = await inkRows(page);
  expect(focused.suffix, JSON.stringify(focused)).toEqual(focused.typed);
  await page.evaluate(() => {
    const element = document.querySelector('#host input');
    element.placeholder = 'HHHH';
    element.value = '';
    element.dispatchEvent(new Event('input', { bubbles: true }));
  });
  const empty = await inkRows(page);
  expect(empty.suffix, JSON.stringify(empty)).toEqual(empty.typed);
});
