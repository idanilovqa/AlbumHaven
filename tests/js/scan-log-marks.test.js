const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

test('a scan step is marked at the first look after its line, also when a write cut the line', async (t) => {
  const { watchScanLog } = await import('../e2e/helpers/scanLogMarks.js');
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'scan-log-marks-'));
  t.after(() => fs.rmSync(folder, { recursive: true, force: true }));
  const log = path.join(folder, 'app.log');
  fs.writeFileSync(log, 'Scan cache read (an earlier scan)\n');
  const marks = watchScanLog({ read: 'Scan cache read', grouped: 'scan cache grouped' }, log);
  assert.deepEqual(marks.look(), {}, 'lines from before the call do not count');
  fs.appendFileSync(log, 'Scan cache re');
  assert.deepEqual(marks.look(), {});
  fs.appendFileSync(log, 'ad pages=32\n');
  const readAt = marks.look().read;
  assert.ok(readAt > 0);
  fs.appendFileSync(log, 'Library scan cache grouped\nScan cache read again\n');
  assert.ok(marks.look().grouped >= readAt);
  assert.equal(marks.at.read, readAt, 'the first look that saw it stays');
  assert.throws(() => watchScanLog({ read: 'x' }, ''), /ALBUM_HAVEN_SCAN_APP_LOG_PATH/u);
});
