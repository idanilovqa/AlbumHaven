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
const RUN_PLAN = { kind: 'albums', waiting: 30, low_usd: 0.15, high_usd: 0.5, measured: false, least_limit_usd: 17 };
const group = (waiting, changes = {}) => ({ albums: waiting, albums_searched: 0, albums_waiting: waiting, free: 0, changed: 0, again: 0, artists: 0, artists_searched: 0, artists_waiting: 0, ...changes });
const AGAIN = ['again_unmatched', 'again_doubtful_matches', 'again_extra_tracks', 'again_genres'];
const NOT_RUN = { state: 'none', starts_at: null, items: 0, finished: 0, used_usd: 0 };
const firstRuns = changes => ({ unmatched: NOT_RUN, extra_tracks: NOT_RUN, doubtful_matches: NOT_RUN, genres: NOT_RUN, ...changes });
const research = changes => ({ enabled: true, automatic: true, first_runs: firstRuns(), cap_usd: 200, keys: [], notices: [], unmatched: true, doubtful_matches: false, extra_tracks: false, second_search: false, genres: false, genres_checking: false, genres_checked: 0, genres_waiting: 0,
  groups: { unmatched: group(30), doubtful_matches: group(12), extra_tracks: group(1), genres: group(0) }, plans: [RUN_PLAN], runs: [], ...changes });

// The Enhancement tab as the page mounts it. ``answers``: what GET says, in turn; ``dialog``: what the owner does in it.
async function enhancementTab(answers, { saved = ok({}), dialog = async () => null } = {}) {
  const lines = () => ({ lines: [], replaceChildren(...children) { this.lines = children.map(child => child.textContent); } });
  const [error, list, runs] = [element(), lines(), lines()];
  error.hidden = true;
  const toggle = about => element({ checked: false, disabled: true, note: { textContent: about },
    closest() { return { querySelector: () => this.note }; } });
  const toggles = { enabled: toggle('Costs money.'), unmatched: toggle('No match.'), extra: toggle('Extra.'), doubtful: toggle('Not certain.'), newAlbums: toggle('New.'), secondSearch: toggle('Again.'), genres: toggle('No genre.') };
  const buttons = ['albums', 'deep_search', 'independent_look', 'tags', 'genres', ...AGAIN].map(aiRun => element({ dataset: { aiRun }, disabled: true }));
  const startNow = Object.fromEntries(['unmatched', 'extra_tracks', 'doubtful_matches', 'genres'].map(aiFirstRun => [`[data-ai-first-run="${aiFirstRun}"]`, element({ dataset: { aiFirstRun }, hidden: true })]));
  const [automatic, moreInfo, freeAgain, listAgain] = [element(), element(), element({ disabled: true }), element({ hidden: true, dataset: {} })];
  const why = Object.fromEntries(['unmatched', 'extra_tracks', 'doubtful_matches', 'genres', 'new_albums', 'second_search', 'runs'].map(name => [name, element({ hidden: true, textContent: '' })]));
  const section = { querySelector: selector => /data-ai-why="(\w+)"/.test(selector) ? why[/data-ai-why="(\w+)"/.exec(selector)[1]] : ({ ...startNow, '[data-ai-automatic]': automatic, '[data-ai-more-info]': moreInfo, '[data-free-search-again]': freeAgain, '[data-page-list-again]': listAgain, '[data-album-research-keys]': list, '[data-album-research-error]': error, '[data-ai-runs]': runs,
    '[data-ai-enabled]': toggles.enabled, '[data-album-research-unmatched]': toggles.unmatched, '[data-album-research-extra]': toggles.extra,
    '[data-album-research-doubtful]': toggles.doubtful, '[data-album-research-genres]': toggles.genres, '[data-ai-new-albums]': toggles.newAlbums,
    '[data-album-research-second-search]': toggles.secondSearch })[selector],
  querySelectorAll: () => buttons };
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
  vm.runInContext(fs.readFileSync(path.join(path.dirname(sourcePath), 'runtime', 'alert-components.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  const sent = [];
  const queue = [...answers];
  const request = async (url, options = {}) => {
    if (options.method) { sent.push({ url, method: options.method, csrf: options.headers['X-Album-Haven-CSRF'], body: JSON.parse(options.body) }); return saved; }
    return url === '/admin/server/album-research' ? (queue.length > 1 ? queue.shift() : queue[0]) : ok({ revision: 1, mode: 'album_folders' });
  };
  context.window.AlbumHavenMountAdminServer({ querySelector: selector => (
    { '[data-admin-server]': form, '[data-album-research]': section })[selector] || null }, { request, openDialog: dialog });
  await settleController();
  return { error, list, runs, toggles, buttons, sent, automatic, moreInfo, freeAgain, listAgain, why: name => (why[name].hidden ? null : why[name].textContent), startNow: name => startNow[`[data-ai-first-run="${name}"]`] };
}

test('the free searches show how far they are and are repeated without AI or a key', async () => {
  const groups = { ...research().groups, unmatched: group(10, { albums: 30, free: 20 }) };
  const page = await enhancementTab([ok(research({ enabled: false, groups }))]);
  assert.ok(page.list.lines.includes('Free searches: 10 of 30 albums not found by matching are done.'), page.list.lines.join('|'));
  assert.equal(page.freeAgain.disabled, false);
  page.freeAgain.listeners.get('click')();
  await settleController();
  assert.deepEqual(page.sent, [{ url: '/admin/server/album-research/free-steps', method: 'POST', csrf: 'csrf-1', body: {} }]);
  const none = await enhancementTab([ok(research({ groups: { ...groups, unmatched: group(0) } }))]);
  assert.equal(none.freeAgain.disabled, true);
  assert.ok(!none.list.lines.some(line => line.startsWith('Free searches')));
});

test('a site that rests is said with its time, and one that stays left out is tried again by its owner', async () => {
  const site = { site: 'lists.example', files_total: 3, files_read: 3 };
  const resting = await enhancementTab([ok(research({ page_lists: [{ ...site, state: 'loaded', rests_until: '2027-01-15T12:00:00+00:00' }] }))]);
  assert.match(resting.list.lines.at(-1), /^lists\.example did not let this program in\. It is left alone and tried again after .*15.*; the albums it lists wait for it\.$/);
  assert.equal(resting.listAgain.hidden, true);

  const page = await enhancementTab([ok(research({ page_lists: [{ ...site, state: 'refused', rests_until: null }] })), ok(research({ page_lists: [{ ...site, state: 'loaded', rests_until: null }] }))]);
  assert.equal(page.list.lines.at(-1), 'lists.example turns this program away, so albums are not looked up there.');
  assert.deepEqual([page.listAgain.hidden, page.listAgain.disabled, page.listAgain.textContent], [false, false, 'Try lists.example again']);
  page.listAgain.listeners.get('click')();
  await settleController();
  assert.deepEqual(page.sent, [{ url: '/admin/server/album-research/page-lists/try-again', method: 'POST', csrf: 'csrf-1', body: { site: 'lists.example' } }]);
  assert.equal(page.listAgain.hidden, true);
});

test('while AI is off everything but the main switch is shown and disabled', async () => {
  const page = await enhancementTab([ok(research({ enabled: false }))]);
  assert.deepEqual([page.toggles.enabled.checked, page.toggles.enabled.disabled], [false, false]);
  for (const name of ['unmatched', 'extra', 'doubtful', 'newAlbums', 'secondSearch']) assert.equal(page.toggles[name].disabled, true, name);
  assert.deepEqual(page.buttons.map(button => button.disabled), Array(9).fill(true));
  assert.equal(page.toggles.unmatched.checked, true);
  assert.equal(page.toggles.doubtful.note.textContent, 'Not certain. 12 albums: 0 searched, 12 waiting. Its first search starts an hour after this is turned on: 12 albums, about $1.80 to $6.00.');
  assert.equal(page.toggles.extra.note.textContent, 'Extra. 1 album: 0 searched, 1 waiting. Its first search starts an hour after this is turned on: 1 album, about $0.15 to $0.50.');
});

const AI_OFF = 'Turn on "AI enhancement of search results" first.';
const NEW_ALBUMS_PLAN = { kind: 'new_albums', waiting: 0, low_usd: 0.15, high_usd: 0.5, measured: false, least_limit_usd: 17 };

test('a locked control says why in a line under it: AI is off', async () => {
  const page = await enhancementTab([ok(research({ enabled: false, plans: [RUN_PLAN, NEW_ALBUMS_PLAN] }))]);
  assert.equal(page.toggles.newAlbums.disabled, true);
  for (const name of ['new_albums', 'unmatched', 'extra_tracks', 'doubtful_matches', 'genres', 'second_search', 'runs']) assert.equal(page.why(name), AI_OFF, name);
});

test('the switch for new albums says that searches by themselves are off on this server, and names no setting', async () => {
  const page = await enhancementTab([ok(research({ automatic: false, plans: [RUN_PLAN, NEW_ALBUMS_PLAN] }))]);
  assert.equal(page.toggles.newAlbums.disabled, true);
  assert.equal(page.why('new_albums'), 'Searches that start by themselves are turned off on this server. Whoever runs the server turns them on in its settings and restarts it.');
  assert.doesNotMatch(page.why('new_albums'), /ALBUM_HAVEN|_ENABLED/);
});

test('the switch for new albums says that a key is missing when none can be asked', async () => {
  const page = await enhancementTab([ok(research({ plans: [RUN_PLAN, { ...NEW_ALBUMS_PLAN, least_limit_usd: null }] }))]);
  assert.equal(page.toggles.newAlbums.disabled, true);
  assert.equal(page.why('new_albums'), 'Add an API key to the server first.');
});

test('a control that can be used has no reason line', async () => {
  const again = { kind: 'again_unmatched', waiting: 4, low_usd: 0.15, high_usd: 0.5, measured: false, least_limit_usd: 17 };
  const page = await enhancementTab([ok(research({ plans: [RUN_PLAN, NEW_ALBUMS_PLAN, again] }))]);
  assert.equal(page.toggles.newAlbums.disabled, false);
  assert.equal(page.why('new_albums'), null);
  assert.equal(page.why('second_search'), null);
  assert.equal(page.buttons.find(button => button.dataset.aiRun === 'again_unmatched').disabled, false);
  assert.equal(page.why('unmatched'), null);
});

test('a locked Search again and locked run buttons say why', async () => {
  const noKey = kind => ({ kind, waiting: 3, low_usd: 0.15, high_usd: 0.5, measured: false, least_limit_usd: null });
  const page = await enhancementTab([ok(research({ plans: [RUN_PLAN, noKey('again_unmatched'), noKey('tags')] }))]);
  assert.equal(page.why('unmatched'), 'Search again: Add an API key to the server first.');
  assert.equal(page.why('doubtful_matches'), 'Search again: nothing to search again yet.');
  assert.equal(page.why('runs'), 'No API key on the server for: Look up tags. Nothing waits for: Deep search, Independent look, Look up genres.');
});

test('before the server has answered no reason is shown: the error says what failed', async () => {
  const page = await enhancementTab([{ ok: false, status: 500, json: async () => ({ error: 'It failed.' }) }]);
  assert.equal(page.toggles.newAlbums.disabled, true);
  for (const name of ['new_albums', 'unmatched', 'runs', 'second_search']) assert.equal(page.why(name), null, name);
});

test('switching AI on sends only that, and the runs can be approved', async () => {
  const page = await enhancementTab([ok(research({ enabled: false })), ok(research())], { saved: ok({ enabled: true }) });
  page.toggles.enabled.checked = true;
  await page.toggles.enabled.listeners.get('change')();
  await settleController();
  assert.deepEqual(page.sent, [{ url: '/admin/server/album-research', method: 'PUT', csrf: 'csrf-1', body: { enabled: true } }]);
  assert.deepEqual(page.buttons.map(button => button.disabled), [false, ...Array(8).fill(true)]);
  assert.equal(page.toggles.unmatched.disabled, false);
});

test('a run starts with the limits approved in its dialog, and not at all when that is cancelled', async () => {
  let asked = null;
  const values = { item_limit: '12', cost_limit_usd: '20' };
  const content = { querySelector: selector => ({ value: values[/name="(\w+)"/.exec(selector)[1]] }) };
  const page = await enhancementTab([ok(research())], { dialog: async options => { asked = options; return options.onSubmit(content); } });
  assert.deepEqual(page.runs.lines, ['Research albums: 30 albums wait, about $0.15 to $0.50 each (a guess until it has run).']);

  await page.buttons[0].listeners.get('click')({ currentTarget: page.buttons[0] });
  assert.match(asked.description, /30 wait: about \$4\.50 to \$15\.00 for all/);
  assert.match(asked.contentHtml, /name="item_limit" min="1" max="30"[^>]*value="30"/);
  assert.match(asked.contentHtml, /name="cost_limit_usd" min="17"[^>]*value="32"/);
  assert.deepEqual(page.sent, [{ url: '/admin/server/ai-runs', method: 'POST', csrf: 'csrf-1', body: { kind: 'albums', item_limit: 12, cost_limit_usd: 20 } }]);
  for (const [name, wrong] of [['item_limit', '0'], ['item_limit', '1.5'], ['cost_limit_usd', '16'], ['cost_limit_usd', '']]) {
    const before = values[name];
    values[name] = wrong;
    assert.throws(() => asked.onSubmit(content), undefined, `${name} ${wrong}`);
    values[name] = before;
  }

  const cancelled = await enhancementTab([ok(research())]);
  await cancelled.buttons[0].listeners.get('click')({ currentTarget: cancelled.buttons[0] });
  assert.equal(cancelled.sent.length, 0);
  assert.equal(cancelled.buttons[0].disabled, false);
});

test('a running run shows its progress and money, and its button stops it', async () => {
  const run = (kind, state, changes = {}) => ({ kind, state, item_limit: 12, items: 12, finished: 3, cost_limit_usd: 20, used_usd: 1.5, ...changes });
  const page = await enhancementTab([ok(research({ runs: [run('albums', 'running'), run('new_albums', 'running', { items: 1, finished: 1 }), run('tags', 'limit_reached')] }))]);
  assert.deepEqual(page.runs.lines, ['Research albums: 3 of 12 albums done, $1.50 of $20.00 used.',
    'Research new albums: 1 of 12 albums done, $1.50 of $20.00 used.', 'Look up tags: 3 of 12 tags done, $1.50 of $20.00 used. Stopped at its limit. 9 not asked about.']);
  const others = await enhancementTab([ok(research({ runs: [run('albums', 'running', { held_usd: 6.2 }), run('cover_check', 'done')] }))]);
  assert.deepEqual(others.runs.lines.slice(0, 2), ['Research albums: 3 of 12 albums done, $1.50 of $20.00 used. The question being asked can cost up to $6.20 more.',
    'cover check: 3 of 12 items done, $1.50 of $20.00 used. Finished.']);
  assert.equal(page.buttons[0].textContent, 'Stop: Research albums');
  assert.equal(page.toggles.newAlbums.checked, true);
  await page.buttons[0].listeners.get('click')({ currentTarget: page.buttons[0] });
  await page.toggles.newAlbums.listeners.get('change')();
  assert.deepEqual(page.sent.map(({ url, body }) => [url, body]), [['/admin/server/ai-runs/stop', { kind: 'albums' }], ['/admin/server/ai-runs/stop', { kind: 'new_albums' }]]);
});

test('a run says how many albums it left unasked and how many still wait for a free step', async () => {
  const run = (state, changes = {}) => ({ kind: 'albums', state, item_limit: 25, items: 23, finished: 23, cost_limit_usd: 9, used_usd: 6.5, ...changes });
  const settings = research();
  const groups = { ...settings.groups, unmatched: { ...settings.groups.unmatched, free: 2 }, doubtful_matches: { ...settings.groups.doubtful_matches, free: 4 } };
  const shown = async (runs, changes = {}) => (await enhancementTab([ok(research({ runs, groups, unmatched: true, doubtful_matches: false, ...changes }))])).runs.lines;

  const [newest, older] = await shown([run('done'), run('limit_reached', { finished: 19 })]);
  assert.equal(newest, 'Research albums: 23 of 23 albums done, $6.50 of $9.00 used. Finished. 2 more albums wait for a free step first and are not in this run.');
  assert.equal(older, 'Research albums: 19 of 23 albums done, $6.50 of $9.00 used. Stopped at its limit. 4 not asked about.');
  const one = { ...groups, unmatched: { ...groups.unmatched, free: 1 } };
  assert.match((await shown([run('running')], { groups: one }))[0], / 1 more album waits for a free step first and is not in this run\.$/);
  assert.doesNotMatch((await shown([run('done')], { unmatched: false }))[0], /free step/);
});

test('each key\'s spending this month and why it rests are shown, and a failure is said', async () => {
  const key = (name, spent, reason = null) => ({ name, spent_usd: spent, call_count: 3, paused_reason: reason, paused_until: reason && '2027-01-15T12:00:00+00:00' });
  const some = await enhancementTab([ok(research({ keys: [key('Claude key 1', 199.5, 'capped'), key('OpenAI key 1', 1.234)], free_waiting: { discogs: 1, matching: 2 }, without_lengths: 1, discogs_matched: 1, discogs_open: 7 }))]);
  assert.match(some.list.lines[0], /^Claude key 1: \$199\.50 of \$200 this month\. Paused until .*15.*: monthly limit reached\.$/);
  assert.deepEqual(some.list.lines.slice(1), ['OpenAI key 1: $1.23 of $200 this month.', 'Free searches: 30 of 30 albums not found by matching are done.', '2 albums wait for a free step first: MusicBrainz matching with the newest rules.',
    '1 album waits for a free step first: Discogs.', 'Confirmed by a release without track lengths: 1 album.',
    'Found on Discogs instead: 1 album. Found there but not proven: 7.']);

  const told = await enhancementTab([ok(research({ keys: [key('Claude key 1', 200, 'capped')], notices: ['Claude has reached this month\'s limit. It resets on 2027-01-01 12:00 UTC.'] }))]);
  assert.match(told.list.lines.at(-2), /^Claude has reached this month's limit\. It resets on .+ at .+\.$/);
  assert.doesNotMatch(told.list.lines.at(-2), /UTC|2027-01-01/);
  const lists = await enhancementTab([ok(research({ page_lists: [
    { site: 'one.example', state: 'not_loaded', files_total: 0, files_read: 0 }, { site: 'two.example', state: 'loading', files_total: 38, files_read: 4 },
    { site: 'three.example', state: 'refused', files_total: 0, files_read: 0 }, { site: 'four.example', state: 'loaded', files_total: 38, files_read: 38 }] }))]);
  assert.deepEqual(lists.list.lines.slice(1), ['Free searches: 30 of 30 albums not found by matching are done.', 'The list of album pages of one.example is not loaded, so no album is looked up in it. scripts/load_album_page_list.py loads it.',
    'The list of album pages of two.example is loading: 4 of 38 files.', 'three.example turns this program away, so albums are not looked up there.']);
  const paused = await enhancementTab([ok(research({ keys: [key('Claude key 1', 5, 'out_of_credit')] }))]);
  assert.equal(paused.list.lines.at(-2), 'Research is paused: no key can be used now.');
  assert.deepEqual((await enhancementTab([ok(research())])).list.lines, ['No API key is set.', 'Free searches: 30 of 30 albums not found by matching are done.']);

  const failed = await enhancementTab([{ ok: false, status: 503, json: async () => ({ detail: 'Unavailable now.' }) }]);
  assert.deepEqual([failed.error.hidden, failed.error.textContent], [false, 'Unavailable now.']);
});

test('a group is covered once its switch is saved, and a failed save shows the stored setting', async () => {
  const page = await enhancementTab([ok(research()), ok(research({ extra_tracks: true }))], { saved: ok({ extra_tracks: true }) });
  page.toggles.extra.checked = true;
  await page.toggles.extra.listeners.get('change')();
  await settleController();
  assert.deepEqual(page.sent[0].body, { extra_tracks: true });
  assert.equal(page.toggles.extra.checked, true);

  const again = await enhancementTab([ok(research()), ok(research({ second_search: true }))], { saved: ok({ second_search: true }) });
  assert.deepEqual([again.toggles.secondSearch.checked, again.toggles.secondSearch.disabled], [false, false]);
  again.toggles.secondSearch.checked = true;
  await again.toggles.secondSearch.listeners.get('change')();
  await settleController();
  assert.deepEqual([again.sent[0].body, again.toggles.secondSearch.checked], [{ second_search: true }, true]);

  const failing = await enhancementTab([ok(research())], { saved: { ok: false, status: 503, json: async () => ({ detail: 'Not saved.' }) } });
  failing.toggles.doubtful.checked = true;
  await failing.toggles.doubtful.listeners.get('change')();
  assert.equal(failing.toggles.doubtful.checked, false);
  assert.equal(failing.error.textContent, 'Not saved.');
});

test('the genre switch says how many albums wait and how far the look for them is', async () => {
  const page = await enhancementTab([ok(research({ genres: true, genres_checking: true, genres_checked: 400, groups: { ...research().groups, genres: group(7, { albums: 9, albums_searched: 2, artists: 4, artists_searched: 1, artists_waiting: 3 }) } }))]);
  assert.equal(page.toggles.genres.checked, true);
  assert.equal(page.toggles.genres.note.textContent, 'No genre. 9 albums: 2 searched, 7 waiting. 4 artists: 1 searched, 3 waiting. Still looking: 400 albums checked so far.');
  const done = await enhancementTab([ok(research({ genres: true }))]);
  assert.equal(done.toggles.genres.note.textContent, 'No genre. 0 albums: 0 searched, 0 waiting.');
});

test('each switch says how many albums and artists it covers, were searched, wait and changed since', async () => {
  const groups = { ...research().groups, unmatched: group(200, { albums: 1097, albums_searched: 800, free: 57, changed: 40, again: 700, artists: 640, artists_searched: 500, artists_waiting: 140 }) };
  const page = await enhancementTab([ok(research({ groups }))]);
  assert.equal(page.toggles.unmatched.note.textContent,
    'No match. 1097 albums: 800 searched, 200 waiting, 40 changed since searched, 57 in a free step first. 640 artists: 500 searched, 140 waiting. First search not started: 257 albums, about $38.55 to $128.50.');
});

const ON = { enabled: true, unmatched: true, doubtful_matches: true };
const SOON = new Date(Date.now() + 3_600_000).toISOString();

test('a switch says when its first search starts and what it costs, how far it is, and that it finished', async () => {
  const said = async (first, changes = {}) => {
    const page = await enhancementTab([ok(research({ ...ON, first_runs: firstRuns({ doubtful_matches: { ...NOT_RUN, ...first } }), ...changes }))]);
    return [page.toggles.doubtful.note.textContent.replace('Not certain. 12 albums: 0 searched, 12 waiting. ', ''), page.startNow('doubtful_matches').hidden];
  };
  const [scheduled, hidden] = await said({ state: 'scheduled', starts_at: SOON });
  assert.match(scheduled, /^First search starts at \d.*: 12 albums, about \$1\.80 to \$6\.00\.$/);
  assert.equal(hidden, false);
  assert.match((await said({ state: 'scheduled', starts_at: '2026-01-01T00:00:00+00:00' }))[0], /^First search starts once matching is done, usually within a minute: /);
  assert.deepEqual(await said({ state: 'running', items: 412, finished: 120, used_usd: 18.4 }), ['First search: 120 of 412 albums done, $18.40 used.', true]);
  const capped = { name: 'Claude key 1', spent_usd: 200, call_count: 3, paused_reason: 'capped', paused_until: '2027-01-15T12:00:00+00:00' };
  assert.match((await said({ state: 'running', items: 412, finished: 120, used_usd: 18.4 }, { keys: [capped] }))[0], /used\. Paused until .*15.*\.$/);
  assert.deepEqual(await said({ state: 'finished', items: 12, finished: 12, used_usd: 3 }), ['First search finished.', true]);
  assert.deepEqual(await said({ state: 'stopped', items: 12, finished: 3, used_usd: 3 }), ['First search stopped: 12 albums, about $1.80 to $6.00.', false]);
  assert.deepEqual(await said({}), ['First search not started: 12 albums, about $1.80 to $6.00.', false]);
  assert.deepEqual(await said({}, { enabled: false }), ['Its first search starts an hour after AI is turned on: 12 albums, about $1.80 to $6.00.', true]);
  assert.deepEqual(await said({}, { plans: [{ ...RUN_PLAN, least_limit_usd: null }] }), ['Not certain. 12 albums: 0 searched, 12 waiting.', true], 'no key can pay');
});

test('switching a group on asks nothing in a dialog, and Start now sends its group alone', async () => {
  const dialogs = [];
  const on = research({ ...ON, first_runs: firstRuns({ doubtful_matches: { ...NOT_RUN, state: 'scheduled', starts_at: SOON } }) });
  const page = await enhancementTab([ok(research()), ok(on)], { dialog: async options => { dialogs.push(options); return null; } });
  page.toggles.doubtful.checked = true;
  await page.toggles.doubtful.listeners.get('change')();
  await settleController();
  await page.startNow('doubtful_matches').listeners.get('click')({ currentTarget: page.startNow('doubtful_matches') });
  assert.equal(dialogs.length, 0);
  assert.deepEqual(page.sent.map(({ url, method, body }) => [url, method, body]), [['/admin/server/album-research', 'PUT', { doubtful_matches: true }],
    ['/admin/server/ai-first-runs', 'POST', { group: 'doubtful_matches' }]]);
});

test('while the server lets no search start by itself the tab says so, and only approved runs are offered', async () => {
  const page = await enhancementTab([ok(research({ ...ON, automatic: false, plans: [RUN_PLAN, { ...RUN_PLAN, kind: 'new_albums', waiting: 0 }] }))]);
  assert.equal(page.automatic.textContent, 'Searches that start by themselves are turned off on this server. A switch only chooses what a run you approve covers.');
  assert.deepEqual([page.toggles.newAlbums.disabled, page.startNow('unmatched').hidden, page.moreInfo.hidden, page.buttons[0].disabled], [true, true, true, false]);
  assert.match(page.toggles.unmatched.note.textContent, /Searching what is left: 30 albums, about \$4\.50 to \$15\.00\.$/);
  const open = await enhancementTab([ok(research({ plans: [{ ...RUN_PLAN, kind: 'new_albums', waiting: 0 }],
    first_runs: firstRuns({ unmatched: { ...NOT_RUN, state: 'finished' }, extra_tracks: { ...NOT_RUN, state: 'finished' } }) }))]);
  assert.equal(open.toggles.newAlbums.disabled, false);
  assert.equal(open.moreInfo.textContent, 'First searches finished: 1 of 3.');
});

// The dialog the owner sees and approves as it is suggested.
const approving = seen => async options => {
  seen.push(options);
  return options.onSubmit({ querySelector: selector => ({ value: new RegExp(`${selector.slice(1, -1)}[^>]*value="(\\d+)"`).exec(options.contentHtml)[1] }) });
};
test('search again is a run of its own for one group, with its own count, cost and approval', async () => {
  const seen = [];
  const again = { ...RUN_PLAN, kind: 'again_unmatched', waiting: 7 };
  const page = await enhancementTab([ok(research({ plans: [RUN_PLAN, again] }))], { dialog: approving(seen) });
  const button = page.buttons.find(found => found.dataset.aiRun === 'again_unmatched');
  assert.deepEqual([button.textContent, button.disabled, page.buttons.at(-1).disabled], ['Search again', false, true]);
  assert.equal(page.runs.lines.at(-1), 'Search again, albums not found: 7 albums can be searched again, about $0.15 to $0.50 each (a guess until it has run).');
  await button.listeners.get('click')({ currentTarget: button });
  assert.match(seen[0].description, /^Asks once more about albums that were searched before/);
  assert.deepEqual(page.sent.map(({ body }) => body), [{ kind: 'again_unmatched', item_limit: 7, cost_limit_usd: 21 }]);
});

// The section as the Enhancement tab mounts it. ``answers``: what is stored first, and after the change.
async function coverChecksRuntime(answers, confirm = async () => true, name = 'cover-checks', ai = true) {
  const toggle = element();
  toggle.disabled = true;
  toggle.removeEventListener = () => {};
  const error = element();
  error.hidden = true;
  const waiting = { replaceChildren(child) { this.text = child.textContent; } };
  const section = { querySelector: selector => ({ [`[data-${name}-switch]`]: toggle, [`[data-${name}-error]`]: error,
    [`[data-${name}-waiting]`]: waiting })[selector] };
  const other = element({ replaceChildren() {}, closest: () => null });
  const aiSwitch = element();
  const tab = { querySelector: selector => (selector === '[data-ai-enabled]' ? aiSwitch : other), querySelectorAll: () => [] };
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
    if (url !== `/admin/server/${name}`) return { ok: true, status: 200, json: async () => ({ revision: 1, mode: 'album_folders' }) };
    if (options.body) {
      sent.push([JSON.parse(options.body), options.headers['X-Album-Haven-CSRF']]);
      answers.shift();
    }
    return ok(answers[0]);
  };
  context.window.AlbumHavenMountAdminServer({ querySelector: selector => (
    { '[data-admin-server]': form, [`[data-${name}]`]: section, '[data-album-research]': tab })[selector] || null }, { request, confirm });
  await settleController();
  return { toggle, waiting, error, sent, async switchAi(on) {
    aiSwitch.checked = on;
    await aiSwitch.listeners.get('change')();
    await settleController();
  } };
}

const NO_EXISTING_COVERS = { albums: 0, unread: 0, unjudged: 0, wrong: 0, answered: 0, wrong_share: null };

test('cover checks show how many albums wait and what they cost before they are turned on', async () => {
  const waiting = { available: true, enabled: false, missing: 149, unsettled: 1, asked: 0, existing: NO_EXISTING_COVERS, expected_usd: 21.5, highest_usd: 310.4, approval: null,
    offer: { albums: 150, cost_limit_usd: 33 } };
  const shown = [];
  const approval = { albums: 150, albums_used: 0, cost_limit_usd: 33, spent_usd: 0 };
  const ui = await coverChecksRuntime([waiting, { ...waiting, enabled: true, approval }], async message => { shown.push(message); return true; });
  assert.deepEqual([ui.toggle.checked, ui.toggle.disabled], [false, false]);
  assert.equal(ui.waiting.text, 'Waiting: 149 albums without a cover, 1 album with a cover that is not settled, 0 albums you asked for. Expected cost: about $21.50. The most it can cost is $310.40, and it always stops at the limit you approve.');
  ui.toggle.checked = true;
  await ui.toggle.listeners.get('change')();
  assert.deepEqual(shown, ['Claude checks up to 150 albums and stops at $33, whichever comes first. This costs money.']);
  assert.deepEqual(ui.sent, [[{ enabled: true, albums: 150, cost_limit_usd: 33 }, 'csrf-1']]);
  assert.equal(ui.toggle.checked, true);
  assert.match(ui.waiting.text, / Approved: 0 of 150 albums and \$0\.00 of \$33\.00 used\.$/);
  const existing = async covers => (await coverChecksRuntime([{ ...waiting, existing: { ...NO_EXISTING_COVERS, albums: 5000, ...covers } }])).waiting.text;
  const unmeasured = await existing({ unjudged: 5000, unread: 1 });
  assert.match(unmeasured, /0 albums you asked for, 5000 albums whose own cover is to be checked\. Expected/);
  assert.match(unmeasured, /approve\. Too few covers were checked to know how many are wrong, so the expected cost counts on every one being wrong\. 1 album still has a free comparison ahead, which can lower the cost\.$/);
  const measured = await existing({ unjudged: 4988, wrong: 12, answered: 640, wrong_share: 0.0421875 });
  assert.match(measured, /approve\. 12 albums are already known to show a wrong cover\. The expected cost counts on 4\.2% wrong covers, as among the 640 checked so far\.$/);
  assert.match(await existing({ albums: 1, wrong: 1 }), /approve\. 1 album is already known to show a wrong cover\.$/);
  // The free look at existing covers starts by itself: how far it has come is told after the counts.
  const walking = await coverChecksRuntime([{ ...waiting, existing_pass: { rule_version: 1, walked: 150, total: 4000, completed_at: null } }]);
  assert.match(walking.waiting.text, /approve\. The free look at existing covers has gone through 150 of 4000 albums\.$/);
  const walked = await coverChecksRuntime([{ ...waiting, existing_pass: { rule_version: 1, walked: 4000, total: 4000, completed_at: '2026-01-01T10:00:00+00:00' } }]);
  assert.match(walked.waiting.text, /approve\. The free look at existing covers has gone through all 4000 albums\.$/);
  const ended = await coverChecksRuntime([{ ...waiting, approval: { ...approval, spent_usd: 29.5, used_up: 'cost' } }]);
  assert.match(ended.waiting.text, /Last approval: .* \$29\.50 of \$33\.00 used\. It ended because the next check could have passed the cost limit\.$/);
});

test('covers of other editions show their count and cost, and start only as approved', async () => {
  const waiting = { available: true, has_key: true, enabled: false, albums: 12, pictures: 19, being_read: 1, expected_usd: 0.04, approval: null,
    offer: { albums: 12, cost_limit_usd: 1 } };
  const shown = [];
  const confirm = async message => { shown.push(message); return true; };
  const ui = await coverChecksRuntime([waiting, { ...waiting, enabled: true }], confirm, 'edition-covers');
  assert.equal(ui.waiting.text, 'Waiting: 12 albums with 19 different pictures. Expected cost: about $0.04. The editions of 1 album are still to be read, which is free.');
  ui.toggle.checked = true;
  await ui.toggle.listeners.get('change')();
  assert.deepEqual(shown, ['Claude checks up to 12 albums and stops at $1, whichever comes first. This costs money.']);
  assert.deepEqual(ui.sent, [[{ enabled: true, albums: 12, cost_limit_usd: 1 }, 'csrf-1']]);
  const none = await coverChecksRuntime([{ ...waiting, available: false, albums: 0, pictures: 0, being_read: 0 }], confirm, 'edition-covers');
  assert.deepEqual([none.waiting.text, none.toggle.disabled], ['No album waits.', true]);
});

test('title translations are counted in titles and start only as approved', async () => {
  const waiting = { available: true, enabled: false, waiting: 40, expected_usd: 0.01, approval: null, offer: { albums: 40, cost_limit_usd: 1 } };
  const shown = [];
  const confirm = async message => { shown.push(message); return true; };
  const ui = await coverChecksRuntime([waiting, { ...waiting, enabled: true,
    approval: { albums: 40, albums_used: 40, spent_usd: 0.01, cost_limit_usd: 1, used_up: 'albums' } }], confirm, 'title-translations');
  assert.equal(ui.waiting.text, 'Waiting: 40 titles. Expected cost: about $0.01.');
  ui.toggle.checked = true;
  await ui.toggle.listeners.get('change')();
  assert.deepEqual(shown, ['Claude translates up to 40 titles and stops at $1, whichever comes first. This costs money.']);
  assert.deepEqual(ui.sent, [[{ enabled: true, albums: 40, cost_limit_usd: 1 }, 'csrf-1']]);
  assert.match(ui.waiting.text, /Approved: 40 of 40 titles and \$0\.01 of \$1\.00 used\. It ended because every approved title was asked about\./);
  const many = await coverChecksRuntime([{ ...waiting, waiting: 10000 }], confirm, 'title-translations');
  assert.match(many.waiting.text, /^Waiting: 10000 titles or more\./);
  const none = await coverChecksRuntime([{ ...waiting, available: false }], confirm, 'title-translations');
  assert.deepEqual([none.waiting.text, none.toggle.disabled], ['Unavailable: it needs a Claude key.', true]);
});

test('cover checks that are not approved stay off and nothing is sent', async () => {
  const ui = await coverChecksRuntime([{ available: true, enabled: false, missing: 1, unsettled: 0, asked: 0, existing: NO_EXISTING_COVERS, expected_usd: 0.3, highest_usd: 4,
    approval: null, offer: { albums: 10, cost_limit_usd: 8 } }], async () => false);
  ui.toggle.checked = true;
  await ui.toggle.listeners.get('change')();
  assert.deepEqual([ui.sent, ui.toggle.checked, ui.toggle.disabled, ui.error.hidden], [[], false, false, true]);
});

test('cover checks can be turned on only while AI is on', async () => {
  const waiting = { available: true, enabled: false, missing: 1, unsettled: 0, asked: 0, existing: NO_EXISTING_COVERS, expected_usd: 0.3, highest_usd: 4, approval: null,
    offer: { albums: 10, cost_limit_usd: 8 } };
  const ui = await coverChecksRuntime([waiting], undefined, undefined, false);
  assert.equal(ui.toggle.disabled, true);
  assert.match(ui.waiting.text, /^Waiting: 1 album without a cover/);
  await ui.switchAi(true);
  assert.equal(ui.toggle.disabled, false);
  await ui.switchAi(false);
  assert.deepEqual([ui.toggle.disabled, ui.sent], [true, []]);
});

test('cover checks cannot be turned on without a Claude key, and still be turned off', async () => {
  const waiting = { available: false, enabled: false, missing: 2, unsettled: 0, asked: 0, expected_usd: 0.3 };
  const off = await coverChecksRuntime([waiting]);
  assert.equal(off.toggle.disabled, true);
  assert.match(off.waiting.text, /needs a Claude key/);
  assert.equal((await coverChecksRuntime([{ ...waiting, enabled: true }])).toggle.disabled, false);
});
