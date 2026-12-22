const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const { summarize, summaryMarkdown, watch } = require('../../scripts/ci/functional-job-report.cjs');

const at = (second) => new Date(Date.UTC(2026, 11, 22, 0, 0, 0) + second * 1000).toISOString();
const span = (phase, from, to, fields = {}) => `[functional-shard-timing] ${JSON.stringify({
  shard: 'functional-3', phase, ms: (to - from) * 1000, ...fields, startedAt: at(from), endedAt: at(to),
})}\n`;
const invocation = (name, from, to, cases = 1) => span('invocation', from, to, { invocation: name, cases, variant: 'started' });

function job(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'functional-job-report-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const lane = (number, shard) => ({ lane: number, shard, log: path.join(root, `${shard}.log`), startedAt: at(0), endedAt: at(100) });
  return { setupMs: 12000, stopFile: path.join(root, 'stop'), lanes: [lane(1, 'functional-3'), lane(2, 'functional-4')] };
}

test('one line per finished invocation reaches the job log while the other lane hangs', async (t) => {
  const manifest = job(t);
  const [log] = manifest.lanes.map((lane) => lane.log);
  const lines = [];
  const waitFor = async (count) => {
    const deadline = Date.now() + 5000;
    while (lines.length < count && Date.now() < deadline) await new Promise((resolve) => { setTimeout(resolve, 5); });
    assert.equal(lines.length, count);
  };
  const watching = watch(manifest, (line) => lines.push(line), 5);
  const text = `secret-looking app output\n::add-mask::value\n${span('image-restore', 1, 4)}${invocation('wave-01-01-playwright-config-js', 4, 34.2, 3)}`;
  // A line the lane has only half written waits for its end.
  fs.writeFileSync(log, text.slice(0, -20));
  await new Promise((resolve) => { setTimeout(resolve, 40); });
  assert.deepEqual(lines, []);
  fs.appendFileSync(log, text.slice(-20));
  await waitFor(1);
  fs.appendFileSync(log, invocation('wave-01-02-playwright-config-js', 40, 50));
  await waitFor(2);
  fs.appendFileSync(log, invocation('wave-01-03-playwright-config-js', 50, 51));
  fs.writeFileSync(manifest.stopFile, '');
  await watching;
  assert.deepEqual(lines, [
    '[functional-progress] lane 1 (functional-3): wave-01-01-playwright-config-js, 3 case(s), finished after 30.2 s',
    '[functional-progress] lane 1 (functional-3): wave-01-02-playwright-config-js, 1 case(s), finished after 10.0 s',
    '[functional-progress] lane 1 (functional-3): wave-01-03-playwright-config-js, 1 case(s), finished after 1.0 s',
  ]);
});

test('a line that is not a well-formed invocation span is never printed', async (t) => {
  const manifest = job(t);
  fs.writeFileSync(manifest.lanes[0].log, [
    '[functional-shard-timing] {"phase":"invocation"',
    invocation('C:\\private\\path', 1, 2),
    span('invocation', 1, 2, { invocation: 'wave-01', cases: 'postgresql://user' }),
  ].join('\n'));
  fs.writeFileSync(manifest.stopFile, '');
  const lines = [];
  await watch(manifest, (line) => lines.push(line), 1);
  assert.deepEqual(lines, []);
});

test('preparation counts every moment outside invocations once, nested and overlapping spans included', (t) => {
  const manifest = job(t);
  fs.writeFileSync(manifest.lanes[0].log, [
    span('image-build', 10, 20),
    // image-prepare holds its settled start, whose line comes first.
    span('settle-start', 21, 28), span('image-writes', 28, 29), span('image-prepare', 20, 30),
    span('image-restore', 30, 34),
    invocation('wave-01-01', 34, 64),
    // Clock rounding can make neighbours overlap.
    span('media-restore', 63.5, 66), span('image-restore', 66, 70), invocation('wave-01-02', 70, 90),
  ].join(''));
  const summary = summarize(manifest);
  const [lane, silent] = summary.lanes;
  assert.equal(lane.invocationMs, 50000);
  assert.equal(lane.preparationMs, 50000);
  assert.deepEqual(Object.fromEntries(lane.phases), {
    'image-build': 10000, 'image-prepare': 10000, 'image-restore': 8000, 'media-restore': 2000, 'no span': 20000,
  });
  // A lane that never wrote a log is all preparation.
  assert.equal(silent.preparationMs, 100000);
  assert.equal(summary.preparationMs, 12000 + 50000 + 100000);
  assert.match(summaryMarkdown(summary), /\*\*Preparation: 162\.0 s\*\*/u);
  assert.match(summaryMarkdown(summary), /\| 1: functional-3 \| 100\.0 s \| 50\.0 s \| 50\.0 s \| no span 20\.0 s, image-build 10\.0 s/u);
});
