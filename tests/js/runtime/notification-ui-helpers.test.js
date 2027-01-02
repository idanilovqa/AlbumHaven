const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'notification-ui-helpers.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
const alertSource = fs.readFileSync(path.join(path.dirname(helperPath), 'alert-components.js'), 'utf8');
const ButtonComponent = require('../../../music_app/static/js/button-component.js');
const warningHelperPath = path.join(path.dirname(helperPath), 'library-warning-ui.js');
const warningHelperSource = fs.readFileSync(warningHelperPath, 'utf8');
const baseLayoutPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'css',
  'runtime',
  'base-layout.css',
);
const runtimeCssDirectory = path.dirname(baseLayoutPath);
const baseLayoutSource = fs.readFileSync(baseLayoutPath, 'utf8');
const indexTemplateSource = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app', 'templates', 'index.html'),
  'utf8',
);
const coverLookupModalSource = fs.readFileSync(
  path.join(runtimeCssDirectory, 'cover-lookup-modal.css'),
  'utf8',
);
const coverLookupActionsSource = fs.readFileSync(
  path.join(__dirname, '..', '..', 'e2e', 'actions', 'coverLookupActions.js'),
  'utf8',
);
const coverLookupPomSource = fs.readFileSync(
  path.join(__dirname, '..', '..', 'e2e', 'poms', 'coverLookup.js'),
  'utf8',
);
const coverLookupSpecSource = fs.readFileSync(
  path.join(__dirname, '..', '..', 'e2e', 'specs', 'coverLookup.spec.js'),
  'utf8',
);

function createContext(storage = new Map()) {
  const toasts = [];
  const scheduledTimeouts = [];
  const requests = [];
  const scanNotice = { hidden: true, innerHTML: '' };
  const loader = { scanPageVisible: false, classList: { contains: () => loader.scanPageVisible } };
  const layer = {
    appendChild(toast) {
      toasts.push(toast);
      toast.parentElement = layer;
    },
  };
  const context = {
    state: { ui: { dismissedLibraryWarningToken: '' }, status: {} },
    fetch: async (url, options) => {
      requests.push({ url, ...options });
      return { ok: true, status: 200, json: async () => ({ dismissed_token: JSON.parse(options.body).token }) };
    },
    buildOnPageAlertHtml: config => JSON.stringify(config),
    window: { localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) }, ButtonComponent: { renderButton: config => `<button>${config.label}</button>` } },
    document: {
      createElement() {
        const toast = {
          dataset: {},
          className: '',
          classList: {
            add() {},
            remove() {},
          },
          innerHTML: '',
          addEventListener(type, callback) { this[type] = callback; },
          parentElement: null,
          remove() {
            const index = toasts.indexOf(toast);
            if (index >= 0) toasts.splice(index, 1);
            toast.parentElement = null;
          },
        };
        return toast;
      },
      getElementById(id) {
        return id === 'toast-layer' ? layer : id === 'library-scan-warning' ? scanNotice
          : id === 'library-loader' ? loader : null;
      },
    },
    scheduleBrowserAnimationFrame() {},
    scheduleBrowserTimeout(callback, duration) {
      scheduledTimeouts.push({ callback, duration });
      return scheduledTimeouts.length;
    },
  };
  context.ButtonComponent = context.window.ButtonComponent;
  vm.createContext(context);
  vm.runInContext(alertSource, context, { filename: 'alert-components.js' });
  vm.runInContext(warningHelperSource, context, { filename: warningHelperPath });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { context, scheduledTimeouts, toasts, requests, scanNotice, loader };
}

const firstWarningToken = 'a'.repeat(64);
const nextWarningToken = 'b'.repeat(64);
function watcherWarning(token = firstWarningToken, dismissed = false) {
  return { watcher_health: { state: 'warning', warning_token: token, dismissed,
    problems: [{ state: 'root_unavailable', allowed_actions: { 'library.refresh': true } }] } };
}
function warningButton(toast) {
  const token = toast.dataset.warningToken;
  const button = { disabled: false,
    getAttribute: name => name === 'data-warning-token' ? token : null };
  return button;
}

test('floating notification placement preserves a clear preferred corner', () => {
  const { context } = createContext();
  const result = context.findClearNotificationPosition({ width: 200, height: 100 }, { left: 784, top: 688 },
    { left: 0, top: 0, right: 1000, bottom: 800 }, [{ left: 20, top: 20, right: 120, bottom: 60 }]);
  assert.equal(result.left, 784);
  assert.equal(result.top, 688);
});

test('floating notification placement shifts the whole alert clear of Save and another notification', () => {
  const { context } = createContext();
  const obstacles = [
    { left: 800, top: 680, right: 960, bottom: 750 },
    { left: 784, top: 572, right: 984, bottom: 672 },
  ];
  const result = context.findClearNotificationPosition({ width: 200, height: 100 }, { left: 784, top: 688 },
    { left: 0, top: 0, right: 1000, bottom: 800 }, obstacles);
  assert.ok(result);
  for (const rect of obstacles) assert.ok(result.left + 200 <= rect.left - 8 || result.left >= rect.right + 8
    || result.top + 100 <= rect.top - 8 || result.top >= rect.bottom + 8);
});

test('floating notification placement respects a panned narrow visual viewport', () => {
  const { context } = createContext();
  const result = context.findClearNotificationPosition({ width: 240, height: 110 }, { left: 1000, top: 1000 },
    { left: 50, top: 100, right: 350, bottom: 500 }, []);
  assert.equal(result.left, 102);
  assert.equal(result.top, 382);
});

test('floating notifications defer when the viewport has no unobstructed rectangle', () => {
  const { context } = createContext();
  const viewport = { left: 0, top: 0, right: 300, bottom: 200 };
  assert.equal(context.findClearNotificationPosition({ width: 240, height: 100 }, { left: 44, top: 88 }, viewport, [viewport]), null);
  assert.equal(context.findClearNotificationPosition({ width: 301, height: 100 }, { left: 0, top: 0 }, viewport, []), null);
});

test('notification placement protects foreground Edit Tags controls when Album Details is later in DOM order', () => {
  const { context } = createContext();
  // Each open modal's controls are watched; a control counts until an observer reports it off screen.
  context.IntersectionObserver = class { observe() {} unobserve() {} disconnect() {} };
  context.MutationObserver = class { observe() {} disconnect() {} };
  const apply = { closest: () => null, matches: () => false };
  const close = { closest: () => null, matches: () => false };
  const hidden = { hidden: true };
  const inert = { closest: () => ({ inert: true }) };
  const disabled = { matches: () => true };
  const modal = controls => ({
    getAttribute: name => name === 'role' ? 'dialog' : null,
    querySelectorAll: () => controls,
  });
  context.document.querySelectorAll = () => [
    modal([apply, hidden, inert, disabled]), modal([close]),
    { ...modal([{ hiddenModalControl: true }]), hidden: true },
  ];
  const nodes = context.getNotificationCollisionNodes();
  assert.deepEqual(Array.from(nodes), [apply, close]);
  const rectangles = new Map([
    [apply, { left: 800, top: 680, right: 960, bottom: 750 }],
    [close, { left: 900, top: 20, right: 960, bottom: 60 }],
  ]);
  const position = context.findClearNotificationPosition(
    { width: 200, height: 100 }, { left: 784, top: 688 },
    { left: 0, top: 0, right: 1000, bottom: 800 }, nodes.map(node => rectangles.get(node)),
  );
  assert.ok(position);
  for (const rect of rectangles.values()) {
    assert.ok(position.left + 200 <= rect.left - 8 || position.left >= rect.right + 8
      || position.top + 100 <= rect.top - 8 || position.top >= rect.bottom + 8);
  }
});

test('notification lanes inspect and observe only the header, player, and visible modals', () => {
  const { context } = createContext();
  const callbacks = [], styles = new Map(), attributes = new Map(), listeners = new Set(), observed = [];
  let mutations, resizes, disconnected = 0, shown = 0;
  const listen = (_name, callback) => listeners.add(callback);
  const unlisten = (_name, callback) => listeners.delete(callback);
  const surface = (rect, options = {}) => ({
    ...options,
    hidden: options.hidden ?? false,
    getAttribute: name => name === 'aria-modal' ? options.ariaModal ?? null
      : name === 'role' ? options.role ?? null : null,
    getBoundingClientRect: () => rect,
    closest: options.closest || (() => null),
  });
  const header = surface({ left: 0, top: 0, right: 300, bottom: 20, width: 300, height: 20 });
  const player = surface({ left: 0, top: 180, right: 300, bottom: 200, width: 300, height: 20 });
  const body = {};
  const directBodyDialog = surface({ left: 20, top: 20, right: 280, bottom: 180, width: 260, height: 160 },
    { ariaModal: 'true', parentElement: body, querySelectorAll: () => [] });
  const modalRoot = { hidden: false };
  const modalAction = {
    hidden: false,
    matches: () => false,
    closest: selector => selector.includes('[hidden]') && modalRoot.hidden ? modalRoot : null,
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 300, bottom: 200, width: 300, height: 200 }),
  };
  const modal = surface({ left: 0, top: 0, right: 300, bottom: 200, width: 300, height: 200 },
    { ariaModal: 'true', parentElement: modalRoot,
      closest: selector => selector.includes('[hidden]') && modalRoot.hidden ? modalRoot : null,
      querySelectorAll: selector => {
        assert.match(selector, /button/u);
        assert.doesNotMatch(selector, /\.artist-link/u);
        return [modalAction];
      } });
  const node = {
    isConnected: true, hidden: false, offsetHeight: 100,
    offsetWidth: 240,
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 240, bottom: 100, width: 240, height: 100 }),
    contains: candidate => candidate === node,
    classList: { add() {}, remove() {} },
    setAttribute: (key, value = '') => attributes.set(key, value), removeAttribute: key => attributes.delete(key),
    style: { getPropertyValue: key => styles.get(key), setProperty: (key, value) => styles.set(key, value) },
  };
  Object.assign(context.window, { innerWidth: 300, innerHeight: 200, addEventListener: listen, removeEventListener: unlisten });
  Object.assign(context.document, {
    body, documentElement: {}, addEventListener: listen, removeEventListener: unlisten,
    querySelectorAll: selector => {
      assert.match(selector, /\.app-bar/u);
      assert.match(selector, /\.global-player/u);
      assert.match(selector, /\[aria-modal="true"\]/u);
      assert.doesNotMatch(selector, /button|a\[href\]|input|tabindex/u);
      return [header, player, directBodyDialog, modal];
    },
    elementsFromPoint: () => { throw new Error('notification placement must not hit-test the page'); },
  });
  Object.assign(context, {
    requestAnimationFrame: callback => { callbacks.push(callback); return callbacks.length; }, cancelAnimationFrame() {},
    getComputedStyle: () => ({ getPropertyValue: () => '0px' }),
    // The first mutation observer watches the lanes; the active modal's control watch adds its own.
    MutationObserver: class { constructor(callback) { mutations ??= callback; } observe(target) { observed.push(target); } disconnect() { disconnected++; } },
    ResizeObserver: class { constructor(callback) { resizes = callback; } observe(target) { observed.push(target); } unobserve() {} disconnect() { disconnected++; } },
    IntersectionObserver: class { observe() {} unobserve() {} disconnect() {} },
  });
  context.registerFloatingNotification(node, { lane: 'bottom-right', onPlaced: () => shown++ });
  callbacks.shift()();
  assert.equal(shown, 0, 'a deferred notification must not start its lifetime');
  assert.equal(attributes.has('data-notification-deferred'), true);
  assert.equal(attributes.get('data-notification-lane'), 'bottom-right');
  assert.equal(observed.includes(context.document.body), false, 'the page body must not be observed');
  assert.ok(observed.includes(header));
  assert.ok(observed.includes(player));
  assert.ok(observed.includes(modal));
  assert.ok(observed.includes(modalRoot));
  modalRoot.hidden = true;
  mutations([{ target: modalRoot }]);
  callbacks.shift()();
  assert.equal(shown, 1, 'closing the active modal exposes its fixed lane');
  assert.equal(attributes.has('data-notification-deferred'), false);
  resizes();
  callbacks.shift()();
  assert.equal(shown, 1, 'layout changes must not restart its lifetime');
  assert.match(baseLayoutSource, /#toast-layer > \.toast\.floating-notification-positioned\s*\{[^}]*min-width:\s*0/u);
  context.unregisterFloatingNotification(node);
  assert.equal(attributes.has('data-notification-lane'), false);
  assert.equal(disconnected, 4, 'both lane observers and the control watch of each active modal disconnect');
  assert.equal(listeners.size, 0);
});

test('watcher warning uses one shared global alert, survives partial status, and clears on recovery', async () => {
  const { context, toasts } = createContext();
  const configurations = [];
  context.buildOnPageAlertHtml = config => { configurations.push(config); return '<section role="alert">Warning</section>'; };
  const warning = watcherWarning();
  warning.watcher_health.problems[0].root_key = 'private-root';
  warning.watcher_health.problems[0].message = 'private-path';
  context.syncLibraryWatcherWarning(warning);
  const mounted = toasts[0];
  context.syncLibraryWatcherWarning(warning);
  context.syncLibraryWatcherWarning({ scan_in_progress: true });
  assert.equal(toasts.length, 1);
  assert.equal(toasts[0], mounted);
  assert.equal(mounted.className, 'system-warning-notification');
  assert.equal(configurations.length, 1);
  assert.equal(configurations[0].severity, 'warning');
  assert.match(configurations[0].actionsHtml, /Dismiss/);
  assert.match(configurations[0].actionsHtml, /Go to Library page/);
  assert.doesNotMatch(JSON.stringify(configurations), /private-root|private-path/);
  context.syncLibraryWatcherWarning({ watcher_health: { state: 'healthy', problems: [] } });
  assert.equal(toasts.length, 0);
  context.syncLibraryWatcherWarning(warning);
  assert.equal(toasts.length, 1);
  assert.equal(await context.dismissLibraryWatcherWarning(warningButton(toasts[0])), true);
  assert.equal(toasts.length, 0);
  context.syncLibraryWatcherWarning(warning);
  assert.equal(toasts.length, 0, 'polling must not reopen a dismissed warning');
});

test('dismissal persists the displayed token and leaves recovery notice only on Library', async () => {
  const { context, toasts, requests, scanNotice, loader } = createContext();
  const warning = watcherWarning();
  context.state.status = warning;
  context.syncLibraryWatcherWarning(warning);
  context.syncScanLibraryWatcherHealth(warning, true);
  assert.equal(scanNotice.hidden, true, 'the floating alert owns an unacknowledged warning');
  assert.equal(await context.dismissLibraryWatcherWarning(warningButton(toasts[0])), true);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/account/library-warning/dismiss');
  assert.equal(requests[0].method, 'POST');
  assert.deepEqual(JSON.parse(requests[0].body), { token: firstWarningToken });
  assert.equal(context.state.ui.dismissedLibraryWarningToken, firstWarningToken);
  assert.equal(toasts.length, 0);
  context.syncScanLibraryWatcherHealth(warning, false);
  assert.equal(scanNotice.hidden, true);
  loader.scanPageVisible = true;
  context.syncScanLibraryWatcherHealth(warning, true);
  assert.equal(scanNotice.hidden, false);
  assert.match(scanNotice.innerHTML, /Full Rescan/);
  const reloaded = createContext();
  reloaded.context.syncLibraryWatcherWarning(watcherWarning(firstWarningToken, true));
  assert.equal(reloaded.toasts.length, 0, 'the server acknowledgement survives reload');
  reloaded.context.syncLibraryWatcherWarning(watcherWarning(nextWarningToken));
  assert.equal(reloaded.toasts.length, 1, 'a new warning must surface');
});

test('legacy localStorage dismissal cannot suppress current account warnings', () => {
  const storage = new Map([['album-haven.library-watcher-warning-dismissed.v1', '1']]);
  const { context, toasts } = createContext(storage);
  context.syncLibraryWatcherWarning(watcherWarning());
  assert.equal(toasts.length, 1);
});

test('tokenless view health cannot reopen an acknowledged warning or dismiss an unknown event', async () => {
  const { context, toasts, requests } = createContext();
  const tokenless = { watcher_health: { state: 'warning', problems: [{ state: 'root_unavailable' }] } };
  context.syncLibraryWatcherWarning(tokenless);
  assert.equal(toasts.length, 0, 'wait for authoritative status before mounting an actionable warning');
  assert.equal(await context.dismissLibraryWatcherWarning(), false);
  assert.equal(requests.length, 0);
  context.syncLibraryWatcherWarning(watcherWarning(firstWarningToken, true));
  context.syncLibraryWatcherWarning(tokenless);
  assert.equal(toasts.length, 0, 'unscoped view responses must retain server acknowledgement');
  context.syncLibraryWatcherWarning(watcherWarning(nextWarningToken));
  assert.equal(toasts.length, 1);
});

test('healthy recovery resets transient dismissal before a later warning', async () => {
  const { context, toasts } = createContext();
  context.syncLibraryWatcherWarning(watcherWarning());
  await context.dismissLibraryWatcherWarning(warningButton(toasts[0]));
  context.syncLibraryWatcherWarning({ watcher_health: { state: 'healthy', problems: [] } });
  assert.equal(context.state.ui.dismissedLibraryWarningToken, '');
  context.syncLibraryWatcherWarning(watcherWarning(nextWarningToken));
  assert.equal(toasts.length, 1);
});

for (const status of [409, 503, 'network']) test(`failed dismissal ${status} retains the warning`, async () => {
  const { context, toasts } = createContext();
  const errors = [];
  context.showRepairAlert = message => errors.push(message);
  context.fetch = async () => {
    if (status === 'network') throw new Error('Network unavailable');
    return { ok: false, status };
  };
  context.syncLibraryWatcherWarning(watcherWarning());
  const mounted = toasts[0], button = warningButton(mounted);
  assert.equal(await context.dismissLibraryWatcherWarning(button), false);
  assert.equal(toasts[0], mounted);
  assert.equal(button.disabled, false);
  assert.equal(context.state.ui.dismissedLibraryWarningToken, '');
  assert.equal(errors.length, status === 409 ? 0 : 1);
});

for (const status of [200, 409]) test(`in-flight dismissal ${status} cannot hide a newer warning`, async () => {
  const { context, toasts } = createContext();
  let complete, calls = 0;
  context.showRepairAlert = () => {};
  context.fetch = () => { calls++; return new Promise(resolve => { complete = resolve; }); };
  context.syncLibraryWatcherWarning(watcherWarning());
  const button = warningButton(toasts[0]);
  const first = context.dismissLibraryWatcherWarning(button);
  const repeated = context.dismissLibraryWatcherWarning(button);
  assert.equal(calls, 1, 'duplicate clicks share the token request');
  context.syncLibraryWatcherWarning(watcherWarning(nextWarningToken));
  complete({ ok: status === 200, status, json: async () => ({ dismissed_token: firstWarningToken }) });
  await Promise.all([first, repeated]);
  assert.equal(toasts.length, 1);
  assert.equal(toasts[0].dataset.warningToken, nextWarningToken);
  context.syncLibraryWatcherWarning(watcherWarning(nextWarningToken));
  assert.equal(toasts.length, 1, 'later polling must retain the new warning');
});

for (const replaceQueuedWarning of [false, true]) test(`different warning acknowledgements serialize and revalidate queued tokens (replaced=${replaceQueuedWarning})`, async () => {
  const { context, toasts } = createContext();
  const pending = [];
  context.fetch = (_url, options) => new Promise(resolve => {
    pending.push({ token: JSON.parse(options.body).token, resolve });
  });
  context.syncLibraryWatcherWarning(watcherWarning());
  const first = context.dismissLibraryWatcherWarning(warningButton(toasts[0]));
  context.syncLibraryWatcherWarning(watcherWarning(nextWarningToken));
  const second = context.dismissLibraryWatcherWarning(warningButton(toasts[0]));
  assert.equal(pending.length, 1, 'the newer acknowledgement must wait for the previous write');
  const thirdToken = 'c'.repeat(64);
  if (replaceQueuedWarning) context.syncLibraryWatcherWarning(watcherWarning(thirdToken));
  pending[0].resolve({ ok: true, status: 200 });
  assert.equal(await first, true);
  if (replaceQueuedWarning) {
    assert.equal(await second, false, 'a queued click cannot acknowledge a superseded event');
    assert.equal(pending.length, 1);
    assert.equal(toasts[0].dataset.warningToken, thirdToken);
  } else {
    assert.equal(pending.length, 2);
    assert.equal(pending[1].token, nextWarningToken);
    assert.equal(toasts[0].dataset.warningToken, nextWarningToken);
    pending[1].resolve({ ok: true, status: 200 });
    assert.equal(await second, true);
    assert.equal(toasts.length, 0);
    assert.equal(context.state.ui.dismissedLibraryWarningToken, nextWarningToken);
  }
});

test('Go to Library awaits persisted acknowledgement before opening Scan Library', async () => {
  const { context, toasts } = createContext();
  const actions = [];
  context.buildOnPageAlertHtml = () => '<section>Warning</section>';
  context.closeUtilityModal = () => actions.push('close');
  context.openScanPage = () => actions.push('scan');
  let complete;
  context.fetch = () => new Promise(resolve => { complete = resolve; });
  const warning = watcherWarning();
  context.syncLibraryWatcherWarning(warning);
  const button = warningButton(toasts[0]);
  const clicked = toasts[0].click({ target: { closest: selector => selector === '[data-watcher-library]' ? button : null } });
  assert.deepEqual(actions, []);
  complete({ ok: true, status: 200, json: async () => ({ dismissed_token: firstWarningToken }) });
  await clicked;
  assert.deepEqual(actions, ['close', 'scan']);
  assert.equal(toasts.length, 0);
  context.syncLibraryWatcherWarning(warning);
  assert.equal(toasts.length, 0, 'polling must not reopen the dismissed alert');
});

test('toast placement is opt-in for the cover lookup start notification', () => {
  const { context, toasts } = createContext();

  context.showToast('Default toast');
  context.showToast(
    'Cover art lookup started.',
    'success',
    2200,
    { placement: 'top-center', fixedViewport: true },
  );

  assert.equal(toasts[0].className, 'toast');
  assert.equal(toasts[1].className, 'toast is-top-center is-viewport-fixed');
});

test('toast alerts render as compact single-line notifications without a heading', () => {
  const { context, toasts } = createContext();

  context.showToast('Cover art lookup started.', 'success');

  assert.match(toasts[0].innerHTML, /on-page-alert--compact/);
  assert.match(toasts[0].innerHTML, /Cover art lookup started\./);
  assert.doesNotMatch(toasts[0].innerHTML, /on-page-alert__title/);
  assert.doesNotMatch(toasts[0].innerHTML, />Update</);
});

test('simultaneous identical error toasts coalesce while distinct errors remain visible', () => {
  const { context, toasts } = createContext();

  context.showToast('Unable to load the selected problematic album.', 'error', 3200);
  context.showToast('Unable to load the selected problematic album.', 'error', 3200);
  context.showToast('Unable to load problematic files.', 'error', 3200);

  assert.deepEqual(
    toasts.map((toast) => toast.innerHTML.match(/class="on-page-alert__message">([^<]*)<\/p>/)?.[1]),
    [
      'Unable to load the selected problematic album.',
      'Unable to load problematic files.',
    ],
  );
});

test('an identical error can appear after its prior toast is removed', () => {
  const { context, scheduledTimeouts, toasts } = createContext();

  context.showToast('Unable to load the selected problematic album.', 'error', 3200);
  scheduledTimeouts.shift().callback();
  scheduledTimeouts.shift().callback();
  assert.equal(toasts.length, 0);

  context.showToast('Unable to load the selected problematic album.', 'error', 3200);

  assert.equal(toasts.length, 1);
  assert.match(toasts[0].innerHTML, /Unable to load the selected problematic album\./);
});

test('global toast layer stays noninteractive and above every other runtime CSS layer', () => {
  const toastLayerRule = baseLayoutSource.match(/\.toast-layer\s*\{([^}]*)\}/u)?.[1] || '';
  const toastLayerZIndex = Number(
    toastLayerRule.match(/z-index:\s*(\d+)\s*;/u)?.[1] || 0,
  );
  const runtimeCssWithoutToastLayer = fs.readdirSync(runtimeCssDirectory)
    .filter((fileName) => fileName.endsWith('.css'))
    .map((fileName) => fs.readFileSync(path.join(runtimeCssDirectory, fileName), 'utf8'))
    .join('\n')
    .replace(/\.toast-layer\s*\{[^}]*\}/u, '');
  const otherLayerValues = Array.from(
    runtimeCssWithoutToastLayer.matchAll(/z-index:\s*(\d+)\s*;/gu),
    (match) => Number(match[1]),
  );
  const highestOtherLayer = Math.max(...otherLayerValues);

  assert.match(toastLayerRule, /pointer-events:\s*none\s*;/u);
  assert.match(toastLayerRule, /Global notification layer/u);
  assert.ok(
    toastLayerZIndex > highestOtherLayer,
    `Expected toast layer ${toastLayerZIndex} above runtime layer ${highestOtherLayer}.`,
  );
});

test('managed cover-start assertion proves center-point stacking above the active overlay', () => {
  assert.match(
    coverLookupActionsSource,
    /elementFromPoint\([\s\S]*underlyingStackingZIndex[\s\S]*topmostAtCenter/u,
  );
  assert.match(
    coverLookupActionsSource,
    /pointerEvents:\s*toastLayerStyle\.pointerEvents/u,
  );
  assert.match(
    coverLookupSpecSource,
    /expect\(toastPlacement\.topmostAtCenter\)\.toBe\(true\)/u,
  );
  assert.match(
    coverLookupSpecSource,
    /expect\(toastPlacement\.pointerEvents\)\.toBe\('none'\)/u,
  );
});

test('managed cover-start assertion waits for settled toast geometry and preserves modal geometry', () => {
  assert.match(
    coverLookupPomSource,
    /waitForCoverLookupStartedToastFinalState[\s\S]*querySelector\('\.on-page-alert__message'\)[\s\S]*toastText/u,
    'toast identity must come from the message node because shared notification actions add container text',
  );
  assert.match(
    coverLookupPomSource,
    /waitForCoverLookupStartedToastFinalState[\s\S]*classList\.contains\('is-visible'\)[\s\S]*opacity[\s\S]*getAnimations/u,
  );
  assert.match(
    coverLookupPomSource,
    /requestAnimationFrame[\s\S]*transformStable/u,
  );
  assert.match(
    coverLookupPomSource,
    /modalDialogSelector[\s\S]*modalActionsSelector/u,
  );
  assert.match(
    coverLookupActionsSource,
    /waitForCoverLookupStartedToastFinalState[\s\S]*toastOcclusionTargets[\s\S]*rectanglesIntersect/u,
  );
  assert.match(
    coverLookupActionsSource,
    /observeStartedToastEntrance\(\{ timeout \}\)[\s\S]*await this\.startSearch\(\{ timeout \}\);[\s\S]*?const finalVisualState = await this\.coverLookup\s*\.waitForCoverLookupStartedToastFinalState\(\{ timeout \}\);\s*await expect\(this\.coverLookup\.coverLookupStartedToast\)\.toBeVisible\(\{ timeout \}\);[\s\S]*?await expect\(this\.coverLookup\.searchProgress\)\.toBeVisible/u,
    'finite-lived toast geometry must be captured before slower provider progress assertions',
  );
  assert.match(
    coverLookupSpecSource,
    /expect\(toastPlacement\.finalVisualState\)[\s\S]*transformStable:\s*true/u,
  );
  assert.match(
    coverLookupSpecSource,
    /expect\(toastPlacement\.modalGeometryDelta\)\.toEqual\(\{[\s\S]*height:\s*0,[\s\S]*width:\s*0,[\s\S]*x:\s*0,[\s\S]*y:\s*0/u,
  );
  assert.match(coverLookupSpecSource, /overlaps\.modalActions\)\.toBe\(false\)/u);
  assert.match(coverLookupSpecSource, /overlaps\.toolbarRight\)\.toBe\(false\)/u);
});

test('visible centered cover lookup notifications do not alter modal layout', () => {
  assert.doesNotMatch(
    coverLookupModalSource,
    /body:has\(\.toast\.is-top-center\.is-visible\)/u,
  );
  assert.doesNotMatch(
    coverLookupModalSource,
    /--cover-lookup-toast-lane:\s*\d+px/u,
  );
  assert.match(
    coverLookupModalSource,
    /\.cover-lookup-modal\s*\{[^}]*align-items:\s*center/u,
  );
  assert.match(
    coverLookupModalSource,
    /\.cover-lookup-modal-dialog\s*\{[^}]*max-height:\s*min\(90vh,\s*940px\)/u,
  );
});

function createRepairAlertContext() {
  const alertClasses = new Set();
  const scheduledAnimationFrames = [];
  const scheduledTimeouts = new Map();
  let nextTimeoutId = 1;
  const alert = {
    hidden: true,
    classList: {
      add(value) { alertClasses.add(value); },
      remove(value) { alertClasses.delete(value); },
      toggle(value, force) {
        if (force) alertClasses.add(value);
        else alertClasses.delete(value);
      },
    },
  };
  const message = { textContent: '', innerHTML: '' };
  const logHistoryLink = { hidden: true, dataset: {} };
  const context = {
    state: { repairAlertTimer: null },
    ButtonComponent,
    document: {
      getElementById(id) {
        if (id === 'repair-alert') return alert;
        if (id === 'repair-alert-message') return message;
        if (id === 'repair-alert-log-history') return logHistoryLink;
        return null;
      },
    },
    scheduleBrowserAnimationFrame(callback) { scheduledAnimationFrames.push(callback); },
    scheduleBrowserTimeout(callback) {
      const timeoutId = nextTimeoutId;
      nextTimeoutId += 1;
      scheduledTimeouts.set(timeoutId, callback);
      return timeoutId;
    },
    clearBrowserTimeout(timeoutId) {
      scheduledTimeouts.delete(timeoutId);
    },
  };
  vm.createContext(context);
  vm.runInContext(alertSource, context, { filename: 'alert-components.js' });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return {
    alert,
    alertClasses,
    context,
    logHistoryLink,
    message,
    runScheduledAnimationFrames() {
      const callbacks = scheduledAnimationFrames.splice(0);
      callbacks.forEach((callback) => callback());
    },
    runScheduledTimeouts() {
      const callbacks = Array.from(scheduledTimeouts.values());
      scheduledTimeouts.clear();
      callbacks.forEach((callback) => callback());
    },
    scheduledTimeoutCount() {
      return scheduledTimeouts.size;
    },
  };
}

test('repair alert auto-hide duration starts after its first visible frame', () => {
  const {
    alert,
    alertClasses,
    context,
    runScheduledAnimationFrames,
    runScheduledTimeouts,
    scheduledTimeoutCount,
  } = createRepairAlertContext();

  context.showRepairAlert('Saved.', 'success', 2000);

  assert.equal(alert.hidden, false);
  assert.equal(alertClasses.has('is-visible'), false);
  assert.equal(scheduledTimeoutCount(), 0);
  runScheduledTimeouts();
  assert.equal(alert.hidden, false);

  runScheduledAnimationFrames();
  assert.equal(alertClasses.has('is-visible'), true);
  assert.equal(scheduledTimeoutCount(), 1);
});

test('repair progress alert supports a contextual title without an empty action row', () => {
  const { alert, context, message } = createRepairAlertContext();

  context.showRepairAlert(
    'Updating 12 tracks in “Spiritual Romance”.',
    'info',
    null,
    { title: 'Saving tags', dismissible: false },
  );

  assert.equal(message.textContent, 'Updating 12 tracks in “Spiritual Romance”.');
  assert.match(alert.innerHTML, /Saving tags/u);
  assert.doesNotMatch(alert.innerHTML, /data-dismiss-repair-alert/u);
  assert.doesNotMatch(alert.innerHTML, /repair-alert-log-history/u);
  assert.doesNotMatch(alert.innerHTML, /on-page-alert__actions/u);
});

test('showing a repair alert cancels a pending hide finalizer', () => {
  const {
    alert,
    context,
    message,
    runScheduledTimeouts,
  } = createRepairAlertContext();

  context.showRepairAlert('First alert.', 'success', null);
  context.hideRepairAlert();
  context.showRepairAlert('Replacement alert.', 'success', null);
  runScheduledTimeouts();

  assert.equal(message.textContent, 'Replacement alert.');
  assert.equal(alert.hidden, false);
});

test('log-linked repair alert is compact, top-centered, and targets one Log History entry', () => {
  const {
    alertClasses,
    context,
    message,
    logHistoryLink,
  } = createRepairAlertContext();

  context.showRepairAlert(
    'Failed to edit tags.',
    'error',
    null,
    { logHistoryEntryId: 'tag-edit-failure-42', logHistoryLink: true },
  );

  assert.equal(message.textContent, 'Failed to edit tags.');
  assert.equal(logHistoryLink.hidden, false);
  assert.equal(logHistoryLink.dataset.logHistoryEntryId, 'tag-edit-failure-42');
  assert.equal(alertClasses.has('has-log-history-link'), true);
  assert.match(indexTemplateSource, /id="repair-alert" hidden><\/div>/u);
  const markup = context.document.getElementById('repair-alert').innerHTML;
  assert.match(markup, /class="on-page-alert on-page-alert--error"/u);
  assert.match(markup, /id="repair-alert-message"/u);
  assert.match(markup, /class="[^"]*ui-button[^"]*"[^>]*id="repair-alert-log-history"[^>]*data-open-log-history-alert="1"/u);
  assert.match(markup, /data-dismiss-repair-alert="1"/u);
  assert.match(
    baseLayoutSource,
    /#repair-alert\.floating-notification-positioned\.has-log-history-link\s*,\s*\.repair-alert\.has-log-history-link\s*\{/u,
  );
  assert.match(
    baseLayoutSource,
    /\.repair-alert\.has-log-history-link\s*\{[^}]*top:\s*\d+px;[^}]*left:\s*50%;[^}]*right:\s*auto;[^}]*bottom:\s*auto;[^}]*transform:\s*translate\(-50%,\s*-\d+px\);[^}]*transition:\s*opacity\s+220ms\s+ease;/u,
  );
  assert.match(
    baseLayoutSource,
    /\.repair-alert\.has-log-history-link\.is-visible\s*\{[^}]*transform:\s*translate\(-50%,\s*0\);/u,
  );
  assert.match(
    baseLayoutSource,
    /#repair-alert-message\s*\{[^}]*overflow:\s*hidden;[^}]*text-overflow:\s*ellipsis;[^}]*white-space:\s*nowrap;/u,
  );

  context.showRepairAlert('Saved.', 'success');
  assert.equal(logHistoryLink.hidden, true);
  assert.equal(logHistoryLink.dataset.logHistoryEntryId, '');
  assert.equal(alertClasses.has('has-log-history-link'), false);
});

test('acknowledged Library warning leaves stable loader DOM untouched and applies health transitions', () => {
  const { context } = createContext();
  const values = { hidden: true, innerHTML: '' };
  const writes = [];
  const host = {};
  for (const property of Object.keys(values)) {
    Object.defineProperty(host, property, {
      get: () => values[property],
      set: value => { writes.push(property); values[property] = value; },
    });
  }
  context.document.getElementById = id => id === 'library-scan-warning' ? host : null;
  context.buildOnPageAlertHtml = config => JSON.stringify(config);
  const warning = watcherWarning(firstWarningToken, true);
  context.syncScanLibraryWatcherHealth(warning, false);
  context.syncScanLibraryWatcherHealth({}, false);
  assert.deepEqual(writes, [], 'background health updates must not mutate the hidden loader');
  context.syncScanLibraryWatcherHealth({}, true);
  assert.equal(host.hidden, false);
  assert.match(host.innerHTML, /became unavailable/);
  writes.length = 0;
  context.syncScanLibraryWatcherHealth({}, true);
  assert.deepEqual(writes, [], 'unchanged visible warning must retain its DOM');
  context.syncScanLibraryWatcherHealth({ watcher_health: { state: 'healthy', problems: [] } }, true);
  assert.equal(host.hidden, true);
  assert.match(host.innerHTML, /became unavailable/, 'hidden notice retains its reusable markup');
  writes.length = 0;
  context.syncScanLibraryWatcherHealth({}, true);
  assert.deepEqual(writes, [], 'unchanged recovery state must retain its DOM');
});

test('floating alerts use approved severity, escaped messages, and shared repair actions', () => {
  const { context, toasts } = createContext();
  context.showToast('<img src=x onerror=alert(1)>', 'error');
  context.showToast('Watch the library', 'warning');
  context.showToast('Saved', 'success');
  assert.match(toasts[0].innerHTML, /on-page-alert--error on-page-alert--compact" role="alert"/);
  assert.match(toasts[0].innerHTML, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.doesNotMatch(toasts[0].innerHTML, /<img/);
  assert.match(toasts[1].innerHTML, /on-page-alert--warning/);
  assert.match(toasts[2].innerHTML, /on-page-alert--info on-page-alert--compact" role="status"/);
  const repair = createRepairAlertContext();
  repair.context.showRepairAlert('<b>Pending</b>', 'success', null);
  assert.match(repair.alert.innerHTML, /on-page-alert--info" role="status"/);
  assert.match(repair.alert.innerHTML, /&lt;b&gt;Pending&lt;\/b&gt;/);
  assert.match(repair.alert.innerHTML, /ui-button/);
  assert.match(repair.alert.innerHTML, /data-dismiss-repair-alert="1"/);
  repair.context.showRepairAlert('<a href="#details">Details</a>', 'info', null, { html: true });
  assert.equal(repair.message.innerHTML, '<a href="#details">Details</a>');
});


for (const allowed of [false, true]) {
  test(`failed-tag notification ${allowed ? 'exposes' : 'withholds'} Log History under its independent read permission`, () => {
    const { context, alert, alertClasses, message, logHistoryLink, scheduledTimeoutCount } = createRepairAlertContext();
    context.window = { AlbumHavenCapabilities: { allows: action => {
      assert.equal(action, 'library.logs.read'); return allowed;
    } } };
    context.showRepairAlert('Failed to edit tags.', 'error', null,
      { logHistoryLink: true, logHistoryEntryId: 'failed-edit-owned-event' });
    assert.equal(alert.hidden, false);
    assert.equal(message.textContent, 'Failed to edit tags.');
    assert.equal(logHistoryLink.hidden, !allowed);
    assert.equal(logHistoryLink.dataset.logHistoryEntryId, allowed ? 'failed-edit-owned-event' : '');
    assert.equal(alertClasses.has('has-log-history-link'), allowed);
    assert.equal(alertClasses.has('is-error'), true);
    assert.match(alert.innerHTML, /data-dismiss-repair-alert="1"/u);
    assert.equal(scheduledTimeoutCount(), 0, 'the failed-tag message must remain persistent');
  });
}

test('a replacement failure notice clears an earlier permitted Log History action after access is revoked', () => {
  const { context, logHistoryLink, alertClasses } = createRepairAlertContext();
  let allowed = true;
  context.window = { AlbumHavenCapabilities: { allows: () => allowed } };
  const show = id => context.showRepairAlert('Failed to edit tags.', 'error', null,
    { logHistoryLink: true, logHistoryEntryId: id });
  show('earlier-permitted-event');
  assert.equal(logHistoryLink.hidden, false);
  allowed = false;
  show('later-denied-event');
  assert.equal(logHistoryLink.hidden, true);
  assert.equal(logHistoryLink.dataset.logHistoryEntryId, '');
  assert.equal(alertClasses.has('has-log-history-link'), false);
});

test('persistent warnings can use a readable narrow gap beside dense interactive content', () => {
  const { context } = createContext();
  const viewport = { left: 0, top: 0, right: 1000, bottom: 800 };
  const obstacles = [
    { left: 240, top: 0, right: 1000, bottom: 800 },
    { left: 0, top: 0, right: 240, bottom: 200 },
  ];
  const preferred = { left: 624, top: 668 };
  assert.equal(context.findClearNotificationPosition({ width: 360, height: 120 }, preferred, viewport, obstacles), null);
  const fitted = context.findClearNotificationPosition({ width: 360, height: 120, minWidth: 164 }, preferred, viewport, obstacles);
  assert.ok(fitted, 'a persistent warning should reflow into available space without covering controls');
  assert.equal(fitted.width, 224);
  assert.equal(context.findClearNotificationPosition({ width: 360, height: 120, minWidth: 225 }, preferred, viewport, obstacles), null,
    'placement must not shrink below the readable action width');
});

for (const opacity of ['1', '0']) for (const reflowHeight of [230, 650]) {
  test(`notification reflow measures its actual ${reflowHeight}px height around opacity ${opacity} controls and remains bounded`, () => {
    const { context } = createContext();
    const styles = new Map(), attributes = new Set(), callbacks = [], widths = [];
    let shown = 0;
    const boxes = [
      { left: 240, top: 0, right: 1000, bottom: 800, width: 760, height: 800 },
      { left: 0, top: 0, right: 240, bottom: 200, width: 240, height: 200 },
    ];
    const controls = boxes.map(rect => ({ matches: () => false, closest: () => null,
      contains(other) { return other === this; }, getBoundingClientRect: () => rect }));
    const action = { offsetWidth: 140 }, alert = {};
    const node = { isConnected: true, hidden: false,
      get offsetWidth() { return Math.min(360, parseFloat(styles.get('--notification-available-width')) || 360); },
      get offsetHeight() { return this.offsetWidth < 360 ? reflowHeight : 120; },
      getBoundingClientRect() { return { width: this.offsetWidth, height: this.offsetHeight }; },
      contains: other => other === node || other === action || other === alert,
      querySelector: selector => selector === '.on-page-alert' ? alert : null,
      querySelectorAll: selector => selector === '.on-page-alert__actions .ui-button' ? [action] : [],
      classList: { add() {}, remove() {} },
      setAttribute: key => attributes.add(key), removeAttribute: key => attributes.delete(key),
      style: { getPropertyValue: key => styles.get(key), setProperty(key, value) {
        styles.set(key, value); if (key === '--notification-available-width') widths.push(value);
      } },
    };
    Object.assign(context.window, { innerWidth: 1000, innerHeight: 800, addEventListener() {}, removeEventListener() {} });
    Object.assign(context.document, { body: {}, documentElement: {}, addEventListener() {}, removeEventListener() {},
      querySelectorAll: () => controls,
      elementsFromPoint: (x, y) => controls.filter(control => { const rect = control.getBoundingClientRect();
        return x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom; }),
    });
    Object.assign(context, {
      requestAnimationFrame(callback) { callbacks.push(callback); return callbacks.length; }, cancelAnimationFrame() {},
      getComputedStyle: () => ({ visibility: 'visible', opacity, paddingLeft: '12px', paddingRight: '12px', borderLeftWidth: '0px', borderRightWidth: '0px' }),
      MutationObserver: class { observe() {} disconnect() {} },
      ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    });
    context.registerFloatingNotification(node, { lane: 'bottom-right', onPlaced: () => { shown += 1; } });
    callbacks.shift()();
    assert.deepEqual(widths, ['984px', '224px'], 'natural width plus one reflow attempt only');
    assert.equal(attributes.has('data-notification-deferred'), reflowHeight === 650);
    assert.equal(shown, reflowHeight === 650 ? 0 : 1);
    if (reflowHeight === 230) {
      const left = parseFloat(styles.get('--notification-left')), top = parseFloat(styles.get('--notification-top'));
      assert.ok(boxes.every(rect => left + node.offsetWidth <= rect.left - 8 || left >= rect.right + 8
        || top + node.offsetHeight <= rect.top - 8 || top >= rect.bottom + 8));
      context.placeFloatingNotifications();
      assert.equal(shown, 1, 'reflow must not restart the warning lifecycle');
    }
    context.unregisterFloatingNotification(node);
  });
}

test('bounded interaction: notification lane observers place only the visible notifications after 500 shown toasts', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const { createCountedDom } = require('../helpers/counted-dom.js');
  const run = async (shownToasts) => {
    const counter = createInteractionCounter();
    const { CountedElement } = createCountedDom(counter);
    const { context } = createContext();
    const frames = [];
    let mutations = null;
    const notification = () => {
      const node = new CountedElement('DIV', { offsetHeight: 40, rect: { left: 0, top: 0, right: 240, bottom: 40, width: 240, height: 40 } });
      node.removeAttribute = name => { delete node.attributes[name]; };
      Object.defineProperty(node, 'offsetWidth', { get: () => { counter.count('itemsVisited'); return 240; } });
      return node;
    };
    const header = new CountedElement('HEADER', { rect: { left: 0, top: 0, right: 1200, bottom: 48, width: 1200, height: 48 } });
    Object.assign(context.window, { innerWidth: 1200, innerHeight: 800, addEventListener() {}, removeEventListener() {} });
    Object.assign(context.document, {
      body: {}, documentElement: {}, addEventListener() {}, removeEventListener() {},
      querySelectorAll: () => { counter.count('domQueries'); return [header]; },
    });
    Object.assign(context, {
      requestAnimationFrame: callback => { counter.count('animationFrames'); frames.push(callback); return frames.length; },
      cancelAnimationFrame() {},
      getComputedStyle: () => ({ getPropertyValue: () => '0px' }),
      MutationObserver: class { constructor(callback) { counter.count('observers'); mutations = callback; } observe() {} disconnect() {} },
      ResizeObserver: class { constructor() { counter.count('observers'); } observe() {} unobserve() {} disconnect() {} },
    });
    const flushFrames = () => frames.splice(0).forEach(callback => callback());
    const visible = [notification(), notification()];
    visible.forEach(node => context.registerFloatingNotification(node, { lane: 'top-right' }));
    flushFrames();
    for (let toast = 0; toast < shownToasts; toast += 1) {
      const node = notification();
      context.registerFloatingNotification(node, { lane: 'top-right' });
      flushFrames();
      context.unregisterFloatingNotification(node);
      flushFrames();
    }
    const work = await counter.measure(() => {
      for (let change = 0; change < 10; change += 1) {
        mutations([{ target: header }]);
        flushFrames();
      }
    });
    assert.ok(visible.every(node => node.attributes['data-notification-deferred'] === undefined), 'both visible notifications stay placed');
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/notification-ui-helpers.js#registerFloatingNotification',
    small: 5,
    large: 500,
    run,
    budgets: { itemsVisited: 20, domQueries: 10, animationFrames: 10, observers: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

const MODAL_CONTROL_COUNT = 12;

// Real showToast and placement while an open modal leaves no room: toasts are
// shown one at a time, each frame running as it would in the browser.
function blockedToastLanes(counter) {
  const { createCountedDom } = require('../helpers/counted-dom.js');
  const { CountedElement } = createCountedDom(counter);
  const { context, scheduledTimeouts, toasts } = createContext();
  const frames = [];
  // The lanes' mutation observer, then the open modal's control watch.
  const mutationCallbacks = [];
  const controlSelector = vm.runInContext('NOTIFICATION_MODAL_CONTROL_SELECTOR', context);
  const counted = (tagName, rect, properties = {}) => {
    const node = new CountedElement(tagName, { rect, ...properties });
    const read = node.getBoundingClientRect.bind(node);
    node.getBoundingClientRect = () => { counter.count('itemsVisited'); return read(); };
    node.removeAttribute = name => { delete node.attributes[name]; };
    return node;
  };
  const viewport = { left: 0, top: 0, right: 1200, bottom: 800, width: 1200, height: 800 };
  const header = counted('HEADER', { ...viewport, bottom: 48, height: 48 });
  // A full-screen control blocks every lane until the modal closes.
  const controls = [counted('BUTTON', viewport, { matching: [controlSelector] }), ...Array.from({ length: MODAL_CONTROL_COUNT - 1 }, (_, index) => (
    counted('BUTTON', { left: 40 * index, top: 100, right: 40 * index + 32, bottom: 132, width: 32, height: 32 }, { matching: [controlSelector] })
  ))];
  const modal = counted('SECTION', viewport);
  modal.setAttribute('aria-modal', 'true');
  modal.querySelectorAll = () => { counter.count('domQueries'); return controls; };
  context.document.createElement = () => {
    const toast = counted('DIV', { left: 0, top: 0, right: 240, bottom: 40, width: 240, height: 40 }, { offsetHeight: 40 });
    Object.defineProperty(toast, 'offsetWidth', { get: () => { counter.count('itemsVisited'); return 240; } });
    toast.remove = () => toasts.splice(toasts.indexOf(toast), 1);
    return toast;
  };
  Object.assign(context.window, { innerWidth: 1200, innerHeight: 800, addEventListener() {}, removeEventListener() {} });
  Object.assign(context.document, {
    body: {}, documentElement: {}, addEventListener() {}, removeEventListener() {},
    querySelectorAll: () => { counter.count('domQueries'); return [header, modal]; },
  });
  Object.assign(context, {
    requestAnimationFrame: callback => { counter.count('animationFrames'); frames.push(callback); return frames.length; },
    cancelAnimationFrame() {},
    getComputedStyle: () => ({ getPropertyValue: () => '0px' }),
    MutationObserver: class { constructor(callback) { mutationCallbacks.push(callback); } observe() {} disconnect() {} },
    ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    IntersectionObserver: class { observe() {} unobserve() {} disconnect() {} },
  });
  const flushFrames = () => { while (frames.length) frames.shift()(); };
  const showToast = (index) => {
    context.showToast(`Update ${index}`, 'success', 3600);
    flushFrames();
  };
  const layoutChange = () => {
    mutationCallbacks[0]([{ target: modal }]);
    flushFrames();
  };
  // The modal removes its blocking control, as its rendering reports it.
  const removeBlockingControl = () => {
    const [removed] = controls.splice(0, 1);
    mutationCallbacks.at(-1)([{ type: 'childList', target: modal, addedNodes: [], removedNodes: [removed] }]);
  };
  return { context, controls, flushFrames, layoutChange, removeBlockingControl, scheduledTimeouts, showToast, toasts };
}

test('BI a blocked notification lane keeps one waiting toast and constant placement work at production scale', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const run = async (shownToasts) => {
    const counter = createInteractionCounter();
    const { context, layoutChange, removeBlockingControl, scheduledTimeouts, showToast, toasts } = blockedToastLanes(counter);
    for (let index = 0; index < shownToasts; index += 1) showToast(index);
    assert.equal(toasts.length, 1, 'never-shown toasts are replaced, not piled up');
    const [waiting] = toasts;
    assert.equal(waiting.attributes['data-notification-deferred'], '');
    assert.equal(scheduledTimeouts.length, 0, 'a waiting toast has not started its lifetime');
    const work = await counter.measure(layoutChange);
    removeBlockingControl();
    layoutChange();
    assert.equal(waiting.attributes['data-notification-deferred'], undefined, 'the newest toast shows once the lane clears');
    assert.equal(scheduledTimeouts.length, 1, 'and starts its lifetime');
    assert.match(waiting.markup, new RegExp(`Update ${shownToasts - 1}`));
    return work;
  };
  // One frame reads the header, the open modal's controls and the one waiting toast.
  const { small, large } = await measureScalePair({
    id: 'js:runtime/notification-ui-helpers.js#scheduleFloatingNotificationPlacement',
    small: 20,
    large: 14000,
    run,
    budgets: { itemsVisited: MODAL_CONTROL_COUNT + 2, domQueries: 4, animationFrames: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
  assert.deepEqual(large, small);
});

test('a blocked lane never lets a newer lesser toast discard a waiting error or warning', () => {
  const { createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  const { context, layoutChange, removeBlockingControl, showToast, toasts } = blockedToastLanes(createInteractionCounter());
  const show = (message, variant) => {
    context.showToast(message, variant, 3600);
    layoutChange();
  };
  show('Save failed', 'error');
  show('Cover lookup slow', 'warning');
  for (let index = 0; index < 5; index += 1) showToast(index);
  show('Tag write failed', 'error');
  assert.deepEqual(
    toasts.map(toast => toast.markup.match(/Save failed|Tag write failed|Cover lookup slow|Update \d/)[0]),
    ['Save failed', 'Cover lookup slow', 'Update 4', 'Tag write failed'],
    'each lesser severity keeps its newest waiting toast, and no error is discarded',
  );
  assert.deepEqual(
    toasts.map(toast => toast.attributes['data-notification-deferred'] === undefined),
    [true, false, false, true],
    'the errors show at once over the page; the warning and the update wait',
  );
  removeBlockingControl();
  layoutChange();
  assert.ok(toasts.every(toast => toast.attributes['data-notification-deferred'] === undefined), 'every waiting toast shows once the lane clears');
});

const notificationPlace = toast => ['left', 'top'].map(side => parseFloat(toast.style.getPropertyValue(`--notification-${side}`)));
const isWaiting = toast => toast.attributes['data-notification-deferred'] !== undefined;
function blockedLanes() {
  const { createInteractionCounter } = require('../helpers/bounded-interaction-counter.js');
  return blockedToastLanes(createInteractionCounter());
}
// The open modal's control at `index` becomes one of an open question's buttons, standing at `rect`.
function questionButton(controls, index, rect) {
  const button = controls[index];
  button.rect = { ...rect, width: rect.right - rect.left, height: rect.bottom - rect.top };
  button.closest = selector => (selector.includes('.confirm-modal-actions') ? button : null);
}

test('an error that arrives while no spot is free is seen, and is not lost to the next one', () => {
  const { context, layoutChange, toasts } = blockedLanes();
  for (const message of ['Save failed', 'Tag write failed']) {
    context.showToast(message, 'error', 3600);
    layoutChange();
  }
  assert.deepEqual(toasts.map(toast => [toast.markup.match(/Save failed|Tag write failed/)[0], isWaiting(toast)]),
    [['Save failed', false], ['Tag write failed', false]]);
  const [first, second] = toasts.map(notificationPlace);
  assert.ok(second[1] >= first[1] + 40 + 8 || second[0] + 240 + 8 <= first[0], 'the second stands clear of the first');
});

test('an error with no free spot shows at once in the top right corner, its time on screen counted from there', () => {
  const { context, flushFrames, layoutChange, removeBlockingControl, scheduledTimeouts, toasts } = blockedLanes();
  context.showToast('Save failed', 'error', 3600);
  assert.equal(scheduledTimeouts.length, 0, 'not placed yet: its time has not started');
  flushFrames();
  assert.equal(isWaiting(toasts[0]), false);
  assert.deepEqual(notificationPlace(toasts[0]), [944, 14], 'the usual corner, over the page that fills the window');
  assert.deepEqual(scheduledTimeouts.map(({ duration }) => duration), [3600], 'its time starts as it shows');

  // Room appears: it stands where any notification would, below the header, and its time is not started again.
  removeBlockingControl();
  layoutChange();
  assert.deepEqual(notificationPlace(toasts[0]), [944, 56]);
  assert.equal(scheduledTimeouts.length, 1);
});

test('a warning that waits for room neither shows nor holds back an error that comes after it', () => {
  const { context, flushFrames, layoutChange, removeBlockingControl, scheduledTimeouts, toasts } = blockedLanes();
  context.showToast('Cover lookup slow', 'warning', 3600);
  flushFrames();
  context.showToast('Save failed', 'error', 3600);
  flushFrames();
  assert.deepEqual(toasts.map(isWaiting), [true, false]);
  assert.equal(scheduledTimeouts.length, 1, 'only the error\'s time has started');
  removeBlockingControl();
  layoutChange();
  assert.deepEqual(toasts.map(isWaiting), [false, false], 'the warning shows once there is room');
});

test('an error goes right under the buttons of an open question that stand in its corner', () => {
  const { context, controls, flushFrames, toasts } = blockedLanes();
  questionButton(controls, 1, { left: 900, top: 10, right: 1190, bottom: 60 });
  context.showToast('Save failed', 'error', 3600);
  flushFrames();
  assert.equal(isWaiting(toasts[0]), false);
  assert.deepEqual(notificationPlace(toasts[0]), [944, 68], 'as far right, 8 px under the buttons');
});

test('an error waits where the buttons of an open question leave no room in the whole window', () => {
  const { context, controls, flushFrames, toasts } = blockedLanes();
  questionButton(controls, 0, { left: 0, top: 0, right: 1200, bottom: 800 });
  context.showToast('Save failed', 'error', 3600);
  flushFrames();
  assert.equal(isWaiting(toasts[0]), true);
});

test('bounded interaction: scrolling a 2,000-control modal places a notification from its on-screen controls only', async () => {
  const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const { createCountedDom } = require('../helpers/counted-dom.js');
  const ON_SCREEN_CONTROLS = 12;
  const run = async (modalControls) => {
    const counter = createInteractionCounter();
    const { CountedElement } = createCountedDom(counter);
    const { context } = createContext();
    const frames = [];
    const documentListeners = new Map();
    let reportIntersections = null;
    const controlSelector = vm.runInContext('NOTIFICATION_MODAL_CONTROL_SELECTOR', context);
    const counted = (tagName, rect, properties = {}) => {
      const node = new CountedElement(tagName, { rect, ...properties });
      const read = node.getBoundingClientRect.bind(node);
      node.getBoundingClientRect = () => { counter.count('itemsVisited'); return read(); };
      node.removeAttribute = name => { delete node.attributes[name]; };
      return node;
    };
    const viewport = { left: 0, top: 0, right: 1200, bottom: 800, width: 1200, height: 800 };
    const header = counted('HEADER', { ...viewport, bottom: 48, height: 48 });
    // A long modal list: one row of controls on screen, the rest scrolled below the viewport.
    const controls = Array.from({ length: modalControls }, (_, index) => {
      const top = index < ON_SCREEN_CONTROLS ? 400 : 900 + 40 * index;
      const left = 40 * (index % ON_SCREEN_CONTROLS);
      return counted('BUTTON', { left, top, right: left + 32, bottom: top + 32, width: 32, height: 32 }, { matching: [controlSelector] });
    });
    const modal = counted('SECTION', viewport);
    modal.setAttribute('aria-modal', 'true');
    modal.querySelectorAll = () => { counter.count('domQueries'); return controls; };
    const notification = counted('DIV', { left: 0, top: 0, right: 240, bottom: 40, width: 240, height: 40 }, { offsetHeight: 40 });
    Object.defineProperty(notification, 'offsetWidth', { get: () => { counter.count('itemsVisited'); return 240; } });
    Object.assign(context.window, { innerWidth: 1200, innerHeight: 800, addEventListener() {}, removeEventListener() {} });
    Object.assign(context.document, {
      body: {}, documentElement: {}, removeEventListener() {},
      addEventListener: (type, listener) => documentListeners.set(type, listener),
      querySelectorAll: () => { counter.count('domQueries'); return [header, modal]; },
    });
    Object.assign(context, {
      requestAnimationFrame: callback => { counter.count('animationFrames'); frames.push(callback); return frames.length; },
      cancelAnimationFrame() {},
      getComputedStyle: () => ({ getPropertyValue: () => '0px' }),
      MutationObserver: class { observe() {} disconnect() {} },
      ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
      // As a browser reports the observed controls: on screen when they meet the viewport.
      IntersectionObserver: class {
        constructor(callback) {
          const observed = new Set();
          this.observe = target => observed.add(target);
          this.unobserve = target => observed.delete(target);
          this.disconnect = () => observed.clear();
          reportIntersections = () => callback([...observed].map(target => ({
            target, isIntersecting: target.rect.top < viewport.bottom && target.rect.bottom > viewport.top,
          })));
        }
      },
    });
    const flushFrames = () => { while (frames.length) frames.shift()(); };
    context.registerFloatingNotification(notification, { lane: 'top-right' });
    flushFrames();
    reportIntersections?.();
    flushFrames();
    assert.equal(notification.attributes['data-notification-deferred'], undefined, 'the notification is placed');
    const work = await counter.measure(() => {
      for (let scroll = 0; scroll < 10; scroll += 1) {
        documentListeners.get('scroll')({ type: 'scroll', target: modal });
        flushFrames();
      }
    });
    assert.equal(notification.style.getPropertyValue('--notification-top'), '56px', 'it stays just below the header');
    context.unregisterFloatingNotification(notification);
    return work;
  };
  // Each scroll frame reads the header, the on-screen row and the notification.
  await measureScalePair({
    id: 'js:runtime/notification-ui-helpers.js#registerFloatingNotification#2',
    small: ON_SCREEN_CONTROLS,
    large: 2000,
    run,
    budgets: { itemsVisited: 10 * (ON_SCREEN_CONTROLS + 2), domQueries: 10, animationFrames: 10 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('bounded interaction: the modal control watch handles one scrolled and one rendered row of a 2,000-control modal', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const { createCountedDom } = require('../helpers/counted-dom.js');
  const ROW = 12;
  const run = async (modalControls) => {
    const counter = createInteractionCounter();
    const { CountedElement } = createCountedDom(counter);
    const { context } = createContext();
    const frames = [];
    const mutationCallbacks = [];
    let intersection = null;
    const controlSelector = vm.runInContext('NOTIFICATION_MODAL_CONTROL_SELECTOR', context);
    const counted = (tagName, rect, properties = {}) => {
      const node = new CountedElement(tagName, { rect, ...properties });
      node.removeAttribute = name => { delete node.attributes[name]; };
      return node;
    };
    const control = (index, top) => counted('BUTTON',
      { left: 40 * (index % ROW), top, right: 40 * (index % ROW) + 32, bottom: top + 32, width: 32, height: 32 },
      { matching: [controlSelector] });
    const viewport = { left: 0, top: 0, right: 1200, bottom: 800, width: 1200, height: 800 };
    const controls = Array.from({ length: modalControls }, (_, index) => control(index, index < ROW ? 400 : 900 + 40 * index));
    const modal = counted('SECTION', viewport);
    modal.setAttribute('aria-modal', 'true');
    modal.querySelectorAll = () => { counter.count('domQueries'); return controls; };
    const notification = counted('DIV', { left: 0, top: 0, right: 240, bottom: 40, width: 240, height: 40 }, { offsetHeight: 40, offsetWidth: 240 });
    Object.assign(context.window, { innerWidth: 1200, innerHeight: 800, addEventListener() {}, removeEventListener() {} });
    Object.assign(context.document, {
      body: {}, documentElement: {}, addEventListener() {}, removeEventListener() {},
      querySelectorAll: () => { counter.count('domQueries'); return [modal]; },
    });
    Object.assign(context, {
      requestAnimationFrame: callback => { counter.count('animationFrames'); frames.push(callback); return frames.length; },
      cancelAnimationFrame() {},
      getComputedStyle: () => ({ getPropertyValue: () => '0px' }),
      MutationObserver: class { constructor(callback) { mutationCallbacks.push(callback); } observe() {} disconnect() {} },
      ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
      IntersectionObserver: class {
        constructor(callback) {
          this.callback = callback;
          intersection = this;
        }
        observe() { counter.count('subscriptions'); }
        unobserve() { counter.count('subscriptions'); }
        disconnect() {}
      },
    });
    const flushFrames = () => { while (frames.length) frames.shift()(); };
    const report = (targets, isIntersecting) => targets.map(target => ({ target, isIntersecting }));
    context.registerFloatingNotification(notification, { lane: 'top-right' });
    flushFrames();
    // The browser's first report: the first row on screen, every other control below it.
    intersection.callback([...report(controls.slice(0, ROW), true), ...report(controls.slice(ROW), false)]);
    flushFrames();
    const leaving = controls.slice(0, ROW), entering = controls.slice(ROW, 2 * ROW);
    const renderedRow = counted('DIV', viewport, { selectors: {
      [`all:${controlSelector}`]: countedCollection(Array.from({ length: ROW }, (_, index) => control(index, 600)), counter),
    } });
    const removedRow = counted('DIV', viewport, { selectors: { [`all:${controlSelector}`]: countedCollection(leaving, counter) } });
    const work = await counter.measure(() => {
      // One row scrolls off screen while the next scrolls on.
      intersection.callback([...report(leaving, false), ...report(entering, true)]);
      flushFrames();
      // The modal renders one row and removes another.
      mutationCallbacks.at(-1)([{ type: 'childList', target: modal, addedNodes: [renderedRow], removedNodes: [removedRow] }]);
      flushFrames();
    });
    assert.equal(notification.attributes['data-notification-deferred'], undefined, 'the notification stays placed');
    context.unregisterFloatingNotification(notification);
    return work;
  };
  // The callbacks touch only the two changed rows: each rendered control is observed afresh, each
  // removed one unobserved, and one frame re-places the notification.
  await measureScalePair({
    id: 'js:runtime/notification-ui-helpers.js#watchModalControls',
    small: 2 * ROW,
    large: 2000,
    run,
    budgets: { itemsVisited: 2 * ROW, domQueries: 3, subscriptions: 3 * ROW, animationFrames: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});
