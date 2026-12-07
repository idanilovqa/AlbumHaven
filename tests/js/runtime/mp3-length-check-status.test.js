// LIB-010 (owner, 2026-12-05): the one-time MP3 length check shows one Library status line while it runs.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const context = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/loader-status-helpers.js'), 'utf8'), context);

test('the running MP3 length check is one status line with its checked, total, corrected and incomplete counts', () => {
  const lines = context.buildLoaderStatusLines({
    mp3_length_check_in_progress: true, mp3_length_check_checked: 1240, mp3_length_check_total: 52000,
    mp3_length_check_corrected: 12, mp3_length_check_incomplete: 3,
  }, { scanPageVisible: true });
  assert.deepEqual(JSON.parse(JSON.stringify(lines)), [
    { title: 'Checking MP3 lengths', detail: '1,240 of 52,000 (12 corrected, 3 incomplete)' },
  ]);
});

test('a completed MP3 length check shows no line', () => {
  const lines = context.buildLoaderStatusLines({ mp3_length_check_in_progress: false }, { scanPageVisible: true });
  assert.equal(lines.some(line => line.title === 'Checking MP3 lengths'), false);
});
