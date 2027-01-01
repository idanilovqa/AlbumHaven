const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { spawnSync } = require('node:child_process');

const SCRIPT = path.join(__dirname, '..', '..', 'scripts', 'ci', 'python-evidence.cjs');
const { unitsOf } = require('../../scripts/ci/ci-waves.cjs');

// Downloaded artifacts as the Cloud Verification Gate finds them: one folder per shard and attempt.
function shardFolders(shards) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'python-evidence-'));
  for (const [shard, attempt, line] of shards) {
    const folder = path.join(dir, `foundation-versions-python-windows-${shard}-${attempt}`);
    fs.mkdirSync(folder);
    if (line !== undefined) fs.writeFileSync(path.join(folder, 'bounded-interactions-evidence.jsonl'), line);
  }
  return dir;
}

function collect(dir) {
  const out = path.join(dir, 'combined.jsonl');
  const result = spawnSync(process.execPath, [SCRIPT, '--dir', dir, '--out', out], { encoding: 'utf8' });
  return { ...result, combined: fs.existsSync(out) ? fs.readFileSync(out, 'utf8') : null };
}

test('every shard of the plan brings its evidence: the evidence of all attempts is combined', () => {
  const shards = unitsOf('test_python');
  assert.deepEqual(shards, [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]);
  const dir = shardFolders([...shards.map((shard) => [shard, 1, `{"shard":${shard}}`]), [3, 2, '{"shard":"3 again"}']]);
  const { status, stderr, combined } = collect(dir);
  assert.equal(status, 0, stderr);
  assert.deepEqual(combined.split('\n').filter(Boolean).sort(),
    [...shards.map((shard) => `{"shard":${shard}}`), '{"shard":"3 again"}'].sort());
});

// Run 51474791425: the download saw 100 of 182 artifacts and brought shards 1, 4, 6 and 8, and every contract then
// read "did not measure". The missing shards are named first, and nothing is combined.
test('missing shards fail by name before any contract is checked', () => {
  const dir = shardFolders([[1, 1, '{}'], [4, 1, '{}'], [6, 1, '{}'], [8, 1, '{}'], [2, 1, undefined]]);
  const { status, stderr, combined } = collect(dir);
  assert.equal(status, 1);
  assert.equal(combined, null);
  assert.equal(stderr.trim(), 'Python contract evidence is incomplete: shards 2, 3, 5, 7, 9, 10, 11, 12, 13 and 14 of 14 brought no '
    + 'bounded-interactions-evidence.jsonl (artifact foundation-versions-python-windows-<shard>-<attempt>). '
    + 'Found shards 1, 4, 6 and 8.');
});
