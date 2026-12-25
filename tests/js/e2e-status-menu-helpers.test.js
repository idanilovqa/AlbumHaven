const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// An open Library menu keeps the rows it opened with until
// it closes (tests/js/runtime/status-menu-open-action-flip.test.js). A click on an open menu therefore does what
// the row says, and a helper that needs another row closes the menu and opens it again: waiting on an open menu
// for a row to change waits for ever. The real e2e actions run here against a stand-in for that menu.
const READS_BEFORE_GIVING_UP = 40;

function standInMenu(statusAtRead) {
  let reads = 0;
  let readsOfThisOpening = 0;
  let opened = null;
  const started = [];
  const openings = [];
  // status-ui-helpers.js syncStatusContextMenu, taken once when the menu opens.
  const rowsFor = ({ scan = false, covers = false }) => ({
    scan: scan || covers
      ? { action: 'go-to-scan-page', label: 'Go to Library Status Page' }
      : { action: 'full-rescan', label: 'Full Rescan' },
    cover: covers
      ? { action: 'cancel-cover-scan', label: 'Cancel Album Cover Scan' }
      : { action: 'fetch-covers', label: 'Fetch Album Covers' },
    statusPageHidden: scan || covers,
  });
  const read = (value) => async () => {
    reads += 1;
    readsOfThisOpening += 1;
    if (readsOfThisOpening > READS_BEFORE_GIVING_UP) {
      throw new Error(`the open menu keeps its rows: read ${readsOfThisOpening} times without being reopened`);
    }
    assert.ok(opened, 'the menu is closed');
    return value();
  };
  const open = () => {
    opened = rowsFor(statusAtRead(reads));
    readsOfThisOpening = 0;
    openings.push(opened.scan.label);
  };
  const close = () => { opened = null; };
  const activate = (action) => { started.push(action); close(); };
  const row = (name) => ({
    getAttribute: read(() => opened[name].action),
    textContent: read(() => opened[name].label),
    isVisible: read(() => true),
    isEnabled: read(() => true),
    async click() { assert.ok(opened, 'the menu is closed'); activate(opened[name].action); },
  });
  const appBar = {
    statusContextMenu: { isVisible: async () => opened !== null },
    scanIndicator: { async click({ button }) { assert.equal(button, 'right'); open(); } },
    scanActionButton: row('scan'),
    coverActionButton: row('cover'),
  };
  const scanPage = {
    // '[data-status-action="go-to-scan-page"]:visible': the first row while busy, else the status-page row.
    openStatusPage: { async click() { assert.ok(opened, 'the menu is closed'); activate('go-to-scan-page'); } },
  };
  return { appBar, scanPage, started, openings, open, close, reads: () => reads };
}

async function appBarActions(statusAtRead) {
  const { AppBarActions } = await import('../e2e/actions/appBarActions.js');
  const menu = standInMenu(statusAtRead);
  const actions = new AppBarActions(menu.appBar);
  actions.dismissStatusMenu = async () => menu.close();
  return { actions, menu };
}

test('Full Rescan is found by reopening a menu that opened on a busy library', async () => {
  const { actions, menu } = await appBarActions((reads) => ({ covers: reads < 3 }));
  await actions.triggerFullRescan();
  assert.deepEqual(menu.started, ['full-rescan']);
  assert.deepEqual([menu.openings[0], menu.openings.at(-1)], ['Go to Library Status Page', 'Full Rescan']);
});

test('a label the open menu does not show is found by reopening it; one it shows is read once', async () => {
  const late = await appBarActions((reads) => ({ scan: reads >= 2 }));
  late.menu.open();
  await late.actions.waitForScanActionLabel('Go to Library Status Page');
  assert.deepEqual([late.menu.openings[0], late.menu.openings.at(-1)], ['Full Rescan', 'Go to Library Status Page']);

  const shown = await appBarActions(() => ({ scan: true }));
  shown.menu.open();
  await shown.actions.waitForScanActionLabel('Go to Library Status Page');
  assert.equal(shown.menu.openings.length, 1, 'the menu the caller opened is left as it is');
  assert.equal(shown.menu.reads(), 1, 'as before: one read of the label inside a measured step');
});

test('the cover run\'s Cancel row is found by reopening a menu that opened before the run began', async () => {
  const { actions, menu } = await appBarActions((reads) => ({ scan: reads < 4, covers: reads >= 4 }));
  menu.open();
  await actions.expectActiveCoverScanAction({ timeout: 5000 });
  assert.ok(menu.openings.length > 1);
  await menu.appBar.coverActionButton.click();
  assert.deepEqual(menu.started, ['cancel-cover-scan']);
});

test('the status page opens from the menu as it stands, busy or idle', async () => {
  const { ScanPageActions } = await import('../e2e/actions/scanPageActions.js');
  for (const status of [{ covers: true }, {}]) {
    const menu = standInMenu(() => status);
    const actions = new ScanPageActions(menu.scanPage);
    actions.waitForDedicatedPageVisible = async () => assert.deepEqual(menu.started, ['go-to-scan-page']);
    menu.open();
    await actions.openStatusPageFromMenu();
  }
});

function e2eSources(folder = path.join(__dirname, '..', 'e2e')) {
  return fs.readdirSync(folder, { withFileTypes: true }).flatMap((entry) => {
    const file = path.join(folder, entry.name);
    if (entry.isDirectory()) return e2eSources(file);
    return entry.name.endsWith('.js') ? [[path.relative(path.join(__dirname, '..', 'e2e'), file).replaceAll('\\', '/'), fs.readFileSync(file, 'utf8')]] : [];
  });
}

test('no case waits on an open menu for a row to change, and every status-page open clicks a shown row', () => {
  const sources = e2eSources();
  const byName = Object.fromEntries(sources);
  for (const [name, source] of sources) {
    // The earlier idle-menu wait and the status-page row it clicked: hidden for good on a menu opened busy.
    assert.doesNotMatch(source, /expectMenuShowsIdleLibrary|openStatusPageFromIdleMenu|\[data-status-role="scan-page"\]/u, name);
    // The first row carries this action while busy and the status-page row is then hidden: one of them is shown.
    for (const [locator] of source.matchAll(/\[data-status-action="go-to-scan-page"\][^']*'/gu)) {
      assert.equal(locator, '[data-status-action="go-to-scan-page"]:visible\'', name);
    }
  }
  const waits = byName['actions/appBarActions.js'];
  assert.doesNotMatch(waits.slice(waits.indexOf('async waitForScanActionLabel('), waits.indexOf('async readScanActionLabel(')), /waitForPageCondition/u);
  assert.doesNotMatch(waits.slice(waits.indexOf('async expectActiveCoverScanAction('), waits.indexOf('async triggerRepeatedIncrementalScanAndExpectAlreadyRunning(')), /waitForPageCondition/u);
  const libraryRoots = byName['specs/libraryRootsLifecycle.functional.spec.js'];
  const start = libraryRoots.indexOf("test('FTC-LIBROOTS-023 ");
  const body = libraryRoots.slice(start, libraryRoots.indexOf('\ntest(', start + 1));
  assert.equal((body.match(/scanPageActions\.openStatusPageFromMenu\(\)/gu) || []).length, 2);
  assert.equal((byName['scanPerformance/scanPerformance.spec.js'].match(/scanPageActions\.openStatusPageFromMenu\(\)/gu) || []).length, 3);
});
