const fs = require('node:fs');
const path = require('node:path');
const { expandTemplate } = require('../templateSource.js');

const staticRoot = path.resolve(__dirname, '../../../music_app/static');
const ORIGIN = 'http://page-runtime.test';
// Every module of the page's bundle but its start-up, which would load the whole library on its own.
const modules = JSON.parse(fs.readFileSync(path.join(staticRoot, 'js/component-manifest.json'), 'utf8')).bundle.modules
  .filter((file) => file !== 'js/runtime/bootstrap-init.js');
const template = expandTemplate('index.html');
const styles = [...template.matchAll(/filename='(css\/[^']+\.css)'/g)].map((match) => match[1]);
const between = (start, end) => template.slice(template.indexOf(start), template.indexOf(end, template.indexOf(start)));
const plain = (markup) => markup.replace(/{%[^]*?%}|{{[^]*?}}|{#[^]*?#}/g, '');
const markup = plain(`
  <div id="scan-indicator"></div>
  <main class="main shell-main-surface" id="shell-main-surface" style="height: 800px">
    ${between('<section class="library-loader', '<section class="mobile-home')}
    <div class="albums-scroll" id="albums-scroll"><div class="albums-viewport" id="albums-viewport"><div id="artist-groups"></div></div></div>
  </main>
  <button type="button" id="cover-lookup-drawer-button" data-toggle-cover-lookup-drawer="1">Cover art lookups<span id="cover-lookup-drawer-badge" hidden></span></button>
  ${between('<aside class="cover-lookup-drawer', '</aside>')}</aside>
  <script id="navigation-tree-item-template" type="text/plain">${expandTemplate('components/navigation-tree-item.html')}</script>
  ${expandTemplate('partials/primary-modals.html')}
  <div class="toast-layer" id="toast-layer"></div>`);

/**
 * The library page's own markup, styles, modules and click handlers. `answer({ path, method, body })` stands in
 * for the server; the page's clock stands still, so only `page.clock.runFor` lets a wait or a poll come due.
 */
async function mountPageRuntime(page, answer) {
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.route(`${ORIGIN}/**`, (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname === '/') {
      return route.fulfill({ contentType: 'text/html', body: `<!doctype html><html data-appearance-mode="dark"><body>${markup}</body></html>` });
    }
    const body = request.method() === 'POST' ? request.postDataJSON() : null;
    return route.fulfill({ contentType: 'application/json',
      body: JSON.stringify(answer({ path: url.pathname, query: url.searchParams, method: request.method(), body }) || { ok: true }) });
  });
  await page.clock.install({ time: new Date('2026-01-05T10:00:00Z') });
  await page.goto(`${ORIGIN}/`);
  for (const file of styles) {
    // Inlined, a stylesheet's byte order mark would become part of its first selector and drop that rule.
    await page.addStyleTag({ content: fs.readFileSync(path.join(staticRoot, file), 'utf8').replace(/^\uFEFF/, '') });
  }
  for (const file of ['js/button-component.js', 'js/navigation-tree.js', 'js/path-input.js']) await page.addScriptTag({ path: path.join(staticRoot, file) });
  for (const file of modules) await page.addScriptTag({ path: path.join(staticRoot, file) });
  await page.clock.pauseAt(new Date('2026-01-05T11:00:00Z'));
  return errors;
}

module.exports = { mountPageRuntime };
