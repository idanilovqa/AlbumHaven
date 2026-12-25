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
  assert.match(spec, /await cdp\.send\('HeapProfiler\.collectGarbage'\);\n\s+lastForcedCollectionEndedAtMs = performance\.now\(\);/u);
  assert.match(spec, /bodyReads: coverLookupActions\.imageBodyReads,/u);
  const actions = read('tests/e2e/actions/coverLookupActions.js');
  assert.match(actions, /const startedAtMs = performance\.now\(\);\n\s+const body = await response\.body\(\);\n\s+this\.imageBodyReads\.push\(\{ startedAtMs, endedAtMs: performance\.now\(\) \}\);/u);
});
