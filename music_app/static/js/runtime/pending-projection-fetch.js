// Two states, two messages (owner, 2026-12-06: "it would be better if message can distinguish
// between server is unavailable and offline"):
// - Offline: the device itself has no network (navigator.onLine is false, the browser's `offline`).
// - Server unavailable: the device is online but Album Haven cannot be reached: a connection refused
//   or other network error, a gateway that could not get an answer from it (502, its 503 page, 504,
//   520-530 including 524), or no answer at all for NO_ANSWER_MS. Wi-Fi without internet looks the
//   same as a stopped server to a browser (no third-party host is ever probed), so it says this too.
// A slow answer, a request that takes less than NO_ANSWER_MS, and the server's own 5xx (its JSON 503
// "not ready yet" included) are neither: the request keeps its loading state, or fails with a
// readable error of its own (owner, 2026-12-05: slow is not offline).
const isGatewayFailure = (response) => {
  const status = response?.status;
  if (status === 503) return /^text\//i.test(response.headers?.get?.('Content-Type') || '');
  return status === 502 || status === 504 || (status >= 520 && status <= 530);
};

const OFFLINE_TITLE = 'Offline';
const SERVER_UNAVAILABLE_TITLE = 'Server unavailable';
// Which of the two the page is in while the server cannot be reached: 'offline' or 'server'.
function serverUnreachableReason() {
  return typeof navigator !== 'undefined' && navigator?.onLine === false ? 'offline' : 'server';
}
function serverUnreachableTitle() {
  return serverUnreachableReason() === 'offline' ? OFFLINE_TITLE : SERVER_UNAVAILABLE_TITLE;
}
// What a surface that needs the server says while it cannot be reached: [subject] names what could
// not load. The detail stands under the title where the message is centered (OfflineNotice v004).
function serverUnreachableDetail(subject) {
  return serverUnreachableReason() === 'offline'
    ? `Can't load ${subject}, check your network or try again later`
    : `Can't reach the server to load ${subject}, try again later`;
}
function serverUnreachableMessage(subject) {
  return `${serverUnreachableTitle()}. ${serverUnreachableDetail(subject)}`;
}

// One threshold for "no answer": a request with no answer at all for NO_ANSWER_MS (owner, 2026-12-06:
// "Maybe 4 s is too quick"). A health check confirms it before the page switches: sent
// CONFIRM_CHECK_MS before the threshold, it must fail to connect or get no answer either, so the switch
// comes at NO_ANSWER_MS. Any answer to it, however slow the request, keeps the page online.
//
// Reachability, so neither state outlasts the outage. Once the server is found unreachable, it is
// probed every few seconds, each probe given up after NO_ANSWER_MS, and at once on the browser's
// `online` event; the first answer, or any answered request, tells every surface showing either
// state to load again (onServerReachableAgain).
const NO_ANSWER_MS = 10000;
const CONFIRM_CHECK_MS = 2000;
const REACHABILITY_PROBE_INTERVAL_MS = 2500;
const REACHABILITY_CONFIRM_CHECKS = 2;
const REACHABILITY_CONFIRM_GAP_MS = 750;
const serverReachability = {
  unreachable: false, probing: false, timer: 0, listening: false, listeners: new Set(),
  // Some answer while unreachable came from the device copy, so its views refresh on recovery.
  copyServed: false,
};

// The device copy's worker answered in the server's place (app-copy-worker.js marks such answers).
const isDeviceCopyAnswer = response => response?.headers?.get?.('X-Album-Haven-App-Copy') === 'cache';
// The worker gave up on the server under the same rule (no answer for NO_ANSWER_MS, confirmed) and
// kept nothing for this request: its verdict, not a gateway's, so it needs no second confirmation.
const isDeviceCopyGiveUp = response => response?.headers?.get?.('X-Album-Haven-App-Copy') === 'unanswered';

function onServerReachableAgain(listener) {
  serverReachability.listeners.add(listener);
  return () => serverReachability.listeners.delete(listener);
}

function isServerUnreachable() {
  return serverReachability.unreachable;
}

// The page says Offline or Server unavailable: the runtime found the server unreachable, or the page
// runs from its device copy without an answer yet (app-copy.js). A failure then is explained by that
// line, not an alert.
function isOfflineShown() {
  if (serverReachability.unreachable) return true;
  const notice = typeof document !== 'undefined' ? document.getElementById('app-copy-offline-notice') : null;
  return Boolean(notice && !notice.hidden);
}

// The page's line and read-only follow this state in every tab (app-copy.js), which words the line
// by serverUnreachableReason's rule.
function tellAppCopyReachability(unreachable) {
  if (typeof window !== 'undefined') window.AlbumHavenAppCopy?.setServerUnreachable?.(unreachable);
}

function noteServerReachable() {
  if (!serverReachability.unreachable) {
    // The page's line can be there without this state: a copy starts with it (app-copy.js).
    if (typeof window !== 'undefined') window.AlbumHavenAppCopy?.serverAnswered?.();
    return;
  }
  serverReachability.unreachable = false;
  tellAppCopyReachability(false);
  // Scripts outside the runtime (settings sync, client-device-preferences.js) retry on it.
  if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
    window.dispatchEvent(new CustomEvent('album-haven:server-reachable'));
  }
  clearTimeout(serverReachability.timer);
  serverReachability.timer = 0;
  const recovery = { copyServed: serverReachability.copyServed };
  serverReachability.copyServed = false;
  serverReachability.listeners.forEach((listener) => {
    try {
      listener(recovery);
    } catch (error) {
      console.error('[AlbumHaven][Reachability] A surface failed to load again.', error);
    }
  });
}

function noteServerUnreachable() {
  if (!serverReachability.listening && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    serverReachability.listening = true;
    window.addEventListener('online', () => {
      if (serverReachability.unreachable) void probeServerReachability();
    });
  }
  if (serverReachability.unreachable) return;
  serverReachability.unreachable = true;
  tellAppCopyReachability(true);
  scheduleReachabilityProbe();
}

// The device going offline is known at once: the open page says so without waiting for a request.
if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('offline', () => noteServerUnreachable());
}
// The copy's own checks (app-copy.js) can get the first answer.
if (typeof window !== 'undefined') window.AlbumHavenAppCopy?.onOwnCheckAnswered?.(noteServerReachable);

function scheduleReachabilityProbe() {
  clearTimeout(serverReachability.timer);
  serverReachability.timer = setTimeout(() => { void probeServerReachability(); }, REACHABILITY_PROBE_INTERVAL_MS);
}

// What one health check found within [limitMs]: 'reachable' for any answer from Album Haven (its own
// 5xx included); 'down' for no connection (a network error, a gateway failure, or the device
// offline); 'silent' for no answer in time.
async function checkServerHealth(limitMs) {
  if (typeof navigator !== 'undefined' && navigator?.onLine === false) return 'down';
  const controller = new AbortController();
  let timedOut = false;
  const giveUp = setTimeout(() => { timedOut = true; controller.abort(); }, limitMs);
  try {
    const response = await fetch('/health', { cache: 'no-store', headers: { Accept: 'application/json' }, signal: controller.signal });
    return isGatewayFailure(response) ? 'down' : 'reachable';
  } catch (_error) {
    return timedOut ? 'silent' : 'down';
  } finally {
    clearTimeout(giveUp);
  }
}

// Whether the server is unreachable after a sign without its own wait (a refused request, a
// gateway's answer, a silent playback socket): already known so, or REACHABILITY_CONFIRM_CHECKS
// health checks in a row that fail to connect or get no answer, the first given NO_ANSWER_MS, the one
// confirming it CONFIRM_CHECK_MS. Any answer is not.
async function confirmServerUnreachable() {
  if (serverReachability.unreachable) return true;
  for (let checkIndex = 0; checkIndex < REACHABILITY_CONFIRM_CHECKS; checkIndex += 1) {
    if (checkIndex > 0) await new Promise(resolve => setTimeout(resolve, REACHABILITY_CONFIRM_GAP_MS));
    if (serverReachability.unreachable) return true;
    if (await checkServerHealth(checkIndex === 0 ? NO_ANSWER_MS : CONFIRM_CHECK_MS) === 'reachable') return false;
  }
  noteServerUnreachable();
  return true;
}

async function probeServerReachability() {
  if (!serverReachability.unreachable || serverReachability.probing) return;
  serverReachability.probing = true;
  clearTimeout(serverReachability.timer);
  // The page's line takes its words from what a check found, never from the device's network alone,
  // and only from a check sent since the device last came back online (app-copy.js counts those).
  const appCopy = typeof window !== 'undefined' ? window.AlbumHavenAppCopy : null;
  const sentAt = appCopy?.reconnects?.();
  let outcome = 'down';
  try {
    outcome = await checkServerHealth(NO_ANSWER_MS);
  } finally {
    serverReachability.probing = false;
  }
  if (outcome === 'reachable') {
    noteServerReachable();
    return;
  }
  // The device came back online while this check was out: its failure says nothing of the server
  // since then, and the check that does goes out now, not after the interval.
  if (sentAt !== appCopy?.reconnects?.()) {
    void probeServerReachability();
    return;
  }
  appCopy?.serverCheckSinceOnline?.(outcome, sentAt);
  if (serverReachability.unreachable) scheduleReachabilityProbe();
}

// A dead network often fails no request at all (a laptop whose VPN or virtual adapter stays up never
// reports `offline`, a tunnel holding the connection for its stopped server): the request just hangs
// until the system gives up, a minute or more. So a request still unanswered CONFIRM_CHECK_MS before
// NO_ANSWER_MS sends a health check; when that fails to connect or is still unanswered too, the server
// is unreachable and the request is given up. A check that answers keeps the request waiting, checked
// the same way again. Once the server is known unreachable, a request is given up after
// CONFIRM_CHECK_MS without an answer. A worker keeping the device copy gives up under the same rule
// and answers first (kept data, or its own verdict), so a page it controls waits WORKER_FIRST_MS more.
const WORKER_FIRST_MS = 1000;
async function fetchGivingUpWhenUnreachable(url, init) {
  // Without abortable requests (a bare script host) the request is simply waited on.
  if (typeof AbortController !== 'function' || typeof AbortSignal === 'undefined'
      || typeof AbortSignal.timeout !== 'function') return fetch(url, init);
  const own = new AbortController();
  const callerSignal = init?.signal;
  const forward = () => own.abort();
  if (callerSignal?.aborted) own.abort();
  else callerSignal?.addEventListener('abort', forward, { once: true });
  const workerFirstMs = typeof navigator !== 'undefined' && navigator?.serviceWorker?.controller ? WORKER_FIRST_MS : 0;
  let settled = false;
  let givenUp = false;
  let due = null;
  let dueTask = null;
  const giveUp = () => {
    if (settled) return;
    givenUp = true;
    own.abort();
  };
  const check = async () => {
    if (settled) return;
    if (!serverReachability.unreachable && await checkServerHealth(CONFIRM_CHECK_MS) === 'reachable') {
      if (!settled) schedule(NO_ANSWER_MS - CONFIRM_CHECK_MS, check);
      return;
    }
    if (settled) return;
    noteServerUnreachable();
    if (workerFirstMs) schedule(workerFirstMs, giveUp);
    else giveUp();
  };
  function schedule(delayMs, task) {
    due?.removeEventListener('abort', dueTask);
    due = AbortSignal.timeout(delayMs);
    dueTask = task;
    due.addEventListener('abort', task, { once: true });
  }
  if (serverReachability.unreachable) schedule(CONFIRM_CHECK_MS + workerFirstMs, giveUp);
  else schedule(NO_ANSWER_MS - CONFIRM_CHECK_MS, check);
  try {
    return await fetch(url, { ...init, signal: own.signal });
  } catch (error) {
    if (givenUp) throw new TypeError('Album Haven did not answer.');
    throw error;
  } finally {
    settled = true;
    due?.removeEventListener('abort', dueTask);
    callerSignal?.removeEventListener('abort', forward);
  }
}

// Once the server is known unreachable, a request says so to the device copy's worker, which then
// answers kept data at once instead of first waiting to tell a busy server from a cut network
// (app-copy-worker.js): a kept gallery scrolls page by page without seconds per page.
function withKnownUnreachable(init) {
  if (!serverReachability.unreachable || typeof Headers !== 'function') return init;
  const headers = new Headers(init?.headers);
  headers.set('X-Album-Haven-Unreachable', '1');
  return { ...init, headers };
}

// One projection-backed request. No answer at all, or the device copy's worker giving up on the server,
// rejects with `serverUnreachable` set; so does a gateway's answer once health checks confirm the server
// is unreachable, and otherwise it rejects as that request's own failure. Any other answer, a pending
// 503 included, is returned as it is.
async function fetchProjectionOnce(url, init) {
  let response;
  try {
    response = await fetchGivingUpWhenUnreachable(url, withKnownUnreachable(init));
  } catch (error) {
    // fetch rejects with a TypeError when no answer arrives; an abort is the caller's own.
    if (error?.name === 'TypeError') {
      error.serverUnreachable = true;
      noteServerUnreachable();
    }
    throw error;
  }
  if (isDeviceCopyGiveUp(response)) {
    noteServerUnreachable();
    throw Object.assign(new Error('Album Haven could not be reached.'), { status: response.status, serverUnreachable: true });
  }
  if (isGatewayFailure(response)) {
    const unreachable = await confirmServerUnreachable();
    throw Object.assign(new Error(unreachable
      ? `Album Haven could not be reached (${response.status}).`
      : `Album Haven could not finish this request (${response.status}). Try again.`), {
      status: response.status, serverUnreachable: unreachable,
    });
  }
  // An answer from the device copy is shown as kept data. Only one carrying the worker's verdict
  // switches the page to the server unavailable (probed until it answers); one given sooner for
  // data already kept while the server is only silent (instant return) leaves the state as it is.
  if (isDeviceCopyAnswer(response)) {
    serverReachability.copyServed = true;
    if (response.headers?.get?.('X-Album-Haven-Server') === 'unavailable') noteServerUnreachable();
    return response;
  }
  noteServerReachable();
  return response;
}

// While the server publishes the library, projection-backed requests answer 503
// with a pending code. The same request repeats once per second for up to 60 s;
// aborting init.signal cancels the wait without another request. A root artist tree never comes
// here: it waits for the publication instead (fetchArtistTree).
async function fetchRetryingPendingProjection(url, init) {
  const signal = init?.signal;
  const deadline = Date.now() + 60000;
  while (true) {
    const response = await fetchProjectionOnce(url, init);
    if (response.status !== 503 || isDeviceCopyAnswer(response)) return response;
    const pending = await response.clone().json().catch(() => null);
    if (!['search_projection_pending', 'gallery_projection_pending'].includes(pending?.code) || Date.now() >= deadline) return response;
    await new Promise((resolve, reject) => {
      let timer;
      const abort = () => {
        clearTimeout(timer);
        signal?.removeEventListener('abort', abort);
        reject(Object.assign(new Error('Request cancelled'), { name: 'AbortError' }));
      };
      if (signal?.aborted) return abort();
      signal?.addEventListener('abort', abort, { once: true });
      timer = setTimeout(() => {
        signal?.removeEventListener('abort', abort);
        resolve();
      }, 1000);
    });
  }
}
