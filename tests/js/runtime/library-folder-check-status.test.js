const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function loadStatusHelpers() {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync(path.join(__dirname,
    '../../../music_app/static/js/runtime/status-ui-helpers.js'), 'utf8'), context);
  return context;
}

test('the watcher folder check shows its progress in the library status indicator and keeps it busy', () => {
  const context = loadStatusHelpers();
  const status = { folder_check_in_progress: true, folder_check_processed: 120, folder_check_total: 3000 };

  const parts = Array.from(context.buildStatusIndicatorTitleParts(status));

  assert.ok(parts.includes('Checking library folders for missed changes: 120 / 3000'));
  assert.ok(!parts.includes('Library ready'));
  assert.equal(context.resolveStatusIndicatorTone(status), 'busy');
});

test('a folder check before its first count names itself without numbers; an idle library is ready', () => {
  const context = loadStatusHelpers();

  assert.ok(Array.from(context.buildStatusIndicatorTitleParts({ folder_check_in_progress: true }))
    .includes('Checking library folders for missed changes'));
  assert.ok(Array.from(context.buildStatusIndicatorTitleParts({ folder_check_in_progress: false }))
    .includes('Library ready'));
  assert.equal(context.resolveStatusIndicatorTone({ folder_check_in_progress: false }), 'done');
});
