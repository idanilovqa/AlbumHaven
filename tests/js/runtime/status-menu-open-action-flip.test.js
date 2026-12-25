// FTC-LIBROOTS-023 on PR Gates: the case opened the Library menu while a cover run was ending,
// clicked the button that read "Go to Library Status Page" and started a second Full Rescan instead: a status
// update had changed that button's action in place. The rule now: an open menu keeps the rows it opened with
// until it closes, so nothing changes under the pointer; reopening shows the current state. This drives the
// real menu code.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (file) => fs.readFileSync(path.join(repoRoot, file), 'utf8');
const statusSource = read('music_app/static/js/runtime/status-ui-helpers.js');
const galleryEventsSource = read('music_app/static/js/runtime/bootstrap-gallery-event-handlers.js');
const refreshSource = read('music_app/static/js/runtime/gallery-refresh-and-status.js');
// The app's own Full Rescan starter, whose guard answers a click on a row that is out of date.
const triggerLibraryRefreshSource = refreshSource.slice(
  refreshSource.indexOf('async function triggerLibraryRefresh('),
  refreshSource.indexOf('\nfunction claimLocalViewStateNavigation('),
);

// The delegated click handler's branches for the menu's rows, as the app runs them.
const clickBranches = galleryEventsSource.slice(
  galleryEventsSource.indexOf("const fullRescanAction = event.target.closest('[data-status-action=\"full-rescan\"]');"),
  galleryEventsSource.indexOf("const artistProblemAction = event.target.closest('[data-open-musicbrainz-artist-problem]');"),
);

// The app's own cover actions, which answer a click on a cover row that is out of date.
const coverSource = read('music_app/static/js/runtime/utility-loaders-and-cover-lookup.js');
const coverActionsSource = coverSource.slice(
  coverSource.indexOf('async function fetchUnsuccessfulAlbumCovers('),
  coverSource.indexOf('\nasync function loadUtilityRules('),
);

function button(role, action, label) {
  const attributes = new Map([['data-status-role', role], ['data-status-action', action]]);
  return {
    hidden: false,
    disabled: false,
    textContent: label,
    getAttribute: (name) => attributes.get(name) ?? null,
    setAttribute(name, value) { attributes.set(name, String(value)); },
    // One element matches the selector of the action it carries at the moment of the click.
    closest(selector) { return selector === `[data-status-action="${attributes.get('data-status-action')}"]` ? this : null; },
  };
}

const ROLES = ['scan-action', 'cover-action', 'musicbrainz-sync', 'scan-page'];

function loadOpenMenu(status, { realFullRescan = false, realCoverActions = false } = {}) {
  const buttons = {
    'scan-action': button('scan-action', 'full-rescan', 'Full Rescan'),
    'cover-action': button('cover-action', 'fetch-covers', 'Fetch Album Covers'),
    'musicbrainz-sync': button('musicbrainz-sync', 'musicbrainz-sync', 'MusicBrainz sync'),
    'scan-page': button('scan-page', 'go-to-scan-page', 'Open Library Status Page'),
  };
  const rendered = [];
  const menu = {
    id: 'status-context-menu',
    hidden: true,
    dataset: { statusActionSignature: 'full-rescan|fetch-covers|musicbrainz-sync|go-to-scan-page' },
    set innerHTML(html) { rendered.push(html); },
    querySelector: (selector) => buttons[/^\[data-status-role="([^"]+)"\]$/u.exec(selector)?.[1]] || null,
  };
  const started = [];
  const toasts = [];
  const requests = [];
  const context = {
    state: { status: { allowed_actions: { 'catalogue.enrichment.request': true }, ...status }, ui: {} },
    // The indicator is absent, so a status update ends after the menu; the Full Rescan starter is given one.
    document: { getElementById: (id) => (id === 'status-context-menu' ? menu : (id === 'scan-indicator' && context.indicator) || null) },
    ButtonComponent: { renderButton: ({ label }) => `<button>${label}</button>` },
    // The poll's payload becomes the page's status, as response-state-helpers.js applies it.
    applyStatusPayload(payload) {
      context.state.status = { allowed_actions: context.state.status.allowed_actions, ...payload };
      return context.state.status;
    },
    openGalleryMainSurface(_key, _anchor, surface) { surface.hidden = false; return surface; },
    hideStatusContextMenu() { menu.hidden = true; },
    triggerLibraryRefresh(fullRescan) { started.push(fullRescan ? 'full rescan' : 'scan'); },
    openScanPage() { started.push('status page'); },
    fetchUnsuccessfulAlbumCovers() { started.push('fetch covers'); },
    showToast(message) { toasts.push(message); },
    fetch(url) { requests.push(url); return new Promise(() => {}); },
    claimLibraryStatusAction: () => ({}),
    settleLibraryStatusAction: () => true,
    scheduleStatusPoll() {},
    console: { log() {}, error() {} },
  };
  vm.createContext(context);
  vm.runInContext(statusSource, context, { filename: 'status-ui-helpers.js' });
  if (realFullRescan) vm.runInContext(triggerLibraryRefreshSource, context, { filename: 'gallery-refresh-and-status.js' });
  if (realCoverActions) vm.runInContext(coverActionsSource, context, { filename: 'utility-loaders-and-cover-lookup.js' });
  vm.runInContext(
    `function clickStatusMenuButton(event) {\n${clickBranches}\n}`, context, { filename: 'bootstrap-gallery-event-handlers.js' },
  );
  const open = () => context.showStatusContextMenu({});
  open();
  return {
    buttons,
    menu,
    rendered,
    started,
    toasts,
    requests,
    context,
    // What the user sees and what each row does: shown or not, label, action, enabled or not.
    rows: () => ROLES.map((role) => [
      role, buttons[role].hidden, buttons[role].textContent, buttons[role].getAttribute('data-status-action'), buttons[role].disabled,
    ]),
    statusUpdate: (payload) => context.updateStatusIndicator(payload),
    click: (target) => context.clickStatusMenuButton({ target, preventDefault() {} }),
    reopen() { context.hideStatusContextMenu(); open(); },
  };
}

const COVERS_RUNNING = { scan_in_progress: false, relations_in_progress: false, covers_in_progress: true };
const IDLE = { scan_in_progress: false, relations_in_progress: false, covers_in_progress: false };

test('the click handler branches under test are the app\'s own', () => {
  assert.match(clickBranches, /triggerLibraryRefresh\(true\)/u);
  assert.match(clickBranches, /openScanPage\(\)/u);
});

test('during a cover run the open menu offers the status page on its first button and hides the separate one', () => {
  const run = loadOpenMenu(COVERS_RUNNING);

  assert.equal(run.menu.hidden, false);
  assert.equal(run.buttons['scan-action'].getAttribute('data-status-action'), 'go-to-scan-page');
  assert.equal(run.buttons['scan-action'].textContent, 'Go to Library Status Page');
  assert.equal(run.buttons['scan-page'].hidden, true);

  run.click(run.buttons['scan-action']);
  assert.deepEqual(run.started, ['status page']);
});

const SCANNING = { ...IDLE, scan_in_progress: true, album_total: 12 };
const COVERS_CANCELABLE = { ...COVERS_RUNNING, covers_cancelable: true };
const COVERS_QUEUED = { ...IDLE, pending_cover_refresh_after_scan: true };
const STATUSES = { IDLE, SCANNING, COVERS_RUNNING, COVERS_CANCELABLE, COVERS_QUEUED };

test('a status update to idle leaves the open menu\'s status-page button what it was; reopening shows Full Rescan', () => {
  const run = loadOpenMenu(COVERS_RUNNING);
  const underThePointer = run.buttons['scan-action'];
  assert.equal(underThePointer.textContent, 'Go to Library Status Page');

  run.statusUpdate(IDLE);

  assert.equal(run.menu.hidden, false, 'the menu stays open through the update');
  assert.equal(underThePointer.getAttribute('data-status-action'), 'go-to-scan-page');
  assert.equal(underThePointer.textContent, 'Go to Library Status Page');
  assert.equal(run.buttons['scan-page'].hidden, true);
  run.click(underThePointer);
  assert.deepEqual(run.started, ['status page'], 'the click does what the row said when the menu opened');

  run.reopen();
  assert.equal(underThePointer.getAttribute('data-status-action'), 'full-rescan');
  assert.equal(underThePointer.textContent, 'Full Rescan');
  assert.equal(run.buttons['scan-page'].hidden, false);
});

test('an open menu keeps every row it opened with through every status; a reopened one shows the current status', () => {
  for (const [openedAs, opening] of Object.entries(STATUSES)) {
    const run = loadOpenMenu(opening);
    const opened = run.rows();
    for (const [name, next] of Object.entries(STATUSES)) {
      run.statusUpdate(next);
      assert.deepEqual(run.rows(), opened, `opened ${openedAs}, then ${name}`);
      assert.equal(run.menu.hidden, false);
    }
    for (const [name, next] of Object.entries(STATUSES)) {
      run.statusUpdate(next);
      run.reopen();
      assert.deepEqual(run.rows(), loadOpenMenu(next).rows(), `opened ${openedAs}, reopened ${name}`);
    }
  }
});

test('an open menu keeps the rows it has when the account\'s actions change; the next opening renders them', () => {
  const run = loadOpenMenu(IDLE);
  run.context.state.status.allowed_actions = {};

  run.statusUpdate(SCANNING);
  assert.deepEqual(run.rendered, [], 'no row is added or removed under the pointer');

  run.reopen();
  assert.equal(run.rendered.length, 1);
  assert.doesNotMatch(run.rendered[0], /MusicBrainz sync/u);
});

test('a scan that starts by itself under an open idle menu: Full Rescan stays, and its click starts no second scan', () => {
  const run = loadOpenMenu(IDLE, { realFullRescan: true });
  const fullRescan = run.buttons['scan-action'];

  run.statusUpdate(SCANNING);
  assert.equal(fullRescan.textContent, 'Full Rescan');
  assert.equal(fullRescan.disabled, false);

  // The app's own guard in triggerLibraryRefresh answers it; the server's 409 "already_running" stands behind it.
  run.context.indicator = {};
  run.click(fullRescan);
  assert.deepEqual(run.toasts, ['Library scan is already running.']);
  assert.deepEqual(run.requests, [], 'no refresh request is sent');
});

test('a cover run that starts by itself under an open idle menu: Fetch Album Covers stays, and its click says a run is on', () => {
  const run = loadOpenMenu(IDLE, { realCoverActions: true });
  const fetchCovers = run.buttons['cover-action'];

  run.statusUpdate({ ...COVERS_CANCELABLE, covers_processed: 7, covers_total: 20 });
  assert.equal(fetchCovers.textContent, 'Fetch Album Covers');
  assert.equal(fetchCovers.disabled, false);

  run.click(fetchCovers);
  assert.deepEqual(run.toasts, ['Album cover scan is already running.']);
  assert.deepEqual(run.requests, [], 'no second fetch is asked for');
  assert.equal(run.context.state.status.covers_processed, 7, 'the running scan\'s shown progress is left alone');
});

test('a cover run that ends under an open busy menu: Cancel stays, and its click says nothing is running', () => {
  const run = loadOpenMenu(COVERS_CANCELABLE, { realCoverActions: true });
  const cancel = run.buttons['cover-action'];
  assert.equal(cancel.textContent, 'Cancel Album Cover Scan');

  run.statusUpdate({ ...IDLE, covers_outcome: 'completed' });
  assert.equal(cancel.textContent, 'Cancel Album Cover Scan');
  assert.equal(cancel.disabled, false);

  run.click(cancel);
  assert.deepEqual(run.toasts, ['No album cover scan is running.']);
  assert.deepEqual(run.requests, [], 'nothing is cancelled');
  assert.equal(run.context.state.status.covers_outcome, 'completed');
});

test('a running cover scan is still cancelled from a menu that shows it', () => {
  const run = loadOpenMenu(COVERS_CANCELABLE, { realCoverActions: true });

  run.click(run.buttons['cover-action']);
  assert.deepEqual(run.requests, ['/utilities/cancel-cover-scan']);
  assert.deepEqual(run.toasts, []);
});

test('the MusicBrainz row still goes busy under the user\'s own click in the open menu, and free again after it', async () => {
  const run = loadOpenMenu(IDLE);
  const sync = run.buttons['musicbrainz-sync'];
  run.context.setMusicBrainzSyncFeedback = () => {};

  run.click(sync);
  assert.equal(run.menu.hidden, false, 'this click leaves the menu open: its answer is shown inside it');
  assert.equal(sync.disabled, true);
  assert.equal(sync.textContent, 'MusicBrainz sync');
  assert.equal(sync.getAttribute('data-status-action'), 'musicbrainz-sync');

  run.context.state.status.musicbrainz_sync_in_progress = false;
  run.context.syncStatusContextMenu();
  assert.equal(sync.disabled, false);
});
