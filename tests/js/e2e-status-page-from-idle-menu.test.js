const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// FTC-LIBROOTS-023 (PR Gates run 51681650570): the case opened the Library menu while the cover run after its
// Full Rescan was ending and clicked '[data-status-action="go-to-scan-page"]:visible'. The menu's first button
// carried that action until the status went idle, then became Full Rescan in place
// (tests/js/runtime/status-menu-open-action-flip.test.js): the click started a second Full Rescan and no status
// page opened. The real scan-page actions run here against a stand-in for the menu with its own clock.
function standInMenu({ idleAfterMs, clickLandsAfterMs }) {
  let now = 0;
  const started = [];
  const busy = () => now < idleAfterMs;
  // status-ui-helpers.js syncStatusContextMenu: what each button is at this moment.
  const firstButton = { action: () => (busy() ? 'go-to-scan-page' : 'full-rescan'), hidden: () => false };
  const statusPageButton = { action: () => 'go-to-scan-page', hidden: busy };
  const activate = (button) => started.push(button.action() === 'full-rescan' ? 'full rescan' : 'status page');
  // Playwright's click: the element is found, then the click lands on that element some time later.
  const clickOn = (find) => ({
    async click() {
      const button = find();
      assert.ok(button, 'no element matched within the action timeout');
      now += clickLandsAfterMs;
      assert.equal(button.hidden(), false, 'the element was hidden when the click landed: Playwright waits, then times out');
      activate(button);
    },
  });
  const scanPage = {
    openStatusPage: clickOn(() => [firstButton, statusPageButton]
      .find((button) => button.action() === 'go-to-scan-page' && !button.hidden())),
    statusPageMenuButton: clickOn(() => (statusPageButton.hidden() ? null : statusPageButton)),
    async expectMenuShowsIdleLibrary({ timeout }) {
      for (let waited = 0; busy(); waited += 50, now += 50) {
        if (waited >= timeout) throw new Error(`Timeout ${timeout}ms exceeded.`);
      }
    },
  };
  return { scanPage, started };
}

async function scanPageActions(options) {
  const { ScanPageActions } = await import('../e2e/actions/scanPageActions.js');
  const menu = standInMenu(options);
  const actions = new ScanPageActions(menu.scanPage);
  actions.waitForDedicatedPageVisible = async () => {
    assert.deepEqual(menu.started, ['status page'], '#library-loader stays hidden: no status page was opened');
  };
  return { actions, started: menu.started };
}

test('clicking the visible go-to-scan-page button as a cover run ends starts a Full Rescan', async () => {
  const menu = standInMenu({ idleAfterMs: 100, clickLandsAfterMs: 300 });
  await menu.scanPage.openStatusPage.click();
  assert.deepEqual(menu.started, ['full rescan']);
});

test('the idle-menu action opens the status page whenever the cover run ends and however late the click lands', async () => {
  for (const idleAfterMs of [0, 100, 5000]) {
    for (const clickLandsAfterMs of [0, 300, 3000]) {
      const { actions, started } = await scanPageActions({ idleAfterMs, clickLandsAfterMs });
      await actions.openStatusPageFromIdleMenu();
      assert.deepEqual(started, ['status page'], `idle after ${idleAfterMs} ms, click after ${clickLandsAfterMs} ms`);
    }
  }
});

test('the idle-menu action waits for the idle menu before it clicks and clicks the button whose action never changes', () => {
  const e2e = path.join(__dirname, '..', 'e2e');
  const pom = fs.readFileSync(path.join(e2e, 'poms', 'scanPage.js'), 'utf8');
  assert.match(pom, /this\.statusPageMenuButton = page\.locator\('#status-context-menu \[data-status-role="scan-page"\]'\);/u);
  const idle = pom.slice(pom.indexOf('async expectMenuShowsIdleLibrary('));
  assert.match(idle, /menuScanAction\)\.toHaveAttribute\('data-status-action', 'full-rescan'/u);
  assert.match(idle, /menuCoverAction\)\.toHaveAttribute\('data-status-action', 'fetch-covers'/u);
  assert.match(idle, /menuCoverAction\)\.toBeEnabled\(/u);
});

test('FTC-LIBROOTS-023 opens the status page only from an idle menu', () => {
  const spec = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'specs', 'libraryRootsLifecycle.functional.spec.js'), 'utf8');
  const start = spec.indexOf("test('FTC-LIBROOTS-023 ");
  const body = spec.slice(start, spec.indexOf('\ntest(', start + 1));
  assert.equal((body.match(/scanPageActions\.openStatusPageFromIdleMenu\(\)/gu) || []).length, 2);
  assert.doesNotMatch(body, /openStatusPageFromMenu\(\)/u);
});

// Every other case that opened the status page through the visible go-to-scan-page button, moved 2026-12-24.
function e2eSources(folder = path.join(__dirname, '..', 'e2e')) {
  return fs.readdirSync(folder, { withFileTypes: true }).flatMap((entry) => {
    const file = path.join(folder, entry.name);
    if (entry.isDirectory()) return e2eSources(file);
    return entry.name.endsWith('.js') ? [[path.relative(path.join(__dirname, '..', 'e2e'), file).replaceAll('\\', '/'), fs.readFileSync(file, 'utf8')]] : [];
  });
}

test('no case opens the status page through a button whose action can change under the click', () => {
  const sources = e2eSources();
  const byName = Object.fromEntries(sources);
  // The first menu button is go-to-scan-page only while the library is busy; a locator on that action finds it.
  const onTheAction = sources
    .filter(([, source]) => /\[data-status-action="go-to-scan-page"\]/u.test(source))
    .map(([name]) => name);
  // One is left on purpose: a timed toast must still be showing when Status opens, so that helper cannot wait
  // for an idle library first (see its comment). Its locator stays in the scan page object for it alone.
  assert.deepEqual(onTheAction, ['poms/scanPage.js']);
  const users = sources.filter(([, source]) => /\bopenStatusPage\b(?!From)/u.test(source)).map(([name]) => name).sort();
  assert.deepEqual(users, ['helpers/savedNotificationDelivery.js', 'poms/scanPage.js']);
  assert.doesNotMatch(byName['actions/scanPageActions.js'], /openStatusPageFromMenu/u);

  const statusPageButton = /page\.locator\('#status-context-menu \[data-status-role="scan-page"\]'\)/u;
  assert.match(byName['poms/galleryRegressions.js'], new RegExp(`this\\.openScan=${statusPageButton.source}`, 'u'));
  assert.match(byName['poms/mobileTouchFeedbackPage.js'], new RegExp(`this\\.statusPageAction = ${statusPageButton.source}`, 'u'));
  const scanPerformance = byName['scanPerformance/scanPerformance.spec.js'];
  assert.equal((scanPerformance.match(/scanPageActions\.openStatusPageFromIdleMenu\(\)/gu) || []).length, 3);
});
