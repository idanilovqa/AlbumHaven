// Component test SDK: mount a catalog component from the component manifest on a real host page.
//
//   const { test, expect } = require('../index.js');
//   test('...', async ({ mount, backend, page }) => {
//     backend.on('GET', '/api/thing', { json: { ok: true } });
//     const host = await mount('Button', { macro: 'ui_button', kwargs: { label: 'Save' } });
//   });
//
// The page carries the library document's stylesheets in their order, the vendored test font, the
// project's theme, and the component's module closure in bundle order after session-csrf-fetch.js.
// Every request outside the fixture server's assets goes to the strict fake backend.
const base = require('@playwright/test');
const { componentClosure, loadManifest } = require('../../scripts/component-manifest.cjs');
const { expandTemplate } = require('../components/templateSource.js');
const { createBackend } = require('./backend.js');
const { startFixtureServer } = require('./server.js');

const FETCH_BOUNDARY = 'js/runtime/session-csrf-fetch.js';
const CSRF_COOKIE = '__Host-album_haven_csrf';

let hostStylesheets = null;
// The library document's stylesheet cascade, in order, as index.html and its includes link it.
function libraryStylesheets() {
  if (!hostStylesheets) {
    const source = expandTemplate('index.html');
    const links = [...source.matchAll(/<link rel="stylesheet" href="(?:\{\{ url_for\('static', filename='([^']+)'\) \}\}|\/static\/([^"?{]+))/g)];
    if (links.length !== source.split('rel="stylesheet"').length - 1) throw new Error('index.html links a stylesheet in a form the component SDK does not read.');
    hostStylesheets = [...new Set(links.map((match) => `static/${match[1] || match[2]}`))];
  }
  return hostStylesheets;
}

let manifest = null;
function manifestComponent(key) {
  manifest ||= loadManifest();
  if (!manifest.components[key]) throw new Error(`Not a component in the component manifest: ${key}`);
  return manifest.components[key];
}

// The manifest's checked `modules` section gives the closure, so no mount re-analyzes the sources.
function closureScripts(key) {
  manifestComponent(key);
  return [...new Set([FETCH_BOUNDARY, ...componentClosure(manifest, key, manifest.modules)])].map((file) => `static/${file}`);
}

// The component's own template when it has exactly one; otherwise the mount must name it.
function renderSpec(key, { template, macro, args, kwargs, context, html }) {
  if (html !== undefined) return { html };
  if (!macro && !context) return { html: '' };
  const templates = manifestComponent(key).templates || [];
  const name = template || (templates.length === 1 ? templates[0] : null);
  if (!name) throw new Error(`${key} has ${templates.length} templates; name the one to render.`);
  return { template: name, ...(macro ? { macro, args: args || [], kwargs: kwargs || {} } : { context }) };
}

const test = base.test.extend({
  theme: ['dark', { option: true }],

  componentServer: [async ({}, use) => {
    const server = await startFixtureServer();
    await use(server);
    await server.stop();
  }, { scope: 'worker' }],

  backend: async ({ page, componentServer }, use) => {
    const backend = await createBackend(page, componentServer.origin);
    await use(backend);
    base.expect(backend.unmatched(), 'requests and sockets with no scripted response').toEqual([]);
  },

  // mount(key, { template, macro, args, kwargs, context, html, theme, palette, clock, csrfToken, storage })
  // returns the #sdk-mount locator once scripts ran and the test font is loaded. `clock` is a start
  // time (Date, number or ISO string); `storage` holds localStorage entries set before any script.
  // Depending on `backend` routes every request through the fake before the page loads. An uncaught
  // page error fails the test.
  mount: async ({ page, theme, backend: _backend, componentServer }, use) => {
    const pageErrors = [];
    page.on('pageerror', (error) => pageErrors.push(error.message));
    await use(async (key, options = {}) => {
      const scripts = closureScripts(key);
      const response = await page.request.post(`${componentServer.origin}/mounts`, {
        data: {
          theme: options.theme || theme,
          palette: options.palette,
          stylesheets: libraryStylesheets(),
          scripts,
          render: renderSpec(key, options),
        },
      });
      if (!response.ok()) throw new Error(`Mount of ${key} failed: ${await response.text()}`);
      // Before any page script. The session cookie goes through document.cookie: a loopback page is a
      // secure context, which a __Host- cookie needs, while CDP refuses Secure cookies over http.
      await page.addInitScript(({ cookie, entries }) => {
        if (cookie) document.cookie = `${cookie}; Secure; Path=/`;
        for (const [name, value] of Object.entries(entries)) localStorage.setItem(name, typeof value === 'string' ? value : JSON.stringify(value));
      }, { cookie: options.csrfToken ? `${CSRF_COOKIE}=${encodeURIComponent(options.csrfToken)}` : '', entries: options.storage || {} });
      if (options.clock !== undefined) {
        // Paused exactly at the given time: timers and animation frames run only on page.clock.runFor
        // and friends. The installed clock runs until paused, so it starts a minute early and pauseAt
        // jumps it forward to the exact start; no page exists yet to have scheduled anything.
        const start = new Date(options.clock).getTime();
        await page.clock.install({ time: start - 60_000 });
        await page.clock.pauseAt(start);
      }
      await page.goto(componentServer.origin + (await response.json()).path);
      await page.evaluate(() => document.fonts.load("16px 'Component Test Sans'"));
      return page.locator('#sdk-mount');
    });
    base.expect(pageErrors, 'uncaught page errors').toEqual([]);
  },
});

module.exports = {
  test,
  expect: base.expect,
  ...require('./geometry.js'),
  ...require('./focus.js'),
};
