const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const staticRoot = path.resolve(__dirname, '../../music_app/static');
const SUFFIX = '/2021 - Harbor Lights - Harbor Field';

// PathInput's suffix: dim text drawn inline right after the typed text (the placeholder when empty), on the same
// text line, following typing, deleting and pasting, with no hover effect.
async function field(page, { value = 'X:/Library', suffix = SUFFIX, css = '', width = 620, showEnd = false } = {}) {
  await page.setViewportSize({ width: 900, height: 300 });
  await page.setContent(`<!doctype html><html><body style="margin:0;padding:24px;background:#000;color:#ddd;font:14px system-ui">
    <div id="host" style="width:${width}px"></div><style>${css}</style></body></html>`);
  await page.addStyleTag({ path: path.join(staticRoot, 'css', 'button-component.css') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js', 'button-component.js') });
  await page.addScriptTag({ path: path.join(staticRoot, 'js', 'path-input.js') });
  await page.evaluate(({ value, suffix, showEnd }) => {
    const host = document.getElementById('host');
    host.innerHTML = window.AlbumHavenPathInput.render({ value, placeholder: 'Folder for the album',
      ariaLabel: 'Folder for the album', canBrowse: true, showEnd,
      ...(suffix ? { suffix: { text: suffix, editable: true } } : {}) });
    window.AlbumHavenPathInput.bindSuffix(host.querySelector('.ui-path-input'));
  }, { value, suffix, showEnd });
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

// Each line of the suffix's text as drawn, beside the box and the input's own line.
const places = (page) => page.evaluate(() => {
  const range = document.createRange();
  range.selectNodeContents(document.querySelector('[data-path-input-suffix]'));
  const edges = ({ left, top, right, bottom }) => ({ left, top, right, bottom });
  return { lines: [...range.getClientRects()].map(edges), input: edges(document.querySelector('#host input').getBoundingClientRect()),
    box: edges(document.querySelector('#host .ui-path-input').getBoundingClientRect()) };
});

test('PathInput suffix that does not fit beside the typed text stands whole on a line under it, and goes back when it fits', async ({ page }) => {
  const input = await field(page, { value: 'X:/Library/Fixture Avenue', width: 290 });
  const expectUnder = async () => {
    const { lines, input: typed, box } = await places(page);
    expect(lines.length).toBeGreaterThan(0);
    for (const line of lines) {
      expect(line.top, 'under the typed text').toBeGreaterThanOrEqual(typed.bottom - 1);
      expect(line.left).toBeGreaterThanOrEqual(box.left);
      expect(line.right).toBeLessThanOrEqual(box.right);
      expect(line.bottom).toBeLessThanOrEqual(box.bottom);
    }
  };
  await expectUnder();
  // A path longer than the box scrolls in its own line; the suffix does not move with it.
  await input.fill('X:/Library/A Long Shelf of Fixture Folders/Fixture Avenue');
  await input.press('End');
  await expectUnder();
  await input.fill('X:/');
  const { lines, input: typed } = await places(page);
  expect(lines[0].top, 'on the typed text\'s line again').toBeLessThan(typed.bottom);
});

// The ink of the typed text and of the suffix, drawn in one colour for the test, lies on the same rows: one text
// line, one baseline and centre, empty or not, focused or not.
async function inkRows(page) {
  const box = await page.locator('#host .ui-path-input__ghost').boundingBox();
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
    const field = document.querySelector('#host .ui-path-input__ghost').getBoundingClientRect();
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
  const css = `.ui-path-input { color: #fff; } .ui-path-input input, .ui-path-input input::placeholder { caret-color: transparent; }
    .ui-path-input input::placeholder { color: #fff !important; opacity: 1; }
    .ui-path-input__suffix { color: #fff !important; opacity: 1 !important; }
    .ui-path-input { background: #000 !important; border-color: #000 !important;
      /* The frame of a box in use is no ink of its text. */
      --ui-input-action-focus-outline: none; --ui-input-action-focus-border: #000; }`;
  const input = await field(page, { value: 'HHHH', suffix: 'HHHH', css });
  const unfocused = await inkRows(page);
  expect(unfocused.typed[0], JSON.stringify(unfocused)).not.toBeNull();
  expect(unfocused.suffix, JSON.stringify(unfocused)).toEqual(unfocused.typed);
  await input.click();
  await page.keyboard.press('End');
  const focused = await inkRows(page);
  expect(focused.suffix, JSON.stringify(focused)).toEqual(focused.typed);
  expect(focused.typed, 'the path does not move when the box is taken into use').toEqual(unfocused.typed);
  await page.evaluate(() => {
    const element = document.querySelector('#host input');
    element.placeholder = 'HHHH';
    element.value = '';
    element.dispatchEvent(new Event('input', { bubbles: true }));
  });
  const empty = await inkRows(page);
  expect(empty.suffix, JSON.stringify(empty)).toEqual(empty.typed);
});

// Rows with ink in a slice of the typed line, from its top, `null` where the slice is empty.
async function inkIn(page, from, to) {
  const line = await page.locator('#host input').boundingBox();
  const png = (await page.screenshot({ clip: { x: line.x + from, y: line.y + 2, width: to - from, height: line.height - 4 } })).toString('base64');
  return page.evaluate(async (data) => {
    const image = new Image();
    image.src = `data:image/png;base64,${data}`;
    await image.decode();
    const canvas = Object.assign(document.createElement('canvas'), { width: image.width, height: image.height });
    const context = canvas.getContext('2d');
    context.drawImage(image, 0, 0);
    const { data: pixels } = context.getImageData(0, 0, canvas.width, canvas.height);
    const rows = [...Array(canvas.height).keys()].filter((y) => [...Array(canvas.width).keys()]
      .some((x) => pixels[(y * canvas.width + x) * 4] > 128));
    return rows.length ? { top: rows[0], height: rows.at(-1) - rows[0] + 1 } : null;
  }, png);
}

// Tall letters all through and a low "____" at the end: which end is in sight shows in the height of the ink.
const LONG = `X:/${'H'.repeat(80)}/____`;
for (const [name, options] of [['beside a suffix', {}], ['without one', { suffix: '', showEnd: true }]]) {
  for (const width of [290, 620]) {
    test(`a path longer than its ${width} px box shows its end after "…" until the box is in use, ${name}`, async ({ page }) => {
      const css = '.ui-path-input { color: #fff; border-color: #000 !important; background: #000 !important; } .ui-path-input input { caret-color: transparent; }';
      const input = await field(page, { value: LONG, width, css, ...options });
      const inner = await input.evaluate((node) => node.clientWidth);
      const atRest = async () => {
        const [start, end] = [await inkIn(page, 12, 25), await inkIn(page, inner - 30, inner - 13)];
        expect(start, 'the "…" before it').not.toBeNull();
        expect(start.height, 'the "…", not a letter').toBeLessThanOrEqual(4);
        expect(end, 'the path\'s last letters').not.toBeNull();
        expect(end.height, 'the low last letters').toBeLessThanOrEqual(4);
      };
      await atRest();
      await expect(input).toHaveValue(LONG);
      await expect(input).toHaveAccessibleName('Folder for the album');

      // In use: the input's own text, from its start again with Home.
      await input.focus();
      await input.press('Home');
      expect((await inkIn(page, 12, 40)).height, 'the path\'s own first letters').toBeGreaterThan(4);
      await expect(page.locator('#host .ui-path-input__line')).toBeHidden();
      await input.blur();
      await atRest();

      // A path that fits is shown whole, from the left.
      await input.fill('HH');
      await input.blur();
      expect((await inkIn(page, 12, 30)).height).toBeGreaterThan(4);
    });
  }
}
