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

function whereShownEditor(recorded = [{ message: 'Tag changes saved.', ...PLACED, overlaps: ['A card under the toast'] }]) {
  const { editor, events, page } = savedEditor();
  const presentations = { jsonValue: async () => { events.push('read-presentations'); return recorded; } };
  let recorderStopped = 0;
  Object.assign(editor, {
    // The toast closes on its own, so its hidden state is not tied to a click.
    repairAlert: { ...editor.repairAlert, _expect: async (expression) => { events.push(`alert:${expression}`); return { matches: true, received: { value: true }, log: [] }; } },
    recordRepairAlertPresentations: async () => { events.push('record'); return presentations; },
    stopRecordingRepairAlertPresentations: async (received) => {
      assert.equal(received, presentations);
      recorderStopped += 1;
    },
    waitForPostSaveViewRequestFinished: async ({ timeout }) => { assert.equal(timeout, 60000); events.push('view-settled'); },
  });
  return { editor, events, page, stopped: () => recorderStopped };
}

test('a saved notice is proven on the page where it appeared, and only then does the case go on', async () => {
  const { TagEditorActions } = await import('../e2e/actions/tagEditorActions.js');
  const { editor, events, page, stopped } = whereShownEditor();
  await new TagEditorActions(editor).applyAndWaitForSavedFiles({
    savedNotificationDelivery: 'where-shown',
    onSaveTaskCompleted: () => events.push('save-committed'),
    afterSavedNotification: () => events.push('close-details'),
  });
  const sequence = ['record', 'confirm', 'save-committed', 'read-presentations', 'alert:to.be.hidden', 'view-settled', 'close-details'];
  for (let index = 0; index < sequence.length; index++) {
    assert.ok(events.includes(sequence[index]), JSON.stringify(events));
    if (index) assert.ok(events.indexOf(sequence[index - 1]) < events.indexOf(sequence[index]), JSON.stringify(events));
  }
  assert.equal(events.includes('dismiss'), false);
  assert.equal(stopped(), 1);
  assert.equal(page.listenerCount('request'), 0);
  assert.equal(page.listenerCount('response'), 0);
});

test('a failure after the save and a failing recorder clean-up are both reported', async () => {
  const { TagEditorActions } = await import('../e2e/actions/tagEditorActions.js');
  const { editor } = whereShownEditor();
  editor.waitForPostSaveViewRequestFinished = async () => { throw new Error('The view never settled'); };
  editor.stopRecordingRepairAlertPresentations = async () => { throw new Error('Recorder cleanup failed'); };
  await assert.rejects(
    new TagEditorActions(editor).applyAndWaitForSavedFiles({ savedNotificationDelivery: 'where-shown' }),
    (error) => {
      assert.equal(error instanceof AggregateError, true);
      assert.deepEqual(error.errors.map(item => item.message), ['The view never settled', 'Recorder cleanup failed']);
      return true;
    },
  );
});

test('every case names a delivery the shared save knows', () => {
  const specs = path.join(__dirname, '..', 'e2e', 'specs');
  const named = fs.readdirSync(specs).filter(name => name.endsWith('.js')).flatMap((name) => (
    [...fs.readFileSync(path.join(specs, name), 'utf8').matchAll(/savedNotificationDelivery: '([^']+)'/gu)].map(match => `${name}: ${match[1]}`)
  ));
  assert.ok(named.length > 0);
  assert.deepEqual(named.filter(entry => !/: (?:current-view|where-shown)$/u.test(entry)), []);
});

test('the recorder keeps a running notice that becomes the saved one, and not a notice from before it', async () => {
  const { inspectRepairAlert } = await import('../e2e/poms/tagEditor.js');
  const observers = [];
  let visible = true;
  let message = 'Saved changes to 1 track.';
  const alert = {
    classList: { contains: value => value === 'is-visible' && visible },
    contains: () => false,
    getBoundingClientRect: () => ({ left: 10, top: 10, right: 210, bottom: 70, width: 200, height: 60 }),
    querySelector: () => ({ textContent: message }),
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
    disconnect() { this.stopped = true; }
    observe(target) { this.target = target; }
  };
  global.document = { elementsFromPoint: () => [], querySelectorAll: () => [] };
  global.getComputedStyle = () => ({ display: 'block', opacity: '1', visibility: 'visible' });
  global.innerHeight = 800;
  global.innerWidth = 1200;
  try {
    const presentations = inspectRepairAlert(alert, '#repair-alert-message');
    assert.deepEqual(Array.from(presentations), [], 'an earlier notice proves nothing about this save');
    const [observer] = observers;
    assert.equal(observer.target, alert);
    for (const next of [message, 'Updating 1 track.', 'Saved changes to 1 track.', 'Saved changes to 1 track.']) {
      message = next;
      observer.callback();
    }
    visible = false;
    observer.callback();
    assert.deepEqual(Array.from(presentations), [
      { message: 'Updating 1 track.', ...PLACED }, { message: 'Saved changes to 1 track.', ...PLACED },
    ]);
    presentations.stop();
    assert.equal(observer.stopped, true);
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

test('a timed saved toast shown off screen, unrendered or with another message still fails', async () => {
  const { confirmTimedSavedNotification } = await import('../e2e/helpers/savedNotificationDelivery.js');
  for (const recorded of [
    { message: 'Tag changes saved.', ...PLACED, withinViewport: false },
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
