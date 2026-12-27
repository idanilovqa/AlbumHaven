'use strict';
// What a measure over its target leaves behind: when it is read, which clock it is taken from, and what it says.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');

const load = (file) => import(pathToFileURL(path.join(__dirname, '..', 'e2e', 'helpers', file)).href);
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// A page whose main thread has worked `work` seconds so far; it notes when it was read.
function watchedPage() {
  const seen = { reads: [], work: 1, frames: { count: 0, listFull: false, longest: [] }, fails: false };
  const session = {
    send: async (method) => {
      if (method !== 'Performance.getMetrics') return {};
      seen.reads.push(performance.now());
      if (seen.fails) throw new Error('Target closed');
      return { metrics: [
        ['TaskDuration', seen.work], ['ScriptDuration', seen.work / 2], ['LayoutDuration', 0], ['RecalcStyleDuration', 0],
      ].map(([name, value]) => ({ name, value })) };
    },
    detach: async () => {},
  };
  const context = {
    newCDPSession: async () => session,
    browser: () => ({ newBrowserCDPSession: async () => ({ send: async () => ({ processInfo: [] }), detach: async () => {} }) }),
  };
  return { seen, page: { context: () => context, evaluate: async () => seen.frames } };
}

const over = (metricId, actualMs, targetMaximum = 40) => ({ metricId, actualMs, targetMaximum, targetMet: false });
const machine = (byRole, { idleMs = 0, wallMs = 100, others = [] } = {}) => ({ byRole, idleMs, wallMs, machineMs: 400, others });

test('the totals are read before the clock starts and after it ends, never while it or another one runs', async () => {
  const { readyClock, startClock, stopClock, takeEndedClocks, whileClockRuns } = await load('clockScope.js');
  const { watchPage } = await load('slowAttemptRecord.js');
  const { page, seen } = watchedPage();
  takeEndedClocks();
  await watchPage(page, { port: 1 });

  await readyClock();
  const startedAt = startClock();
  await readyClock();
  await whileClockRuns(() => delay(5));
  const endedAt = performance.now();
  await stopClock();

  assert.equal(seen.reads.length, 2);
  assert.ok(seen.reads[0] <= startedAt && seen.reads[1] >= endedAt);
});

test('only a measure over its target leaves a record, from the shortest clock that can hold it', async () => {
  const { readyClock, takeEndedClocks, whileClockRuns } = await load('clockScope.js');
  const { noteOverTarget, recordLine, takeSlowRecords, watchPage } = await load('slowAttemptRecord.js');
  const { page, seen } = watchedPage();
  const timed = async (ms, work) => {
    await readyClock();
    await whileClockRuns(async () => { await delay(ms); seen.work += work; });
  };
  takeEndedClocks();
  await watchPage(page, { port: 1 });
  await timed(5, 0);
  await timed(120, 0.119);
  noteOverTarget({ ...over('a.quickMs', 5), targetMet: true });
  noteOverTarget(over('a.slowMs', 60));
  noteOverTarget(over('a.slowMs', 100));
  noteOverTarget(over('a.slowMs', 90));
  noteOverTarget(over('a.longerThanAnyClockMs', 60000));

  const records = await takeSlowRecords();

  assert.deepEqual(records.map(({ metricId, actualMs, targetMs }) => [metricId, actualMs, targetMs]), [['a.slowMs', 100, 40]]);
  assert.ok(records[0].clockMs >= 110, `the long clock, got ${records[0].clockMs}`);
  // A real record, so a field that the line takes and the record lacks shows; the words depend on this computer's load.
  assert.match(recordLine(records[0]),
    /^\[slow-attempt\] a\.slowMs 100 ms \(target 40\), clock slow-attempt-record\.test\.js:\d+ \d+(\.\d)? ms: \S/u);
  assert.doesNotMatch(recordLine(records[0]), /undefined|null|NaN/u);
  assert.equal(records[0].page.workMs, 119);
  assert.match(records[0].clockAt, /slow-attempt-record\.test\.js:\d+/u);
  assert.deepEqual(await takeSlowRecords(), [], 'taking the records ends the watching');
});

test('a clock without a reading before it, a page that is gone and a switched-off record leave none, and fail nothing', async () => {
  const { readyClock, takeEndedClocks, whileClockRuns } = await load('clockScope.js');
  const { noteOverTarget, takeSlowRecords, watchPage } = await load('slowAttemptRecord.js');
  const { page, seen } = watchedPage();
  takeEndedClocks();
  await watchPage(page, { port: 1 });
  await whileClockRuns(() => delay(1));
  noteOverTarget(over('a.ms', 0.5, 0.1));
  assert.deepEqual(await takeSlowRecords(), []);

  await watchPage(page, { port: 1 });
  seen.fails = true;
  await readyClock();
  await whileClockRuns(() => delay(1));
  noteOverTarget(over('a.ms', 0.5, 0.1));
  const [gone] = await takeSlowRecords();
  assert.equal(gone.page, null);
  assert.ok(gone.unread.includes('Target closed'), 'the record says why a part is missing');

  seen.reads.length = 0;
  await watchPage(page, { port: 1, env: { ALBUM_HAVEN_E2E_SLOW_RECORD: 'off' } });
  await readyClock();
  await whileClockRuns(() => delay(1));
  noteOverTarget(over('a.ms', 0.5, 0.1));
  assert.deepEqual([await takeSlowRecords(), seen.reads], [[], []]);
});

test('a slow press has its own record: the totals are read only between two presses', async () => {
  const { samplePresses } = await load('pressSampler.js');
  const { noteOverTarget, takeSlowRecords, watchPage } = await load('slowAttemptRecord.js');
  const { page, seen } = watchedPage();
  const out = [];
  let sent = 0;
  await watchPage(page, { port: 1 });
  const presses = await samplePresses({
    url: () => 'http://127.0.0.1:4810/',
    context: () => ({ cookies: async () => [{ name: '__Host-album_haven_session', value: 'session', domain: '127.0.0.1', path: '/' }] }),
    request: { get: async () => {
      sent += 1;
      const from = performance.now();
      // The third is still out when the fourth is sent.
      await delay(sent === 3 ? 130 : 2);
      out.push([from, performance.now()]);
      return { ok: () => true, status: () => 200, body: async () => Buffer.alloc(0) };
    } },
  }, { count: 6, intervalMs: 100 });
  noteOverTarget(over('press.maxMs', presses.maxMs));

  const [record] = await takeSlowRecords();

  assert.ok(record.clockMs >= 125 && record.clockAt === 'pressSampler.js', JSON.stringify(record));
  for (const read of seen.reads) assert.ok(out.every(([from, to]) => read <= from || read >= to), 'a read lay inside a press');
});

test('the words name whose work it was, and say so when nothing explains it', async () => {
  const { inWords } = await load('slowAttemptRecord.js');
  const quiet = { ms: 100, page: { workMs: 10 }, frames: { longest: [] }, runnerShare: 0.1, machine: machine({ server: 5 }, { idleMs: 390 }) };
  const script = { name: 'draw', file: 'a.js', position: 7 };
  for (const [change, words] of [
    [{}, /^not explained$/u],
    [{ page: { workMs: 90 }, frames: { longest: [{ script }] } }, /^the page's own work took 90 ms, longest script draw in a\.js:7$/u],
    [{ machine: machine({ server: 40, others: 340 }, { others: [['scanner.exe', 300]] }) }, /^the processors were full, most of it programs beside the test, first of them scanner\.exe \(340 ms in all\)$/u],
    [{ machine: machine({ server: 40, others: 340 }, { others: [] }) }, /^the processors were full, most of it programs beside the test \(340 ms in all\)$/u],
    [{ page: { workMs: 90 }, machine: { ...machine({ browser: 20 }, { idleMs: 380 }), browser: { renderer: 20 } } },
      /^the page's tasks lasted 90 ms, but it had a processor for only 20 ms$/u],
    // Totals that fall short name nobody: a machine that was held up cannot be told from them.
    [{ machine: machine({ server: 20 }, { idleMs: 180 }) }, /^not explained$/u],
    [{ machine: machine({ server: 95 }, { idleMs: 290 }) }, /^the server had a processor for 95 ms$/u],
    [{ runnerShare: 0.9 }, /^the test runner was busy/u],
    [{ page: null, frames: null, machine: null }, /^not explained$/u],
  ]) assert.match(inWords({ ...quiet, ...change }), words);
});
