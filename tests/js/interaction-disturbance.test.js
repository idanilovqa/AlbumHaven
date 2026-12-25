'use strict';
// The diagnosis written beside the four Edit Tags editor opens: what the page's main thread and the test itself
// were doing while each open was timed. It measures nothing and moves no clock.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const helper = import('../e2e/helpers/interactionDisturbance.js');
const read = (file) => fs.readFileSync(path.join(__dirname, '..', '..', file), 'utf8').replace(/\r\n/gu, '\n');

test('an interaction\'s record places the page\'s long tasks and the test\'s own reads against its window', async () => {
  const { interactionDisturbance } = await helper;
  // The page's clock is 1,000 ms behind the test's: a task at page time 4,300 began at test time 5,300.
  const seen = {
    supported: true,
    pageNowMs: 5000,
    testNowMs: 6000,
    tasks: [{ startMs: 3900, durationMs: 90 }, { startMs: 4300, durationMs: 316.24 }, { startMs: 4350, durationMs: 60 }, { startMs: 4800, durationMs: 400 }],
  };
  assert.deepEqual(interactionDisturbance({
    seen,
    startedAtMs: 5000,
    endedAtMs: 5705,
    bodyReads: [{ startedAtMs: 4000, endedAtMs: 4055 }, { startedAtMs: 5350, endedAtMs: 5752 }, { startedAtMs: 5800, endedAtMs: 5900 }],
    collectionEndedAtMs: 4885,
  }), {
    interactionMs: 705,
    longTasksSupported: true,
    longTasks: 2,
    longestTaskMs: 316.2,
    longestTaskStartAfterStartMs: 300,
    bodyReads: 1,
    longestBodyReadMs: 402,
    collectionEndedBeforeStartMs: 115,
  });
  // Nothing in the window: zeroes, and no collection forced.
  assert.deepEqual(interactionDisturbance({ seen: { ...seen, tasks: [] }, startedAtMs: 5000, endedAtMs: 5100 }), {
    interactionMs: 100, longTasksSupported: true, longTasks: 0, longestTaskMs: 0, longestTaskStartAfterStartMs: null,
    bodyReads: 0, longestBodyReadMs: 0, collectionEndedBeforeStartMs: null,
  });
});

test('the long-task listener only listens, and its stop disconnects it and lets the handle go even when the page is gone', async () => {
  const { startMainThreadTaskWatch, stopMainThreadTaskWatch } = await helper;
  let disposed = 0;
  let stopped = 0;
  const record = { tasks: [{ startMs: 1, durationMs: 80 }], supported: true, stop: () => { stopped += 1; } };
  const watch = { evaluate: async (callback) => callback(record), dispose: async () => { disposed += 1; } };
  const page = { evaluateHandle: async () => watch };
  assert.equal(await startMainThreadTaskWatch(page), watch);
  const seen = await stopMainThreadTaskWatch(watch);
  assert.deepEqual([stopped, disposed, seen.tasks.length, seen.supported], [1, 1, 1, true]);
  assert.ok(Number.isFinite(seen.pageNowMs) && Number.isFinite(seen.testNowMs));
  await assert.rejects(stopMainThreadTaskWatch({ evaluate: async () => { throw new Error('Target closed'); }, dispose: async () => { disposed += 1; } }), /Target closed/u);
  assert.equal(disposed, 2);
  const source = read('tests/e2e/helpers/interactionDisturbance.js');
  assert.doesNotMatch(source, /\.(?:click|fill|press|dispatchEvent)\(|addEventListener|setAttribute|\.style\b/u, 'it touches nothing in the page');
});

test('each of the four Edit Tags editor opens is watched from before its clock starts until after it ends', () => {
  const spec = read('tests/e2e/syntheticLargeLibrary/editTagsPostEditPerformance.spec.js');
  // Started before the clock's start, stopped in a finally after the clock's end; the clock's own lines are as before.
  const watched = /const openWatch = await startMainThreadTaskWatch\(page\);\n\s+const editOpenStartedAt = performance\.now\(\);\n\s+try \{\n\s+await trackModalActions\.openTagEditor\(\);\n\s+clockProbes\.tagEditorOpenMs\.push\(await tagEditorActions\.waitForOpen\(\{[^}]*measuredClock: true,?\s*\}\)\);\n\s+editOpenTimingsMs\.push\(performance\.now\(\) - editOpenStartedAt\);\n\s+\} finally \{\n\s+editOpenDisturbances\.push\(await editOpenDisturbance\(openWatch, editOpenStartedAt\)\);\n\s+\}/gu;
  assert.equal([...spec.matchAll(watched)].length, 2, 'the first open and the open of the repeated-save loop');
  assert.equal([...spec.matchAll(/startMainThreadTaskWatch\(/gu)].length, 2);
  // Written under its own key of the checkpoint, not among the clocks ended once a frame.
  assert.match(spec, /details: \{ intervalsMs: \[\.\.\.MEASURED_CLOCK_PROBE_INTERVALS_MS\], clockProbes, waitPasses: \{ searchGalleryReadyMs: searchSettlePasses \}, editOpenDisturbances \}/u);
  assert.doesNotMatch(spec, /clockProbes\.editOpenDisturbances|clockProbes = \{[^}]*editOpenDisturbances/u);
  // The forced collection's end and the test's cover-body reads are stamped on the test's clock.
  assert.match(spec, /async function sampleRendererRetention\(cdp, phase\) \{\n\s+await collectGarbage\(cdp\);/u);
  assert.match(spec, /collectionEndedAtMs: lastForcedCollectionEndedAtMs\(\),/u);
  assert.match(spec, /bodyReads: coverLookupActions\.imageBodyReads,/u);
  const actions = read('tests/e2e/actions/coverLookupActions.js');
  assert.match(actions, /const startedAtMs = performance\.now\(\);\n\s+const body = await response\.body\(\);\n\s+this\.imageBodyReads\.push\(\{ startedAtMs, endedAtMs: performance\.now\(\) \}\);/u);
});

// Every place that forces a garbage collection says when it ended, and every clock the shared helpers time says how
// long before its start that was: one list a test, written with its report and judged by nothing.
test('a forced collection\'s end is noted in one place, and a helper-timed clock says how long before its start it was', async () => {
  const disturbance = await helper;
  const { collectGarbage, measureActionTime } = await import('../e2e/helpers/performanceHelpers.js');
  disturbance.resetClockDisturbances();
  assert.equal(disturbance.lastForcedCollectionEndedAtMs(), null);
  assert.equal(await measureActionTime(async () => {}), 0);
  const sent = [];
  await collectGarbage({ send: async (method) => { sent.push(method); } });
  assert.deepEqual(sent, ['HeapProfiler.enable', 'HeapProfiler.collectGarbage'], 'the commands are as they were');
  const endedAtMs = disturbance.lastForcedCollectionEndedAtMs();
  assert.ok(Number.isFinite(endedAtMs));
  await collectGarbage(null);
  assert.equal(disturbance.lastForcedCollectionEndedAtMs(), endedAtMs, 'no session, no collection, no note');
  await new Promise((resolve) => { setTimeout(resolve, 30); });
  const durationMs = await measureActionTime(async () => {}, async () => { await new Promise((resolve) => { setTimeout(resolve, 20); }); });
  disturbance.noteTimingCheckpoint('tree-selection', 83.4);
  const record = disturbance.drainClockDisturbances();
  assert.equal(record.forcedCollections, 1);
  assert.deepEqual(record.clocks.map((clock) => [clock.kind, clock.durationMs, clock.collectionEndedBeforeStartMs === null]), [
    ['action', 0, true], ['action', durationMs, false],
  ]);
  assert.ok(record.clocks[1].collectionEndedBeforeStartMs >= 25 && record.clocks[1].collectionEndedBeforeStartMs < 500);
  // A checkpoint knows its value and when it was written, not its clock's start: the gap from the collection's
  // end to the writing, less the value, is the most the collection can have ended before the start.
  assert.equal(record.checkpoints.length, 1);
  assert.deepEqual([record.checkpoints[0].key, record.checkpoints[0].timingMs], ['tree-selection', 83.4]);
  assert.ok(record.checkpoints[0].collectionEndedBeforeStartAtMostMs < 500);
  assert.deepEqual(disturbance.drainClockDisturbances(), { forcedCollections: 0, clocks: [], checkpoints: [] }, 'a drain starts the next test empty');
  assert.equal(disturbance.lastForcedCollectionEndedAtMs(), null);
});

test('no spec or helper forces a collection past the one helper, and the report carries the test\'s list', () => {
  const directory = path.join(__dirname, '..', 'e2e');
  const direct = [];
  const walk = (folder) => {
    for (const entry of fs.readdirSync(folder, { withFileTypes: true })) {
      const file = path.join(folder, entry.name);
      if (entry.isDirectory()) walk(file);
      else if (entry.name.endsWith('.js') && fs.readFileSync(file, 'utf8').includes("'HeapProfiler.collectGarbage'")) direct.push(path.relative(directory, file).replace(/\\/gu, '/'));
    }
  };
  walk(directory);
  assert.deepEqual(direct.sort(), ['helpers/navigationWorkTrace.js', 'helpers/performanceHelpers.js']);
  assert.match(read('tests/e2e/helpers/navigationWorkTrace.js'), /await session\.send\('HeapProfiler\.collectGarbage'\);\n\s+noteForcedCollectionEnd\(\);/u);
  assert.match(read('tests/e2e/helpers/performanceHelpers.js'), /await cdpSession\.send\('HeapProfiler\.collectGarbage'\);\n\s+noteForcedCollectionEnd\(\);/u);
  const fixtures = read('tests/e2e/support/performanceFixtures.js');
  // Noted before the checkpoint's own memory sample, which forces the next collection.
  assert.match(fixtures, /async recordTimingCheckpoint\(\{ key, label, timingMs, details = null \}\) \{\n\s+noteTimingCheckpoint\(key, timingMs\);\n\s+const memorySample = await sampleMemoryPoint\(page\);/u);
  assert.match(fixtures, /performanceReport: async \(\{ stepLogger, testArtifacts \}, use\) => \{\n\s+let payload = null;\n\s+resetClockDisturbances\(\);/u);
  assert.match(fixtures, /rawMetrics: \{ \.\.\.payload\.rawMetrics, clockDisturbances: drainClockDisturbances\(\) \}/u);
  // The paint helper adds what its own recorder saw; neither helper's returned time changes.
  const helpers = read('tests/e2e/helpers/performanceHelpers.js');
  assert.match(helpers, /const collectionEndedBeforeStartMs = sinceForcedCollectionEndMs\(\);\n\s+const startedAt = Date\.now\(\);\n\s+await action\(\);\n\s+if \(readyCheck\) \{\n\s+await readyCheck\(\);\n\s+\}\n\s+const durationMs = Date\.now\(\) - startedAt;\n\s+noteMeasuredClock\(\{ kind: 'action', collectionEndedBeforeStartMs, durationMs \}\);\n\s+return durationMs;/u);
  assert.match(helpers, /noteMeasuredClock\(\{\n\s+kind: 'paint', collectionEndedBeforeStartMs, durationMs: result\.durationMs, longTasks: result\.longTaskCount, longestTaskMs: result\.maxLongTaskMs,\n\s+\}\);\n\s+return result;/u);
});
