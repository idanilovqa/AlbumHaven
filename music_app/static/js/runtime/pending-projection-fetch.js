// A gateway answering for a server it cannot reach (a tunnel without its server answers 502,
// 504 or 520-530 with its own page). The app's own 503 means "not ready yet", never unreachable.
const isGatewayFailureStatus = status => status === 502 || status === 504 || (status >= 520 && status <= 530);
// A gateway that reached the server but gave up waiting for its answer (504, Cloudflare's 524): slow, not gone.
const isGatewayTimeoutStatus = status => status === 504 || status === 524;

// What a surface that needs the server says while the server cannot be reached, the device
// offline or the server down alike: [subject] names what could not load.
// The detail stands under an "Offline" title where the message is centered (v004).
const SERVER_UNREACHABLE_TITLE = 'Offline';
function serverUnreachableDetail(subject) {
  return `Can't load ${subject}, check your network or try again later`;
}
function serverUnreachableMessage(subject) {
  return `${SERVER_UNREACHABLE_TITLE}. ${serverUnreachableDetail(subject)}`;
}

// Offline means unreachable, never slow (owner, 2026-12-05: "it is not offline" of a server that
// answered slowly at 100% CPU). Only a network failure (fetch's TypeError), the device offline, or
// REACHABILITY_CONFIRM_CHECKS health checks in a row that fail to connect make it Offline. A slow
// answer, a request or check that takes too long, and the server's own 5xx never do: the request
// keeps its loading state, or fails with a readable error of its own.
//
// Reachability, so Offline does not outlast an outage after the network returns. Once a
// request finds the server unreachable, it is probed every few seconds, each probe given up after a
// few more so a tunnel holding requests cannot stall it, and at once on the browser's `online`
// event; the first answer, or any answered request, tells every surface showing Offline to load
// again (onServerReachableAgain).
const REACHABILITY_PROBE_INTERVAL_MS = 2500;
const REACHABILITY_PROBE_TIMEOUT_MS = 4000;
const REACHABILITY_CONFIRM_CHECKS = 2;
const REACHABILITY_CONFIRM_GAP_MS = 750;
const serverReachability = {
  unreachable: false, probing: false, timer: 0, listening: false, listeners: new Set(),
  // Some answer while unreachable came from the device copy, so its views refresh on recovery.
  copyServed: false,
};

// The device copy's worker answered in the server's place (app-copy-worker.js marks such answers).
const isDeviceCopyAnswer = response => response?.headers?.get?.('X-Album-Haven-App-Copy') === 'cache';

function onServerReachableAgain(listener) {
  serverReachability.listeners.add(listener);
  return () => serverReachability.listeners.delete(listener);
}

function isServerUnreachable() {
  return serverReachability.unreachable;
}

// The page says Offline: the runtime found the server unreachable, or the page runs from its device
// copy without an answer yet (app-copy.js). A failure then is explained by that line, not an alert.
function isOfflineShown() {
  if (serverReachability.unreachable) return true;
  const notice = typeof document !== 'undefined' ? document.getElementById('app-copy-offline-notice') : null;
  return Boolean(notice && !notice.hidden);
}

// The page's Offline line and read-only follow this state in every tab (app-copy.js).
function tellAppCopyReachability(unreachable) {
  if (typeof window !== 'undefined') window.AlbumHavenAppCopy?.setServerUnreachable?.(unreachable);
}

function noteServerReachable() {
  if (!serverReachability.unreachable) return;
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

function scheduleReachabilityProbe() {
  clearTimeout(serverReachability.timer);
  serverReachability.timer = setTimeout(() => { void probeServerReachability(); }, REACHABILITY_PROBE_INTERVAL_MS);
}

// What one health check found: 'reachable' for any answer from Album Haven (its own 5xx included),
// 'down' for no connection (a network error, a gateway that could not connect to the server, or the
// device offline), 'slow' for no answer within a few seconds or a gateway that gave up waiting.
async function checkServerHealth() {
  if (typeof navigator !== 'undefined' && navigator?.onLine === false) return 'down';
  const controller = new AbortController();
  let timedOut = false;
  const giveUp = setTimeout(() => { timedOut = true; controller.abort(); }, REACHABILITY_PROBE_TIMEOUT_MS);
  try {
    const response = await fetch('/health', { cache: 'no-store', headers: { Accept: 'application/json' }, signal: controller.signal });
    if (!isGatewayFailureStatus(response.status)) return 'reachable';
    return isGatewayTimeoutStatus(response.status) ? 'slow' : 'down';
  } catch (_error) {
    return timedOut ? 'slow' : 'down';
  } finally {
    clearTimeout(giveUp);
  }
}

// Whether the server is unreachable: already known so, or REACHABILITY_CONFIRM_CHECKS health checks
// in a row fail to connect, which then makes it Offline. Any answer, or a slow check, is not.
async function confirmServerUnreachable() {
  if (serverReachability.unreachable) return true;
  for (let checkIndex = 0; checkIndex < REACHABILITY_CONFIRM_CHECKS; checkIndex += 1) {
    if (checkIndex > 0) await new Promise(resolve => setTimeout(resolve, REACHABILITY_CONFIRM_GAP_MS));
    if (serverReachability.unreachable) return true;
    if (await checkServerHealth() !== 'down') return false;
  }
  noteServerUnreachable();
  return true;
}

async function probeServerReachability() {
  if (!serverReachability.unreachable || serverReachability.probing) return;
  serverReachability.probing = true;
  clearTimeout(serverReachability.timer);
  let answered = false;
  try {
    answered = await checkServerHealth() === 'reachable';
  } finally {
    serverReachability.probing = false;
  }
  if (answered) noteServerReachable();
  else if (serverReachability.unreachable) scheduleReachabilityProbe();
}

// A dead network often fails no request at all (a laptop whose VPN or virtual adapter stays up never
// reports `offline`): the request just hangs until the system gives up, a minute or more. So a request
// still unanswered after a few seconds checks the server, and again every few seconds while it waits:
// health checks that fail to connect (or the server already known unreachable) give the request up as
// unreachable at once. A slow server, or a health check slow to answer, is waited on as long as it takes.
async function fetchGivingUpWhenUnreachable(url, init) {
  // Without abortable requests (a bare script host) the request is simply waited on.
  if (typeof AbortController !== 'function' || typeof AbortSignal === 'undefined'
      || typeof AbortSignal.timeout !== 'function') return fetch(url, init);
  const own = new AbortController();
  const callerSignal = init?.signal;
  const forward = () => own.abort();
  if (callerSignal?.aborted) own.abort();
  else callerSignal?.addEventListener('abort', forward, { once: true });
  let settled = false;
  let givenUp = false;
  let checkDue = null;
  const check = async () => {
    if (settled) return;
    const unreachable = await confirmServerUnreachable();
    if (settled) return;
    if (!unreachable) {
      scheduleCheck();
      return;
    }
    givenUp = true;
    own.abort();
  };
  function scheduleCheck() {
    checkDue = AbortSignal.timeout(REACHABILITY_PROBE_TIMEOUT_MS);
    checkDue.addEventListener('abort', check, { once: true });
  }
  scheduleCheck();
  try {
    return await fetch(url, { ...init, signal: own.signal });
  } catch (error) {
    if (givenUp) throw new TypeError('Album Haven did not answer.');
    throw error;
  } finally {
    settled = true;
    checkDue?.removeEventListener('abort', check);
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

// While the server publishes the library, projection-backed requests answer 503
// with a pending code. The same request repeats once per second for up to 60 s;
// aborting init.signal cancels the wait without another request. No answer at all rejects with
// `serverUnreachable` set; so does a gateway's answer once health checks confirm the server is
// unreachable, and otherwise it rejects as that request's own failure.
async function fetchRetryingPendingProjection(url, init) {
  const signal = init?.signal;
  const deadline = Date.now() + 60000;
  while (true) {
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
    if (isGatewayFailureStatus(response.status)) {
      const unreachable = await confirmServerUnreachable();
      throw Object.assign(new Error(unreachable
        ? `Album Haven could not be reached (${response.status}).`
        : `Album Haven could not finish this request (${response.status}). Try again.`), {
        status: response.status, serverUnreachable: unreachable,
      });
    }
    // An answer from the device copy means the server was not reached: shown as kept data, and the
    // server still probed until it answers.
    if (isDeviceCopyAnswer(response)) {
      noteServerUnreachable();
      serverReachability.copyServed = true;
      return response;
    }
    noteServerReachable();
    if (response.status !== 503) return response;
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
