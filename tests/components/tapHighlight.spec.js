const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const appRoot = path.join(__dirname, '..', '..', 'music_app');
const templates = path.join(appRoot, 'templates');

// The template with everything it includes, as the server sends it.
function pageSource(name) {
  return fs.readFileSync(path.join(templates, name), 'utf8')
    .replace(/\{%-?\s*include\s+["']([^"']+)["'][^%]*%\}/g, (_, included) => pageSource(included));
}

function pageStylesheets(source) {
  const links = source.match(/<link\b[^>]*rel="stylesheet"[^>]*>/g) || [];
  return [...new Set(links.map((link) => link.match(/css\/[\w/-]+\.css/)[0]))];
}

test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

// Nothing in the app flashes the browser's own colour on a tap, whatever kind of control it is.
test("no control of any page flashes the browser's tap colour", async ({ page }) => {
  const pages = fs.readdirSync(templates).filter((name) => name.endsWith('.html'))
    .map((name) => ({ name, source: pageSource(name) })).filter(({ source }) => /<html\b/i.test(source));
  expect(pages.map(({ name }) => name))
    .toEqual(expect.arrayContaining(['index.html', 'login.html', 'account.html', 'admin-members.html', 'password-recovery.html']));
  for (const { name, source } of pages) {
    await page.setContent(`<!doctype html><html><body>
      <details><summary data-control="summary">More</summary></details>
      <label data-control="label">Choice <input type="checkbox" data-control="checkbox"></label>
      <div data-control="custom row" tabindex="0">A row of its own kind</div>
      <button type="button" data-control="button">Save</button>
      <a href="#here" data-control="link">Open</a>
      <input type="range" class="player-timeline" data-control="player seek bar">
    </body></html>`);
    for (const stylesheet of pageStylesheets(source)) {
      await page.addStyleTag({ path: path.join(appRoot, 'static', stylesheet) });
    }
    const flashing = await page.locator('[data-control]').evaluateAll((controls) => controls
      .filter((control) => getComputedStyle(control).webkitTapHighlightColor !== 'rgba(0, 0, 0, 0)')
      .map((control) => control.dataset.control));
    expect.soft(flashing, name).toEqual([]);
  }
});
