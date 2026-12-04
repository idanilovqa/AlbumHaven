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
  'cover-lookup-modal-and-drawer.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');

function loadContext() {
  const stored = new Map();
  const context = vm.createContext({
    console,
    document: { getElementById: () => null },
    window: {},
    state: { coverLookup: { modal: {} } },
    getLocalStorageItem: key => stored.get(key) || '',
    setLocalStorageItem: (key, value) => {
      stored.set(key, String(value));
      return true;
    },
    buildSmallAlertHtml: ({ message }) => `<span class="small-alert">${message}</span>`,
    escapeHtml: value => String(value || ''),
  });
  vm.runInContext(helperSource, context, { filename: helperPath });
  return { context, stored };
}

test('interrupted lookup shows one compact dismissible notice and never replays startup copy', () => {
  const { context } = loadContext();
  const interrupted = {
    id: 'eden-interrupted',
    status: 'failed',
    result_kind: 'interrupted',
    progress_label: 'Starting cover search…',
    message: 'Cover lookup stopped before finish. Retry ready.',
  };

  context.applyCoverLookupTaskModalStatus(interrupted);

  assert.equal(context.state.coverLookup.modal.statusText, '');
  assert.equal(context.state.coverLookup.modal.statusTone, 'neutral');
  assert.equal(
    context.state.coverLookup.modal.failureNotice,
    'Previous cover lookup was interrupted.',
  );
  const markup = context.buildCoverLookupModalStatusHtml(false);
  assert.match(markup, /class="cover-lookup-inline-notice"/);
  assert.match(markup, /data-dismiss-cover-lookup-notice="1"/);
  assert.doesNotMatch(markup, /on-page-alert/);
  assert.doesNotMatch(markup, /Starting cover search/);

  context.state.coverLookup.modal.failureNotice = '';
  context.state.coverLookup.modal.statusText = 'Starting cover search…';
  context.applyCoverLookupTaskModalStatus(interrupted);

  assert.equal(context.state.coverLookup.modal.failureNotice, '');
  assert.equal(context.state.coverLookup.modal.statusText, '');
  assert.equal(context.buildCoverLookupModalStatusHtml(false), '');
});

test('only an active lookup may publish its current progress copy', () => {
  const { context } = loadContext();

  context.applyCoverLookupTaskModalStatus({
    id: 'active-lookup',
    status: 'running',
    progress_label: 'Searching providers…',
  });

  assert.equal(context.state.coverLookup.modal.statusText, 'Searching providers…');
  assert.equal(context.state.coverLookup.modal.failureNotice || '', '');
});

test('completed lookup preserves its terminal status copy', () => {
  const { context } = loadContext();

  context.applyCoverLookupTaskModalStatus({
    id: 'completed-lookup',
    status: 'completed',
    message: 'Possible matches are ready.',
  });

  assert.equal(context.state.coverLookup.modal.statusText, 'Possible matches are ready.');
  assert.equal(context.state.coverLookup.modal.failureNotice || '', '');
});

test('the device remembers shown interruption notices in one key: the 20 most recent, for 30 days', () => {
  const { context, stored } = loadContext();
  const day = 24 * 60 * 60 * 1000;
  const now = 1_800_000_000_000;
  stored.set('albumhaven.coverLookup.interruptionNotices.v1', JSON.stringify({ expired: now - 31 * day, recent: now - 29 * day }));
  assert.equal(context.markCoverLookupInterruptionNoticeShown('first', now), true);
  assert.deepEqual(Object.keys(JSON.parse(stored.get('albumhaven.coverLookup.interruptionNotices.v1'))), ['recent', 'first'],
    'a notice shown 30 days ago or more is forgotten');
  for (let index = 0; index < 25; index += 1) {
    assert.equal(context.markCoverLookupInterruptionNoticeShown(`task-${index}`, now + index), true);
  }
  assert.equal(context.markCoverLookupInterruptionNoticeShown('task-24', now + 30), false, 'a shown notice is not shown again');
  const kept = JSON.parse(stored.get('albumhaven.coverLookup.interruptionNotices.v1'));
  assert.equal(Object.keys(kept).length, 20);
  assert.deepEqual(Object.keys(kept).filter(id => !id.startsWith('task-')), [], 'expired and oldest notices went first');
  assert.equal(kept['task-24'], now + 24, 'a notice keeps the time it was first shown');
  assert.equal(kept['task-5'], now + 5);
  assert.equal(kept['task-4'], undefined);
});

test('the one key per task that earlier versions kept moves into the list and is removed', () => {
  const { context, stored } = loadContext();
  stored.set('albumhaven.coverLookup.interruptionNotice.old-task', '1');
  context.removeLocalStorageItemsWithPrefix = (prefix) => {
    const keys = [...stored.keys()].filter(key => key.startsWith(prefix));
    keys.forEach(key => stored.delete(key));
    return keys;
  };
  assert.equal(context.markCoverLookupInterruptionNoticeShown('old-task'), false, 'a notice shown before is not shown again');
  assert.equal(stored.has('albumhaven.coverLookup.interruptionNotice.old-task'), false);
  assert.ok(Number.isFinite(JSON.parse(stored.get('albumhaven.coverLookup.interruptionNotices.v1'))['old-task']));
});
