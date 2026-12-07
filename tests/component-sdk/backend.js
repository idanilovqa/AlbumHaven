// The scripted fake backend. It answers at the network layer, below session-csrf-fetch.js, so the
// real fetch wrapper (CSRF header, one CSRF retry, read retry, no-store drain) runs on every call.
// Strict: a request or socket nothing scripted is answered 501, recorded, and fails the test.

const ASSET_PATH = /^\/(static|sdk|mounts)\//;

function matcher(method, target) {
  const wanted = String(method).toUpperCase();
  return (callMethod, url) => (wanted === '*' || callMethod === wanted)
    && (target instanceof RegExp ? target.test(url.pathname + url.search) : url.pathname === target);
}

// A reply that answers once the test releases it with a reply of its own.
function hold() {
  let release;
  let arrive;
  const released = new Promise((resolve) => { release = resolve; });
  const arrived = new Promise((resolve) => { arrive = resolve; });
  return { kind: 'hold', arrived, arrive, released, release };
}

function recordedCall(request, url) {
  let json;
  try { json = request.postDataJSON(); } catch (_error) { json = undefined; }
  return { method: request.method(), path: url.pathname, search: url.search, headers: request.headers(), json };
}

async function answer(route, reply, request) {
  if (typeof reply === 'function') return answer(route, await reply(request), request);
  if (reply.kind === 'fail') return route.abort(reply.error);
  if (reply.kind === 'hold') {
    reply.arrive(request);
    return answer(route, await reply.released, request);
  }
  const body = 'json' in reply ? JSON.stringify(reply.json) : (reply.body ?? '');
  const headers = { 'Cache-Control': 'no-store', ...(reply.headers || {}) };
  return route.fulfill({ status: reply.status ?? 200, contentType: 'json' in reply ? 'application/json' : reply.contentType, headers, body });
}

async function createBackend(page, origin) {
  const handlers = [];
  const calls = [];
  const unmatched = [];
  const sockets = [];

  await page.route((url) => !(url.origin === origin && ASSET_PATH.test(url.pathname)), async (route, request) => {
    const url = new URL(request.url());
    const handler = handlers.find((candidate) => candidate.matches(request.method(), url));
    calls.push(recordedCall(request, url));
    if (!handler) {
      unmatched.push(`${request.method()} ${url.pathname}${url.search}`);
      return route.fulfill({ status: 501, contentType: 'application/json', body: JSON.stringify({ detail: 'No scripted response.' }) });
    }
    const reply = handler.replies.length > 1 ? handler.replies.shift() : handler.replies[0];
    return answer(route, reply, request);
  });
  await page.routeWebSocket(() => true, (socket) => {
    const handler = sockets.find((candidate) => candidate.matches(new URL(socket.url())));
    if (handler) return handler.connect(socket);
    unmatched.push(`WebSocket ${new URL(socket.url()).pathname}`);
    return socket.close({ code: 1011, reason: 'No scripted socket.' });
  });

  return {
    // Replies are used in order; the last one repeats. A reply is {json|body, status, headers},
    // backend.fail(), backend.hold(), or a function of the request returning one of those. A later
    // on() for the same request wins.
    on(method, target, ...replies) {
      if (!replies.length) throw new Error('backend.on needs at least one reply.');
      handlers.unshift({ matches: matcher(method, target), replies });
      return this;
    },
    socket(target, connect) {
      sockets.unshift({ matches: (url) => (target instanceof RegExp ? target.test(url.pathname) : url.pathname === target), connect });
      return this;
    },
    fail: (error = 'failed') => ({ kind: 'fail', error }),
    hold,
    calls(method = '*', target = /.*/) {
      const matches = matcher(method, target);
      return calls.filter((call) => matches(call.method, { pathname: call.path, search: call.search }));
    },
    unmatched: () => [...unmatched],
  };
}

module.exports = { createBackend };
