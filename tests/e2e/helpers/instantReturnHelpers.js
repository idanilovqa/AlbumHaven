// Shared steps of the instant-return browser specs (IAR-W cases): the copy is read from the
// browser's own storage, never from an internal API.
import { expect } from '../support/baseFixtures.js';

// The library's address. Its old address, /?surface=albums, is redirected here by the server.
export const LIBRARY_PATH = '/albums';
export const LEGACY_LIBRARY_PATH = '/?surface=albums';

export async function workerReady(page) {
  // parity-check: allow-read-only-measurement-evaluate: reads which worker controls the origin.
  const scriptURL = await page.evaluate(async () => (await navigator.serviceWorker.ready).active.scriptURL);
  expect(scriptURL).toMatch(/\/app-copy-worker\.js\?mode=web$/);
}

// Takes [context] offline and returns once each of its service workers also cannot reach the
// server. Playwright applies offline to a worker through that worker's own session, and a worker
// fetch once still reached the server 0.45 s after setOffline returned (FTC-IAR-W12).
export async function goOffline(context, { timeoutMs = 5000, pollMs = 50 } = {}) {
  await context.setOffline(true);
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    // parity-check: allow-service-worker-outage-probe: only the worker's own GET proves its network is cut.
    const answers = await Promise.all(context.serviceWorkers().map(worker => worker.evaluate(() => (
      fetch('/app-copy/account', { cache: 'no-store' }).then(() => 'online', () => 'offline')
    ))));
    if (answers.every(answer => answer === 'offline')) return;
    if (Date.now() >= deadline) {
      throw new Error(`After setOffline(true) a service worker still reached the server for ${timeoutMs} ms.`);
    }
    await new Promise(resolve => setTimeout(resolve, pollMs));
  }
}

// Takes [context] back online and returns once [page] reads library data from the server again,
// within the 5 s the app has to recover (FTC-IAR-W15). Playwright lifts offline from the page
// before its service worker: the page's `online` check is answered and it loads its views again
// while the worker still cannot reach the server, so the copy answers them, and the page counts the
// server unreachable until its next check 2.5 s later (pending-projection-fetch.js). Each data
// answer is counted from before going online; the latest must be the server's.
export async function goOnline(page, context, { timeoutMs = 5000 } = {}) {
  const answers = [];
  const record = (response) => {
    if (!['/view-data', '/album-details', '/home-data'].includes(new URL(response.url()).pathname)) return;
    answers.push(response.headers()['x-album-haven-app-copy'] === 'cache' ? 'device' : 'server');
  };
  page.on('response', record);
  try {
    await context.setOffline(false);
    await expect.poll(() => answers.at(-1), {
      timeout: timeoutMs, message: 'back online, the page reads library data from the server again',
    }).toBe('server');
  } finally {
    page.off('response', record);
  }
}

// The scripts of the workers registered for [page]'s origin, and whether one controls [page].
export async function registeredWorkers(page) {
  // parity-check: allow-read-only-measurement-evaluate: lists the origin's worker registrations without changing them.
  return page.evaluate(async () => ({
    scripts: (await navigator.serviceWorker.getRegistrations())
      .map(registration => (registration.active || registration.waiting || registration.installing)?.scriptURL || ''),
    controlled: Boolean(navigator.serviceWorker.controller),
  }));
}

// The pages in the copy, read from the browser's own storage.
export async function keptPages(page) {
  // parity-check: allow-read-only-measurement-evaluate: lists the copy's pages without changing the storage.
  return page.evaluate(async () => {
    const pages = [];
    for (const name of (await caches.keys()).filter(key => key.startsWith('album-haven-app-copy-'))) {
      const cache = await caches.open(name);
      for (const request of await cache.keys()) {
        const url = new URL(request.url);
        if (['/', '/albums'].includes(url.pathname)) pages.push({ key: `${url.pathname}${url.search}`, html: await (await cache.match(request)).text() });
      }
    }
    return pages;
  });
}

// Opens the library twice (the first visit installs the worker, the second is kept as the worker
// passes it on) and waits until the copy holds the library page. [origin] is where the browser
// reaches the app: a network relay in front of it keeps a copy of its own, as another origin.
export async function primeCopy(page, galleryActions, origin = '') {
  await galleryActions.goto(`${origin}${LIBRARY_PATH}`);
  await galleryActions.waitForGalleryReady();
  await workerReady(page);
  await galleryActions.goto(`${origin}${LIBRARY_PATH}`);
  await galleryActions.waitForGalleryReady();
  await expect(galleryActions.galleryPage.appCopyMarker).toHaveAttribute('content', 'network');
  await expect.poll(async () => (await keptPages(page)).map(kept => kept.key)).toContain(LIBRARY_PATH);
}

// A slow but working connection for the page and the copy's worker: Chrome's own network
// throttling, so every request still reaches the real server unchanged. Throttling the page alone
// does not reach the worker's requests, so its target is throttled too. Returns the undo.
export async function slowConnection(page, latency) {
  const conditions = ms => ({ offline: false, latency: ms, downloadThroughput: -1, uploadThroughput: -1 });
  const pageSession = await page.context().newCDPSession(page);
  const browserSession = await page.context().browser().newBrowserCDPSession();
  const { targetInfos } = await browserSession.send('Target.getTargets');
  const worker = targetInfos.find(info => info.type === 'service_worker' && info.url.includes('/app-copy-worker.js'));
  expect(worker, 'the copy worker runs').toBeTruthy();
  // Chrome answers commands for an attached target as events on the browser session.
  const replies = new Map();
  browserSession.on('Target.receivedMessageFromTarget', ({ message }) => {
    const reply = JSON.parse(message);
    replies.get(reply.id)?.(reply);
  });
  const { sessionId } = await browserSession.send('Target.attachToTarget', { targetId: worker.targetId, flatten: false });
  let lastId = 0;
  const sendToWorker = (method, params) => new Promise((resolve) => {
    lastId += 1;
    replies.set(lastId, resolve);
    void browserSession.send('Target.sendMessageToTarget', { sessionId, message: JSON.stringify({ id: lastId, method, params }) });
  });
  const apply = async (ms) => {
    await pageSession.send('Network.emulateNetworkConditions', conditions(ms));
    const reply = await sendToWorker('Network.emulateNetworkConditions', conditions(ms));
    expect(reply.error, 'the worker accepts the throttling').toBeUndefined();
  };
  await pageSession.send('Network.enable');
  await sendToWorker('Network.enable', {});
  await apply(latency);
  return async () => {
    await apply(0);
    await pageSession.detach();
    await browserSession.detach();
  };
}

// The /static/ paths the copy keeps, read from the browser's own storage.
export async function keptStaticPaths(page) {
  // parity-check: allow-read-only-measurement-evaluate: lists the copy's static files without changing the storage.
  return page.evaluate(async () => {
    const paths = [];
    for (const name of (await caches.keys()).filter(key => key.startsWith('album-haven-app-copy-'))) {
      for (const request of await (await caches.open(name)).keys()) {
        const url = new URL(request.url);
        if (url.pathname.startsWith('/static/')) paths.push(url.pathname);
      }
    }
    return paths;
  });
}

// Same-origin /static/ requests of [page] that fail from now on, by path.
export function failedStaticRequests(page) {
  const failed = [];
  page.on('requestfailed', (request) => {
    const url = new URL(request.url());
    if (url.pathname.startsWith('/static/')) failed.push(url.pathname);
  });
  return failed;
}

// The album titles inside the window, as the gallery POM finds them.
export async function visibleAlbumNames(galleryPage) {
  // parity-check: allow-read-only-measurement-evaluate: reads which album titles are inside the window.
  return galleryPage.albumCard.visibleTitles.evaluateAll(titles => titles
    .filter((title) => {
      const box = title.getBoundingClientRect();
      return box.height > 0 && box.bottom > 0 && box.top < window.innerHeight;
    })
    .map(title => title.textContent.trim()));
}

// The album keys whose details [page] asks the server for from now on, counted when each request
// starts (a click or the gallery's prewarm of visible albums), whether or not it is answered.
export function requestedAlbumKeys(page) {
  const keys = new Set();
  page.on('request', (request) => {
    const url = new URL(request.url());
    const key = url.pathname === '/album-details' ? url.searchParams.get('album_key') : null;
    if (key) keys.add(key);
  });
  return keys;
}

// The first album inside the window whose details were never asked for, so nothing keeps them.
export async function albumNeverRequested(galleryActions, requested) {
  for (const name of await visibleAlbumNames(galleryActions.galleryPage)) {
    if (name && !requested.has(await galleryActions.readAlbumKeyByName(name))) return name;
  }
  throw new Error('every album in the window had its details asked for');
}

// The library data kept on the device, by address, read from the browser's own storage.
export async function keptDataKeys(page) {
  // parity-check: allow-read-only-measurement-evaluate: lists the copy's data entries without changing the storage.
  return page.evaluate(async () => {
    const keys = [];
    for (const name of (await caches.keys()).filter(key => key.startsWith('album-haven-app-copy-'))) {
      for (const request of await (await caches.open(name)).keys()) {
        const url = new URL(request.url);
        if (['/view-data', '/album-details', '/home-data'].includes(url.pathname)) keys.push(`${url.pathname}${url.search}`);
      }
    }
    return keys;
  });
}

// Scrolls the gallery down, as a person does, until [artist]'s heading is rendered.
export async function scrollToArtistHeading(galleryActions, artist, { timeout = 45_000 } = {}) {
  await expect.poll(async () => {
    if ((await galleryActions.readArtistHeadings()).some(heading => heading.trim() === artist)) return true;
    await galleryActions.scrollGalleryBy(900);
    return false;
  }, { timeout, intervals: [300] }).toBe(true);
}

// What answered [page]'s navigations and library-data requests from now on, the last 12, each
// reduced to a few fields: kept for a failure's diagnostics (FTC-IAR-W10), never asserted.
export function recordPageAnswers(page) {
  const answers = [];
  const note = (answer) => {
    answers.push({ atMs: Date.now(), ...answer });
    if (answers.length > 12) answers.shift();
  };
  const describe = (request) => {
    const url = new URL(request.url());
    const kind = request.resourceType() === 'document' ? 'document' : 'data';
    const kept = kind === 'document' || ['/view-data', '/album-details', '/home-data'].includes(url.pathname);
    return kept ? { kind, path: `${url.pathname}${url.search}`.slice(0, 200) } : null;
  };
  page.on('response', (response) => {
    const answer = describe(response.request());
    if (answer) {
      note({
        ...answer, status: response.status(), fromServiceWorker: response.fromServiceWorker(),
        copy: response.headers()['x-album-haven-app-copy'] || '',
      });
    }
  });
  page.on('requestfailed', (request) => {
    const answer = describe(request);
    if (answer) note({ ...answer, failure: String(request.failure()?.errorText || '').slice(0, 80) });
  });
  return answers;
}

// Why an offline navigation to [href] showed what it showed (FTC-IAR-W10 once showed the kept
// all-artists gallery, with no Offline notice, for an artist never opened): the worker, what the
// copy holds for that address, how the page was answered, and what the gallery chose to render.
// Read from the page's own storage and state and through [galleryPage]'s locators; every value is
// clipped so the payload stays small.
export async function readOfflineViewDiagnostics(galleryPage, href) {
  const texts = async locator => (await locator.allTextContents()).map(text => text.trim().slice(0, 160)).slice(0, 3);
  return {
    ...(await readOfflinePageState(galleryPage.page, href)),
    rendered: {
      // parity-check: allow-read-only-measurement-evaluate: reads the copy marker's attributes.
      marker: await galleryPage.appCopyMarker.evaluateAll(markers => markers.map(marker => marker.outerHTML.slice(0, 240))),
      offlineNoticeVisible: await galleryPage.appCopyOfflineNotice.isVisible(),
      unreachableViews: await galleryPage.unreachableView.count(),
      unreachableNotices: await galleryPage.unreachable.count(),
      contextName: await texts(galleryPage.galleryContextName),
      contextMetadata: await texts(galleryPage.galleryContextMetadata),
      albumCards: await galleryPage.albumCards.count(),
    },
  };
}

async function readOfflinePageState(page, href) {
  // parity-check: allow-read-only-measurement-evaluate: reads the worker, the copy and the runtime's view without changing them.
  return page.evaluate(async ({ asked }) => {
    const clip = (value, max = 160) => String(value ?? '').slice(0, max);
    const askedUrl = new URL(asked);
    const askedArtist = askedUrl.searchParams.get('artist') || '';
    const markerOf = html => clip((/<meta name="album-haven-app-copy"[^>]*>/.exec(html) || [''])[0], 240);
    const registration = await navigator.serviceWorker?.getRegistration('/');
    const copies = [];
    for (const name of (await caches.keys()).filter(key => key.startsWith('album-haven-app-copy-'))) {
      const cache = await caches.open(name);
      const urls = (await cache.keys()).map(request => new URL(request.url));
      const saved = await cache.match(new URL('/__app-copy__/meta', location.origin).href);
      const meta = saved ? await saved.json() : null;
      const kept = await cache.match(askedUrl.href);
      copies.push({
        name: clip(name, 80),
        entries: urls.length,
        pages: urls.filter(url => ['/', '/albums'].includes(url.pathname)).map(url => clip(`${url.pathname}${url.search}`)).slice(0, 8),
        dataForArtist: urls.filter(url => url.pathname === '/view-data' && url.searchParams.get('artist') === askedArtist)
          .map(url => clip(`${url.pathname}${url.search}`, 200)).slice(0, 5),
        askedKept: kept ? markerOf(await kept.text()) : null,
        meta: meta && {
          last: clip(meta.last), served: clip(meta.served, 40),
          pages: Object.entries(meta.pages || {}).slice(0, 8).map(([key, entry]) => ({
            key: clip(key), ageMs: Date.now() - Number(entry?.savedAt || 0), expiresInMs: Number(entry?.expiresAt || 0) - Date.now(),
            version: clip(entry?.version, 40), beside: Boolean(entry?.beside),
          })),
        },
      });
    }
    const [navigation] = performance.getEntriesByType('navigation');
    const runtime = typeof state === 'undefined' ? null : state;
    const copyClient = window.AlbumHavenAppCopy;
    return {
      askedKey: clip(`${askedUrl.pathname}${askedUrl.search}`, 200),
      onLine: navigator.onLine,
      worker: {
        controller: clip(navigator.serviceWorker?.controller?.scriptURL),
        controllerState: clip(navigator.serviceWorker?.controller?.state, 20),
        active: clip(registration?.active?.scriptURL),
        activeState: clip(registration?.active?.state, 20),
        waiting: clip(registration?.waiting?.scriptURL),
        installing: clip(registration?.installing?.scriptURL),
      },
      copies,
      page: {
        url: clip(location.href, 240),
        historyLength: history.length,
        historyState: clip(JSON.stringify(history.state ?? null), 400),
        navigation: navigation && {
          name: clip(navigation.name, 240), type: navigation.type, deliveryType: clip(navigation.deliveryType, 20),
          fromWorker: navigation.workerStart > 0, responseStatus: navigation.responseStatus, transferSize: navigation.transferSize,
        },
        copyClient: copyClient && {
          startedFromCopy: Boolean(copyClient.startedFromCopy), viewMissing: Boolean(copyClient.viewMissing),
          readOnly: Boolean(copyClient.isReadOnly?.()),
        },
      },
      gallery: {
        bodyViewUnreachable: Boolean(document.body?.hasAttribute('data-gallery-view-unreachable')),
        runtime: runtime && {
          galleryUnreachable: clip(JSON.stringify(runtime.ui?.galleryUnreachable ?? null), 240),
          selectedArtist: clip(runtime.view?.selected_artist),
          allArtistsActive: Boolean(runtime.view?.all_artists_active),
          surface: clip(runtime.view?.surface, 40),
          query: clip(runtime.view?.query),
          artistCount: runtime.view?.artist_count ?? null,
          albumCount: runtime.view?.album_count ?? null,
        },
      },
    };
  }, { asked: href });
}

// Runs [assertion]; when it fails, attaches what [readDiagnostics] reads as [name].json, logs it
// as one compact line, and rethrows the assertion's own error unchanged.
export async function withFailureDiagnostics(testInfo, name, assertion, readDiagnostics) {
  try {
    await assertion();
  } catch (error) {
    let diagnostics;
    try {
      diagnostics = await readDiagnostics();
    } catch (readError) {
      diagnostics = { unreadable: String(readError?.message || readError).slice(0, 300) };
    }
    const body = JSON.stringify({ name, ...diagnostics });
    console.log(`[DIAGNOSTICS] ${body}`);
    await testInfo.attach(`${name}.json`, { body, contentType: 'application/json' });
    throw error;
  }
}
