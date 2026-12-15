const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const context = vm.createContext({});
vm.runInContext(
  fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/loader-status-helpers.js'), 'utf8'),
  context,
);

test('the one-time file identity backfill shows its progress while it runs (migration 0358)', () => {
  const lines = context.buildLoaderStatusLines({
    file_identity_backfill_in_progress: true,
    file_identity_backfill_checked: 1500,
    file_identity_backfill_total: 163000,
  });
  const line = lines.find((entry) => entry.title === 'Recording file identities');
  assert.ok(line, 'the status line is shown');
  assert.equal(line.detail, '1,500 of 163,000');
});

test('the file identity backfill line is gone once the pass completes', () => {
  const lines = context.buildLoaderStatusLines({ file_identity_backfill_in_progress: false });
  assert.equal(lines.some((entry) => entry.title === 'Recording file identities'), false);
});

test('recording saved cover sources shows its progress only while it runs (migration 0381)', () => {
  const running = context.buildLoaderStatusLines({
    cover_identity_in_progress: true, cover_identity_checked: 500, cover_identity_total: 1200,
  });
  const line = running.find((entry) => entry.title === 'Recording cover file identities');
  assert.ok(line, 'the status line is shown');
  assert.equal(line.detail, '500 of 1,200');
  const idle = context.buildLoaderStatusLines({ cover_identity_in_progress: false });
  assert.equal(idle.some((entry) => entry.title === 'Recording cover file identities'), false);
});
