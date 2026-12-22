// The scripted backend of a mounted component. The page half replaces window.fetch, sendBeacon, WebSocket and
// EventSource before any page script runs, so the app's own fetch wrapper (session-csrf-fetch.js) runs on top of it.
// The Node half scripts the replies and reads the calls.
const REPORT_BINDING = '__componentBackendReport';

// ---- Page half: serialized into the page, so it uses nothing from this file's scope. ----
function installFakeBackend({ binding, rules: initialRules }) {
  const rules = [];
  const streams = new Map();
  const report = entry => window[binding](entry);
  const macrotask = () => new Promise(resolve => {
    const { port1, port2 } = new MessageChannel();
    port1.onmessage = () => { port1.close(); resolve(); };
    port2.postMessage(null);
  });
  const locate = (input) => {
    const url = new URL(input?.url ?? input, window.location.href);
    return { path: url.origin === window.location.origin ? url.pathname : url.origin + url.pathname, url };
  };
  const matchesPath = (pattern, path) => {
    const expected = pattern.split('/');
    const actual = path.split('/');
    return expected.length === actual.length
      && expected.every((part, index) => (/^:\w/.test(part) ? actual[index] !== '' : part === actual[index]));
  };
  const matchesQuery = (query, params) => Object.entries(query)
    .every(([key, value]) => JSON.stringify(params.getAll(key)) === JSON.stringify([value].flat().map(String)));
  // The newest matching rule answers; a sequence that has run out steps aside.
  const findRule = (method, path, params) => rules.findLast(rule => rule.method === method
    && matchesPath(rule.path, path) && matchesQuery(rule.query, params) && !(rule.once && !rule.replies.length));

  const readBody = async (body) => {
    if (body === undefined || body === null) return null;
    if (body instanceof FormData) {
      return Object.fromEntries([...new Set(body.keys())].map(key => [key, body.getAll(key)
        .map(value => (value instanceof Blob ? { name: value.name, size: value.size, type: value.type } : value))]));
    }
    const text = await new Response(body).text();
    try { return JSON.parse(text); } catch (_error) { return text; }
  };

  const toResponse = ({ status = 200, headers = {}, body = '' }, url) => {
    const response = new Response([204, 205, 304].includes(status) ? null : body, { status, headers });
    Object.defineProperty(response, 'url', { value: url });
    return response;
  };

  async function answer(method, input, init = {}) {
    const { path, url } = locate(input);
    const request = input instanceof Request ? input : null;
    const headers = Object.fromEntries(new Headers(init.headers || request?.headers || {}));
    const rule = findRule(method, path, url.searchParams);
    const reply = rule && (rule.once ? rule.replies.shift() : rule.replies[0]);
    const signal = init.signal || request?.signal;
    const body = await readBody(init.body ?? (request && !['GET', 'HEAD'].includes(method) ? await request.clone().text() : null));
    const query = {};
    for (const key of new Set(url.searchParams.keys())) {
      const values = url.searchParams.getAll(key);
      query[key] = values.length > 1 ? values : values[0];
    }
    report({ kind: 'call', matched: Boolean(rule), method, path, query, headers, body });
    // Not a TypeError: the app's wrapper would take that for a dropped connection and ask again.
    if (!rule) throw new Error(`No scripted reply for ${method} ${path}${url.search}`);

    const settled = new Promise((resolve, reject) => {
      const finish = final => (final.type === 'network'
        ? reject(new TypeError('Failed to fetch'))
        : resolve(toResponse(final, url.href)));
      if (signal?.aborted) reject(signal.reason);
      signal?.addEventListener('abort', () => reject(signal.reason), { once: true });
      if (reply.type === 'hold') {
        rule.held.push(finish);
        rule.arrivals += 1;
        rule.waiters.splice(0).forEach(wake => wake());
      } else if (reply.delayMs) window.setTimeout(finish, reply.delayMs, reply);
      else finish(reply);
    });
    return settled;
  }

  window.fetch = (input, init) => answer(String(init?.method || input?.method || 'GET').toUpperCase(), input, init);
  navigator.sendBeacon = (input, body) => { answer('POST', input, { body }).catch(() => {}); return true; };

  // A scripted WebSocket or EventSource: open on creation, driven by the spec.
  const openStream = (kind, target, url) => {
    const { path } = locate(url.replace(/^ws/, 'http'));
    const stream = streams.get(`${kind} ${path}`);
    report({ kind: 'call', matched: Boolean(stream), method: kind, path, query: {}, headers: {}, body: null });
    if (!stream) { macrotask().then(() => { target.readyState = target.CLOSED; target.emit(new Event('error')); }); return; }
    stream.targets.push(target);
    macrotask().then(() => { if (target.readyState === 0) { target.readyState = 1; target.emit(new Event('open')); } });
  };
  class FakeStream extends EventTarget {
    constructor() { super(); this.readyState = 0; }
    emit(event) { this[`on${event.type}`]?.(event); this.dispatchEvent(event); }
  }
  window.WebSocket = class WebSocket extends FakeStream {
    static CONNECTING = 0; static OPEN = 1; static CLOSING = 2; static CLOSED = 3;
    CONNECTING = 0; OPEN = 1; CLOSING = 2; CLOSED = 3;
    binaryType = 'blob'; bufferedAmount = 0;
    constructor(url) { super(); this.url = String(url); openStream('WEBSOCKET', this, this.url); }
    send(data) { report({ kind: 'sent', path: locate(this.url.replace(/^ws/, 'http')).path, data: typeof data === 'string' ? data : '[binary]' }); }
    close(code = 1000, reason = '') { this.readyState = 3; macrotask().then(() => this.emit(new CloseEvent('close', { code, reason, wasClean: true }))); }
  };
  window.EventSource = class EventSource extends FakeStream {
    static CONNECTING = 0; static OPEN = 1; static CLOSED = 2;
    CONNECTING = 0; OPEN = 1; CLOSED = 2;
    constructor(url) { super(); this.url = String(url); openStream('EVENTSOURCE', this, this.url); }
    close() { this.readyState = 2; }
  };

  const api = {
    add: rule => { rules.push({ ...rule, held: [], arrivals: 0, waiters: [] }); },
    addStream: key => { streams.set(key, { targets: [] }); },
    async arrived(id, count) {
      const rule = rules.find(item => item.id === id);
      while (rule.arrivals < count) await new Promise(resolve => { rule.waiters.push(resolve); });
    },
    // Answers the oldest held call, then lets the app react to it.
    async release(id, reply) {
      const rule = rules.find(item => item.id === id);
      while (!rule.held.length) await new Promise(resolve => { rule.waiters.push(resolve); });
      rule.held.shift()(reply);
      await macrotask();
    },
    async emit(key, type, data) {
      for (const target of streams.get(key).targets) {
        if (type === 'close') target.close();
        else target.emit(new MessageEvent(type, { data }));
      }
      await macrotask();
    },
  };
  Object.defineProperty(window, '__componentBackend', { value: api });
  initialRules.rules.forEach(api.add);
  initialRules.streams.forEach(api.addStream);
}

// ---- Node half ----
const json = (body, { status = 200, headers = {}, delayMs = 0 } = {}) => ({
  type: 'respond', status, delayMs, body: JSON.stringify(body), headers: { 'Content-Type': 'application/json', ...headers },
});
const text = (body, { status = 200, headers = {}, delayMs = 0 } = {}) => ({
  type: 'respond', status, delayMs, body: String(body), headers: { 'Content-Type': 'text/plain; charset=utf-8', ...headers },
});
const networkFailure = ({ delayMs = 0 } = {}) => ({ type: 'network', delayMs });
// What the server answers to a write whose session token is missing or out of date.
const csrfRejected = () => json({ detail: 'CSRF validation failed.' }, { status: 403 });

class FakeBackend {
  #page = null;
  #rules = [];
  #streams = [];
  #log = [];
  #sent = [];
  #seenUnmatched = 0;

  // Rules scripted before the page exists go in with the init script; later ones are added to the live page.
  async install(page) {
    await page.exposeBinding(REPORT_BINDING, (_source, entry) => { (entry.kind === 'sent' ? this.#sent : this.#log).push(entry); });
    await page.addInitScript(installFakeBackend, { binding: REPORT_BINDING, rules: { rules: this.#rules, streams: this.#streams } });
    this.#page = page;
  }

  #inPage(method, ...args) {
    if (!this.#page) throw new Error(`backend.${method} needs a mounted component`);
    return this.#page.evaluate(([name, values]) => window.__componentBackend[name](...values), [method, args]);
  }

  #rule(method, path, query, once, replies) {
    const rule = { id: `rule-${this.#rules.length + 1}`, method, path, query, once, replies };
    this.#rules.push(rule);
    return { rule, added: this.#page ? this.#inPage('add', rule) : Promise.resolve() };
  }

  #script(method, path, query = {}) {
    const answerWith = (once, ...replies) => this.#rule(method, path, query, once, replies).added;
    return {
      json: (body, options) => answerWith(false, json(body, options)),
      text: (body, options) => answerWith(false, text(body, options)),
      fail: (_kind = 'network', options) => answerWith(false, networkFailure(options)),
      // One reply per call, in order. A call after the last one is unscripted.
      sequence: replies => answerWith(true, ...replies),
      // Every matching call waits; the handle answers them oldest first, so specs choose the order replies land in.
      hold: () => {
        const { rule, added } = this.#rule(method, path, query, false, [{ type: 'hold' }]);
        return {
          arrived: async (count = 1) => { await added; await this.#inPage('arrived', rule.id, count); },
          resolve: async reply => { await added; await this.#inPage('release', rule.id, reply); },
          fail: async () => { await added; await this.#inPage('release', rule.id, networkFailure()); },
        };
      },
    };
  }

  get = (path, query) => this.#script('GET', path, query);
  post = (path, query) => this.#script('POST', path, query);
  put = (path, query) => this.#script('PUT', path, query);
  patch = (path, query) => this.#script('PATCH', path, query);
  delete = (path, query) => this.#script('DELETE', path, query);

  #stream(kind, path) {
    const key = `${kind} ${path}`;
    this.#streams.push(key);
    const added = this.#page ? this.#inPage('addStream', key) : Promise.resolve();
    return {
      emit: async (type, data) => { await added; await this.#inPage('emit', key, type, data); },
      message: async data => { await added; await this.#inPage('emit', key, 'message', data); },
      close: async () => { await added; await this.#inPage('emit', key, 'close'); },
      sent: async () => { await this.#flush(); return this.#sent.filter(entry => entry.path === path).map(entry => entry.data); },
    };
  }

  webSocket = path => this.#stream('WEBSOCKET', path);
  eventSource = path => this.#stream('EVENTSOURCE', path);

  // The page reports each call through a binding; one round trip delivers every report made before it.
  async #flush() { if (this.#page && !this.#page.isClosed()) await this.#page.evaluate(() => null); }

  async calls(method, path) {
    await this.#flush();
    return this.#log.filter(call => (!method || call.method === method) && (!path || call.path === path))
      .map(({ method: verb, path: target, query, headers, body }) => ({ method: verb, path: target, query, headers, body }));
  }

  // Calls no rule answered since the last time this was asked.
  async takeUnmatched() {
    await this.#flush();
    const unmatched = this.#log.filter(call => !call.matched);
    const fresh = unmatched.slice(this.#seenUnmatched);
    this.#seenUnmatched = unmatched.length;
    return fresh.map(call => `${call.method} ${call.path}${Object.keys(call.query).length ? ` ${JSON.stringify(call.query)}` : ''}`);
  }
}

module.exports = { FakeBackend, csrfRejected, json, networkFailure, text };
