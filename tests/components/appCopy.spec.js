// The Android app's copy of the last view in a real browser: the shipped service worker and page
// client on a real origin, with a small server standing in for Album Haven and a fake shell port.
// IAR-001 (a start from the copy), IAR-005 (offline read-only and recovery without a reload),
// IAR-006 (signed out deletes the copy), IAR-007 (the seven-day limit) and IAR-008 (a deploy
// replaces a copy of the build before); in an ordinary browser,
// IAR-W01 (the server first), IAR-W11 (a slow server is waited for; a stale worker is replaced) and
// IAR-W12 (the first visit is kept before the page has finished loading).
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const root = path.resolve(__dirname, '../..');
const client = fs.readFileSync(path.join(root, 'music_app/static/js/app-copy.js'));
const worker = fs.readFileSync(path.join(root, 'music_app/static/js/app-copy-worker.js'));
const capabilityUi = fs.readFileSync(path.join(root, 'music_app/static/js/capability-ui.js'), 'utf8');
// The Offline line's way back, which the app page carries inline (index.html).
const offlineLine = fs.readFileSync(path.join(root, 'music_app/static/js/inline/app-copy-offline-line.js'), 'utf8');
// A page with the real read-only owner (capability-ui.js), a write control and the Offline line worded as
// index.html words it, for the cases about what a start from the copy shows and allows.
const controlsHead = androidShell => `${androidShell ? '<script>window.AlbumHavenBridge = { postMessage() {} };</script>' : ''}
  <script id="capability-bootstrap" type="application/json">${JSON.stringify({
    allowed_actions: { 'library.files.edit_tags': true }, denied_selectors: [], denied_tabs: [], read_only_selectors: ['[data-open-tag-editor]'],
  })}</script><script>${capabilityUi}</script>`;
const controlsBody = `<button type="button" data-open-tag-editor onclick="window.edits = (window.edits || 0) + 1">Edit tags</button>
  <div id="app-copy-offline-notice" tabindex="0" hidden data-reason="server" data-server-full="The server cannot be reached"
    data-server-short="Server unavailable" data-offline-full="This device is offline" data-offline-short="Offline">
    <div class="app-bar-offline__full"><p class="offline-notice__text">The server cannot be reached</p></div>
    <div class="app-bar-offline__short"><p class="offline-notice__text">Server unavailable</p></div></div>`;
// The shipped "Offline" view of an address never kept, drawn in place of the library by a boot that learns it
// only from app-copy.js, as a page without that script never could.
const runtimeFile = name => fs.readFileSync(path.join(root, 'music_app/static/js/runtime', name), 'utf8');
const unreachableView = /^function buildGalleryUnreachableHtml[\s\S]*?^}/m.exec(runtimeFile('gallery-main-components.js'))[0];
const missingViewBoot = `<script type="module">const escapeHtml = text => text;
  ${runtimeFile('pending-projection-fetch.js')}\n${runtimeFile('offline-notice.js')}\n${unreachableView}
  if (window.AlbumHavenAppCopy?.viewMissing) {
    document.querySelector('[data-render]').outerHTML = buildGalleryUnreachableHtml(
      serverUnreachableDetail(new URL(location.href).searchParams.get('artist')));
  }</script>`;
// The shipped worker, with every request a page makes for app-copy.js failing, also when the copy holds it.
const CLIENT_REQUESTS_FAIL = Buffer.concat([Buffer.from(`self.addEventListener('fetch', (event) => {
  if (new URL(event.request.url).pathname !== '/static/js/app-copy.js') return;
  event.stopImmediatePropagation();
  event.respondWith(Response.error());
});
`), worker]);
// A worker from an earlier build that answers every navigation itself.
const STALE_WORKER = Buffer.from(`self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (event) => {
  if (event.request.mode !== 'navigate') return;
  event.respondWith(new Response('<!doctype html><h1 data-render>Stale</h1>', { headers: { 'Content-Type': 'text/html' } }));
});`);

function startServer() {
  // [androidShell]: the page runs inside the Android app (capability-ui.js reports its bridge).
  // [holdLoad]: the page has an image that never arrives, so its `load` never fires (a busy device).
  // [hang]: every request is taken and never answered, as a tunnel does for its stopped server; the
  // worker's reachability check finds no connection (a held check alone is a busy server, never
  // Offline: owner, 2026-12-05).
  // [clientKept]: app-copy.js is served immutable, so the copy keeps it.
  // [build]: the server's asset version, on its page and its data. [loadsData]: the page asks for
  // library data once loaded, as the gallery does.
  // [controls]: the page has controlsHead and controlsBody. [clientServed]: how often app-copy.js was served.
  // [accountGate]: a promise the account check waits for. [bootsView]: the page has missingViewBoot.
  const server = {
    renders: 0, signedIn: true, account: 'acct-a', delayMs: 0, androidShell: true, workerBody: worker, workerServed: [],
    holdLoad: false, hang: false, clientKept: true, build: 't1', loadsData: false,
    controls: false, clientServed: 0, accountGate: null, bootsView: false,
  };
  server.http = http.createServer(async (request, response) => {
    const url = new URL(request.url, 'http://localhost');
    if (server.hang) {
      if (url.pathname === '/app-copy/account') request.socket.destroy();
      return;
    }
    if (url.pathname === '/') {
      if (server.delayMs) await new Promise(resolve => setTimeout(resolve, server.delayMs));
      if (!server.signedIn) {
        response.writeHead(303, { Location: '/login', 'Cache-Control': 'no-store' });
        response.end();
        return;
      }
      server.renders += 1;
      const copy = request.headers['x-album-haven-app-copy'] === '1';
      const marker = copy ? `<meta name="album-haven-app-copy" content="network" data-account="${server.account}">` : '';
      response.writeHead(200, {
        'Content-Type': 'text/html; charset=utf-8',
        ...(copy
          ? { 'Cache-Control': 'private, no-store', 'X-Album-Haven-App-Copy': server.account, 'X-Album-Haven-Asset-Version': server.build }
          : { 'Cache-Control': 'no-store, max-age=0' }),
      });
      const shell = server.controls ? controlsHead(server.androidShell) : server.androidShell
        ? '<script>window.AlbumHavenCapabilities = { isAndroidShell: () => true, setReadOnly() {} };</script>' : '';
      response.end(`<!doctype html><html><head>${marker}${shell}<script src="/static/js/app-copy.js?v=t1" defer></script></head>
        <body><h1 data-render>Render ${server.renders}</h1><p data-build>Build ${server.build}</p>
        ${server.holdLoad ? '<img src="/held.png" alt="">' : ''}
        ${server.loadsData ? '<script>addEventListener("load", () => fetch("/view-data?surface=artists"));</script>' : ''}
        ${server.controls ? controlsBody : '<section id="app-copy-offline-notice" class="on-page-alert" role="status" hidden>Offline</section>'}
        <script>${offlineLine}</script>${server.bootsView ? missingViewBoot : ''}</body></html>`);
      return;
    }
    if (url.pathname === '/static/js/app-copy.js') {
      server.clientServed += 1;
      response.writeHead(200, {
        'Content-Type': 'text/javascript',
        'Cache-Control': server.clientKept ? 'public, max-age=31536000, immutable' : 'no-store',
      });
      response.end(client);
      return;
    }
    if (url.pathname === '/view-data') {
      response.writeHead(200, {
        'Content-Type': 'application/json',
        'Cache-Control': 'private, no-store',
        'X-Album-Haven-App-Copy': server.account,
        'X-Album-Haven-Asset-Version': server.build,
      });
      response.end('{"artists":[]}');
      return;
    }
    if (url.pathname === '/health') {
      response.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
      response.end('{"status":"ok"}');
      return;
    }
    if (url.pathname === '/app-copy-worker.js') {
      server.workerServed.push(server.workerBody);
      response.writeHead(200, { 'Content-Type': 'text/javascript', 'Cache-Control': 'no-cache' });
      response.end(server.workerBody);
      return;
    }
    if (url.pathname === '/app-copy/account') {
      await server.accountGate;
      if (server.delayMs) await new Promise(resolve => setTimeout(resolve, server.delayMs));
      response.writeHead(server.signedIn ? 200 : 401, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
      response.end(JSON.stringify(server.signedIn ? { account: server.account } : { detail: 'Authentication required.' }));
      return;
    }
    // Never answered: the connection closes with the server.
    if (url.pathname === '/held.png') return;
    if (url.pathname === '/login') {
      response.writeHead(200, { 'Content-Type': 'text/html', 'Cache-Control': 'no-store' });
      response.end('<!doctype html><title>Sign in</title><form aria-label="Album Haven sign in"><label>Username <input></label></form>');
      return;
    }
    response.writeHead(404);
    response.end();
  });
  return new Promise((resolve) => {
    server.http.listen(0, '127.0.0.1', () => {
      server.origin = `http://localhost:${server.http.address().port}`;
      resolve(server);
    });
  });
}

const renderHeading = page => page.locator('[data-render]');

// The runtime's bridge client calls adoptShell after its handshake; this stands in for it.
async function adoptShell(page) {
  await page.evaluate(async () => {
    window.reports = [];
    window.AlbumHavenAppCopy.adoptShell({ forget: false }, { report: async (stored) => { window.reports.push(stored); } });
    await navigator.serviceWorker.ready;
  });
  await expect.poll(() => page.evaluate(() => Boolean(navigator.serviceWorker.controller))).toBe(true);
}

async function copyCount(page) {
  return page.evaluate(async () => (await caches.keys()).filter(name => name.startsWith('album-haven-app-copy-v2.1:')).length);
}

// Whether the page kept for `/` has its app-copy.js inside it.
const clientKeptOnDevice = page => page.evaluate(async () => (
  /<head>(?![\s\S]*src="\/static\/js\/app-copy\.js)/.test(await (await caches.match(new URL('/', location.origin).href))?.text() || '')
));
// Offline for the page and, checked, for the service worker too.
const goOffline = async (context) => { await (await import('../e2e/helpers/instantReturnHelpers.js')).goOffline(context); };

const editTags = page => page.locator('[data-open-tag-editor]');
const offlineWords = page => page.locator('#app-copy-offline-notice .app-bar-offline__short .offline-notice__text');

// Records, from before the page's first script: how often app-copy.js started, every time the Offline line was
// on the page, and every time writes were hidden after app-copy.js took over (before that the app's startup
// screen covers the page).
const watchStart = page => page.addInitScript(() => {
  let client;
  window.started = { clientRuns: 0, shown: [] };
  Object.defineProperty(window, 'AlbumHavenAppCopy', {
    configurable: true, get: () => client, set: (value) => { client = value; window.started.clientRuns += 1; },
  });
  new MutationObserver(() => {
    if (document.getElementById('app-copy-offline-notice')?.hidden === false) window.started.shown.push('line');
    if (client && document.getElementById('capability-read-only')) window.started.shown.push('writes hidden');
  }).observe(document, { subtree: true, childList: true, attributes: true, attributeFilter: ['hidden'] });
});

test.describe('app copy service worker', () => {
  let server;
  test.beforeEach(async () => { server = await startServer(); });
  test.afterEach(async () => {
    server.http.closeAllConnections();
    await new Promise(resolve => server.http.close(resolve));
  });

  test('IAR-001: once kept, a start shows the copy at once without asking the server for the page', async ({ page }) => {
    await page.goto(`${server.origin}/`);
    await adoptShell(page);
    // The first page under the worker is fetched as a copy request and kept.
    await page.reload();
    await expect(renderHeading(page)).toHaveText('Render 2');
    await expect.poll(() => copyCount(page)).toBe(1);

    await page.reload();
    await expect(renderHeading(page)).toHaveText('Render 2');
    expect(server.renders).toBe(2);
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'cache');
    await expect(page.locator('#app-copy-offline-notice')).toBeHidden();
  });

  test('IAR-005: offline, the copy is read-only with its notice, and recovers without a reload', async ({ page, context }) => {
    await page.goto(`${server.origin}/`);
    await adoptShell(page);
    await page.reload();
    await expect.poll(() => copyCount(page)).toBe(1);
    await context.setOffline(true);

    await page.reload();
    await expect(renderHeading(page)).toHaveText('Render 2');
    await expect(page.locator('#app-copy-offline-notice')).toBeVisible();
    expect(await page.evaluate(() => window.AlbumHavenAppCopy.isReadOnly())).toBe(true);

    const navigations = [];
    page.on('framenavigated', frame => { if (frame === page.mainFrame()) navigations.push(frame.url()); });
    await context.setOffline(false);
    await expect(page.locator('#app-copy-offline-notice')).toBeHidden({ timeout: 15000 });
    expect(await page.evaluate(() => window.AlbumHavenAppCopy.isReadOnly())).toBe(false);
    await expect(renderHeading(page)).toHaveText('Render 2');
    expect(navigations).toEqual([]);
  });

  test('IAR-006: a copy whose session ended is deleted and the sign-in page replaces it', async ({ page }) => {
    await page.goto(`${server.origin}/`);
    await adoptShell(page);
    await page.reload();
    await expect.poll(() => copyCount(page)).toBe(1);
    server.signedIn = false;

    await page.reload();
    await expect(page.getByRole('form', { name: 'Album Haven sign in' })).toBeVisible();
    await expect(page).toHaveURL(/\/login$/);
    expect(await copyCount(page)).toBe(0);
  });

  test('IAR-006: another account\'s copy is never left on screen', async ({ page }) => {
    await page.goto(`${server.origin}/`);
    await adoptShell(page);
    await page.reload();
    await expect.poll(() => copyCount(page)).toBe(1);
    server.account = 'acct-b';

    await page.reload();
    await expect(renderHeading(page)).toHaveText('Render 3');
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('data-account', 'acct-b');
    await expect.poll(() => page.evaluate(async () => caches.keys())).toEqual(['album-haven-app-copy-v2.1:acct-b']);
  });

  // The browser's own quota for the origin, not a failing write stood in by the test.
  test('IAR-W08: with storage full, every load still shows the server\'s page and no copy is kept', async ({ page, context }) => {
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(String(error)));
    await page.goto(`${server.origin}/`);
    await adoptShell(page);
    const cdp = await context.newCDPSession(page);
    await cdp.send('Storage.overrideQuotaForOrigin', { origin: server.origin, quotaSize: 1 });

    try {
      // The worker fetches this load as a copy request (one more server render) and cannot keep it.
      for (const render of ['Render 2', 'Render 3']) {
        await page.reload();
        await expect(renderHeading(page)).toHaveText(render);
        await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'network');
        await expect(page.locator('#app-copy-offline-notice')).toBeHidden();
      }
      expect(await page.evaluate(() => Boolean(navigator.serviceWorker.controller))).toBe(true);
      expect(await page.evaluate(async () => {
        const kept = await Promise.all((await caches.keys()).map(async name => (await (await caches.open(name)).keys()).length));
        return kept.reduce((sum, count) => sum + count, 0);
      })).toBe(0);
      expect(pageErrors).toEqual([]);
    } finally {
      await cdp.send('Storage.overrideQuotaForOrigin', { origin: server.origin });
      await cdp.detach();
    }
  });

  test('IAR-007: a copy older than seven days is not shown', async ({ page }) => {
    await page.goto(`${server.origin}/`);
    await adoptShell(page);
    await page.reload();
    await expect.poll(() => copyCount(page)).toBe(1);
    // allow-read-only-measurement-evaluate: ages the kept copy's record by eight days.
    await page.evaluate(async () => {
      const cache = await caches.open('album-haven-app-copy-v2.1:acct-a');
      const metaUrl = new URL('/__app-copy__/meta', location.origin).href;
      const meta = await (await cache.match(metaUrl)).json();
      for (const kept of Object.values(meta.pages)) kept.savedAt -= 8 * 24 * 60 * 60 * 1000;
      await cache.put(metaUrl, new Response(JSON.stringify(meta)));
    });

    await page.reload();
    await expect(renderHeading(page)).toHaveText('Render 3');
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'network');
  });

  // Owner, 2026-12-14: after a deploy the app kept opening the page of the build before.
  test('IAR-008: after a deploy, a copy of the build before is shown once, then the new build replaces it', async ({ page }) => {
    server.loadsData = true;
    await page.goto(`${server.origin}/`);
    await adoptShell(page);
    await page.reload();
    await expect.poll(() => copyCount(page)).toBe(1);
    await page.reload();
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'cache');
    await expect(page.locator('[data-build]')).toHaveText('Build t1');

    server.build = 't2';
    const navigations = [];
    page.on('framenavigated', frame => { if (frame === page.mainFrame()) navigations.push(frame.url()); });
    await page.reload();
    // The tab loads once more by itself, now from the server, which has the new build.
    await expect(page.locator('[data-build]')).toHaveText('Build t2');
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'network');
    await expect(renderHeading(page)).toHaveText('Render 3');
    expect(navigations).toHaveLength(2);

    // The new build is kept: the next start opens it at once, and nothing reloads again.
    await page.reload();
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'cache');
    await expect(page.locator('[data-build]')).toHaveText('Build t2');
    await expect(renderHeading(page)).toHaveText('Render 3');
    await page.waitForLoadState('load');
    await expect.poll(() => server.renders, { timeout: 2000 }).toBe(3);
    expect(navigations).toHaveLength(3);
  });

  test("IAR-W01: a browser takes the server's page and keeps the first visit once the worker runs", async ({ page }) => {
    // No Android shell: the page registers the browser worker once it has loaded.
    server.androidShell = false;
    await page.goto(`${server.origin}/`);
    await expect.poll(() => page.evaluate(async () => (await navigator.serviceWorker.getRegistration('/'))?.active?.scriptURL || ''))
      .toMatch(/\/app-copy-worker\.js\?mode=web$/);
    // The first visit is kept once the worker runs (one more server render), without a reload or
    // leaving the tab.
    await expect.poll(() => copyCount(page)).toBe(1);
    expect(server.renders).toBe(2);

    // A quick server still answers every start.
    await page.reload();
    await expect(renderHeading(page)).toHaveText('Render 3');
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'network');

  });

  // On a busy device `load` can come late, and the network can go before the copy is kept.
  test('IAR-W12: the first visit is kept while the page is still loading; a new tab opened offline then shows it', async ({ page, context }) => {
    server.androidShell = false;
    server.holdLoad = true;
    await page.goto(`${server.origin}/`, { waitUntil: 'domcontentloaded' });
    await expect.poll(() => copyCount(page)).toBe(1);
    expect(await page.evaluate(() => document.readyState)).not.toBe('complete');

    await context.setOffline(true);
    const tab = await context.newPage();
    await tab.goto(`${server.origin}/`, { waitUntil: 'domcontentloaded' });
    await expect(renderHeading(tab)).toHaveText('Render 2');
    await expect(tab.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'cache');
    await expect(tab.locator('#app-copy-offline-notice')).toBeVisible();
  });

  // The Offline line once waited for app-copy.js, whose download hung behind the same stopped
  // server: the copy now arrives with the line shown, the missing script fails after the no-answer
  // wait instead of holding the page, and the line goes within seconds of the server answering.
  test('IAR-W14: without app-copy.js, a copy shown after no answer says Offline at once and drops it soon after the server answers', async ({ page, context }) => {
    test.setTimeout(60_000);
    server.androidShell = false;
    server.clientKept = false;
    await page.goto(`${server.origin}/`);
    await expect.poll(() => copyCount(page)).toBe(1);

    server.hang = true;
    const tab = await context.newPage();
    await tab.goto(`${server.origin}/`, { waitUntil: 'commit', timeout: 20_000 });
    await expect(tab.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('data-unanswered', '1');
    await expect(tab.locator('#app-copy-offline-notice')).toBeVisible({ timeout: 1000 });
    expect(await tab.evaluate(() => typeof window.AlbumHavenAppCopy), 'app-copy.js has not run').toBe('undefined');

    // The script the copy lacks fails once the wait ends, so the page finishes loading without it.
    await expect.poll(() => tab.evaluate(() => document.readyState), { timeout: 15_000 }).toBe('complete');
    expect(await tab.evaluate(() => typeof window.AlbumHavenAppCopy), 'app-copy.js never ran').toBe('undefined');
    await expect(tab.locator('#app-copy-offline-notice')).toBeVisible();

    // The server answers again: the line goes within a few seconds.
    server.hang = false;
    await expect(tab.locator('#app-copy-offline-notice')).toBeHidden({ timeout: 6000 });
  });

  test('IAR-W11: a slow server that still answers is waited for; the copy and its notice never stand in', async ({ page }) => {
    server.androidShell = false;
    await page.goto(`${server.origin}/`);
    await expect.poll(() => copyCount(page)).toBe(1);

    server.delayMs = 2500;
    const started = Date.now();
    await page.reload();
    expect(Date.now() - started).toBeGreaterThanOrEqual(2500);
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'network');
    await expect(renderHeading(page)).toHaveText('Render 3');
    await expect(page.locator('#app-copy-offline-notice')).toBeHidden();
  });

  test('IAR-W11: a worker left from an earlier build answers at most one more load once the server has a new one', async ({ page }) => {
    server.androidShell = false;
    server.workerBody = STALE_WORKER;
    await page.goto(`${server.origin}/`);
    await expect.poll(() => page.evaluate(() => Boolean(navigator.serviceWorker.controller))).toBe(true);
    await page.reload();
    await expect(renderHeading(page)).toHaveText('Stale');

    // The server is rebuilt. The stale worker still answers this load (its page has no script to
    // register anything), and the browser's own update check replaces it.
    server.workerBody = worker;
    await page.reload();
    await expect(renderHeading(page)).toHaveText('Stale');
    // Chrome checks for an update about 2 s after a navigation and postpones it while the worker is
    // busy, so this wait is longer than the default.
    await expect.poll(() => server.workerServed.at(-1) === worker, { timeout: 15000 }).toBe(true);
    // Both workers have one script URL, and that fetch only starts the update. Update jobs run one at
    // a time, so joining one settles once the new worker is installing; then it must become active.
    await page.evaluate(async () => { await (await navigator.serviceWorker.getRegistration('/')).update(); });
    await expect.poll(() => page.evaluate(async () => {
      const registration = await navigator.serviceWorker.getRegistration('/');
      return registration.active?.state === 'activated' && !registration.installing && !registration.waiting;
    })).toBe(true);

    await page.reload();
    await expect(renderHeading(page)).toHaveText(/^Render \d+$/);
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'network');
  });

  // The request for app-copy.js can fail on its own. The page must then still be safe and say so.
  test('IAR-W29: offline, a copy whose request for app-copy.js fails is read-only and says Offline', async ({ page, context }) => {
    Object.assign(server, { androidShell: false, controls: true, clientKept: false });
    await page.goto(`${server.origin}/`);
    await expect.poll(() => copyCount(page)).toBe(1);
    await goOffline(context);

    const tab = await context.newPage();
    const failed = [];
    tab.on('requestfailed', request => failed.push(new URL(request.url()).pathname));
    await tab.goto(`${server.origin}/`);
    await expect(tab.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'cache');
    expect(failed).toContain('/static/js/app-copy.js');
    expect(await tab.evaluate(() => typeof window.AlbumHavenAppCopy), 'app-copy.js never ran').toBe('undefined');
    await expect(offlineWords(tab)).toBeVisible();
    await expect(offlineWords(tab)).toHaveText('Offline');
    await expect(editTags(tab)).toHaveCount(1);
    await expect(editTags(tab)).toBeHidden();
  });

  test('IAR-W30: offline, a copy runs its app-copy.js once without asking for it, and recovers when the server answers', async ({ page, context }) => {
    Object.assign(server, { androidShell: false, controls: true });
    await page.goto(`${server.origin}/`);
    await expect.poll(() => clientKeptOnDevice(page)).toBe(true);
    await goOffline(context);

    const tab = await context.newPage();
    await watchStart(tab);
    const asked = [];
    tab.on('request', request => asked.push(new URL(request.url()).pathname));
    await tab.goto(`${server.origin}/`);
    await expect(tab.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'cache');
    await expect(offlineWords(tab)).toHaveText('Offline');
    await expect(offlineWords(tab)).toBeVisible();
    await expect(editTags(tab)).toBeHidden();
    expect(await tab.evaluate(() => window.started.clientRuns)).toBe(1);
    expect(asked).not.toContain('/static/js/app-copy.js');

    await context.setOffline(false);
    await expect(editTags(tab)).toBeVisible({ timeout: 15000 });
    await expect(tab.locator('#app-copy-offline-notice')).toBeHidden();
    await editTags(tab).click();
    expect(await tab.evaluate(() => window.edits)).toBe(1);
  });

  // In a browser that cancelled its request for app-copy.js, the page standing in for an artist never opened
  // showed the whole kept library as that artist's.
  test('IAR-W32: offline, an artist never opened says Offline by name although every request for app-copy.js fails', async ({ page, context }) => {
    Object.assign(server, { androidShell: false, bootsView: true, workerBody: CLIENT_REQUESTS_FAIL });
    await page.goto(`${server.origin}/`);
    await expect.poll(() => copyCount(page)).toBe(1);
    await expect.poll(() => page.evaluate(async () => Boolean(await caches.match('/static/js/app-copy.js?v=t1')))).toBe(true);
    await goOffline(context);

    const tab = await context.newPage();
    await tab.goto(`${server.origin}/?artist=Mono`);
    await expect(tab.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('data-view-missing', '1');
    await expect(tab.locator('[data-gallery-unreachable] .offline-notice__title')).toHaveText('Offline');
    await expect(tab.locator('[data-gallery-unreachable] .offline-notice__text'))
      .toHaveText("Can't load Mono, check your network or try again later");
    await expect(renderHeading(tab), 'the kept library never stands in for the artist').toHaveCount(0);
    expect(await tab.evaluate(() => fetch('/static/js/app-copy.js?v=t1').then(() => 'answered', () => 'failed'))).toBe('failed');
  });

  for (const [kept, clientKept] of [['with app-copy.js kept', true], ['with app-copy.js missing from the copy', false]]) {
    test(`IAR-010: an ordinary start from the copy ${kept} never shows the line, and writes work before the account is confirmed`, async ({ page }) => {
      Object.assign(server, { controls: true, clientKept });
      await page.goto(`${server.origin}/`);
      await adoptShell(page);
      await page.reload();
      await expect.poll(() => copyCount(page)).toBe(1);
      if (clientKept) await expect.poll(() => clientKeptOnDevice(page)).toBe(true);
      const served = server.clientServed;
      await watchStart(page);

      let answerAccount;
      server.accountGate = new Promise((resolve) => { answerAccount = resolve; });
      const accountAnswered = page.waitForResponse(response => response.url().endsWith('/app-copy/account'));
      await page.reload();
      await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'cache');
      await expect(editTags(page)).toBeVisible();
      await editTags(page).click();
      expect(await page.evaluate(() => window.edits), 'the account check is not answered yet').toBe(1);
      answerAccount();
      expect((await accountAnswered).status()).toBe(200);
      await expect(editTags(page)).toBeVisible();
      expect(await page.evaluate(() => window.started)).toEqual({ clientRuns: 1, shown: [] });
      expect(server.clientServed - served).toBe(clientKept ? 0 : 1);
    });
  }

  test('IAR-011: in the Android app, a copy whose request for app-copy.js fails refuses writes and says Offline', async ({ page, context }) => {
    Object.assign(server, { controls: true, clientKept: false });
    await page.goto(`${server.origin}/`);
    await adoptShell(page);
    await page.reload();
    await expect.poll(() => copyCount(page)).toBe(1);
    await goOffline(context);

    await page.reload();
    await expect(page.locator('meta[name="album-haven-app-copy"]')).toHaveAttribute('content', 'cache');
    expect(await page.evaluate(() => typeof window.AlbumHavenAppCopy), 'app-copy.js never ran').toBe('undefined');
    await expect(offlineWords(page)).toBeVisible();
    await expect(offlineWords(page)).toHaveText('Offline');
    await expect(editTags(page)).toBeHidden();
    // Hidden, and refused also when something else presses it.
    await editTags(page).dispatchEvent('click');
    expect(await page.evaluate(() => window.edits)).toBeUndefined();
  });
});
