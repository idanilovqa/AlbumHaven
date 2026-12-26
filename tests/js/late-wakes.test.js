'use strict';
// The late wakes of one performance attempt: a separate process, the app and the page each sleep 20 ms at a time and
// note, on the wall clock, every wake that came more than 30 ms late. Judged by nothing.
const assert = require('node:assert/strict');
const childProcess = require('node:child_process');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');

const lateWakes = require('../../scripts/ci/late-wakes.cjs');

const REPOSITORY = path.join(__dirname, '..', '..');
const PYTHON = process.env.PLAYWRIGHT_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
const read = (...parts) => fs.readFileSync(path.join(REPOSITORY, ...parts), 'utf8').replace(/\r\n/gu, '\n');
const pause = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);

function folder(t) {
  const made = fs.mkdtempSync(path.join(os.tmpdir(), 'late-wakes-test-'));
  t.after(() => fs.rmSync(made, { recursive: true, force: true }));
  return made;
}

test('only the known parts are read from the setting, and none when it is unset', () => {
  assert.deepEqual(lateWakes.parts({}), []);
  assert.deepEqual(lateWakes.parts({ ALBUM_HAVEN_LATE_WAKES: 'process, page,other' }), ['process', 'page']);
});

test('each part gives its count, its longest wake and its wakes; a part that wrote nothing gives null', (t) => {
  const from = folder(t);
  fs.writeFileSync(path.join(from, 'process-1.jsonl'), '{"startedAt":1000}\n{"at":2000,"lateMs":41.5}\n{"at":3000,"lateMs":90}\n{"at":3');
  fs.writeFileSync(path.join(from, 'page-1.jsonl'), '{"startedAt":1500,"endedAt":4000}\n');
  fs.writeFileSync(path.join(from, 'page-2.jsonl'), '{"startedAt":5000,"endedAt":6000}\n{"at":5500,"lateMs":33}\n');
  assert.deepEqual(lateWakes.summarize(from, ['process', 'app', 'page']), {
    process: { spans: [{ startedAt: 1000, endedAt: null }], unread: 0, count: 2, longestMs: 90, wakes: [[2000, 41.5], [3000, 90]] },
    app: null,
    page: {
      spans: [{ startedAt: 1500, endedAt: 4000 }, { startedAt: 5000, endedAt: 6000 }], unread: 0, count: 1, longestMs: 33, wakes: [[5500, 33]],
    },
  });
});

test('a flood of late wakes keeps its count and longest, and only the first 200 wakes', (t) => {
  const from = folder(t);
  const lines = Array.from({ length: 500 }, (_, index) => JSON.stringify({ at: index, lateMs: 31 + index }));
  fs.writeFileSync(path.join(from, 'app-1.jsonl'), `{"startedAt":0}\n${lines.join('\n')}\n`);
  const { app } = lateWakes.summarize(from, ['app']);
  assert.deepEqual([app.count, app.longestMs, app.wakes.length], [500, 530, 200]);
});

test('switched off, an attempt starts no process, and its steps are kept all the same', () => {
  const watch = lateWakes.start({}, { spawn: () => assert.fail('nothing may start') });
  const kept = watch.env.ALBUM_HAVEN_LATE_WAKES_DIR;
  assert.deepEqual(watch.finish(), { wakes: null, steps: [] });
  assert.equal(fs.existsSync(kept), false);
});

test('the process runs beside a parent that is blocked, is stopped at the end and leaves no folder', () => {
  let child;
  const watch = lateWakes.start({ ALBUM_HAVEN_LATE_WAKES: 'process' }, {
    spawn: (...args) => { child = childProcess.spawn(...args); return child; },
  });
  const kept = watch.env.ALBUM_HAVEN_LATE_WAKES_DIR;
  // The runner waits in spawnSync for the whole attempt; its own event loop does not turn.
  for (let waited = 0; waited < 10000 && !fs.readdirSync(kept).length; waited += 50) pause(50);
  const { wakes } = watch.finish();
  assert.equal(wakes.process.spans.length, 1);
  assert.equal(wakes.processRanToTheEnd, true);
  assert.equal(fs.existsSync(kept), false);
  for (let waited = 0; waited < 5000; waited += 50) {
    try { process.kill(child.pid, 0); } catch (_error) { return; }
    pause(50);
  }
  assert.fail('the recorder process is still running');
});

test('the process ends by itself when the runner that started it is gone', async (t) => {
  const from = folder(t);
  const child = childProcess.spawn(process.execPath, [path.join(REPOSITORY, 'scripts/ci/late-wakes.cjs'), path.join(from, 'process-1.jsonl')], {
    stdio: ['pipe', 'ignore', 'ignore'], windowsHide: true,
  });
  child.stdin.end();
  assert.equal(await new Promise((resolve) => child.once('exit', resolve)), 0);
});

test('a recorder that cannot start costs the attempt nothing', () => {
  const watch = lateWakes.start({ ALBUM_HAVEN_LATE_WAKES: 'process' }, { spawn: () => { throw new Error('no process'); } });
  assert.deepEqual(watch.finish(), { wakes: { process: null, processRanToTheEnd: false }, steps: [] });
});

test("the app's thread notes a wake that the interpreter held back, on the wall clock", (t) => {
  const from = folder(t);
  const script = [
    'import re, time',
    'from tests.e2e.support.late_wakes import start_if_enabled',
    'start_if_enabled()',
    'time.sleep(0.2)',
    'before = time.time() * 1000',
    // One long C call keeps the interpreter's lock, as a stalled app does.
    're.match(r"(a+)+$", "a" * 25 + "b")',
    'after = time.time() * 1000',
    'time.sleep(0.2)',
    'print(before, after)',
  ].join('\n');
  const run = childProcess.spawnSync(PYTHON, ['-c', script], {
    cwd: REPOSITORY, encoding: 'utf8', env: { ...process.env, ALBUM_HAVEN_LATE_WAKES: 'app', ALBUM_HAVEN_LATE_WAKES_DIR: from },
  });
  assert.equal(run.status, 0, run.stderr);
  const [before, after] = run.stdout.trim().split(' ').map(Number);
  assert.ok(after - before > 100, `the hold took ${after - before} ms`);
  const { app } = lateWakes.summarize(from, ['app']);
  const held = app.wakes.find(([, late]) => late > (after - before) / 2);
  assert.ok(held, 'the held wake is noted');
  assert.ok(held[0] >= before - 5 && held[0] <= before + 40, `expected at ${held[0]}, held from ${before}`);
});

test("the app's thread does not start unless its part is named", (t) => {
  const from = folder(t);
  const run = childProcess.spawnSync(PYTHON, ['-c', 'from tests.e2e.support.late_wakes import start_if_enabled; print(start_if_enabled())'], {
    cwd: REPOSITORY, encoding: 'utf8', env: { ...process.env, ALBUM_HAVEN_LATE_WAKES: 'process', ALBUM_HAVEN_LATE_WAKES_DIR: from },
  });
  assert.equal(run.stdout.trim(), 'None', run.stderr);
  assert.deepEqual(fs.readdirSync(from), []);
});

function fakePage() {
  const listeners = {};
  let now = 1000;
  let due = null;
  const window = {};
  const scope = {
    window,
    Date: { now: () => 5_000_000 + now },
    performance: { now: () => now },
    setTimeout: (run) => { due = run; return run; },
    clearTimeout: (run) => { if (due === run) due = null; },
    document: {
      hidden: false,
      addEventListener: (name, run) => { listeners[name] = run; },
      removeEventListener: (name) => { delete listeners[name]; },
    },
  };
  return {
    scope,
    window,
    idle: () => due === null && !Object.keys(listeners).length,
    wakeAfter(ms) { now += ms; due(); },
    hide(hidden) { scope.document.hidden = hidden; listeners.visibilitychange(); },
  };
}

test('the page notes its own late wakes, and none that a hidden tab was given', async () => {
  const { watchPageWakes } = await import('../../tests/e2e/helpers/pageLateWakes.js');
  const page = fakePage();
  const watch = new Function(...Object.keys(page.scope), `return (${watchPageWakes})(${JSON.stringify({ intervalMs: 20, lateMs: 30 })})`)(...Object.values(page.scope));
  page.wakeAfter(21);
  page.wakeAfter(50);
  page.wakeAfter(130);
  page.hide(true);
  page.wakeAfter(1000);
  page.hide(false);
  page.wakeAfter(700);
  page.wakeAfter(20);
  assert.deepEqual(watch.seen, { startedAt: 5_001_000, wakes: [{ at: 5_001_091, lateMs: 110 }] });
  assert.deepEqual(Reflect.ownKeys(page.window), [], 'the app finds nothing new on its window');
  watch.stop();
  assert.ok(page.idle(), 'nothing of the watch is left in the page');
});

test('the last document is watched from its load on and read once the test has ended', async (t) => {
  const { withPageWakes } = await import('../../tests/e2e/helpers/pageLateWakes.js');
  const from = folder(t);
  const env = { ALBUM_HAVEN_LATE_WAKES: 'page', ALBUM_HAVEN_LATE_WAKES_DIR: from };
  const page = Object.assign(new EventEmitter(), { order: [] });
  let document = 0;
  page.evaluateHandle = async () => {
    const startedAt = ++document;
    page.order.push(`watch ${startedAt}`);
    return { evaluate: async () => { page.order.push(`read ${startedAt}`); return { startedAt, endedAt: 9, wakes: [{ at: 5, lateMs: 40 }] }; } };
  };
  await withPageWakes(page, async () => {
    page.order.push('test');
    page.emit('load');
    page.emit('load');
  }, env);
  assert.deepEqual(page.order, ['test', 'watch 1', 'watch 2', 'read 2']);
  assert.equal(page.listenerCount('load'), 0);
  assert.deepEqual(lateWakes.summarize(from, ['page']).page, {
    spans: [{ startedAt: 2, endedAt: 9 }], unread: 0, count: 1, longestMs: 40, wakes: [[5, 40]],
  });
});

test('a page that no longer answers, or went away, is counted as unread and does not hold or fail the test', async (t) => {
  const { withPageWakes } = await import('../../tests/e2e/helpers/pageLateWakes.js');
  const from = folder(t);
  const env = { ALBUM_HAVEN_LATE_WAKES: 'page', ALBUM_HAVEN_LATE_WAKES_DIR: from };
  for (const evaluateHandle of [() => new Promise(() => {}), async () => { throw new Error('closed'); }]) {
    const page = Object.assign(new EventEmitter(), { evaluateHandle });
    await withPageWakes(page, async () => { page.emit('load'); }, env);
  }
  assert.deepEqual(lateWakes.summarize(from, ['page']).page, { spans: [], unread: 2, count: 0, longestMs: 0, wakes: [] });
  await withPageWakes({ on: () => assert.fail('switched off, the page is left alone') }, async () => {}, { ...env, ALBUM_HAVEN_LATE_WAKES: '' });
});

test('the steps keep their exact start and end', async (t) => {
  const { keepSteps } = await import('../../tests/e2e/helpers/pageLateWakes.js');
  const from = folder(t);
  keepSteps(from, [
    { type: 'step', level: 1, label: 'Open', status: 'passed', durationMs: 250, recordedAt: '2026-01-01T00:00:01.250Z' },
    { type: 'note', level: 1, label: 'a note', recordedAt: '2026-01-01T00:00:02.000Z' },
  ]);
  const startedAt = Date.parse('2026-01-01T00:00:01.000Z');
  assert.deepEqual(lateWakes.steps(from), [{ label: 'Open', level: 1, status: 'passed', startedAt, endedAt: startedAt + 250 }]);
});

test('the record says the processor, how the library came to be and how long ago', () => {
  const about = { attempt: 1, startedAt: 90_000, endedAt: 120_000, seen: { wakes: null, steps: [] }, cpu: 'A processor' };
  assert.deepEqual(lateWakes.attemptRecord({
    ...about, env: { ALBUM_HAVEN_PERFORMANCE_LIBRARY: 'prepared', ALBUM_HAVEN_PERFORMANCE_LIBRARY_READY_AT: '60000' },
  }), {
    version: 1, attempt: 1, startedAt: 90_000, endedAt: 120_000, cpu: 'A processor',
    library: { state: 'prepared', readySecondsBefore: 30 }, lateWakes: null, steps: [],
  });
  assert.deepEqual(lateWakes.attemptRecord({ ...about, env: {} }).library, { state: null, readySecondsBefore: null });
});

test('the runner records every attempt and stops the recorder whatever happens', () => {
  const runner = read('scripts', 'run-performance-playwright.cjs');
  assert.match(runner, /const watch = lateWakes\.start\(attemptEnv\);\n\s+Object\.assign\(attemptEnv, watch\.env\);/u);
  assert.match(runner, /\} finally \{\n\s+seen = watch\.finish\(\);\n\s+\}/u);
  assert.match(runner, /path\.join\(artifactDir, 'attempt-record\.json'\)/u);
});

test('the shard names the library and the background load, and the recorder stays off', () => {
  const shard = read('scripts', 'ci', 'run-performance-shard.ps1');
  assert.match(shard, /\$env:ALBUM_HAVEN_LATE_WAKES = Get-LateWakeParts/u);
  assert.match(shard, /\$env:ALBUM_HAVEN_PERFORMANCE_LIBRARY_READY_AT = /u);
  assert.match(shard, /background = \$backgroundSamples\[\$Target\]/u);
  assert.match(read('.github', 'workflows', 'heavy-gates.yml'), /\$env:ALBUM_HAVEN_REPETITION = "\$repetition"/u);
  const body = /function Get-LateWakeParts \{[\s\S]*?\n\}/u.exec(shard)[0];
  const parts = (github, repeated) => {
    const run = childProcess.spawnSync(process.platform === 'win32' ? 'powershell' : 'pwsh', ['-NoProfile', '-Command',
      `${body}\n$env:GITHUB_ACTIONS='${github}'; 1..8 | ForEach-Object { $env:ALBUM_HAVEN_REPETITION = $(if ('${repeated}') { "$_" } else { '' }); '[' + (Get-LateWakeParts) + ']' }`], { encoding: 'utf8' });
    assert.equal(run.status, 0, run.stderr);
    return run.stdout.trim().split(/\r?\n/u);
  };
  // A process Windows guards gives no processor time: that is no reading, never zero seconds.
  assert.match(shard, /Get-CimInstance Win32_Process -Filter "Name='MsMpEng\.exe'"/u);
  assert.deepEqual([...new Set(parts('true', 'yes'))], ['[]']);
  assert.deepEqual([...new Set(parts('true', ''))], ['[]']);
  assert.deepEqual([...new Set(parts('', 'yes'))], ['[]']);
});

test('artist-family keeps where its first album open spent its time, on a passing run too, once every clock has ended', () => {
  const spec = read('tests', 'e2e', 'syntheticLargeLibrary', 'artistFamilyResponsiveness.spec.js');
  assert.match(spec, /benchmarkFailures: benchmarkEvaluation\.failures,\n\s+nealFirstAlbumOpenBreakdown: \{\n\s+\.\.\.firstAlbumOpenTimeline,\n/u);
  // A script's invoker can be a full address or an image's source: names, times and request paths only.
  assert.match(spec, /longFrames: firstAlbumOpenTimeline\.longFrames\.map\(\(\{ scripts, \.\.\.frame \}\) => frame\),/u);
});

test('the album-details record keeps each such request with its start, end and failure, and lets go of the page', async () => {
  const { watchAlbumDetailsRequests } = await import('../e2e/helpers/performanceHelpers.js');
  const page = new EventEmitter();
  const request = (url, errorText) => ({ url: () => url, failure: () => (errorText ? { errorText } : null) });
  const [read, aborted, open, other] = [
    request('http://app.test/album-details?album_key=a'), request('http://app.test/album-details?album_key=b', 'net::ERR_ABORTED'),
    request('http://app.test/album-details?album_key=c'), request('http://app.test/albums?album_key=a'),
  ];
  const watch = watchAlbumDetailsRequests(page);
  [read, aborted, open, other].forEach((each) => page.emit('request', each));
  [read, other].forEach((each) => page.emit('requestfinished', each));
  page.emit('requestfailed', aborted);
  const kept = watch.stop();
  assert.deepEqual(kept.map(({ path: address, failure }) => [address, failure]), [
    ['/album-details?album_key=a', null], ['/album-details?album_key=b', 'net::ERR_ABORTED'], ['/album-details?album_key=c', undefined],
  ]);
  assert.ok(kept.slice(0, 2).every(({ startedAt, endedAt }) => endedAt >= startedAt));
  assert.equal(kept[2].endedAt, null);
  assert.deepEqual(['request', 'requestfinished', 'requestfailed'].map((event) => page.listenerCount(event)), [0, 0, 0]);
});
