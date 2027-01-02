const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const sourcePath = path.join(
  __dirname, '..', '..', '..', 'music_app', 'static', 'js', 'admin-server.js',
);

function element(initial = {}) {
  const listeners = new Map();
  return {
    hidden: false,
    disabled: false,
    textContent: '',
    value: '',
    checked: false,
    dataset: {},
    ...initial,
    listeners,
    addEventListener(name, callback) { listeners.set(name, callback); },
    setAttribute(name, value) { this[name] = value; },
    removeAttribute(name) { delete this[name]; },
  };
}

function runtime(initial = {}) {
  const albumFolders = element({ value: 'album_folders', checked: true });
  const custom = element({ value: 'custom' });
  const pathInput = element({ disabled: true });
  const save = element();
  const cancel = element({ hidden: true });
  const retry = element({ hidden: true });
  const status = element({ hidden: true });
  const error = element({ hidden: true });
  const browse = element({ disabled: true, hasAttribute: (name) => name === 'data-path-input-browsable' });
  const fields = {
    '[data-preview-mode="album_folders"]': albumFolders,
    '[data-preview-mode="custom"]': custom,
    '[data-preview-path]': pathInput,
    '[data-preview-save]': save,
    '[data-preview-cancel]': cancel,
    '[data-preview-retry]': retry,
    '[data-preview-status]': status,
    '[data-preview-error]': error,
    '[data-preview-counts]': element({ hidden: true }),
    '[data-path-input-browse]': browse,
    '[data-preview-failure]': element({ hidden: true }),
  };
  const form = element();
  form.querySelector = selector => fields[selector] || null;
  form.querySelectorAll = selector => selector === '[data-preview-mode]' ? [albumFolders, custom] : [];
  const fetches = [];
  const polls = [];
  const dialogs = [];
  const responses = [initial];
  const context = vm.createContext({
    console,
    document: {
      readyState: 'loading',
      addEventListener() {},
      querySelector: selector => selector === '[data-admin-server]' ? form : null,
    },
    window: { confirm: () => { throw new Error('the browser confirm() is never used'); }, ButtonComponent: require('../../../music_app/static/js/button-component.js') },
    showAppFormDialog: async (options) => { dialogs.push(options); return options.onSubmit(); },
    setTimeout(callback, delay) { polls.push({ callback, delay }); return polls.length; },
    clearTimeout() {},
    fetch: async (url, options = {}) => {
      fetches.push({ url, options });
      const payload = responses.shift() || initial;
      return { ok: true, status: options.method === 'PUT' ? 202 : 200, json: async () => payload };
    },
  });
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  return { context, form, albumFolders, custom, pathInput, save, cancel, retry, status, error, browse, fetches, polls, dialogs };
}

const settleController = () => new Promise(resolve => setImmediate(resolve));

async function mount(ui, options) {
  const cleanup = ui.context.window.AlbumHavenMountAdminServer(ui.context.document, options);
  assert.equal(typeof cleanup, 'function');
  await settleController();
  return cleanup;
}

test('the saved choice shows settled and a choice made here animates (FTC-PREVIEW-STORAGE-001)', async () => {
  const ui = runtime({ mode: 'custom', active_root: 'D:/Previews', operation_state: 'idle' });
  ui.context.window.AlbumHavenMountAdminServer(ui.context.document);
  await settleController();
  assert.equal(ui.custom.checked, true);
  assert.equal(ui.custom.dataset.uiRadioRestored, '');
  assert.equal(ui.albumFolders.dataset.uiRadioRestored, '');
  ui.custom.checked = false;
  ui.albumFolders.checked = true;
  ui.albumFolders.listeners.get('change')();
  assert.equal('uiRadioRestored' in ui.albumFolders.dataset, false);
  assert.equal('uiRadioRestored' in ui.custom.dataset, false);
});

test('save stays disabled until a valid unsaved choice exists', async () => {
  const ui = runtime({
    mode: 'album_folders', revision: 4, operation_state: 'idle',
    total_count: 0, completed_count: 0, failed_count: 0, total_bytes: 0,
    inventory_count: 17, inventory_bytes: 4096,
  });

  const cleanup = ui.context.window.AlbumHavenMountAdminServer(ui.context.document);
  assert.equal(ui.save.disabled, true);
  await settleController();
  assert.equal(ui.save.disabled, true, 'the saved choice is not a change');
  const counts = ui.form.querySelector('[data-preview-counts]');
  assert.equal(counts.hidden, false);
  assert.equal(counts.textContent, '17 previews · 4.0 KB stored');

  ui.albumFolders.checked = false;
  ui.custom.checked = true;
  await ui.custom.listeners.get('change')();
  assert.equal(ui.pathInput.value, '', 'a special path is never filled in silently');
  assert.equal(ui.save.disabled, true, 'a special path without a folder cannot be saved');
  ui.pathInput.value = '   ';
  ui.pathInput.listeners.get('input')();
  assert.equal(ui.save.disabled, true);
  ui.pathInput.value = 'D:\Previews';
  ui.pathInput.listeners.get('input')();
  assert.equal(ui.save.disabled, false);

  ui.custom.checked = false;
  ui.albumFolders.checked = true;
  await ui.albumFolders.listeners.get('change')();
  assert.equal(ui.save.disabled, true, 'returning to the saved choice disables Save again');
  cleanup();
});

test('mode choice controls the server-path field and save payload', async () => {
  const ui = runtime({
    mode: 'album_folders', active_root: null, revision: 4,
    operation_state: 'idle', total_count: 12, completed_count: 0,
    failed_count: 0, total_bytes: 2048, completed_bytes: 0,
    suggested_path: 'C:\\Users\\Owner\\Documents\\Album Haven\\Generated Previews',
  });
  await mount(ui);

  assert.equal(ui.pathInput.disabled, true);
  ui.albumFolders.checked = false;
  ui.custom.checked = true;
  await ui.custom.listeners.get('change')();
  assert.equal(ui.pathInput.disabled, false);
  // Owner (11-09, UI-8): the proposed folder is the field's value, so Save is ready at once.
  assert.equal(ui.pathInput.value, 'C:\\Users\\Owner\\Documents\\Album Haven\\Generated Previews');
  assert.equal(ui.save.disabled, false);
  // UI-7: the browse button rendered with aria-disabled="true" is enabled for real, not only its property.
  assert.equal(ui.browse.disabled, false);
  assert.equal(ui.browse['aria-disabled'], 'false');

  ui.custom.checked = false;
  ui.albumFolders.checked = true;
  await ui.albumFolders.listeners.get('change')();
  assert.equal(ui.pathInput.disabled, true);
  assert.equal(ui.pathInput.value, '');
  ui.albumFolders.checked = false;
  ui.custom.checked = true;
  await ui.custom.listeners.get('change')();

  ui.pathInput.value = 'D:\\Album previews';
  ui.pathInput.listeners.get('input')();
  await ui.form.listeners.get('submit')({ preventDefault() {} });
  const request = ui.fetches.at(-1);
  assert.equal(request.url, '/admin/server/preview-storage');
  assert.equal(request.options.method, 'PUT');
  assert.deepEqual(JSON.parse(request.options.body), {
    mode: 'custom', path: 'D:\\Album previews', expected_revision: 4, confirmed: true,
  });
  // Owner (11-09): the app's own dialog asks, never the browser's confirm(); Cancel moves nothing.
  assert.equal(ui.dialogs.length, 1);
  assert.equal(ui.dialogs[0].title, 'Move album previews');
  assert.equal(ui.dialogs[0].submitLabel, 'Move previews');
  const sent = ui.fetches.length;
  ui.save.disabled = false;
  ui.context.showAppFormDialog = async () => null;
  await ui.form.listeners.get('submit')({ preventDefault() {} });
  assert.equal(ui.fetches.length, sent, 'cancelled: no request');
});

test('active relocation polls a bounded status request and exposes cancel', async () => {
  const ui = runtime({
    mode: 'album_folders', revision: 7, operation_state: 'running',
    operation_id: 'operation-1', total_count: 10, completed_count: 4,
    failed_count: 0, total_bytes: 1000, completed_bytes: 400,
    suggested_path: 'C:\\Previews',
  });
  const cleanup = await mount(ui);

  assert.equal(ui.cancel.hidden, false);
  assert.equal(ui.retry.hidden, true);
  assert.match(ui.form.querySelector('[data-preview-counts]').textContent, /4 of 10 moved · 0 failed/);
  assert.equal(ui.save.disabled, true);
  assert.equal(ui.polls.length, 1);
  assert.equal(ui.polls[0].delay, 2000);

  await ui.cancel.listeners.get('click')();
  assert.equal(ui.fetches.at(-1).url, '/admin/server/preview-storage/cancel');
  assert.equal(ui.fetches.at(-1).options.method, 'POST');
  cleanup();
});

test('failed terminal relocation exposes retry without continued polling', async () => {
  const ui = runtime({
    mode: 'custom', active_root: 'C:\\Previews', revision: 8,
    operation_state: 'failed', operation_id: 'operation-1',
    total_count: 10, completed_count: 8, failed_count: 2,
    total_bytes: 1000, completed_bytes: 800,
    failure_summary: [{ item_id: 4, error: 'Target disk is full' }],
    suggested_path: 'C:\\Previews',
  });
  await mount(ui);

  assert.equal(ui.retry.hidden, false);
  assert.equal(ui.cancel.hidden, true);
  assert.match(ui.form.querySelector('[data-preview-counts]').textContent, /1000 B/);
  assert.equal(ui.form.querySelector('[data-preview-failure]').hidden, false);
  assert.match(ui.form.querySelector('[data-preview-failure]').textContent, /Target disk is full/);
  assert.equal(ui.polls.length, 0);
  await ui.retry.listeners.get('click')();
  assert.equal(ui.fetches.at(-1).url, '/admin/server/preview-storage/retry');
});

test('completed relocation with failures permits choosing a new destination', async () => {
  const ui = runtime({
    mode: 'album_folders', requested_mode: 'album_folders', revision: 9,
    operation_state: 'completed_with_failures', operation_id: 'operation-1',
    total_count: 10, completed_count: 9, failed_count: 1,
    total_bytes: 1000, completed_bytes: 900,
    failure_summary: [{ item_id: 4, error: 'Source preview disappeared' }],
    suggested_path: 'C:\\Previews',
  });
  await mount(ui);

  assert.equal(ui.albumFolders.disabled, false);
  assert.equal(ui.custom.disabled, false);
  assert.equal(ui.retry.hidden, false);

  ui.albumFolders.checked = false;
  ui.custom.checked = true;
  await ui.custom.listeners.get('change')();
  assert.equal(ui.pathInput.disabled, false);
  ui.pathInput.value = 'E:\Previews';
  ui.pathInput.listeners.get('input')();
  assert.equal(ui.save.disabled, false);
});

test('folder browse fills the special path and is disabled for album folders', async () => {
  const ui = runtime({
    mode: 'album_folders', revision: 3, operation_state: 'idle',
    total_count: 0, completed_count: 0, failed_count: 0, suggested_path: 'C:\Previews',
  });
  const chosen = [];
  await mount(ui, { chooseFolder: async settings => { chosen.push(settings.title); return 'F:/Album previews'; } });

  assert.equal(ui.browse.disabled, true, 'album folders keep the folder picker disabled');
  ui.albumFolders.checked = false;
  ui.custom.checked = true;
  await ui.custom.listeners.get('change')();
  assert.equal(ui.browse.disabled, false);
  await ui.browse.listeners.get('click')({ preventDefault() {} });
  assert.deepEqual(chosen, ['Choose server folder']);
  assert.equal(ui.pathInput.value, 'F:/Album previews');
  assert.equal(ui.save.disabled, false);
});

test('canceled relocation offers resume so moved bytes can be reconciled', async () => {
  const ui = runtime({
    mode: 'album_folders', requested_mode: 'custom', requested_root: 'C:\\Previews',
    revision: 8, operation_state: 'canceled', operation_id: 'operation-1',
    total_count: 10, completed_count: 4, failed_count: 0,
    total_bytes: 1000, completed_bytes: 400, suggested_path: 'C:\\Previews',
  });
  await mount(ui);

  assert.equal(ui.retry.hidden, false);
  assert.equal(ui.retry.textContent, 'Resume move');
  assert.equal(ui.save.disabled, true);
  assert.equal(ui.custom.disabled, true);
  assert.equal(ui.polls.length, 0);
});

test('active relocation retries polling after a transient status failure', async () => {
  const state = {
    mode: 'album_folders', revision: 7, operation_state: 'running',
    operation_id: 'operation-1', total_count: 10, completed_count: 4,
    failed_count: 0, total_bytes: 1000, completed_bytes: 400,
    suggested_path: 'C:\\Previews',
  };
  const ui = runtime(state);
  let requests = 0;
  const request = async () => {
    requests += 1;
    if (requests === 2) throw new Error('Temporary network failure');
    return { ok: true, status: 200, json: async () => state };
  };
  const cleanup = await mount(ui, { request });

  assert.equal(ui.polls.length, 1);
  await ui.polls[0].callback();
  assert.equal(ui.polls.length, 2);
  cleanup();
});

function watchRecoveryRuntime(responses) {
  const toggle = element({ checked: true, disabled: true });
  const error = element({ hidden: true });
  error.querySelector = () => null;
  const section = element();
  section.querySelector = selector => ({
    '[data-watch-recovery-switch]': toggle,
    '[data-watch-recovery-error]': error,
  })[selector] || null;
  toggle.removeEventListener = name => toggle.listeners.delete(name);
  const form = element({ dataset: { csrfToken: 'csrf-1' } });
  form.querySelector = () => element();
  form.querySelectorAll = () => [element(), element()];
  const root = {
    querySelector: selector => ({ '[data-admin-server]': form, '[data-watch-recovery]': section })[selector] || null,
  };
  const fetches = [];
  const queue = [...responses];
  const context = vm.createContext({
    console,
    document: { readyState: 'loading', addEventListener() {}, querySelector: () => null },
    window: { confirm: () => true, ButtonComponent: require('../../../music_app/static/js/button-component.js') },
    setTimeout() { return 1; },
    clearTimeout() {},
  });
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  const request = async (url, options = {}) => {
    fetches.push({ url, options });
    if (url !== '/admin/server/library-watch-recovery') {
      return { ok: true, status: 200, json: async () => ({ revision: 1, mode: 'album_folders' }) };
    }
    const next = queue.shift();
    return { ok: next.ok !== false, status: next.status || 200, json: async () => next.body };
  };
  const dispose = context.window.AlbumHavenMountAdminServer(root, { request });
  return { toggle, error, fetches, dispose };
}

test('Library watcher switch shows the saved setting and saves a change with CSRF', async () => {
  const ui = watchRecoveryRuntime([
    { body: { automatic_recovery: false, watcher_status: 'healthy' } },
    { body: { automatic_recovery: true, watcher_status: 'healthy' } },
  ]);
  await settleController();

  assert.equal(ui.toggle.checked, false);
  assert.equal(ui.toggle.disabled, false);

  ui.toggle.checked = true;
  await ui.toggle.listeners.get('change')();

  const put = ui.fetches.find(call => call.options.method === 'PUT');
  assert.equal(put.url, '/admin/server/library-watch-recovery');
  assert.equal(put.options.headers['X-Album-Haven-CSRF'], 'csrf-1');
  assert.deepEqual(JSON.parse(put.options.body), { automatic_recovery: true });
  assert.equal(ui.toggle.checked, true);
  assert.equal(ui.toggle.disabled, false);
  ui.dispose();
  assert.equal(ui.toggle.listeners.has('change'), false);
});

test('Library watcher switch reverts and explains a failed save', async () => {
  const ui = watchRecoveryRuntime([
    { body: { automatic_recovery: true } },
    { ok: false, status: 503, body: { detail: 'The library watcher setting could not be saved.' } },
  ]);
  await settleController();

  ui.toggle.checked = false;
  await ui.toggle.listeners.get('change')();

  assert.equal(ui.toggle.checked, true);
  assert.equal(ui.toggle.disabled, false);
  assert.equal(ui.error.hidden, false);
  assert.equal(ui.error.textContent, 'The library watcher setting could not be saved.');
});

test('folder browse stays disabled without the browse permission', async () => {
  const ui = runtime({ mode: 'custom', requested_root: 'C:/Previews', revision: 2, operation_state: 'idle' });
  ui.browse.hasAttribute = () => false;
  await mount(ui);
  assert.equal(ui.custom.checked, true);
  assert.equal(ui.pathInput.disabled, false);
  assert.equal(ui.browse.disabled, true);
});

test('an unfinished move shows where previews live now and why the switch has not happened', async () => {
  // Owner (11-10): "what do you mean it never did?" Special path looked chosen while previews still lived in
  // the album folders, because 148 files failed and the move never switched.
  const ui = runtime({
    mode: 'album_folders', active_root: null,
    requested_mode: 'custom', requested_root: 'C:\Users\Owner\Documents\Album Haven\Generated Previews',
    revision: 12, operation_state: 'completed_with_failures', operation_id: 'operation-2',
    total_count: 14310, completed_count: 14162, failed_count: 148,
    total_bytes: 1000, completed_bytes: 900,
    cache_cleanup: { cleaned_count: 14058, kept_count: 2, left_count: 1 },
    suggested_path: 'C:\Previews',
  });
  await mount(ui);

  // Owner (11-10): the requested option stays chosen after a reload; the note says it is not finished.
  assert.equal(ui.custom.checked, true);
  assert.equal(ui.albumFolders.checked, false);
  assert.equal(ui.pathInput.value, 'C:\Users\Owner\Documents\Album Haven\Generated Previews');
  assert.equal(ui.status.hidden, false);
  assert.equal(ui.status.textContent,
    "Moving to C:\Users\Owner\Documents\Album Haven\Generated Previews: 148 files failed. The switch happens after they're retried.");
  assert.equal(ui.retry.hidden, false);
  assert.equal(ui.retry.textContent, 'Retry failed files');
  // Owner (11-09): the move reports the album folders' .album-haven folders it cleaned, kept and left.
  assert.match(ui.form.querySelector('[data-preview-counts]').textContent,
    / · cleaned up 14058 cache folders · 2 kept \(they hold other files\) · 1 left for later \(drive unavailable\)$/);
});

const unfinishedMove = (overrides = {}) => ({
  mode: 'album_folders', active_root: null, requested_mode: 'custom', requested_root: 'C:\Previews',
  revision: 12, operation_state: 'completed_with_failures', operation_id: 'operation-2',
  total_count: 14310, completed_count: 14162, failed_count: 148, total_bytes: 1000, completed_bytes: 900,
  suggested_path: 'C:\Previews', ...overrides,
});

test('Retry failed files reacts at once and the note waits only for the click', async () => {
  // Owner (11-10): "I clicked Retry failed files - but saw no reaction"; then "I don't think I need a separate info
  // message ... after retry is clicked remove it". The button shows it is working, the summary line carries the
  // progress, and the note is gone once Retry is clicked.
  const ui = runtime(unfinishedMove());
  let answerRetry;
  const answers = [];
  const request = async (url) => {
    if (url.endsWith('/retry')) return new Promise((resolve) => { answerRetry = resolve; });
    const payload = answers.shift() || unfinishedMove();
    return { ok: true, status: 200, json: async () => payload };
  };
  await mount(ui, { request });
  assert.equal(ui.status.hidden, false, 'the note asks for Retry');

  const clicked = ui.retry.listeners.get('click')();
  assert.equal(ui.retry.disabled, true);
  assert.equal(ui.retry['aria-busy'], 'true', 'the shared Button shows it is working');
  assert.equal(ui.status.hidden, true, 'the note goes once Retry is clicked');

  answerRetry({ ok: true, status: 202, json: async () => unfinishedMove({ operation_state: 'running', completed_count: 14200, failed_count: 0 }) });
  await clicked;
  assert.equal(ui.status.hidden, true);
  assert.match(ui.form.querySelector('[data-preview-counts]').textContent, /14200 of 14310 moved/);

  answers.push(unfinishedMove({
    mode: 'custom', active_root: 'C:\Previews', requested_mode: null, requested_root: null,
    operation_state: 'completed', completed_count: 14310, failed_count: 0, regenerate_later_count: 148,
  }));
  await ui.polls.at(-1).callback();
  await settleController();
  assert.equal(ui.status.hidden, true, 'no separate success note');
  assert.match(ui.form.querySelector('[data-preview-counts]').textContent, /14162 of 14310 moved · 148 to be regenerated · 0 failed/);
  assert.equal(ui.custom.checked, true);
  assert.equal(ui.retry.hidden, true);
});

test('a refused retry says why and frees the button', async () => {
  const ui = runtime(unfinishedMove());
  const request = async (url) => (url.endsWith('/retry')
    ? { ok: false, status: 403, json: async () => ({ detail: 'CSRF validation failed.' }) }
    : { ok: true, status: 200, json: async () => unfinishedMove() });
  await mount(ui, { request });

  await ui.retry.listeners.get('click')();

  assert.equal(ui.error.hidden, false);
  assert.equal(ui.error.textContent, 'Your session changed. Reload the page and try again.');
  assert.equal(ui.retry.disabled, false);
  assert.equal(ui.retry['aria-busy'], undefined);
});

test('the requested option is marked not finished until the move switches to it', async () => {
  // Owner (11-10): "User still needs to know that the option he selected is not fully done."
  const ui = runtime(unfinishedMove());
  const labels = {};
  for (const [control, text] of [[ui.albumFolders, 'Album folders'], [ui.custom, 'Special path']]) {
    labels[text] = { textContent: text, dataset: {} };
    control.parentElement = { querySelector: () => labels[text] };
    control.getAttribute = (name) => (name === 'data-preview-mode' ? control.value : null);
  }
  const answers = [];
  const request = async () => ({ ok: true, status: 200, json: async () => answers.shift() || unfinishedMove() });
  await mount(ui, { request });
  assert.equal(labels['Special path'].textContent, 'Special path (not finished)');
  assert.equal(labels['Album folders'].textContent, 'Album folders');

  answers.push(unfinishedMove({ mode: 'custom', active_root: 'C:\Previews', requested_mode: null, requested_root: null,
    operation_state: 'completed', failed_count: 0 }));
  // A reload after the switch: the option is finished.
  ui.context.window.AlbumHavenMountAdminServer(ui.context.document, { request });
  await settleController();
  assert.equal(labels['Special path'].textContent, 'Special path');
});

const ok = body => ({ ok: true, status: 200, json: async () => body });
const RUN_PLAN = { kind: 'albums', waiting: 30, low_usd: 0.15, high_usd: 0.5, measured: true, least_limit_usd: 17 };
const planned = (kind, waiting, changes = {}) => ({ ...RUN_PLAN, kind, waiting, ...changes });
const PLANS = [RUN_PLAN, planned('new_albums', 0), planned('deep_search', 0), planned('independent_look', 0), planned('tags', 0), planned('genres', 0),
  ...['unmatched', 'doubtful_matches', 'extra_tracks', 'genres'].map(name => planned(`again_${name}`, 0))];
const group = (waiting, changes = {}) => ({ albums: waiting, albums_searched: 0, albums_waiting: waiting, free: 0, changed: 0, again: 0, artists: 0, artists_searched: 0, artists_waiting: 0, ...changes });
const NOT_RUN = { state: 'none', starts_at: null, items: 0, finished: 0, used_usd: 0 };
const firstRuns = changes => ({ unmatched: NOT_RUN, extra_tracks: NOT_RUN, doubtful_matches: NOT_RUN, genres: NOT_RUN, ...changes });
const GROUPS = { unmatched: group(30), doubtful_matches: group(12), extra_tracks: group(1), genres: group(0) };
const research = changes => ({ enabled: true, automatic: false, first_runs: firstRuns(), cap_usd: 200, keys: [], notices: [], unmatched: true, doubtful_matches: false, extra_tracks: false, second_search: false, genres: false, genres_checking: false, genres_checked: 0, genres_waiting: 0,
  groups: GROUPS, plans: PLANS, runs: [], ...changes });

// An element of the tab as the script uses it: its parts are made when they are first asked for.
function tabElement(initial = {}) {
  const parts = new Map();
  const made = element({ hidden: false, attributes: {}, style: { setProperty(name, value) { this[name] = value; } },
    querySelector(selector) {
      if (selector === '.on-page-alert__message') return null;
      if (selector === '.ui-button__content') return made;
      if (!parts.has(selector)) parts.set(selector, tabElement());
      return parts.get(selector);
    },
    toggleAttribute(name, on) { made.attributes[name] = on; },
    scrollIntoView() { made.wasShown = true; },
    ...initial });
  return made;
}

// The tab's section, listening for the clicks on its buttons as the page's does.
function enhancementSection() {
  const found = new Map();
  const tiles = ['Claude key 1', 'Claude key 2', 'OpenAI key 1'].map(aiKey => tabElement({ dataset: { aiKey } }));
  const runs = tabElement({ rows: [], replaceChildren(...rows) { this.rows = rows; this.textContent = ''; } });
  const section = tabElement({
    querySelector(selector) {
      if (selector === '[data-ai-runs]') return runs;
      if (!found.has(selector)) {
        const [, name, value] = /^\[data-([a-z-]+)(?:="(.+)")?\]$/.exec(selector);
        const key = name.replace(/-(\w)/g, (_match, letter) => letter.toUpperCase());
        found.set(selector, tabElement({ dataset: value ? { [key]: value } : {}, hidden: /error|notice|again/.test(name) }));
      }
      return found.get(selector);
    },
    querySelectorAll: () => tiles,
  });
  return { section, tiles, runs };
}

// The Enhancement tab as the page mounts it. ``answers``: what GET says, in turn; ``dialog``: what the owner does in it.
async function enhancementTab(answers, { saved = ok({}), dialog = async () => null } = {}) {
  const { section, tiles, runs } = enhancementSection();
  const at = (name, value) => section.querySelector(value === undefined ? `[data-${name}]` : `[data-${name}="${value}"]`);
  const form = element({ dataset: { csrfToken: 'csrf-1' } });
  form.querySelector = () => element();
  form.querySelectorAll = () => [element(), element()];
  const context = vm.createContext({
    console,
    document: { readyState: 'loading', addEventListener() {}, querySelector: () => null,
      createElement: () => ({ children: [], html: '', append(child) { this.children.push(child); }, insertAdjacentHTML(_place, html) { this.html += html; } }) },
    window: { confirm: () => true, ButtonComponent: require('../../../music_app/static/js/button-component.js') },
    setTimeout() { return 1; },
    clearTimeout() {},
  });
  vm.runInContext(fs.readFileSync(path.join(path.dirname(sourcePath), 'runtime', 'alert-components.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  const sent = [];
  const queue = [...answers];
  const request = async (url, options = {}) => {
    if (options.method) { sent.push({ url, method: options.method, csrf: options.headers['X-Album-Haven-CSRF'], body: JSON.parse(options.body) }); return saved; }
    return url === '/admin/server/album-research' ? (queue.length > 1 ? queue.shift() : queue[0]) : ok({ revision: 1, mode: 'album_folders' });
  };
  const dispose = context.window.AlbumHavenMountAdminServer({ querySelector: selector => (
    { '[data-admin-server]': form, '[data-album-research]': section })[selector] || null }, { request, openDialog: dialog });
  await settleController();
  return {
    at, sent, tiles, section, dispose,
    text: (name, value) => (at(name, value).hidden ? null : at(name, value).textContent),
    numbers: name => ['albums', 'searched', 'left', 'cost'].map(column => String(at('ai-number', `${name}:${column}`).textContent)),
    runs: () => runs.rows.map(row => row.children[0].textContent), runRows: () => runs.rows, runText: () => runs.textContent,
    async click(button) { await section.listeners.get('click')({ target: { closest: () => button } }); await settleController(); },
    async change(toggle, checked) { toggle.checked = checked; await toggle.listeners.get('change')(); await settleController(); },
  };
}
// The dialog the owner sees and approves as it is suggested.
const approving = seen => async options => {
  seen.push(options);
  return options.onSubmit({ querySelector: selector => ({ value: new RegExp(`${selector.slice(1, -1)}[^>]*value="(\\d+)"`).exec(options.contentHtml)[1] }) });
};
const AI_OFF = 'Turn on "AI enhancement of search results" first.';
const GROUP_OFF = 'Switch Search on for this group first.';
const NO_KEY = 'Add an API key to the server first.';

test('every key the server can have has its tile: what it spent, why it rests, or that it is not there', async () => {
  const key = (name, spent, reason = null) => ({ name, spent_usd: spent, call_count: 3, paused_reason: reason, paused_until: reason && '2027-01-15T12:00:00+00:00' });
  const page = await enhancementTab([ok(research({ keys: [key('Claude key 1', 150, 'capped'), key('OpenAI key 1', 1.234)] }))]);
  const shown = page.tiles.map(tile => [tile.dataset.usageState, tile.querySelector('[data-usage-amount]').textContent, tile.style['--usage-share']]);
  assert.deepEqual(shown, [['paused', '$150.00', '75%'], ['absent', '', '0%'], ['open', '$1.23', '1%']]);
  const notes = page.tiles.map(tile => tile.querySelector('[data-usage-note]').textContent);
  assert.match(notes[0], /^spent of the \$200 a month\. Rests until .*15.*: monthly limit reached\.$/);
  assert.deepEqual(notes.slice(1), ['Not on this server.', 'spent of the $200 a month']);
  assert.equal(page.text('ai-notices'), null);

  const paused = await enhancementTab([ok(research({ keys: [key('Claude key 1', 5, 'out_of_credit')] }))]);
  assert.equal(paused.text('ai-notices'), 'Paid searches are paused: no key can be used now.');
  const told = await enhancementTab([ok(research({ keys: [key('Claude key 1', 200, 'capped')], notices: ['Claude has reached this month\'s limit. It resets on 2027-01-01 12:00 UTC.'] }))]);
  assert.match(told.text('ai-notices'), /^Claude has reached this month's limit\. It resets on .+ at .+\.$/);
  assert.doesNotMatch(told.text('ai-notices'), /UTC|2027-01-01/);
});

test('the steps count every album once, and one sentence says how the numbers belong together', async () => {
  const groups = { ...GROUPS, unmatched: group(200, { albums: 279, free: 50, albums_searched: 29 }), doubtful_matches: group(20, { albums: 900, free: 836, albums_searched: 40, changed: 4 }), extra_tracks: group(5) };
  const page = await enhancementTab([ok(research({ groups, free_waiting: { in_line: 870, copies: 4, matching: 1, discogs: 7, deezer: 4 } }))]);
  const steps = Object.fromEntries(['in_line', 'matching', 'discogs', 'linked_pages', 'page_lists', 'deezer', 'paid'].map(step => [step, Number(page.at('step-flow', step).querySelector('[data-step-flow-count]').textContent)]));
  assert.deepEqual(steps, { in_line: 874, matching: 1, discogs: 7, linked_pages: 0, page_lists: 0, deezer: 4, paid: 225 });
  assert.equal(page.at('step-flow', 'linked_pages').attributes['data-step-flow-empty'], true);
  assert.equal(page.at('step-flow', 'paid').attributes['data-step-flow-empty'], false);
  assert.equal(page.text('ai-sum'), '1184 albums are not settled: 279 not found, 900 not surely matched, 5 with extra tracks. '
    + 'Of these, 886 are still in the free searches, 225 are ready for the paid search and 73 were already searched.');
  assert.equal(886 + 225 + 73, 1184);
  const none = await enhancementTab([ok(research({ groups: { ...GROUPS, unmatched: group(0), doubtful_matches: group(0), extra_tracks: group(0) } }))]);
  assert.equal(none.text('ai-sum'), 'Every album is matched. Nothing is left to search.');
});

test('the free searches are repeated without AI or a key, and say why they cannot be', async () => {
  const page = await enhancementTab([ok(research({ enabled: false, discogs_matched: 1, discogs_open: 7, without_lengths: 2 }))]);
  const again = page.at('free-search-again');
  assert.equal(again.disabled, false);
  assert.equal(page.text('ai-why', 'free'), 'Asks every free site once more about the albums not found. Costs nothing.');
  assert.equal(page.text('ai-free-found'), 'Discogs settled 1 album and has 7 more that are not proven to be the same. 2 albums were confirmed by a release without track lengths.');
  await page.click(again);
  assert.deepEqual(page.sent, [{ url: '/admin/server/album-research/free-steps', method: 'POST', csrf: 'csrf-1', body: {} }]);
  const none = await enhancementTab([ok(research({ groups: { ...GROUPS, unmatched: group(0) } }))]);
  assert.equal(none.at('free-search-again').disabled, true);
  assert.equal(none.text('ai-why', 'free'), 'Repeat free searches: every album is found.');
});

test('a site\'s list is explained in plain words, and only while something is wrong with it', async () => {
  const site = { site: 'lists.example', files_total: 3, files_read: 3, rests_until: null };
  const notice = async (changes) => {
    const page = await enhancementTab([ok(research({ page_lists: [{ ...site, ...changes }] }))]);
    return [page.text('page-list-notice'), page.at('page-list-again').hidden];
  };
  const what = 'lists.example is a free music site. The app looks an album up in the site\'s own list of albums. ';
  assert.deepEqual(await notice({ state: 'loaded' }), [null, true]);
  assert.deepEqual(await notice({ state: 'not_loaded', files_total: 0, files_read: 0 }), [`${what}That list is not on this server yet, so this step is skipped. Whoever runs the server loads it with scripts/load_album_page_list.py.`, true]);
  assert.deepEqual(await notice({ state: 'loading', files_read: 1 }), [`${what}That list is being loaded: 1 of 3 files. Albums wait for it.`, true]);
  assert.deepEqual(await notice({ state: 'refused', files_total: 0, files_read: 0 }), [`${what}The site turned the app away, so this step is skipped.`, true]);
  assert.match((await notice({ state: 'loaded', rests_until: '2027-01-15T12:00:00+00:00' }))[0], /The app asks again after .*15.*, and the albums on its list wait until then\.$/);

  const page = await enhancementTab([ok(research({ page_lists: [{ ...site, state: 'refused' }] })), ok(research({ page_lists: [{ ...site, state: 'loaded' }] }))]);
  assert.match(page.text('page-list-notice'), / Try again asks it for one page to see whether it lets the app in now\.$/);
  const again = page.at('page-list-again');
  assert.deepEqual([again.hidden, again.disabled, again.textContent], [false, false, 'Try lists.example again']);
  await page.click(again);
  assert.deepEqual(page.sent, [{ url: '/admin/server/album-research/page-lists/try-again', method: 'POST', csrf: 'csrf-1', body: { site: 'lists.example' } }]);
  assert.deepEqual([again.hidden, page.text('page-list-notice')], [true, null]);
});

test('a group\'s numbers add up, and its cost is for those not searched yet', async () => {
  const groups = { ...GROUPS, unmatched: group(200, { albums: 1097, albums_searched: 800, free: 57, changed: 40, again: 700, artists: 640, artists_searched: 500, artists_waiting: 140 }),
    genres: group(7, { albums: 9, albums_searched: 2, artists: 4, artists_searched: 1, artists_waiting: 3 }) };
  const page = await enhancementTab([ok(research({ groups, genres: true, genres_checking: true, genres_checked: 400, plans: [...PLANS.filter(plan => plan.kind !== 'genres'), planned('genres', 8, { low_usd: 0.06, high_usd: 0.06, measured: false })] }))]);
  assert.deepEqual(page.numbers('unmatched'), ['1097', '840', '257', 'about $38.55 to $128.50']);
  assert.equal(page.at('ai-number', 'unmatched:numbers').textContent, '1097 albums: 840 searched, 257 not yet. To search the rest: about $38.55 to $128.50.');
  assert.equal(page.text('ai-artists', 'unmatched'), 'The same question also asks about 140 artists MusicBrainz does not have, at no extra cost.');
  assert.equal(page.text('ai-why', 'unmatched'), '57 of the rest are still in the free searches. 40 changed since they were searched.');
  assert.deepEqual(page.numbers('genres'), ['9', '2', '7', 'about $0.42 (a first guess)']);
  assert.equal(page.text('ai-artists', 'genres'), 'Also 4 artists, 3 not asked about yet.');
  assert.match(page.text('ai-why', 'genres'), /^Still looking for them: 400 albums checked so far\./);
  assert.equal(page.text('ai-artists', 'extra_tracks'), null);
});

test('a locked control says why and what unlocks it', async () => {
  const locks = page => ['unmatched', 'extra_tracks', 'doubtful_matches', 'genres'].map(name => page.text('ai-why', name));
  const buttons = (page, name) => [page.at('ai-rest', name).disabled, page.at('ai-run', `again_${name}`).disabled];
  const off = await enhancementTab([ok(research({ enabled: false }))]);
  assert.deepEqual(locks(off), Array(4).fill(AI_OFF));
  for (const name of ['new_albums', 'second_search', 'deep_search', 'independent_look', 'tags']) assert.equal(off.text('ai-why', name), AI_OFF, name);
  for (const name of ['album-research-unmatched', 'album-research-extra', 'album-research-doubtful', 'album-research-genres', 'ai-new-albums', 'album-research-second-search']) assert.equal(off.at(name).disabled, true, name);
  assert.deepEqual([off.at('ai-enabled').checked, off.at('ai-enabled').disabled, off.at('album-research-unmatched').checked], [false, false, true]);
  assert.deepEqual(buttons(off, 'unmatched'), [true, true]);

  const on = await enhancementTab([ok(research())]);
  assert.deepEqual(locks(on), ['Search again: nothing was searched yet.', GROUP_OFF, GROUP_OFF, GROUP_OFF]);
  assert.deepEqual([buttons(on, 'unmatched'), buttons(on, 'doubtful_matches')], [[false, true], [true, true]]);
  assert.equal(on.text('ai-why', 'deep_search'), 'Nothing waits for it.');
  assert.match(on.text('ai-why', 'new_albums'), /^Searches that start by themselves are turned off on this server\./);
  assert.doesNotMatch(on.text('ai-why', 'new_albums'), /ALBUM_HAVEN|_ENABLED/);

  const noKey = await enhancementTab([ok(research({ automatic: true, plans: PLANS.map(plan => ({ ...plan, least_limit_usd: null })) }))]);
  assert.deepEqual([noKey.text('ai-why', 'unmatched'), noKey.text('ai-why', 'new_albums'), noKey.text('ai-why', 'tags')], [NO_KEY, NO_KEY, NO_KEY]);

  const why = async (numbers, changes = {}) => (await enhancementTab([ok(research({ groups: { ...GROUPS, unmatched: group(0, numbers) }, ...changes }))])).text('ai-why', 'unmatched');
  assert.equal(await why({ albums: 5, albums_searched: 5 }), 'Search the rest: nothing is left. Search again: every searched album has a proven result.');
  assert.equal(await why({ albums: 7, albums_searched: 5, again: 2, free: 2 }), 'Search the rest: the 2 albums left are still in the free searches.');
  const running = { kind: 'albums', state: 'running', item_limit: 12, items: 12, finished: 3, cost_limit_usd: 20, used_usd: 1.5 };
  assert.match(await why({ albums: 9, albums_waiting: 9, again: 1 }, { runs: [running] }), /^Search the rest: a search is running\. The next one can start when it ends\.$/);
});

test('searching the rest of a group asks for its limits first and covers that group alone', async () => {
  const seen = [];
  const page = await enhancementTab([ok(research({ doubtful_matches: true }))], { dialog: approving(seen) });
  await page.click(page.at('ai-rest', 'doubtful_matches'));
  assert.equal(seen[0].title, 'Search the rest: albums not surely matched');
  assert.match(seen[0].description, /12 wait: about \$1\.80 to \$6\.00 for all/);
  assert.match(seen[0].contentHtml, /name="item_limit" min="1" max="12"[^>]*value="12"/);
  assert.match(seen[0].contentHtml, /name="cost_limit_usd" min="17"[^>]*value="23"/);
  assert.deepEqual(page.sent, [{ url: '/admin/server/ai-runs', method: 'POST', csrf: 'csrf-1', body: { kind: 'albums', item_limit: 12, cost_limit_usd: 23, group: 'doubtful_matches' } }]);

  const values = { item_limit: '0', cost_limit_usd: '23' };
  const content = { querySelector: selector => ({ value: values[/name="(\w+)"/.exec(selector)[1]] }) };
  for (const [items, cost] of [['0', '23'], ['1.5', '23'], ['3', '16'], ['3', '']]) {
    Object.assign(values, { item_limit: items, cost_limit_usd: cost });
    assert.throws(() => seen[0].onSubmit(content), undefined, `${items} ${cost}`);
  }

  const cancelled = await enhancementTab([ok(research())]);
  await cancelled.click(cancelled.at('ai-rest', 'unmatched'));
  assert.deepEqual([cancelled.sent.length, cancelled.at('ai-rest', 'unmatched').disabled], [0, false]);
  await cancelled.click(cancelled.at('ai-rest', 'extra_tracks'));
  assert.equal(cancelled.sent.length, 0, 'a disabled button does nothing');

  const genres = await enhancementTab([ok(research({ genres: true, plans: [...PLANS.filter(plan => plan.kind !== 'genres'), planned('genres', 3)] }))], { dialog: approving([]) });
  await genres.click(genres.at('ai-rest', 'genres'));
  assert.deepEqual(genres.sent.map(({ body }) => body), [{ kind: 'genres', item_limit: 3, cost_limit_usd: 19 }]);
});

test('searching again is a run of its own, and never part of searching the rest', async () => {
  const seen = [];
  const groups = { ...GROUPS, unmatched: group(0, { albums: 9, albums_searched: 9, again: 7 }) };
  const page = await enhancementTab([ok(research({ groups, plans: [...PLANS.filter(plan => plan.kind !== 'again_unmatched'), planned('again_unmatched', 7)] }))], { dialog: approving(seen) });
  assert.deepEqual([page.at('ai-rest', 'unmatched').disabled, page.at('ai-run', 'again_unmatched').disabled], [true, false]);
  await page.click(page.at('ai-run', 'again_unmatched'));
  assert.match(seen[0].description, /^Asks once more about albums that were searched before/);
  assert.deepEqual(page.sent.map(({ body }) => body), [{ kind: 'again_unmatched', item_limit: 7, cost_limit_usd: 21 }]);
});

// Paid work as the Enhancement tab mounts it. ``answers``: what is stored first, and after the change; ``sent``: every
// change that was sent, wherever to, except the switch of AI itself.
async function coverChecksRuntime(answers, confirm = async () => true, name = 'cover-checks', ai = true) {
  const toggle = element();
  toggle.disabled = true;
  toggle.removeEventListener = () => {};
  const error = element();
  error.hidden = true;
  const waiting = { replaceChildren(...lines) { this.lines = lines.map(line => line.textContent); } };
  const why = element();
  const numbers = {};
  const section = { querySelector: selector => {
    const number = /^\[data-paid-number="(.+)"\]$/.exec(selector)?.[1];
    if (number) return { set textContent(text) { numbers[number] = text; } };
    return { [`[data-${name}-switch]`]: toggle, [`[data-${name}-error]`]: error, [`[data-${name}-why]`]: why, [`[data-${name}-waiting]`]: waiting }[selector];
  } };
  const { section: tab } = enhancementSection();
  const aiSwitch = tab.querySelector('[data-ai-enabled]');
  const form = element({ dataset: { csrfToken: 'csrf-1' } });
  form.querySelector = () => element();
  form.querySelectorAll = () => [element(), element()];
  const context = vm.createContext({
    console,
    document: { readyState: 'loading', addEventListener() {}, querySelector: () => null, createElement: () => ({}) },
    window: { confirm: () => true, ButtonComponent: require('../../../music_app/static/js/button-component.js') },
    setTimeout() { return 1; },
    clearTimeout() {},
  });
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  const sent = [];
  const request = async (url, options = {}) => {
    if (url === '/admin/server/album-research') {
      if (options.body) ai = JSON.parse(options.body).enabled;
      return ok(options.body ? { enabled: ai } : research({ enabled: ai }));
    }
    const own = url === `/admin/server/${name}`;
    if (options.method) {
      sent.push([JSON.parse(options.body), options.headers['X-Album-Haven-CSRF'], ...(own ? [] : [url])]);
      if (own) answers.shift();
    }
    return ok(own ? answers[0] : { revision: 1, mode: 'album_folders' });
  };
  context.window.AlbumHavenMountAdminServer({ querySelector: selector => (
    { '[data-admin-server]': form, [`[data-${name}]`]: section, '[data-album-research]': tab })[selector] || null }, { request, confirm });
  await settleController();
  return { toggle, waiting, why, numbers, error, sent, async switchAi(on) {
    aiSwitch.checked = on;
    await aiSwitch.listeners.get('change')();
    await settleController();
  } };
}

const NO_EXISTING_COVERS = { albums: 0, unread: 0, unjudged: 0, wrong: 0, answered: 0, wrong_share: null };
const COVERS_WAIT = { available: true, enabled: false, missing: 149, unsettled: 1, asked: 0, existing: NO_EXISTING_COVERS, expected_usd: 21.5, highest_usd: 310.4,
  expected_by_group: { missing: 21.36, unsettled: 0.14, asked: 0, existing: 0 }, approval: null, offer: { albums: 150, cost_limit_usd: 33 } };
const EDITIONS_WAIT = { available: true, has_key: true, enabled: false, albums: 12, pictures: 19, being_read: 1, expected_usd: 0.04, approval: null,
  offer: { albums: 12, cost_limit_usd: 1 } };
const TITLES_WAIT = { available: true, enabled: false, waiting: 40, expected_usd: 0.004, approval: null, offer: { albums: 40, cost_limit_usd: 1 } };

test('cover checks show what is left of each group and its cost, apart from the money already spent', async () => {
  const shown = [];
  const approval = { albums: 150, albums_used: 12, cost_limit_usd: 33, spent_usd: 1.5 };
  const ui = await coverChecksRuntime([COVERS_WAIT, { ...COVERS_WAIT, enabled: true, approval }], async message => { shown.push(message); return true; });
  assert.deepEqual([ui.toggle.checked, ui.toggle.disabled, ui.why.hidden], [false, false, true]);
  assert.deepEqual(ui.numbers, {
    'missing:left': '149', 'missing:cost': 'about $21.36', 'missing:numbers': '149 left, about $21.36',
    'unsettled:left': '1', 'unsettled:cost': 'about $0.14', 'unsettled:numbers': '1 left, about $0.14',
    'asked:left': '0', 'asked:cost': '\u2013', 'asked:numbers': '0 left',
    'existing:left': '0', 'existing:cost': '\u2013', 'existing:numbers': '0 left',
    'all:left': '150', 'all:cost': 'about $21.50', 'all:numbers': '150 left, about $21.50',
  });
  assert.deepEqual(ui.waiting.lines, ['The most it can cost is $310.40, and it always stops at the limit you approve.']);
  ui.toggle.checked = true;
  await ui.toggle.listeners.get('change')();
  assert.deepEqual(shown, ['Claude checks up to 150 albums and stops at $33, whichever comes first. This costs money.']);
  assert.deepEqual(ui.sent, [[{ enabled: true, albums: 150, cost_limit_usd: 33 }, 'csrf-1']]);
  assert.equal(ui.toggle.checked, true);
  assert.equal(ui.waiting.lines.at(-1), 'Spent so far: $1.50 of $33.00, for 12 of 150 albums.');
  const ended = await coverChecksRuntime([{ ...COVERS_WAIT, approval: { ...approval, spent_usd: 29.5, used_up: 'cost' } }]);
  assert.equal(ended.waiting.lines.at(-1), 'Last approval: $29.50 of $33.00, for 12 of 150 albums. It ended because the next check could have passed the cost limit.');
});

test('cover checks say what the cost of existing covers rests on, a line each', async () => {
  const lines = async covers => (await coverChecksRuntime([{ ...COVERS_WAIT, existing: { ...NO_EXISTING_COVERS, albums: 5000, ...covers },
    expected_by_group: { ...COVERS_WAIT.expected_by_group, existing: 70 } }])).waiting.lines.slice(1);
  assert.deepEqual(await lines({ unjudged: 5000, unread: 1 }), [
    'Too few covers were checked to know how many are wrong, so the cost counts on every one being wrong.',
    '1 album still has a free comparison ahead, which can lower the cost.']);
  assert.deepEqual(await lines({ unjudged: 4988, wrong: 12, answered: 640, wrong_share: 0.0421875 }), [
    '12 albums are already known to show a wrong cover.', 'The cost counts on 4.2% wrong covers, as among the 640 checked so far.']);
  assert.deepEqual(await lines({ albums: 1, wrong: 1 }), ['1 album is already known to show a wrong cover.']);
  // The free look at existing covers starts by itself: how far it has come is told after the counts.
  const walk = async pass => (await coverChecksRuntime([{ ...COVERS_WAIT, existing_pass: { rule_version: 1, total: 4000, ...pass } }])).waiting.lines.at(-1);
  assert.equal(await walk({ walked: 150, completed_at: null }), 'The free look at existing covers has gone through 150 of 4000 albums.');
  assert.equal(await walk({ walked: 4000, completed_at: '2026-01-01T10:00:00+00:00' }), 'The free look at existing covers has gone through all 4000 albums.');
});

test('covers of other editions show their count and cost, and start only as approved', async () => {
  const shown = [];
  const confirm = async message => { shown.push(message); return true; };
  const ui = await coverChecksRuntime([EDITIONS_WAIT, { ...EDITIONS_WAIT, enabled: true }], confirm, 'edition-covers');
  assert.deepEqual(ui.numbers, { 'all:left': '12', 'all:cost': 'about $0.04', 'all:numbers': '12 left, about $0.04' });
  assert.deepEqual(ui.waiting.lines, ['12 albums with 19 different pictures.', 'The editions of 1 album are still to be read, which is free.']);
  ui.toggle.checked = true;
  await ui.toggle.listeners.get('change')();
  assert.deepEqual(shown, ['Claude checks up to 12 albums and stops at $1, whichever comes first. This costs money.']);
  assert.deepEqual(ui.sent, [[{ enabled: true, albums: 12, cost_limit_usd: 1 }, 'csrf-1']]);
  const none = await coverChecksRuntime([{ ...EDITIONS_WAIT, available: false, albums: 0, pictures: 0, being_read: 0, expected_usd: 0 }], confirm, 'edition-covers');
  assert.deepEqual([none.numbers['all:numbers'], none.waiting.lines, none.why.textContent, none.toggle.disabled], ['0 left', [], 'No album waits.', true]);
});

test('title translations are counted in titles and start only as approved', async () => {
  const shown = [];
  const confirm = async message => { shown.push(message); return true; };
  const ui = await coverChecksRuntime([TITLES_WAIT, { ...TITLES_WAIT, enabled: true,
    approval: { albums: 40, albums_used: 40, spent_usd: 0.01, cost_limit_usd: 1, used_up: 'albums' } }], confirm, 'title-translations');
  assert.deepEqual(ui.numbers, { 'all:left': '40', 'all:cost': 'under $0.01', 'all:numbers': '40 left, under $0.01' });
  ui.toggle.checked = true;
  await ui.toggle.listeners.get('change')();
  assert.deepEqual(shown, ['Claude translates up to 40 titles and stops at $1, whichever comes first. This costs money.']);
  assert.deepEqual(ui.sent, [[{ enabled: true, albums: 40, cost_limit_usd: 1 }, 'csrf-1']]);
  assert.deepEqual(ui.waiting.lines, ['Spent so far: $0.01 of $1.00, for 40 of 40 titles. It ended because every approved title was asked about.']);
  const many = await coverChecksRuntime([{ ...TITLES_WAIT, waiting: 10000, expected_usd: 1.2 }], confirm, 'title-translations');
  assert.equal(many.numbers['all:left'], '10000 or more');
  const none = await coverChecksRuntime([{ ...TITLES_WAIT, available: false }], confirm, 'title-translations');
  assert.deepEqual([none.why.textContent, none.toggle.disabled], ['Unavailable: it needs a Claude key.', true]);
});

for (const [name, waiting] of [['cover-checks', COVERS_WAIT], ['edition-covers', EDITIONS_WAIT], ['title-translations', TITLES_WAIT]]) {
  test(`${name.replace('-', ' ')} that are not approved stay off, and nothing is sent before the answer or after it`, async () => {
    let answer;
    let asked = 0;
    const ui = await coverChecksRuntime([waiting], () => { asked += 1; return new Promise((resolve) => { answer = resolve; }); }, name);
    assert.deepEqual([asked, ui.sent], [0, []], 'opening the tab asks for nothing and sends nothing');
    ui.toggle.checked = true;
    const changed = ui.toggle.listeners.get('change')();
    await settleController();
    assert.deepEqual([asked, ui.sent], [1, []]);
    answer(false);
    await changed;
    assert.deepEqual([asked, ui.sent, ui.toggle.checked, ui.toggle.disabled, ui.error.hidden], [1, [], false, false, true]);
  });
}

test('cover checks can be turned on only while AI is on, and say so', async () => {
  const ui = await coverChecksRuntime([COVERS_WAIT], undefined, undefined, false);
  const locked = () => [ui.toggle.disabled, ui.why.hidden, ui.why.textContent];
  assert.deepEqual(locked(), [true, false, 'Turn on "AI enhancement of search results" first.']);
  assert.equal(ui.numbers['missing:left'], '149');
  await ui.switchAi(true);
  assert.deepEqual(locked(), [false, true, '']);
  await ui.switchAi(false);
  assert.deepEqual([ui.toggle.disabled, ui.why.hidden, ui.sent], [true, false, []]);
});

test('cover checks cannot be turned on without a Claude key, and still be turned off', async () => {
  const waiting = { ...COVERS_WAIT, available: false };
  const off = await coverChecksRuntime([waiting]);
  assert.deepEqual([off.toggle.disabled, off.why.hidden], [true, false]);
  assert.match(off.why.textContent, /needs a Claude key/);
  const on = await coverChecksRuntime([{ ...waiting, enabled: true }]);
  assert.deepEqual([on.toggle.disabled, on.why.hidden], [false, true]);
});

test('a started search shows its progress and money, and has the button that stops it', async () => {
  const run = (kind, state, changes = {}) => ({ kind, state, item_limit: 12, items: 12, finished: 3, cost_limit_usd: 20, used_usd: 1.5, ...changes });
  const page = await enhancementTab([ok(research({ runs: [run('albums', 'running', { held_usd: 6.2 }), run('new_albums', 'running', { items: 1, finished: 1 }), run('tags', 'limit_reached'), run('cover_check', 'done')] }))]);
  assert.deepEqual(page.runs(), ['Search albums: 3 of 12 albums done, $1.50 of $20.00 used. The question being asked can cost up to $6.20 more.',
    'Search new albums: 1 of 12 albums done, $1.50 of $20.00 used.', 'Look up tags: 3 of 12 tags done, $1.50 of $20.00 used. Stopped at its limit. 9 not asked about.',
    'cover check: 3 of 12 items done, $1.50 of $20.00 used. Finished.']);
  assert.deepEqual(page.runRows().map(row => /data-ai-stop="(\w+)"/.exec(row.html)?.[1]), ['albums', 'new_albums', undefined, undefined]);
  assert.equal(page.at('ai-new-albums').checked, true);
  await page.click(tabElement({ dataset: { aiStop: 'albums' } }));
  await page.change(page.at('ai-new-albums'), false);
  assert.deepEqual(page.sent.map(({ url, body }) => [url, body]), [['/admin/server/ai-runs/stop', { kind: 'albums' }], ['/admin/server/ai-runs/stop', { kind: 'new_albums' }]]);
  assert.equal((await enhancementTab([ok(research())])).runText(), 'None yet.');
});

test('a search says how many albums it left unasked and how many still wait for a free step', async () => {
  const run = (state, changes = {}) => ({ kind: 'albums', state, item_limit: 25, items: 23, finished: 23, cost_limit_usd: 9, used_usd: 6.5, ...changes });
  const groups = { ...GROUPS, unmatched: { ...GROUPS.unmatched, free: 2 }, doubtful_matches: { ...GROUPS.doubtful_matches, free: 4 } };
  const shown = async (runs, changes = {}) => (await enhancementTab([ok(research({ runs, groups, ...changes }))])).runs();
  const [newest, older] = await shown([run('done'), run('limit_reached', { finished: 19 })]);
  assert.equal(newest, 'Search albums: 23 of 23 albums done, $6.50 of $9.00 used. Finished. 2 more albums wait for a free step first and are not in this run.');
  assert.equal(older, 'Search albums: 19 of 23 albums done, $6.50 of $9.00 used. Stopped at its limit. 4 not asked about.');
  assert.doesNotMatch((await shown([run('done')], { unmatched: false }))[0], /free step/);
});

const ON = { automatic: true, doubtful_matches: true };
const SOON = new Date(Date.now() + 3_600_000).toISOString();

test('a group says when its search starts by itself and how far it is, and Start now sends it off', async () => {
  const shown = first => enhancementTab([ok(research({ ...ON, first_runs: firstRuns({ doubtful_matches: { ...NOT_RUN, ...first } }) }))]);
  const page = await shown({ state: 'scheduled', starts_at: SOON });
  assert.match(page.text('ai-why', 'doubtful_matches'), /^Starts by itself .*\d.*\. Search again: nothing was searched yet\.$/);
  const start = page.at('ai-rest', 'doubtful_matches');
  assert.deepEqual([start.textContent, start['aria-label'], start.disabled], ['Start now', 'Start now, albums not surely matched', false]);
  await page.click(start);
  assert.deepEqual(page.sent.map(({ url, body }) => [url, body]), [['/admin/server/ai-first-runs', { group: 'doubtful_matches' }]]);
  assert.match((await shown({ state: 'scheduled', starts_at: '2026-01-01T00:00:00+00:00' })).text('ai-why', 'doubtful_matches'), /^Starts by itself within a minute\./);

  const running = await shown({ state: 'running', items: 412, finished: 120, used_usd: 18.4 });
  assert.match(running.text('ai-why', 'doubtful_matches'), /^Searching now: 120 of 412 albums, \$18\.40 spent\. Switch Search off to stop it\./);
  assert.equal(running.at('ai-rest', 'doubtful_matches').disabled, true);
  const stopped = await shown({ state: 'stopped', items: 12, finished: 3, used_usd: 3 });
  assert.deepEqual([stopped.at('ai-rest', 'doubtful_matches').textContent, stopped.at('ai-rest', 'doubtful_matches').disabled], ['Search the rest', false]);
  assert.match(stopped.text('ai-why', 'extra_tracks'), /^Switched on, its search starts by itself an hour later\. /);
  assert.match(page.text('ai-automatic'), /^A group switched on starts its first search by itself an hour later\./);
  assert.match((await enhancementTab([ok(research())])).text('ai-automatic'), /^Nothing starts by itself on this server\./);
});

test('a switch saves only itself, and a failed save shows the stored setting and says so', async () => {
  const page = await enhancementTab([ok(research({ enabled: false })), ok(research())], { saved: ok({ enabled: true }) });
  await page.change(page.at('ai-enabled'), true);
  assert.deepEqual(page.sent, [{ url: '/admin/server/album-research', method: 'PUT', csrf: 'csrf-1', body: { enabled: true } }]);
  assert.equal(page.at('album-research-unmatched').disabled, false);
  assert.equal(page.at('ai-rest', 'unmatched').disabled, false);

  for (const [name, attribute] of [['extra_tracks', 'album-research-extra'], ['second_search', 'album-research-second-search']]) {
    const one = await enhancementTab([ok(research()), ok(research({ [name]: true }))], { saved: ok({ [name]: true }) });
    await one.change(one.at(attribute), true);
    assert.deepEqual([one.sent.map(({ body }) => body), one.at(attribute).checked], [[{ [name]: true }], true]);
  }
  const failing = await enhancementTab([ok(research())], { saved: { ok: false, status: 503, json: async () => ({ detail: 'Not saved.' }) } });
  await failing.change(failing.at('album-research-doubtful'), true);
  assert.deepEqual([failing.at('album-research-doubtful').checked, failing.text('album-research-error')], [false, 'Not saved.']);
});

test('a failure is said, brought into view and kept while the tab is read anew', async () => {
  const failed = await enhancementTab([{ ok: false, status: 503, json: async () => ({ detail: 'Unavailable now.' }) }]);
  assert.equal(failed.text('album-research-error'), 'Unavailable now.');
  const page = await enhancementTab([ok(research())], { saved: { ok: false, status: 409, json: async () => ({ detail: 'Nothing was started.' }) }, dialog: approving([]) });
  await page.click(page.at('ai-rest', 'unmatched'));
  assert.deepEqual([page.text('album-research-error'), page.at('album-research-error').wasShown, page.at('ai-rest', 'unmatched').disabled], ['Nothing was started.', true, false]);
});

test('switching new albums on asks for limits, and nothing is sent when that is cancelled', async () => {
  const seen = [];
  const on = research({ automatic: true });
  const page = await enhancementTab([ok(on)], { dialog: approving(seen) });
  assert.deepEqual([page.at('ai-new-albums').disabled, page.text('ai-why', 'new_albums')], [false, null]);
  await page.change(page.at('ai-new-albums'), true);
  assert.deepEqual(page.sent.map(({ body }) => body), [{ kind: 'new_albums', item_limit: 20, cost_limit_usd: 27 }]);
  const cancelled = await enhancementTab([ok(on)]);
  await cancelled.change(cancelled.at('ai-new-albums'), true);
  assert.deepEqual([cancelled.sent.length, cancelled.at('ai-new-albums').checked], [0, false]);
});
