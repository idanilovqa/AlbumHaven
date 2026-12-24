// The component test SDK: mounts one production component (its Jinja partial, its page's stylesheets in the page's
// order, its runtime modules) over a scripted backend. Design: P9-AUD-COMPSDK-001.
//
//   const { test, expect, json } = require('./sdk');
//   test('…', async ({ mount }) => {
//     const view = await mount('Button', { fixture: 'Button/states', backend: b => b.get('/api').json({}) });
//     // view: { root, page, backend, clock, geometry, focus, frames, takeProblems, unmount }
//   });
//
// A test fails when its component throws, calls an endpoint the spec did not script, or loads a file that is missing.
const fs = require('node:fs');
const path = require('node:path');
// The component suite's base: its worker's browser is closed safely (tests/e2e/helpers/ownedBrowserTest.cjs).
const { test: base, expect } = require('../../e2e/helpers/ownedBrowserTest.cjs');
const { componentClosure, loadManifest } = require('../../../scripts/component-manifest.cjs');
const { FakeBackend, csrfRejected, json, networkFailure, text } = require('./fake-backend.js');
const { ComponentClock } = require('./clock.js');
const { Focus } = require('./focus.js');
const { Geometry, realFrames } = require('./geometry.js');
const { startFixtureServer } = require('./server.js');
const { palettes } = require('../../../music_app/static/js/appearance-palettes.js');

const VIEWPORTS = {
  desktop: { width: 1280, height: 800 },
  tablet: { width: 768, height: 1024 },
  phone: { width: 390, height: 844 },
};
// The saved appearance behind each theme name; any palette id from appearance-palettes.js works too.
const THEMES = { dark: {}, light: { palette_id: 'paper' } };
const FIXTURES = path.join(__dirname, 'fixtures');
const FIXTURE_KEYS = ['allowedActions', 'boot', 'context', 'preferences', 'responses', 'storage'];
const OPTION_KEYS = [...FIXTURE_KEYS.filter(key => key !== 'context' && key !== 'responses'),
  'backend', 'browserContext', 'clock', 'csrfToken', 'data', 'fixture', 'modules', 'page', 'theme', 'viewport'];
const manifest = loadManifest();

function rejectUnknownKeys(value, known, where) {
  const unknown = Object.keys(value).filter(key => !known.includes(key));
  if (unknown.length) throw new Error(`${where}: unknown ${unknown.join(', ')} (known: ${known.join(', ')})`);
}

// `<Component>/<state>.json` holds the data; an optional `<state>.html` beside it is the Jinja template that calls the
// component's partial, as a page does. A component its module draws needs no template.
function loadFixture(id) {
  if (!id) return { data: {}, template: '' };
  if (!/^[A-Z]\w+\/[\w-]+$/.test(id)) throw new Error(`Fixture ${id} must be named <Component>/<state>`);
  const file = extension => path.join(FIXTURES, `${id}.${extension}`);
  const hasTemplate = fs.existsSync(file('html'));
  if (!hasTemplate && !fs.existsSync(file('json'))) throw new Error(`Fixture ${id} does not exist`);
  if (hasTemplate && !/{%-?\s*(from|include)\s+"(partials|components)\/|page_element\(/.test(fs.readFileSync(file('html'), 'utf8'))) {
    throw new Error(`Fixture ${id} must draw from the app's partials or components`);
  }
  const data = fs.existsSync(file('json')) ? JSON.parse(fs.readFileSync(file('json'), 'utf8')) : {};
  rejectUnknownKeys(data, FIXTURE_KEYS, `Fixture ${id}`);
  return { data, template: hasTemplate ? `${id}.html` : '' };
}

// The component's modules and any the spec adds, each with everything the manifest says it needs, in bundle order.
function modulesFor(component, extra) {
  const needed = new Set([component.modules, extra].flat());
  // Beside the others, not instead of them: a module outside the bundle is in the order only through its component.
  const components = { ...manifest.components, Mounted: { modules: [...needed] } };
  const closure = componentClosure({ ...manifest, components }, 'Mounted', manifest.modules);
  const missing = [...needed].filter(file => !closure.includes(file));
  if (missing.length) throw new Error(`Not in the component manifest: ${missing.join(', ')}`);
  // The fetch wrapper is on every page of the app, and first.
  return ['js/runtime/session-csrf-fetch.js', ...closure.filter(file => file !== 'js/runtime/session-csrf-fetch.js')];
}

async function mountComponent({ browser, server, defaults }, key, options = {}) {
  const component = manifest.components[key];
  if (!component) throw new Error(`${key} is not in component-manifest.json`);
  rejectUnknownKeys(options, OPTION_KEYS, `mount('${key}')`);
  const { data: fixture, template } = loadFixture(options.fixture);
  const viewport = typeof options.viewport === 'object' ? options.viewport : VIEWPORTS[options.viewport || defaults.viewport];
  const theme = options.theme || defaults.theme;
  const appearance = THEMES[theme] || { palette_id: theme };
  const palette = palettes.find(item => item.id === appearance.palette_id);
  if (appearance.palette_id && !palette) throw new Error(`Unknown theme ${theme}`);
  if (!viewport) throw new Error(`Unknown viewport ${options.viewport}`);
  const preferences = options.preferences || fixture.preferences;
  const profile = viewport.width <= 900 ? 'mobile' : 'web_desktop';
  const spec = {
    page: options.page || 'index.html',
    template,
    context: { ...fixture.context, ...options.data },
    modules: modulesFor(component, options.modules || []),
    // As the app serves them. Coverage matches scripts by their source file, so it loads them one by one.
    bundled: !process.env.COMPONENT_COVERAGE_DIR,
    allowedActions: options.allowedActions || fixture.allowedActions || [],
    appearance,
    clientLayout: preferences ? { account_id: 1, profiles: { [profile]: preferences } } : {},
  };

  const context = await browser.newContext({
    viewport, deviceScaleFactor: 1, reducedMotion: 'reduce', locale: 'en-US', timezoneId: 'UTC',
    colorScheme: palette?.mode || 'dark', ...options.browserContext,
  });
  try {
    return await openMount(context, { server, key, fixture, options, spec });
  } catch (error) {
    await context.close();
    throw error;
  }
}

async function openMount(context, { server, key, fixture, options, spec }) {
  const page = await context.newPage();
  const problems = [];
  const backend = new FakeBackend();
  page.on('pageerror', error => problems.push(`uncaught ${error.stack || error}`));
  page.on('response', (response) => {
    if (response.status() >= 400) problems.push(`${response.status()} for ${new URL(response.url()).pathname}`);
  });
  for (const { method, path: target, query, body, status } of fixture.responses || []) {
    backend[method.toLowerCase()](target, query).json(body, { status });
  }
  options.backend?.(backend);
  const clock = options.clock ? await ComponentClock.install(page) : null;
  await backend.install(page);
  await page.addInitScript(({ cookie, storage: { local = {}, session = {} } }) => {
    if (cookie) document.cookie = cookie;
    for (const [name, value] of Object.entries(local)) localStorage.setItem(name, value);
    for (const [name, value] of Object.entries(session)) sessionStorage.setItem(name, value);
  }, {
    // Set in the page: the browser takes a `__Host-` cookie from a loopback page, but not through the test driver.
    cookie: options.csrfToken ? `__Host-album_haven_csrf=${encodeURIComponent(options.csrfToken)}; Secure; Path=/` : '',
    storage: options.storage || fixture.storage || {},
  });

  const response = await page.goto(`${server.origin}/__component/${key}?spec=${encodeURIComponent(JSON.stringify(spec))}`);
  if (!response.ok()) throw new Error(`${key} did not render: ${await response.text()}`);
  const root = page.locator('[data-component-root]');
  const boot = options.boot === undefined ? fixture.boot : options.boot;
  if (problems.length) throw new Error(`${key} broke while it loaded:\n${problems.join('\n')}`);
  if (boot) {
    await root.evaluate((element, { call, args = [] }) => {
      if (!/^[\w$]+(\.[\w$]+)*$/.test(call)) throw new Error(`boot.call must name a function: ${call}`);
      // Top-level `const` names of a classic script are not on window.
      const [owner, name] = call.includes('.') ? [call.slice(0, call.lastIndexOf('.')), call.split('.').at(-1)] : ['window', call];
      const drawn = new Function(`return ${owner};`)()[name](...args);
      if (typeof drawn === 'string') element.innerHTML = drawn;
      else if (drawn instanceof Node) element.replaceChildren(drawn);
    }, boot);
  }
  const frames = count => (clock ? clock.frames(count) : realFrames(page, count));
  await page.evaluate(async () => {
    await Promise.all([400, 700].map(weight => document.fonts.load(`${weight} 16px "Segoe UI"`)));
    await document.fonts.ready;
    if ([...document.fonts].some(face => face.status === 'error')) throw new Error('The test font did not load');
  });
  await frames(2);

  return {
    root, page, backend, clock, frames,
    geometry: new Geometry(page, frames),
    focus: new Focus(page),
    // What would fail the test at its end; a spec that expects a problem takes it here.
    async takeProblems() {
      problems.push(...(await backend.takeUnmatched()).map(call => `unscripted request ${call}`));
      return problems.splice(0);
    },
    async unmount() { await context.close(); },
  };
}

const test = base.extend({
  // Set per project (playwright.component.config.js) or with test.use.
  mountTheme: ['dark', { option: true }],
  mountViewport: ['desktop', { option: true }],
  // The id of a recorded regression (regressions.json): the test's mounts are served the app's files with that bug
  // back in. The files on disk stay as they are, so a spec running beside it loads today's code.
  mountRegression: [null, { option: true }],

  fixtureServer: [async ({}, use) => {
    const server = await startFixtureServer();
    await use(server);
    await server.stop();
  }, { scope: 'worker' }],

  mount: async ({ browser, fixtureServer, mountRegression, mountTheme, mountViewport }, use) => {
    const server = mountRegression ? await startFixtureServer({ regression: mountRegression }) : fixtureServer;
    const views = [];
    await use(async (key, options) => {
      const view = await mountComponent({ browser, server, defaults: { theme: mountTheme, viewport: mountViewport } }, key, options);
      views.push(view);
      return view;
    });
    const problems = [];
    for (const view of views) problems.push(...await view.takeProblems());
    for (const view of views) await view.unmount();
    if (mountRegression) await server.stop();
    expect(problems, 'the component threw, called an unscripted endpoint, or missed a file').toEqual([]);
  },
});

module.exports = { csrfRejected, expect, json, modulesFor, networkFailure, test, text };
