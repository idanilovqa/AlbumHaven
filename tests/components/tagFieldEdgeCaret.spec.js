const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { offscreenHeadlessArgs } = require('../../scripts/playwright-runtime-flags.cjs');

const repositoryRoot = path.join(__dirname, '..', '..');
const chromeExecutable = String(process.env.PLAYWRIGHT_CHROME_EXECUTABLE || '').trim();

// MAC-CARET-01 (owner, Mac Chrome): a click in the strip at a tag field's top or bottom edge, where the pointer is
// already a caret but not yet level with the text, put the caret at the start of the value. Blink's macOS editing
// behavior moves the caret to the start (or end) for a click above (or below) the text line; this Chrome runs with it.
test.use({
  launchOptions: {
    ...(chromeExecutable ? { executablePath: chromeExecutable } : {}),
    args: ['--blink-settings=editingBehaviorType=0', ...offscreenHeadlessArgs()],
  },
});

const VALUE = 'Hello wonderful world';

async function renderTagEditorFields(page) {
  await page.setContent(`<!doctype html>
    <div id="tag-editor-modal" style="--text:#f9fafb;--muted:#9ca3af;--border:#4b5563;width:420px">
      <form class="tag-editor-form" id="tag-editor-form">
        <label>Artist<input type="text" data-tag-field="artist" value="${VALUE}"></label>
        <label>Album Name<input id="tag-editor-album" type="text" data-tag-field="album" value="${VALUE}"></label>
      </form>
    </div>`);
  for (const file of ['runtime/base-layout.css', 'runtime/utilities.css']) {
    await page.addStyleTag({ path: path.join(repositoryRoot, 'music_app/static/css', file) });
  }
  await page.addScriptTag({ content: 'var state = { utility: {}, coverLookup: {}, tagEditor: {} };' });
  await page.addScriptTag({ path: path.join(repositoryRoot, 'music_app/static/js/runtime/bootstrap-utility-event-handlers.js') });
  await page.evaluate(() => document.addEventListener('mousedown', (event) => handleUtilityBootstrapMouseDown(event)));
}

async function clickAndReadCaret(page, input, x, y) {
  // A fresh press each time: a quick repeat at one point would be a double click (word selection).
  await page.waitForTimeout(600);
  await page.mouse.click(x, y);
  await expect(input).toBeFocused();
  return input.evaluate((element) => [element.selectionStart, element.selectionEnd]);
}

test('a click at a tag field\'s top or bottom edge puts the caret where the pointer points, focused or not', async ({ page }) => {
  await renderTagEditorFields(page);
  const input = page.locator('[data-tag-field="album"]');
  const box = await input.boundingBox();
  const middle = box.y + (box.height / 2);
  const edges = { top: box.y + 0.5, bottom: box.y + box.height - 0.5 };

  for (const x of [box.x + 70, box.x + 115]) {
    // The text line itself is where the browser places the caret natively.
    const blur = () => page.mouse.click(box.x + box.width / 2, box.y + box.height + 120);
    const native = await clickAndReadCaret(page, input, x, middle);
    expect(native[0]).toBeGreaterThan(0);
    expect(native[0]).toBeLessThan(VALUE.length);
    for (const [edge, y] of Object.entries(edges)) {
      await blur();
      expect(await clickAndReadCaret(page, input, x, y), `${edge} edge, unfocused`).toEqual(native);
      // The second click, in an already focused field.
      await clickAndReadCaret(page, input, box.x + 20, middle);
      expect(await clickAndReadCaret(page, input, x, y), `${edge} edge, focused`).toEqual(native);
    }
  }

  // Past the text's end the caret goes to the end, at either edge.
  for (const y of Object.values(edges)) {
    await clickAndReadCaret(page, input, box.x + 20, middle);
    expect(await clickAndReadCaret(page, input, box.x + box.width - 12, y)).toEqual([VALUE.length, VALUE.length]);
  }
});
