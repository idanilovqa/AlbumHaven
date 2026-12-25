const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

function savedEditor(overlap = { rendered: true, withinViewport: true, overlaps: [] }) {
  const events = [];
  let hidden = false;
  const page = new EventEmitter();
  const payload = { ok: true, save_task_id: 'terminal-save', save_task_status: 'completed' };
  const response = {
    request: () => ({ method: () => 'POST' }),
    url: () => 'http://localhost/utilities/edit-tags',
    json: async () => payload, ok: () => true,
  };
  page.waitForResponse = async (predicate, options) => {
    assert.equal(options.timeout, 60000);
    assert.equal(predicate(response), true);
    return response;
  };
  page.locator = () => { throw new Error('Immediate delivery must not navigate to another surface'); };
  const locator = name => ({
    _apiName: 'Locator',
    async _expect(expression, options) {
      assert.equal(options.timeout, 60000);
      events.push(`${name}:${expression}`);
      if (name === 'alert') assert.equal(hidden, expression === 'to.be.hidden');
      return { matches: true, received: { value: true }, log: [] };
    },
    textContent: async () => (name === 'message' ? 'Tag changes saved.' : ''),
    toString: () => name,
  });
  return {
    events, page,
    editor: {
      page,
      applyButton: { click: async () => events.push('apply') },
      confirmButton: { click: async () => events.push('confirm') },
      confirmDialog: locator('confirm'), overlay: locator('editor'), confirmOverlay: locator('confirmation'),
      repairAlertMessage: locator('message'), repairAlert: locator('alert'),
      readRepairAlertOverlap: async () => { events.push('measure-overlap'); return overlap; },
      repairAlertDismiss: { click: async () => { events.push('dismiss'); hidden = true; } },
    },
  };
}

test('current-view saved delivery is acknowledged before subsequent membership work without navigation', async () => {
  const { TagEditorActions } = await import('../e2e/actions/tagEditorActions.js');
  const { editor, page, events } = savedEditor();
  await new TagEditorActions(editor).applyAndWaitForSavedFiles({
    savedNotificationDelivery: 'current-view',
    onSaveTaskCompleted: () => events.push('save-committed'),
  });
  events.push('inspect-membership');
  const sequence = ['save-committed', 'message:to.have.text', 'alert:to.be.visible',
    'measure-overlap', 'dismiss', 'alert:to.be.hidden', 'inspect-membership'];
  for (let index = 1; index < sequence.length; index++) {
    assert.ok(events.indexOf(sequence[index - 1]) < events.indexOf(sequence[index]), JSON.stringify(events));
  }
  assert.equal(page.listenerCount('request'), 0);
  assert.equal(page.listenerCount('response'), 0);
});

test('current-view delivery retains the non-overlap failure and never dismisses an obstructing notice', async () => {
  const { TagEditorActions } = await import('../e2e/actions/tagEditorActions.js');
  const { editor, page, events } = savedEditor({ rendered: true, withinViewport: true, overlaps: ['Save'] });
  await assert.rejects(new TagEditorActions(editor).applyAndWaitForSavedFiles({
    savedNotificationDelivery: 'current-view',
  }), /overlaps|Save/);
  assert.equal(events.includes('measure-overlap'), true);
  assert.equal(events.includes('dismiss'), false);
  assert.equal(page.listenerCount('request'), 0);
  assert.equal(page.listenerCount('response'), 0);
});

function timedToast(...recorded) {
  const events = [];
  const locator = name => ({
    _apiName: 'Locator',
    async _expect(expression, options) {
      assert.equal(options.timeout, 60000);
      events.push(`${name}:${expression}`);
      return { matches: true, received: { value: true }, log: [] };
    },
    toString: () => name,
  });
  return {
    events,
    presentations: { jsonValue: async () => { events.push('read-presentations'); return recorded; } },
    editor: {
      repairAlertMessage: locator('message'), repairAlert: locator('alert'),
      repairAlertDismiss: { click: async () => events.push('dismiss') },
    },
  };
}

const PLACED = { rendered: true, withinViewport: true, overlaps: [] };

test('status delivery installs its Status-gated recorder before navigation', () => {
  const helperSource = fs.readFileSync(
    path.join(__dirname, '..', 'e2e', 'helpers', 'savedNotificationDelivery.js'),
    'utf8',
  );
  const recorderStart = helperSource.indexOf('recordRepairAlertPresentations');
  const navigationStart = helperSource.indexOf('beforeNavigation?.()');

  assert.ok(recorderStart >= 0 && recorderStart < navigationStart, helperSource);
  assert.match(helperSource, /recordRepairAlertPresentations\(\{\s*surfaceSelector:\s*'#library-loader'/u);
});

test('status delivery prearms its recorder before save confirmation can show the timed toast', () => {
  const actionsSource = fs.readFileSync(
    path.join(__dirname, '..', 'e2e', 'actions', 'tagEditorActions.js'),
    'utf8',
  );
  const applyStart = actionsSource.indexOf('async applyAndWaitForSavedFiles(options = {})');
  const recorderStart = actionsSource.indexOf('recordRepairAlertPresentations', applyStart);
  const confirmationStart = actionsSource.indexOf('await this.tagEditor.confirmButton.click()', applyStart);

  assert.ok(applyStart >= 0 && recorderStart > applyStart, actionsSource);
  assert.ok(recorderStart < confirmationStart, actionsSource);
});

test('status delivery transfers one prearmed recorder into protected helper cleanup', async () => {
  const { TagEditorActions } = await import('../e2e/actions/tagEditorActions.js');
  const { editor, events } = savedEditor();
  const presentations = {};
  let armed = false;
  let stopCount = 0;
  editor.recordRepairAlertPresentations = async () => {
    armed = true;
    events.push('record');
    return presentations;
  };
  editor.confirmButton.click = async () => {
    assert.equal(armed, true, 'confirmation must not outrun recorder installation');
    events.push('confirm');
  };
  editor.stopRecordingRepairAlertPresentations = async (received) => {
    assert.equal(received, presentations);
    stopCount += 1;
  };

  await assert.rejects(
    new TagEditorActions(editor).applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' }),
    /Immediate delivery must not navigate/,
  );
  assert.ok(events.indexOf('record') < events.indexOf('confirm'), JSON.stringify(events));
  assert.equal(stopCount, 1);
});

test('status delivery retains operation and recorder cleanup failures after ownership transfer', async () => {
  const { TagEditorActions } = await import('../e2e/actions/tagEditorActions.js');
  const { editor } = savedEditor();
  const presentations = {};
  let stopCount = 0;
  editor.recordRepairAlertPresentations = async () => presentations;
  editor.stopRecordingRepairAlertPresentations = async (received) => {
    assert.equal(received, presentations);
    stopCount += 1;
    throw new Error('Recorder cleanup failed');
  };

  await assert.rejects(
    new TagEditorActions(editor).applyAndWaitForSavedFiles({ savedNotificationDelivery: 'status-page' }),
    (error) => {
      assert.equal(error instanceof AggregateError, true);
      assert.deepEqual(error.errors.map(item => item.message), [
        'Immediate delivery must not navigate to another surface',
        'Recorder cleanup failed',
      ]);
      return true;
    },
  );
  assert.equal(stopCount, 1);
});

test('status delivery cleans up recording failures and restores only after Status opens', () => {
  const helperSource = fs.readFileSync(
    path.join(__dirname, '..', 'e2e', 'helpers', 'savedNotificationDelivery.js'),
    'utf8',
  );
  const statusClicked = helperSource.indexOf('await scan.scanPage.openStatusPage.click()');
  const restoreEnabled = helperSource.indexOf('restoreRequired = true');
  const restoreGuard = helperSource.indexOf('if (!restoreRequired)');
  const backNavigation = helperSource.indexOf('await scan.clickBack()');

  assert.ok(statusClicked >= 0 && statusClicked < restoreEnabled, helperSource);
  assert.ok(restoreEnabled < restoreGuard && restoreGuard < backNavigation, helperSource);
  assert.match(
    helperSource,
    /try\s*\{\s*await tagEditor\.stopRecordingRepairAlertPresentations\(presentations\);\s*\}\s*catch \(cleanupError\) \{[\s\S]*?deliveryError = deliveryError/u,
  );
});

test('the presentation recorder ignores Gallery and captures the same toast when Status activates', async () => {
  const { inspectRepairAlert } = await import('../e2e/poms/tagEditor.js');
  const observers = [];
  const surface = { hidden: true };
  const alert = {
    classList: { contains: value => value === 'is-visible' },
    contains: () => false,
    getBoundingClientRect: () => ({ left: 10, top: 10, right: 210, bottom: 70, width: 200, height: 60 }),
    querySelector: () => ({ textContent: 'Tag changes saved.' }),
  };
  const previous = {
    MutationObserver: global.MutationObserver,
    document: global.document,
    getComputedStyle: global.getComputedStyle,
    innerHeight: global.innerHeight,
    innerWidth: global.innerWidth,
  };

  global.MutationObserver = class {
    constructor(callback) { this.callback = callback; observers.push(this); }
    disconnect() {}
    observe(target) { this.target = target; }
  };
  global.document = {
    elementsFromPoint: () => [],
    querySelector: selector => (selector === '#library-loader' ? surface : null),
    querySelectorAll: () => [],
  };
  global.getComputedStyle = () => ({ display: 'block', opacity: '1', visibility: 'visible' });
  global.innerHeight = 800;
  global.innerWidth = 1200;

  try {
    const presentations = inspectRepairAlert(alert, {
      messageSelector: '#repair-alert-message',
      surfaceSelector: '#library-loader',
    });
    assert.deepEqual(Array.from(presentations), []);

    surface.hidden = false;
    observers.find(observer => observer.target === surface).callback();
    assert.deepEqual(Array.from(presentations), [{ message: 'Tag changes saved.', ...PLACED }]);
    presentations.stop();

    global.document.querySelector = () => null;
    const missingSurfacePresentations = inspectRepairAlert(alert, {
      messageSelector: '#repair-alert-message',
      surfaceSelector: '#library-loader',
    });
    assert.deepEqual(Array.from(missingSurfacePresentations), []);
    missingSurfacePresentations.stop();
  } finally {
    Object.assign(global, previous);
  }
});

test('a timed saved toast recorded while shown is confirmed without clicking and closes on its own', async () => {
  const { confirmTimedSavedNotification } = await import('../e2e/helpers/savedNotificationDelivery.js');
  const { editor, events, presentations } = timedToast({ message: 'Tag changes saved.', ...PLACED });
  await confirmTimedSavedNotification(editor, presentations, 'Tag changes saved.', { timeout: 60000 });
  assert.deepEqual(events, ['read-presentations', 'alert:to.be.hidden']);
});

test('a timed saved toast that was never recorded as shown fails even though its message remains', async () => {
  const { confirmTimedSavedNotification } = await import('../e2e/helpers/savedNotificationDelivery.js');
  const { editor, events, presentations } = timedToast();
  await assert.rejects(confirmTimedSavedNotification(editor, presentations, 'Tag changes saved.', { timeout: 100 }));
  assert.equal(events.includes('alert:to.be.hidden'), false);
  assert.equal(events.includes('dismiss'), false);
});

test('a timed saved toast shown off screen, over a control, unrendered or with another message still fails', async () => {
  const { confirmTimedSavedNotification } = await import('../e2e/helpers/savedNotificationDelivery.js');
  for (const recorded of [
    { message: 'Tag changes saved.', ...PLACED, withinViewport: false },
    { message: 'Tag changes saved.', ...PLACED, overlaps: ['Save'] },
    { message: 'Tag changes saved.', rendered: false, withinViewport: false, overlaps: [] },
    { message: 'Another notice.', ...PLACED },
  ]) {
    const { editor, events, presentations } = timedToast(recorded);
    await assert.rejects(confirmTimedSavedNotification(editor, presentations, 'Tag changes saved.', { timeout: 100 }));
    assert.equal(events.includes('alert:to.be.hidden'), false);
    assert.equal(events.includes('dismiss'), false);
  }
});

test('the presentation recorder measures an alert exactly as the overlap read does', async () => {
  const { inspectRepairAlert, measureRepairAlert } = await import('../e2e/poms/tagEditor.js');
  const packed = (text) => text.replace(/\s+/gu, ' ');
  const source = measureRepairAlert.toString();
  const body = packed(source.slice(source.indexOf('{') + 1, source.lastIndexOf('}'))).trim();

  assert.ok(body.length > 500, 'the overlap read has a body to compare');
  assert.ok(
    packed(inspectRepairAlert.toString()).includes(`const measure = () => { ${body} };`),
    'the recorder travels to the page alone, so it repeats the overlap read; the two must stay the same text',
  );
  const pom = fs.readFileSync(path.join(__dirname, '..', 'e2e', 'poms', 'tagEditor.js'), 'utf8');
  assert.match(pom, /repairAlert\.evaluate\(measureRepairAlert\)/u, 'the read by value sends the function that keeps no record');
  assert.match(pom, /repairAlert\.evaluateHandle\(inspectRepairAlert,/u);
});
