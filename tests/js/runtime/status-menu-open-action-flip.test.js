// FTC-LIBROOTS-023 on PR Gates, 2026-12-24: the case opened the Library menu while a cover run was ending,
// clicked the button that read "Go to Library Status Page" and started a second Full Rescan instead.
// This drives the real menu code: an open menu's first button changes its action in place on a status update.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const repoRoot = path.join(__dirname, '..', '..', '..');
const read = (file) => fs.readFileSync(path.join(repoRoot, file), 'utf8');
const statusSource = read('music_app/static/js/runtime/status-ui-helpers.js');
const galleryEventsSource = read('music_app/static/js/runtime/bootstrap-gallery-event-handlers.js');

// The delegated click handler's two branches for the menu's first button, as the app runs them.
const clickBranches = galleryEventsSource.slice(
  galleryEventsSource.indexOf("const fullRescanAction = event.target.closest('[data-status-action=\"full-rescan\"]');"),
  galleryEventsSource.indexOf("const fetchCoversAction = event.target.closest('[data-status-action=\"fetch-covers\"]');"),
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

function loadOpenMenu(status) {
  const buttons = {
    'scan-action': button('scan-action', 'full-rescan', 'Full Rescan'),
    'cover-action': button('cover-action', 'fetch-covers', 'Fetch Album Covers'),
    'scan-page': button('scan-page', 'go-to-scan-page', 'Open Library Status Page'),
  };
  const menu = {
    id: 'status-context-menu',
    hidden: true,
    dataset: { statusActionSignature: 'full-rescan|fetch-covers|go-to-scan-page' },
    querySelector: (selector) => buttons[/^\[data-status-role="([^"]+)"\]$/u.exec(selector)?.[1]] || null,
  };
  const started = [];
  const context = {
    state: { status: { ...status }, ui: {} },
    document: { getElementById: (id) => (id === 'status-context-menu' ? menu : null) },
    // The poll's payload becomes the page's status, as response-state-helpers.js applies it.
    applyStatusPayload(payload) { context.state.status = { ...payload }; return context.state.status; },
    openGalleryMainSurface(_key, _anchor, surface) { surface.hidden = false; return surface; },
    hideStatusContextMenu() { menu.hidden = true; },
    triggerLibraryRefresh(fullRescan) { started.push(fullRescan ? 'full rescan' : 'scan'); },
    openScanPage() { started.push('status page'); },
  };
  vm.createContext(context);
  vm.runInContext(statusSource, context, { filename: 'status-ui-helpers.js' });
  vm.runInContext(
    `function clickStatusMenuButton(event) {\n${clickBranches}\n}`, context, { filename: 'bootstrap-gallery-event-handlers.js' },
  );
  context.showStatusContextMenu({});
  return {
    buttons,
    menu,
    started,
    statusUpdate: (payload) => context.updateStatusIndicator(payload),
    click: (target) => context.clickStatusMenuButton({ target, preventDefault() {} }),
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

test('a status update to idle turns the open menu\'s status-page button into Full Rescan under the pointer', () => {
  const run = loadOpenMenu(COVERS_RUNNING);
  const underThePointer = run.buttons['scan-action'];
  assert.equal(underThePointer.textContent, 'Go to Library Status Page');

  run.statusUpdate(IDLE);

  assert.equal(run.menu.hidden, false, 'the menu stays open through the update');
  assert.equal(underThePointer.getAttribute('data-status-action'), 'full-rescan');
  assert.equal(underThePointer.textContent, 'Full Rescan');
  run.click(underThePointer);
  assert.deepEqual(run.started, ['full rescan'], 'the click that aimed at the status page starts a Full Rescan');
});

test('the separate status-page button keeps its action through every status: it is only hidden while busy', () => {
  const run = loadOpenMenu(IDLE);
  const statusPage = run.buttons['scan-page'];
  assert.equal(statusPage.hidden, false);

  for (const status of [COVERS_RUNNING, IDLE, { ...IDLE, scan_in_progress: true }, IDLE]) {
    run.statusUpdate(status);
    assert.equal(statusPage.getAttribute('data-status-action'), 'go-to-scan-page');
    assert.equal(statusPage.textContent, 'Open Library Status Page');
  }
  run.click(statusPage);
  assert.deepEqual(run.started, ['status page']);
});
