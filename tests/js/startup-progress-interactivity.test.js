const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function loadStartupProgress({ appCopyMarker = null } = {}) {
  const frames = new Map();
  let nextFrameId = 0;
  const fill = { style: {} };
  const percentLabel = { textContent: '' };
  const bar = { hidden: false, setAttribute() {} };
  const meter = { hidden: false };
  const error = { hidden: true };
  const retry = { addEventListener() {}, focus() {} };
  const content = { inert: false };
  const root = {
    dataset: { startupProgress: '25' },
    hidden: true,
    querySelector(selector) {
      return {
        '.progress-fill': fill,
        '[role="progressbar"]': bar,
        '[data-startup-meter]': meter,
        '[data-startup-percent]': percentLabel,
        '[data-startup-error]': error,
        '[data-startup-retry]': retry,
      }[selector];
    },
  };
  const window = {
    addEventListener() {},
    cancelAnimationFrame(id) { frames.delete(id); },
    location: { reload() {} },
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame(callback) {
      const id = ++nextFrameId;
      frames.set(id, callback);
      return id;
    },
  };
  const document = {
    addEventListener() {},
    body: { children: [root, content] },
    querySelector: selector => (selector.startsWith('meta[name="album-haven-app-copy"]')
      ? (appCopyMarker === null ? null : { getAttribute: name => (name === 'content' ? appCopyMarker : null) })
      : root),
  };
  const sourcePath = path.resolve(__dirname, '../../music_app/static/js/startup-progress.js');
  vm.runInNewContext(fs.readFileSync(sourcePath, 'utf8'), { document, window });
  const runNextFrame = (timestamp) => {
    const next = frames.entries().next().value;
    assert.ok(next, 'expected a queued animation frame');
    frames.delete(next[0]);
    next[1](timestamp);
  };
  return {
    content,
    controller: window.AlbumHavenStartupProgress,
    fill,
    percentLabel,
    root,
    runNextFrame,
    startupMarks: window.__ALBUM_HAVEN_STARTUP_MARKS__,
  };
}

test('startup progress records the first visible feedback boundary', () => {
  const ui = loadStartupProgress();

  assert.equal(ui.startupMarks.length, 1);
  assert.equal(ui.startupMarks[0].name, 'startup_ui_feedback_visible');
  assert.equal(typeof ui.startupMarks[0].atMs, 'number');
});

test('startup completion releases the usable app at once and holds the full bar on top', () => {
  const ui = loadStartupProgress();
  ui.runNextFrame(0);
  assert.equal(ui.root.hidden, false);
  assert.equal(ui.content.inert, true);
  assert.equal(ui.root.dataset.startupFinishing, undefined);

  ui.controller.finish();
  // The app is ready: input reaches it while the bar finishes its ease on top.
  assert.equal(ui.content.inert, false);
  assert.equal(ui.root.dataset.startupFinishing, '');
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(16);
  ui.runNextFrame(716);
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(732);
  ui.runNextFrame(748);
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(916);
  ui.runNextFrame(932);
  ui.runNextFrame(948);

  assert.equal(ui.root.hidden, true);
  assert.equal(ui.content.inert, false);
});

test('a page answered from the device copy hides the bar at once when the app is ready', () => {
  const ui = loadStartupProgress({ appCopyMarker: 'cache' });
  ui.runNextFrame(0);
  assert.equal(ui.root.hidden, false);
  assert.equal(ui.content.inert, true);

  ui.controller.finish();

  assert.equal(ui.content.inert, false);
  assert.equal(ui.percentLabel.textContent, '100%');
  ui.runNextFrame(16);
  ui.runNextFrame(32);
  assert.equal(ui.root.hidden, true);
});

test('a page the server answered, also one marked for the copy, keeps the closing ease', () => {
  const ui = loadStartupProgress({ appCopyMarker: 'network' });
  ui.runNextFrame(0);
  ui.controller.finish();
  ui.runNextFrame(16);
  ui.runNextFrame(32);

  assert.equal(ui.root.hidden, false);
  assert.notEqual(ui.percentLabel.textContent, '100%');
});

test('a finishing startup overlay never takes pointer events', () => {
  const css = fs.readFileSync(path.resolve(__dirname, '../../music_app/static/css/startup-progress.css'), 'utf8');
  assert.match(css, /\.startup-progress\[data-startup-finishing\][^{]*\{[^}]*pointer-events:\s*none/);
});

test('a reset startup overlay blocks input again until the next finish', () => {
  const ui = loadStartupProgress();
  ui.runNextFrame(0);
  ui.controller.finish();
  ui.controller.reset();
  assert.equal(ui.root.dataset.startupFinishing, undefined);
  ui.controller.show(50);
  assert.equal(ui.content.inert, true);
});

test('startup completion animates the visible bar to 100 before hiding', () => {
  const ui = loadStartupProgress();
  ui.runNextFrame(100);
  ui.controller.show(75);
  ui.runNextFrame(200);
  ui.runNextFrame(550);
  const widthBeforeFinish = Number.parseFloat(ui.fill.style.width);

  ui.controller.finish();

  assert.equal(ui.root.hidden, false);
  assert.equal(ui.percentLabel.textContent, `${Math.round(widthBeforeFinish)}%`);
  assert.equal(Number.parseFloat(ui.fill.style.width), widthBeforeFinish);
  ui.runNextFrame(600);
  ui.runNextFrame(1300);
  assert.equal(ui.root.hidden, false);
  assert.equal(ui.percentLabel.textContent, '100%');
  assert.equal(ui.fill.style.width, '100.000%');
  ui.runNextFrame(1316);
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(1332);
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(1500);
  ui.runNextFrame(1516);
  ui.runNextFrame(1532);
  assert.equal(ui.root.hidden, true);
});

test('startup progress keeps moving between real bootstrap milestones', () => {
  const ui = loadStartupProgress();
  ui.runNextFrame(0);
  ui.controller.show(70);
  ui.runNextFrame(100);
  ui.runNextFrame(600);
  const firstWidth = Number.parseFloat(ui.fill.style.width);
  ui.runNextFrame(950);
  ui.runNextFrame(1100);
  ui.runNextFrame(1450);

  assert.ok(Number.parseFloat(ui.fill.style.width) > firstWidth);
  assert.ok(Number.parseFloat(ui.fill.style.width) < 100);
});

test('bounded interaction: startup progress animation frames stay constant beside 200 page regions', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('./helpers/bounded-interaction-counter.js');
  const { createCountedDom } = require('./helpers/counted-dom.js');
  const run = async (regions) => {
    const counter = createInteractionCounter();
    const { CountedElement } = createCountedDom(counter);
    const frames = [];
    const fill = new CountedElement('DIV');
    const percentLabel = new CountedElement('SPAN');
    const bar = new CountedElement('DIV');
    const elements = { '.progress-fill': fill, '[role="progressbar"]': bar, '[data-startup-percent]': percentLabel,
      '[data-startup-error]': new CountedElement('DIV'), '[data-startup-retry]': new CountedElement('BUTTON') };
    const root = new CountedElement('DIV', { dataset: { startupProgress: '50' } });
    root.querySelector = selector => { counter.count('domQueries'); return elements[selector]; };
    const window = {
      addEventListener() {},
      cancelAnimationFrame() {},
      location: { reload() {} },
      matchMedia: () => ({ matches: false }),
      requestAnimationFrame(callback) { counter.count('animationFrames'); frames.push(callback); return frames.length; },
    };
    const document = {
      addEventListener() {},
      body: { children: countedCollection([root, ...Array.from({ length: regions }, () => ({ inert: false }))], counter) },
      querySelector: () => root,
    };
    vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../music_app/static/js/startup-progress.js'), 'utf8'), { document, window });
    frames.shift()(0);
    const work = await counter.measure(() => {
      for (let frame = 1; frame <= 10; frame += 1) frames.shift()(frame * 16);
    });
    assert.equal(root.hidden, false);
    assert.ok(Number(bar.getAttribute('aria-valuenow')) > 25, 'the bar advances toward 50%');
    return work;
  };
  await measureScalePair({
    id: 'js:startup-progress.js#animate',
    small: 2,
    large: 200,
    run,
    budgets: { itemsVisited: 0, domQueries: 10, domMutations: 20, animationFrames: 10 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('a load shows only the bar even when the page arrives with a failure message showing', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const vm = require('node:vm');
  const source = fs.readFileSync(path.join(__dirname, '..', '..', 'music_app', 'static', 'js', 'startup-progress.js'), 'utf8');
  const element = (extra = {}) => ({ hidden: false, style: {}, dataset: {}, setAttribute() {}, focus() {}, addEventListener() {}, ...extra });
  const error = element({ hidden: false });
  const meter = element({ hidden: true });
  const fill = element();
  const root = element({ hidden: false, dataset: { startupProgress: '50' } });
  root.querySelector = (selector) => ({
    '[role="progressbar"]': element(), '[data-startup-meter]': meter, '[data-startup-percent]': element(),
    '[data-startup-error]': error, '[data-startup-retry]': element(), '.progress-fill': fill,
  })[selector];
  const document = { querySelector: (s) => (s === '[data-startup-progress]' ? root : null), body: { children: [] }, addEventListener() {} };
  const window = { requestAnimationFrame: () => 1, cancelAnimationFrame() {}, matchMedia: () => ({ matches: false }), addEventListener() {}, performance: { now: () => 0 } };
  vm.runInNewContext(source, { window, document, Number, Math, Map, Array });
  assert.equal(error.hidden, true, 'no failure message beside the running bar');
  assert.equal(meter.hidden, false, 'the bar shows');
});

// Owner 2026-12-06: "no reload or unable to read library messages when progress bar is normally loading".
// The message and Reload show only when the device is offline or the server is confirmed unreachable.
function loadStartupWithNetwork({ online = true, health }) {
  const source = fs.readFileSync(path.resolve(__dirname, '../../music_app/static/js/startup-progress.js'), 'utf8');
  let clock = 0;
  let nextTimer = 0;
  const timers = new Map();
  const element = (extra = {}) => ({ hidden: false, style: {}, dataset: {}, textContent: '', setAttribute() {}, focus() {}, addEventListener() {}, ...extra });
  const error = element({ hidden: true });
  const meter = element();
  const title = element();
  const message = element();
  const label = element();
  const heading = element();
  const reload = element({ focused: 0, focus() { reload.focused += 1; }, addEventListener(_name, listener) { reload.press = listener; } });
  const root = element({ hidden: true, dataset: { startupProgress: '50' } });
  root.querySelector = selector => ({
    '[role="progressbar"]': element(), '[data-startup-meter]': meter, '[data-startup-percent]': element(),
    '[data-startup-error]': error, '[data-startup-error-message]': message, '[data-startup-retry]': reload,
    '[data-startup-error-title]': title, '[data-startup-retry-label]': label, '[data-startup-heading]': heading,
    '.progress-fill': element(),
  })[selector];
  const healthRequests = [];
  const listeners = {};
  const navigator = { onLine: online };
  const reloads = [];
  const window = {
    navigator,
    location: { reload() { reloads.push(clock); } },
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
    matchMedia: () => ({ matches: false }),
    addEventListener(name, listener) { listeners[name] = listener; },
    setTimeout(task, ms) { const id = ++nextTimer; timers.set(id, { at: clock + ms, task }); return id; },
    clearTimeout(id) { timers.delete(id); },
    fetch(url, init) {
      healthRequests.push(url);
      return new Promise((resolve, reject) => {
        init?.signal?.addEventListener?.('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })));
        health({ resolve, reject, at: clock });
      });
    },
  };
  const document = { querySelector: s => (s === '[data-startup-progress]' ? root : null), body: { children: [root] }, addEventListener() {} };
  vm.runInNewContext(source, { window, document, Date: { now: () => clock }, AbortController });
  const flush = () => new Promise(resolve => setImmediate(resolve));
  // Moves the clock forward, running every timer due on the way and the promise work each one starts.
  const advance = async (ms) => {
    const end = clock + ms;
    for (;;) {
      await flush();
      const due = [...timers.entries()].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      timers.delete(due[0]);
      clock = due[1].at;
      due[1].task();
    }
    clock = end;
    await flush();
  };
  return { controller: window.AlbumHavenStartupProgress, error, meter, title, message, label, heading, press: () => reload.press(), focused: () => reload.focused, healthRequests, listeners, navigator, reloads, advance };
}

// Owner 2026-12-22: the app itself can't load: "Can't connect to the server" with Retry, no counts.
function assertCannotConnect(ui, detail = /^Album Haven opens on its own as soon as it can\.$/) {
  assert.equal(ui.error.hidden, false);
  assert.equal(ui.meter.hidden, true, 'never beside the bar');
  assert.equal(ui.heading.hidden, true, 'one heading at a time');
  assert.equal(ui.title.textContent, "Can't connect to the server");
  assert.match(ui.message.textContent, detail);
  assert.doesNotMatch(ui.message.textContent, /\d/, 'no counts');
  assert.equal(ui.label.textContent, 'Retry');
}

test('a slow load whose server keeps answering shows only the bar and asks the failed step again', async () => {
  // The server answers every health check, but only seconds later (busy machine).
  const unanswered = [];
  const ui = loadStartupWithNetwork({ health: ({ resolve }) => unanswered.push(resolve) });
  const answerPending = () => { while (unanswered.length) unanswered.shift()({ status: 200, headers: { get: () => 'application/json' } }); };
  ui.controller.show(60);
  let retries = 0;
  const outcome = ui.controller.fail({ retry: () => { retries += 1; } });
  await ui.advance(4000);
  answerPending();
  await outcome;
  assert.equal(ui.error.hidden, true, 'no failure message while the server answers');
  assert.equal(ui.meter.hidden, false, 'the bar keeps showing');
  await ui.advance(2000);
  assert.equal(retries, 1, 'the failed step is asked again');
  // No progress for a long while on a slow but answering server is still loading.
  for (let i = 0; i < 6; i += 1) {
    await ui.advance(10000);
    answerPending();
  }
  assert.equal(ui.error.hidden, true);
  assert.equal(ui.meter.hidden, false);
  assert.deepEqual(ui.reloads, []);
});

test('a server confirmed unreachable says it cannot connect, and loading resumes when it answers', async () => {
  let up = false;
  const ui = loadStartupWithNetwork({
    health: ({ resolve, reject }) => (up ? resolve({ status: 200, headers: { get: () => 'application/json' } }) : reject(new TypeError('Failed to fetch'))),
  });
  ui.controller.show(60);
  let retries = 0;
  void ui.controller.fail({ retry: () => { retries += 1; } });
  await ui.advance(0);
  assert.equal(ui.error.hidden, true, 'not before a second check confirms the first');
  await ui.advance(1000);
  assert.equal(ui.error.hidden, false);
  assert.equal(ui.meter.hidden, true);
  assertCannotConnect(ui);
  assert.ok(ui.healthRequests.length >= 2, 'a second check confirms the first');
  up = true;
  await ui.advance(10000);
  assert.equal(ui.error.hidden, true, 'the message goes once the server answers');
  assert.equal(ui.meter.hidden, false);
  assert.equal(retries, 1, 'the failed step is asked again');
});

test('a gateway failure with no confirmed outage is retried, not shown', async () => {
  const ui = loadStartupWithNetwork({ health: ({ resolve }) => resolve({ status: 200, headers: { get: () => 'application/json' } }) });
  ui.controller.show(60);
  let retries = 0;
  await ui.controller.fail({ retry: () => { retries += 1; } });
  await ui.advance(2000);
  assert.equal(ui.error.hidden, true);
  assert.equal(retries, 1);
});

test('a request that confirmed the server unreachable says it cannot connect at once', async () => {
  const ui = loadStartupWithNetwork({ health: () => {} });
  ui.controller.show(60);
  await ui.controller.fail({ serverUnreachable: true, retry() {} });
  assertCannotConnect(ui);
});

test('an offline device shows the offline message, and loading resumes when it reconnects', async () => {
  let up = false;
  const ui = loadStartupWithNetwork({ online: false, health: ({ resolve }) => { if (up) answering({ resolve }); } });
  ui.controller.show(60);
  let retries = 0;
  await ui.controller.fail({ retry: () => { retries += 1; } });
  assert.equal(ui.error.hidden, false);
  assert.equal(ui.meter.hidden, true);
  assertCannotConnect(ui, /^You're offline\. Album Haven opens on its own/);
  assert.equal(ui.healthRequests.length, 0, 'no request while offline');
  ui.navigator.onLine = true;
  ui.listeners.online();
  await ui.advance(5000);
  assert.equal(retries, 0, 'the network is back, the server still silent');
  up = true;
  ui.listeners.online();
  await ui.advance(0);
  assert.equal(ui.error.hidden, true);
  assert.equal(retries, 1);
  assert.deepEqual(ui.reloads, []);
});

test('back online with no step to ask again, the page is loaded again only once the server answers', async () => {
  let up = false;
  const ui = loadStartupWithNetwork({ online: false, health: ({ resolve }) => { if (up) answering({ resolve }); } });
  ui.controller.show(60);
  await ui.controller.fail();
  ui.press();
  ui.navigator.onLine = true;
  ui.listeners.online();
  await ui.advance(12000);
  assert.deepEqual(ui.reloads, [], 'never while the server is silent');
  up = true;
  await ui.advance(20000);
  assert.equal(ui.reloads.length, 1);
});

test('a hung load with no answer for 10 s, confirmed by a second check, says it cannot connect', async () => {
  const ui = loadStartupWithNetwork({ health: () => {} });
  ui.controller.show(60);
  await ui.advance(10000);
  assert.equal(ui.error.hidden, true, 'no progress alone is not a failure');
  await ui.advance(10000 + 750 + 2000);
  assertCannotConnect(ui);
});

// Owner 2026-12-09: "Why is message unable to load library and reload button is still there on the load?"
// An error reported while the runtime bundle runs need not stop the app; the broken state shows only when
// the load then stalls on an answering server, never beside a running or finished bar.
const answering = ({ resolve }) => resolve({ status: 200, headers: { get: () => 'application/json' } });

test('a runtime error report followed by progress keeps only the bar and finishes', async () => {
  const ui = loadStartupWithNetwork({ health: answering });
  ui.controller.show(50);
  await ui.controller.fail({ broken: true });
  assert.equal(ui.error.hidden, true, 'a report alone shows nothing');
  assert.equal(ui.meter.hidden, false);
  await ui.advance(5000);
  ui.controller.show(70);
  await ui.advance(30000);
  assert.equal(ui.error.hidden, true, 'the load went on, so it was not broken');
  ui.controller.finish();
  await ui.advance(60000);
  assert.equal(ui.error.hidden, true);
  assert.equal(ui.meter.hidden, false);
  assert.deepEqual(ui.reloads, []);
});

test('a runtime error report after the app finished never shows the broken state', async () => {
  const ui = loadStartupWithNetwork({ health: answering });
  ui.controller.show(50);
  ui.controller.finish();
  await ui.controller.fail({ broken: true });
  await ui.advance(60000);
  assert.equal(ui.error.hidden, true);
  assert.equal(ui.meter.hidden, false);
});

test('a runtime error report on a stalled load shows broken with Reload only after two answered checks', async () => {
  const ui = loadStartupWithNetwork({ health: answering });
  ui.controller.show(50);
  await ui.controller.fail({ broken: true });
  await ui.advance(10000);
  assert.equal(ui.error.hidden, true, 'one stalled window is not enough');
  await ui.advance(11000);
  assert.equal(ui.error.hidden, false);
  assert.equal(ui.meter.hidden, true, 'never beside the bar');
  assert.equal(ui.label.textContent, 'Reload', 'a broken load offers Reload');
  assert.match(ui.message.textContent, /^Unable to load the library\./);
  ui.controller.show(70);
  assert.equal(ui.error.hidden, true, 'progress after all clears it');
  assert.equal(ui.meter.hidden, false);
});

test('a server down during the load says it cannot connect with Retry, never Reload, then loads when it answers', async () => {
  let up = false;
  const ui = loadStartupWithNetwork({
    health: ({ resolve, reject }) => (up ? answering({ resolve }) : reject(new TypeError('Failed to fetch'))),
  });
  ui.controller.show(50);
  let retries = 0;
  void ui.controller.fail({ retry: () => { retries += 1; } });
  await ui.advance(1000);
  assert.equal(ui.error.hidden, false);
  assertCannotConnect(ui);
  up = true;
  await ui.advance(10000);
  assert.equal(ui.error.hidden, true);
  assert.equal(retries, 1);
});

test('Retry on an unreachable server shows the bar, checks at once, and never loads the page again', async () => {
  let up = false;
  const ui = loadStartupWithNetwork({
    health: ({ resolve, reject }) => (up ? answering({ resolve }) : reject(new TypeError('Failed to fetch'))),
  });
  ui.controller.show(50);
  let retries = 0;
  void ui.controller.fail({ retry: () => { retries += 1; } });
  await ui.advance(1000);
  assertCannotConnect(ui);
  assert.equal(ui.focused(), 0, 'a message that comes by itself takes no focus');

  const before = ui.healthRequests.length;
  ui.press();
  assert.equal(ui.error.hidden, true, 'the press shows: the bar takes the message\'s place');
  assert.equal(ui.heading.hidden, false);
  assert.equal(ui.meter.hidden, false);
  assert.equal(ui.healthRequests.length, before + 1, 'asked at once');
  await ui.advance(1000);
  assertCannotConnect(ui);
  assert.equal(retries, 0, 'the failed step waits for the server');
  assert.equal(ui.focused(), 1, 'the pressed button has the focus again');

  up = true;
  ui.press();
  await ui.advance(0);
  assert.equal(ui.error.hidden, true);
  assert.equal(retries, 1, 'the failed step goes on at once');
  assert.deepEqual(ui.reloads, []);
});

test('Retry while a silent check hangs asks anew instead of waiting for it', async () => {
  let up = false;
  const ui = loadStartupWithNetwork({ health: ({ resolve }) => { if (up) answering({ resolve }); } });
  ui.controller.show(50);
  let retries = 0;
  await ui.controller.fail({ serverUnreachable: true, retry: () => { retries += 1; } });
  // The screen's own check goes out after 10 s and hangs.
  await ui.advance(10500);
  assertCannotConnect(ui);
  up = true;
  ui.press();
  await ui.advance(0);
  assert.equal(retries, 1, 'the answer to the new check resumes the load');
  assert.equal(ui.error.hidden, true);
  assert.deepEqual(ui.reloads, []);
});

test('Retry on an offline device shows the bar for a moment and sends nothing', async () => {
  const ui = loadStartupWithNetwork({ online: false, health: () => assert.fail('no request while offline') });
  ui.controller.show(60);
  await ui.controller.fail({ retry() {} });
  ui.press();
  assert.equal(ui.error.hidden, true);
  await ui.advance(750);
  assertCannotConnect(ui, /^You're offline\. /);
});

test('Reload on a broken load loads the page again', async () => {
  const ui = loadStartupWithNetwork({ health: answering });
  ui.controller.show(50);
  await ui.controller.fail({ broken: true });
  await ui.advance(21000);
  assert.equal(ui.label.textContent, 'Reload');
  ui.press();
  assert.equal(ui.reloads.length, 1);
});

test('only the app script failing to arrive is a startup failure; other page errors leave the bar', () => {
  const source = fs.readFileSync(path.resolve(__dirname, '../../music_app/static/js/startup-progress.js'), 'utf8');
  assert.doesNotMatch(source, /window\.addEventListener\('error'/);
});
