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
  assert.match(actions, /const startedAtMs = performance\.now\(\);\n\s+const body = await response\.body\(\);\n\s+const endedAtMs = performance\.now\(\);\n\s+this\.imageBodyReads\.push\(\{ startedAtMs, endedAtMs \}\);/u);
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
  assert.deepEqual(disturbance.drainClockDisturbances(), {
    forcedCollections: 0, clocks: [], checkpoints: [], imageResponses: { seen: 0, bodiesRead: 0, bodyReadMs: 0, reads: [] },
  }, 'a drain starts the next test empty');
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

// The cover-lookup actions keep evidence of which image bytes the page was served. Read for every response, that is
// one protocol call a cover inside whatever the test is timing; a performance case reads a body only when asked.
const imageResponse = (url, body, reads, { resourceType = 'image', fail = null } = {}) => ({
  request: () => ({ resourceType: () => resourceType }),
  url: () => url,
  finished: async () => null,
  ok: () => true,
  status: () => 200,
  body: async () => { reads.push(url); if (fail) throw new Error(fail); return body; },
});

test('a performance case reads a cover body only when its evidence is asked for, and counts what it left unread', async () => {
  const { createHash } = require('node:crypto');
  const { EventEmitter } = require('node:events');
  const { CoverLookupActions } = await import('../e2e/actions/coverLookupActions.js');
  const disturbance = await helper;
  disturbance.resetClockDisturbances();
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({ page }, { imageEvidence: 'on-demand' });
  const reads = [];
  const first = 'http://127.0.0.1:4173/cover/fixtureCoverReference0?size=480';
  const second = 'http://127.0.0.1:4173/cover/fixtureCoverReference1?size=480';
  page.emit('response', imageResponse(first, Buffer.from('first bytes'), reads));
  page.emit('response', imageResponse(second, Buffer.from('second bytes'), reads, { resourceType: 'fetch' }));
  page.emit('response', imageResponse('http://127.0.0.1:4173/api/view', Buffer.from('{}'), reads, { resourceType: 'fetch' }));
  await new Promise((resolve) => { setImmediate(resolve); });
  assert.deepEqual(reads, [], 'no body is read as responses arrive');
  assert.equal(actions.imageEvidenceFor('http://127.0.0.1:4173/cover/never-served'), null);
  const sha = (text) => createHash('sha256').update(Buffer.from(text)).digest('hex').toUpperCase();
  assert.deepEqual(await actions.imageEvidenceFor(first), { value: { src: first, sha256: sha('first bytes') }, error: null });
  await actions.imageEvidenceFor(first);
  assert.deepEqual(reads, [first], 'asked twice, read once');
  // A newer response for the same address is the one a later question reads.
  page.emit('response', imageResponse(first, Buffer.from('newer bytes'), reads));
  assert.equal((await actions.imageEvidenceFor(first)).value.sha256, sha('newer bytes'));
  // A body the browser no longer holds is an error the asking assertion throws, as a failed read always was.
  page.emit('response', imageResponse(second, null, reads, { fail: 'No resource with given identifier found' }));
  const gone = await actions.imageEvidenceFor(second);
  assert.equal(gone.value, null);
  assert.match(gone.error.message, /No resource with given identifier found/u);
  assert.equal(actions.imageBodyReads.length, 2, 'the reads that ran are stamped for a timed interaction\'s record');
  const before = Date.now() - 60_000;
  const counted = disturbance.drainClockDisturbances().imageResponses;
  assert.deepEqual([counted.seen, counted.bodiesRead], [4, 2]);
  assert.ok(counted.bodyReadMs >= 0);
  // Each read's start and end on the wall clock, beside the late wakes and the steps of the same attempt.
  assert.equal(counted.reads.length, 2);
  for (const [startedAt, endedAt] of counted.reads) assert.ok(startedAt > before && startedAt <= endedAt && endedAt <= Date.now() + 1, `${startedAt} ${endedAt}`);
});

test('every other case reads each cover body as it arrives, as before; only the performance fixtures ask for on-demand', async () => {
  const { EventEmitter } = require('node:events');
  const { CoverLookupActions } = await import('../e2e/actions/coverLookupActions.js');
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({ page });
  const reads = [];
  const url = 'http://127.0.0.1:4173/cover/fixtureCoverReference0?size=480';
  page.emit('response', imageResponse(url, Buffer.from('bytes'), reads));
  await actions.imageResponseEvidence.get(url);
  assert.deepEqual(reads, [url]);
  assert.equal((await actions.imageEvidenceFor(url)).error, null);
  assert.deepEqual(reads, [url]);
  assert.throws(() => new CoverLookupActions({ page }, { imageEvidence: 'lazy' }), /imageEvidence must be "eager" or "on-demand"/u);
  const actionsSource = read('tests/e2e/actions/coverLookupActions.js');
  assert.match(actionsSource, /const pendingEvidence = this\.imageEvidenceFor\(src\);\n\s+if \(!pendingEvidence\) return false;/u);
  const base = read('tests/e2e/support/baseFixtures.js');
  assert.match(base, /coverImageEvidence: \['eager', \{ option: true \}\],/u);
  assert.match(base, /coverLookupActions: async \(\{ page, coverImageEvidence \}, use, testInfo\) => \{\n\s+const actions = new CoverLookupActions\(new CoverLookup\(page, testInfo\), \{ imageEvidence: coverImageEvidence \}\);/u);
  // The session's own browser reads covers the same way: a performance case's extra tab read every body.
  assert.match(base, /freshBrowserSession: async \(\{[^}]*\bcoverImageEvidence,[^}]*\}, use, testInfo\)/u);
  assert.match(base, /coverLookupActions: new CoverLookupActions\(new CoverLookup\(page, testInfo\), \{ imageEvidence: coverImageEvidence \}\),/u);
  assert.match(read('tests/e2e/support/performanceFixtures.js'), /coverImageEvidence: \['on-demand', \{ option: true \}\],/u);
});
