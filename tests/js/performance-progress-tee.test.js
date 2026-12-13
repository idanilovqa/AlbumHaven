const test = require('node:test');
const assert = require('node:assert/strict');
const { Writable } = require('node:stream');
const { formatProgressLine, runWithProgress } = require('../../scripts/performance-progress-tee.cjs');

function sink() {
  const chunks = [];
  const stream = new Writable({ write(chunk, _encoding, done) { chunks.push(String(chunk)); done(); } });
  return { stream, text: () => chunks.join('') };
}

test('progress lines carry a wall-clock timestamp and the elapsed attempt time', () => {
  const startedAt = Date.parse('2026-12-06T10:00:00.000Z');
  assert.equal(
    formatProgressLine('ok 1 [synthetic] case (3.1s)', startedAt, startedAt + 12345),
    '[performance-progress 2026-12-06T10:00:12.345Z +12.3s] ok 1 [synthetic] case (3.1s)\n',
  );
});

test('the tee passes output through unchanged and mirrors each line while the attempt runs', async () => {
  const stdout = sink();
  const stderr = sink();
  const progress = [];
  const code = await runWithProgress([
    '-e',
    "process.stdout.write('first\\nsec'); setTimeout(() => { process.stdout.write('ond\\n'); process.stderr.write('warn\\n'); process.exitCode = 3; }, 50);",
  ], { writeProgress: (text) => progress.push(text), stdout: stdout.stream, stderr: stderr.stream });

  assert.equal(code, 3);
  assert.equal(stdout.text(), 'first\nsecond\n');
  assert.equal(stderr.text(), 'warn\n');
  const mirrored = progress.map((line) => line.replace(/^\[performance-progress \S+ \+\d+\.\ds\] /, ''));
  assert.deepEqual(mirrored, ['first\n', 'second\n', 'warn\n', 'attempt process ended: exit 3\n']);
});

test('a silent attempt writes a heartbeat naming its last line', async () => {
  const progress = [];
  await runWithProgress(['-e', "console.log('waiting for gallery'); setTimeout(() => {}, 250);"], {
    writeProgress: (text) => progress.push(text),
    stdout: sink().stream,
    stderr: sink().stream,
    heartbeatMs: 100,
  });
  assert.ok(progress.some((line) => /no output for \d+s; last line: waiting for gallery/.test(line)), progress.join(''));
});

test('without a progress descriptor the tee only passes output through', async () => {
  const stdout = sink();
  const code = await runWithProgress(['-e', "console.log('only')"], {
    writeProgress: null, stdout: stdout.stream, stderr: sink().stream,
  });
  assert.equal(code, 0);
  assert.equal(stdout.text(), 'only\n');
});
