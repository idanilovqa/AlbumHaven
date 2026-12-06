// SMALL-11 / COV-005 (owner D2, 2026-12-05): the one-time edition repair shows one Library status line while it runs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const context = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/loader-status-helpers.js'), 'utf8'), context);

test('the running edition repair is one status line with its albums checked of the total', () => {
  const lines = context.buildLoaderStatusLines({
    edition_repair_in_progress: true, edition_repair_checked: 3, edition_repair_total: 1200,
  }, { scanPageVisible: true });
  assert.deepEqual(JSON.parse(JSON.stringify(lines)), [{ title: 'Separating editions', detail: '3 of 1,200 albums' }]);
});

test('a completed edition repair shows no line', () => {
  const lines = context.buildLoaderStatusLines({ edition_repair_in_progress: false }, { scanPageVisible: true });
  assert.equal(lines.some(line => line.title === 'Separating editions'), false);
});
