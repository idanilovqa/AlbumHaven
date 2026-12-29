// Shared steps of the instant-return browser specs (IAR-W cases): the copy is read from the
// browser's own storage, never from an internal API.
import { expect } from '../support/baseFixtures.js';
import { addressWithoutQueryValues } from './pageTimings.js';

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
//
// Each command to the worker or the page is answered within [replyMs] or the step fails naming it: FTC-IAR-W11 once waited 235 s
// for a reply that never came and reported only the test's own timeout (PR Gates run 51662938559). A passing run
// answers all of them in about 11 ms together (the same run's rerun), so this is a failure detector with wide
// room, not a budget. A command is never sent again.
export const WORKER_REPLY_MS = 10_000;

export async function slowConnection(page, latency, { replyMs = WORKER_REPLY_MS } = {}) {
  const conditions = ms => ({ offline: false, latency: ms, downloadThroughput: -1, uploadThroughput: -1 });
  const pageSession = await page.context().newCDPSession(page);
  const browserSession = await page.context().browser().newBrowserCDPSession();
  const { targetInfos } = await browserSession.send('Target.getTargets');
  const worker = targetInfos.find(info => info.type === 'service_worker' && info.url.includes('/app-copy-worker.js'));
  expect(worker, 'the copy worker runs').toBeTruthy();
  const workerTargets = infos => JSON.stringify(infos.filter(info => String(info.type).includes('worker'))
    .map(({ type, url, attached }) => ({ type, url: addressWithoutQueryValues(url), attached })));
  // What the browser lists now, if it still answers: a worker stopped or replaced since shows here.
  const workerTargetsNow = () => Promise.race([
    browserSession.send('Target.getTargets').then(({ targetInfos: now }) => workerTargets(now), error => `not listed: ${error?.message || error}`),
    new Promise((resolve) => { setTimeout(() => resolve('not listed: the browser did not answer either'), Math.min(replyMs, 2000)); }),
  ]);
  const answered = (command, sent, who = 'The copy worker') => new Promise((resolve, reject) => {
    const timer = setTimeout(async () => {
      reject(new Error(
        `${who} did not answer ${command} within ${replyMs} ms. `
        + `Worker targets when the command was sent: ${workerTargets(targetInfos)}. Worker targets now: ${await workerTargetsNow()}.`,
      ));
    }, replyMs);
    sent.then(
      (reply) => { clearTimeout(timer); resolve(reply); },
      (error) => { clearTimeout(timer); reject(new Error(`${who}'s ${command} could not be sent: ${error?.message || error}`)); },
    );
  });
  // Chrome answers commands for an attached target as events on the browser session.
  const replies = new Map();
  browserSession.on('Target.receivedMessageFromTarget', ({ message }) => {
    const reply = JSON.parse(message);
    replies.get(reply.id)?.(reply);
  });
  const { sessionId } = await answered(
    'Target.attachToTarget',
    browserSession.send('Target.attachToTarget', { targetId: worker.targetId, flatten: false }),
  );
  let lastId = 0;
  const sendToWorker = (method, params) => answered(method, new Promise((resolve, reject) => {
    lastId += 1;
    replies.set(lastId, resolve);
    browserSession.send('Target.sendMessageToTarget', { sessionId, message: JSON.stringify({ id: lastId, method, params }) })
      .catch(reject);
  }));
  const apply = async (ms) => {
    await answered('Network.emulateNetworkConditions', pageSession.send('Network.emulateNetworkConditions', conditions(ms)), 'The page');
    const reply = await sendToWorker('Network.emulateNetworkConditions', conditions(ms));
    expect(reply.error, 'the worker accepts the throttling').toBeUndefined();
  };
  await answered('Network.enable', pageSession.send('Network.enable'), 'The page');
  await sendToWorker('Network.enable', {});
  await apply(latency);
  return async () => {
    await apply(0);
    await pageSession.detach();
    await browserSession.detach();
  };
}

// The /static/ paths the copy keeps, read from the browser's own storage.
export const keptStaticPaths = page => keptPathsUnder(page, '/static/');

const KEPT_COVERS = '/__album-haven-cover/';

// The covers the copy keeps, by the reference in their address (/cover/<reference>).
export async function keptCoverReferences(page) {
  return (await keptPathsUnder(page, KEPT_COVERS)).map(path => path.slice(KEPT_COVERS.length).split('/')[0]);
}

async function keptPathsUnder(page, prefix) {
  // parity-check: allow-read-only-measurement-evaluate: lists the copy's files without changing the storage.
  return page.evaluate(async (start) => {
    const paths = [];
    for (const name of (await caches.keys()).filter(key => key.startsWith('album-haven-app-copy-'))) {
      for (const request of await (await caches.open(name)).keys()) {
        const url = new URL(request.url);
        if (url.pathname.startsWith(start)) paths.push(url.pathname);
      }
    }
    return paths;
  }, prefix);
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

// Empties the browser's own cache of files, as time or its size limit does; the copy's storage stays.
export async function clearBrowserHttpCache(page) {
  const session = await page.context().newCDPSession(page);
  try {
    await session.send('Network.clearBrowserCache');
  } finally {
    await session.detach();
  }
}

// The same-origin pictures [page] asks for from now on, by path: all of them, and those not answered yet.
export function recordPictures(page) {
  const pictures = new Map();
  const ended = (request) => { if (pictures.has(request)) pictures.get(request).ended = true; };
  page.on('request', (request) => {
    if (request.resourceType() === 'image' && request.url().startsWith('http')) {
      pictures.set(request, { path: new URL(request.url()).pathname, ended: false });
    }
  });
  page.on('requestfinished', ended);
  page.on('requestfailed', ended);
  const paths = entries => [...new Set(entries.map(({ path }) => path))];
  return {
    asked: () => paths([...pictures.values()]),
    waiting: () => paths([...pictures.values()].filter(entry => !entry.ended)),
  };
}

// Records the page's Offline line from now on: each change of whether it shows and of its reason,
// and the browser's `online` event, in order, with the page's clock. read() returns the record.
export async function recordOfflineLine(page) {
  // parity-check: allow-read-only-measurement-evaluate -- observes the line and the online event, changes nothing
  const recorder = await page.evaluateHandle(() => {
    const notice = document.getElementById('app-copy-offline-notice');
    const record = [];
    const note = (what) => record.push({
      at: performance.now(), what, shown: Boolean(notice && !notice.hidden), reason: notice?.getAttribute('data-reason') ?? null,
    });
    window.addEventListener('online', () => note('online'));
    if (notice) new MutationObserver(() => note('line')).observe(notice, { attributes: true, attributeFilter: ['hidden', 'data-reason'] });
    note('start');
    return { read: () => record };
  });
  return {
    // parity-check: allow-read-only-measurement-evaluate -- reads the record
    read: () => recorder.evaluate(handle => handle.read()),
  };
}

// The album titles inside the window, as the gallery POM finds them.
export async function visibleAlbumNames(galleryPage) {
  // One synchronous read of one state of the page. A locator's evaluateAll finds its elements in one page
  // evaluation and reads them in a second (playwright-core 1.61.1, _evalOnSelectorAll), so a gallery that
  // re-renders in between leaves it reading detached titles: [] while every frame showed the cards (run
  // 51331017328). A visible card is one with a box whose visibility is not hidden, as the locator's :visible.
  const { cardSelector, titleButtonSelector } = galleryPage.albumCard;
  // parity-check: allow-read-only-measurement-evaluate: reads which album titles are inside the window.
  return galleryPage.page.evaluate(({ cards, titles }) => [...document.querySelectorAll(cards)]
    .filter((card) => {
      const box = card.getBoundingClientRect();
      return box.width > 0 && box.height > 0 && getComputedStyle(card).visibility !== 'hidden';
    })
    .flatMap(card => [...card.querySelectorAll(titles)])
    .filter((title) => {
      const box = title.getBoundingClientRect();
      return box.height > 0 && box.bottom > 0 && box.top < window.innerHeight;
    })
    .map(title => title.textContent.trim()), { cards: cardSelector, titles: titleButtonSelector });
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
// What decided the view on screen, read once when an expected unreachable view is missing (FTC-IAR-W10): whether the
// page came from the copy and carried its missing-view mark, whether the unreachable view is still applied, how many
// views the app has applied since boot, and every view answer this document asked for. A failed read is the answer.
export async function readAppliedViewEvidence(galleryPage) {
  const readFailed = error => ({ readFailed: String(error?.message || error) });
  // Neither read waits: evaluateAll answers with the tags there are, none included.
  // parity-check: allow-read-only-measurement-evaluate: reads the copy marker's attributes.
  const readMarker = galleryPage.appCopyMarker.evaluateAll(([marker]) => (marker ? {
    content: marker.getAttribute('content'),
    viewMissing: marker.getAttribute('data-view-missing'),
    unanswered: marker.getAttribute('data-unanswered'),
  } : null)).catch(readFailed);
  // parity-check: allow-read-only-measurement-evaluate: reads the page's marks, a counter and its resource timings.
  const readPage = galleryPage.page.evaluate(() => ({
    address: window.location.href,
    viewMissingAtBoot: window.AlbumHavenAppCopy?.viewMissing ?? null,
    unreachableViewApplied: document.body.hasAttribute('data-gallery-view-unreachable'),
    viewStateRevision: typeof state === 'object' ? Number(state.ui?.viewStateRevision || 0) : null,
    viewAnswers: performance.getEntriesByType('resource')
      .filter(entry => /\/(?:view|home)-data(?:\?|$)/.test(entry.name))
      .map(entry => ({
        url: entry.name,
        startMs: Math.round(entry.startTime),
        durationMs: Math.round(entry.duration),
        status: entry.responseStatus ?? null,
        transferSize: entry.transferSize,
        throughWorker: entry.workerStart > 0,
      })),
  })).catch(readFailed);
  return { appCopyMarker: await readMarker, ...await readPage };
}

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
