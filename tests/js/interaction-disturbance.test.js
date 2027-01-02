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

test('a diagnosis that cannot be read says so and never replaces the error of the case it stands beside', async () => {
  const { readInteractionDisturbance } = await helper;
  const window = { startedAtMs: 5000, endedAtMs: 5100 };
  const gone = { evaluate: async () => { throw new Error('Target closed'); }, dispose: async () => { throw new Error('Target closed'); } };
  assert.deepEqual(await readInteractionDisturbance(gone, window), { interactionMs: 100, unavailable: 'Target closed', longestTaskMs: 0 });
  await assert.rejects(async () => {
    try { throw new Error('the editor did not open'); } finally { await readInteractionDisturbance(gone, window); }
  }, /the editor did not open/u);
});

test('each of the four Edit Tags editor opens is watched from before its clock starts until after it ends', () => {
  const spec = read('tests/e2e/syntheticLargeLibrary/editTagsPostEditPerformance.spec.js');
  // Started before the clock's start, stopped in a finally after the clock's end; the clock's own lines are as before.
  const watched = /const openWatch = await startMainThreadTaskWatch\(page\);\n\s+const editOpenStartedAt = startClock\(\);\n\s+let editOpenEndedAt;\n\s+try \{\n\s+await trackModalActions\.openTagEditor\(\);\n\s+await tagEditorActions\.waitForOpen\([^)]*\);\n\s+editOpenEndedAt = performance\.now\(\);\n\s+editOpenTimingsMs\.push\(editOpenEndedAt - editOpenStartedAt\);\n\s+await stopClock\(\);\n\s+\} finally \{\n\s+editOpenDisturbances\.push\(await editOpenDisturbance\(openWatch, editOpenStartedAt, editOpenEndedAt\)\);/gu;
  assert.equal([...spec.matchAll(watched)].length, 2, 'the first open and the open of the repeated-save loop');
  assert.equal([...spec.matchAll(/startMainThreadTaskWatch\(/gu)].length, 2);
  // Written in a checkpoint of its own, judged by nothing.
  assert.match(spec, /key: 'edit-open-disturbances',[\s\S]{0,250}details: \{ editOpenDisturbances \},/u);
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
  const firstMs = await measureActionTime(async () => {});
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
    ['action', firstMs, true], ['action', durationMs, false],
  ]);
  assert.ok(record.clocks[1].collectionEndedBeforeStartMs >= 25 && record.clocks[1].collectionEndedBeforeStartMs < 500);
  // A checkpoint knows its value and when it was written, not its clock's start: the gap from the collection's
  // end to the writing, less the value, is the most the collection can have ended before the start.
  assert.equal(record.checkpoints.length, 1);
  assert.deepEqual([record.checkpoints[0].key, record.checkpoints[0].timingMs], ['tree-selection', 83.4]);
  assert.ok(record.checkpoints[0].collectionEndedBeforeStartAtMostMs < 500);
  assert.deepEqual(disturbance.drainClockDisturbances(), {
    forcedCollections: 0, clocks: [], checkpoints: [], imageResponses: { seen: 0, bodiesRead: 0, bodyReadMs: 0 }, slowMeasures: [],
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
  assert.match(helpers, /const collectionEndedBeforeStartMs = sinceForcedCollectionEndMs\(\);\n\s+const startedAt = Date\.now\(\);\n\s+const \{ end \} = await whileClockRuns\(async \(\) => \{\n\s+await action\(\);\n\s+if \(readyCheck\) \{\n\s+await readyCheck\(\);\n\s+\}\n\s+\}, Date\.now\);\n\s+const durationMs = end - startedAt;\n\s+noteMeasuredClock\(\{ kind: 'action', collectionEndedBeforeStartMs, durationMs \}\);\n\s+return durationMs;/u);
  assert.match(helpers, /noteMeasuredClock\(\{\n\s+kind: 'paint', collectionEndedBeforeStartMs, durationMs: end\.durationMs, longTasks: end\.longTaskCount, longestTaskMs: end\.maxLongTaskMs,\n\s+\}\);\n\s+return end;/u);
});

// The cover-lookup actions read the body of every cover the page is served, one protocol call each, inside whatever the
// test is timing. The report says how many there were and how long they took.
test('each cover body read is stamped on the test\'s clock and counted in the report', async () => {
  const { EventEmitter } = require('node:events');
  const { CoverLookupActions } = await import('../e2e/actions/coverLookupActions.js');
  const disturbance = await helper;
  disturbance.resetClockDisturbances();
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const actions = new CoverLookupActions({ page });
  const reads = [];
  const respond = (url, { resourceType = 'image', fail = null } = {}) => page.emit('response', {
    request: () => ({ resourceType: () => resourceType }),
    url: () => url,
    finished: async () => null,
    ok: () => true,
    status: () => 200,
    body: async () => { reads.push(url); if (fail) throw new Error(fail); return Buffer.from('bytes'); },
  });
  const first = 'http://127.0.0.1:4173/cover/fixtureCoverReference0?size=480';
  const second = 'http://127.0.0.1:4173/cover/fixtureCoverReference1?size=480';
  respond(first);
  respond(second, { resourceType: 'fetch', fail: 'No resource with given identifier found' });
  respond('http://127.0.0.1:4173/api/view', { resourceType: 'fetch' });
  assert.equal((await actions.imageResponseEvidence.get(first)).error, null);
  assert.match((await actions.imageResponseEvidence.get(second)).error.message, /No resource with given identifier found/u);
  assert.deepEqual(reads, [first, second], 'read as they arrive, covers only');
  assert.equal(actions.imageBodyReads.length, 1);
  assert.ok(actions.imageBodyReads[0].endedAtMs >= actions.imageBodyReads[0].startedAtMs);
  const counted = disturbance.drainClockDisturbances().imageResponses;
  assert.deepEqual([counted.seen, counted.bodiesRead], [2, 1]);
  assert.ok(counted.bodyReadMs >= 0);
});

// notification-history's press on a notification waited 750 ms for the card to stand still while three of these reads ran
// (PR Gates run 52110143190); it checks one picture, and cover-lookup two. They read a picture when they check it.
test('a timed case that checks single pictures reads those only, when it asks for them', async () => {
  const { EventEmitter } = require('node:events');
  const { CoverLookupActions } = await import('../e2e/actions/coverLookupActions.js');
  const page = new EventEmitter();
  page.url = () => 'http://127.0.0.1:4173/';
  const shown = 'http://127.0.0.1:4173/cover/fixtureCoverReference0?size=480';
  const actions = new CoverLookupActions({ page }, { readsCoverBytes: 'when asked' });
  const reads = [];
  for (const url of [shown, 'http://127.0.0.1:4173/cover/fixtureCoverReference1?size=480']) {
    page.emit('response', {
      request: () => ({ resourceType: () => 'image' }), url: () => url, finished: async () => null, ok: () => true,
      body: async () => { reads.push(url); return Buffer.from('bytes'); },
    });
  }
  await new Promise((resolve) => { setImmediate(resolve); });
  assert.deepEqual(reads, [], 'nothing is read while no check asks');
  const evidence = await actions.imageEvidenceFor(shown);
  assert.equal(evidence.error, null);
  assert.equal(evidence.value.src, shown);
  assert.match(evidence.value.sha256, /^[0-9A-F]{64}$/u);
  await actions.imageEvidenceFor(shown);
  assert.deepEqual(reads, [shown], 'the picture asked for, once');
  assert.equal(await actions.imageEvidenceFor('http://127.0.0.1:4173/cover/neverServed'), undefined);
  for (const name of ['notificationHistoryPerformance', 'coverLookupPerformance']) {
    assert.match(read(`tests/e2e/syntheticLargeLibrary/${name}.spec.js`), /^\s*test\.use\(\{ readsCoverBytes: 'when asked' \}\);$/mu, name);
  }
});

// The picture's file is looked up through a Python process and the database, about 245 ms in the same run, and
// notification-history's check inside its clock uses only the picture.
test('the picture check inside notification-history\'s clock does not look up the picture\'s file', () => {
  const spec = read('tests/e2e/syntheticLargeLibrary/notificationHistoryPerformance.spec.js');
  assert.equal([...spec.matchAll(/readDisplayedImageEvidence\(/gu)].length, 1);
  assert.match(spec, /\{ timeout: MEASURED_WAIT_TIMEOUT_MS, findsCoverFile: false \},/u);
  assert.doesNotMatch(spec, /notificationArtEvidence\.coverPath/u);
  assert.match(read('tests/e2e/actions/coverLookupActions.js'), /const coverPath = options\.findsCoverFile === false\n\s+\? null\n\s+: await this\.coverReferences\.coverPathForReference\(coverReferenceFromUrl\(src\)\);/u);
});

// Main's run 52129009607: the read of the browser's cookies before a /status took 104 ms of its 149, the request 25.
test('the /status probes of the consecutive saves read the browser\'s cookies before the clock', () => {
  const spec = read('tests/e2e/syntheticLargeLibrary/editTagsApiConsecutivePerformance.spec.js');
  const probe = spec.slice(spec.indexOf('const probeStatus ='), spec.indexOf('const mediaSnapshot ='));
  assert.match(probe, /const startedAt = performance\.now\(\);\n\s+const response = observe\(label, await page\.request\.get\(statusRequest\.target, statusRequest\.options\)\);/u);
  assert.doesNotMatch(probe, /authenticatedPage/u);
  const prepared = spec.indexOf("statusRequest = await authenticatedPageGetRequest(page, '/status', { timeout: 30000 });");
  assert.ok(prepared > spec.indexOf("galleryActions.goto('/')"), 'once the app is open');
  assert.ok(prepared < spec.indexOf("await probeStatus('statusProbeMs', 'baseline /status')"), 'before the first probe');
});

// Seen on 2026-12-27: a timed album open waited 527 ms for its button while four of these reads ran.
test('a case that checks no cover bytes reads none, and says so when asked for them', async () => {
  const { EventEmitter } = require('node:events');
  const { CoverLookupActions } = await import('../e2e/actions/coverLookupActions.js');
  const page = new EventEmitter();
  const actions = new CoverLookupActions({ page }, { readsCoverBytes: false });
  assert.equal(page.listenerCount('response'), 0);
  await assert.rejects(actions.readDisplayedImageEvidence(null, 'cover'), /reads no cover bytes/u);
  assert.match(read('tests/e2e/support/baseFixtures.js'), /new CoverLookupActions\(new CoverLookup\(page, testInfo\), \{ readsCoverBytes \}\)/u);
  assert.match(read('tests/e2e/support/baseFixtures.js'), /coverLookupActions: new CoverLookupActions\(new CoverLookup\(page, testInfo\), \{ readsCoverBytes \}\)/u);
  for (const name of ['selectedArtist', 'editTagsPostEditPerformance', 'looseTracksOpenPerformance', 'longSessionGalleryMemory']) {
    const spec = read(`tests/e2e/syntheticLargeLibrary/${name}.spec.js`);
    assert.match(spec, /test\.use\(\{ (?:longTaskEvidence: false, )?readsCoverBytes: false \}\);/u, name);
    assert.doesNotMatch(spec, /read(?:DisplayedImage|RemoteCandidate|LocalCoverCard)Evidence/u, name);
  }
});

// A measure over its target says what the page, the processors and the test's own process did in its time.
function watchedClock() {
  let at = 1000;
  let cpu = [{ busy: 0, idle: 0 }, { busy: 0, idle: 0 }];
  let used = 0;
  return {
    now: () => at,
    cpus: () => cpu.map(({ busy, idle }) => ({ times: { user: busy, nice: 0, sys: 0, irq: 0, idle } })),
    usage: () => ({ user: used * 1000, system: 0 }),
    pass(ms, { busyShare = 0, computed = 0 } = {}) {
      at += ms;
      cpu = cpu.map(({ busy, idle }) => ({ busy: busy + ms * busyShare, idle: idle + ms * (1 - busyShare) }));
      used += computed;
    },
  };
}

test('the watch gives a window its share of busy processors and the longest pause of the test\'s own process', async () => {
  const { startMomentWatch } = await helper;
  const clock = watchedClock();
  const watch = startMomentWatch(clock);
  try {
    for (let i = 0; i < 10; i += 1) { clock.pass(20, { busyShare: 0.25 }); watch.tick(); } // until 1,200
    clock.pass(150, { busyShare: 1, computed: 30 });
    watch.tick(); // 130 late, until 1,350
    for (let i = 0; i < 10; i += 1) { clock.pass(20); watch.tick(); } // until 1,550
    assert.deepEqual(watch.during({ startedAtMs: 1220, endedAtMs: 1340 }), {
      processors: 2, busyPercent: 100, busyOverMs: 150, testPauseMs: 130, testPauseStartAfterStartMs: 0, testComputedMs: 30,
    });
    const quiet = watch.during({ startedAtMs: 1100, endedAtMs: 1200 });
    assert.deepEqual([quiet.busyPercent, quiet.testPauseMs, quiet.testPauseStartAfterStartMs, quiet.testComputedMs], [25, 0, null, null]);
    // 100% for 150 of 550 ms, 25% for the first 200.
    assert.equal(watch.busyPercentOfCase(), 36);
    // A pause whose tick is still owed when the window is read counts too.
    clock.pass(200, { busyShare: 0.5 });
    assert.equal(watch.during({ startedAtMs: 1560, endedAtMs: 1740 }).testPauseMs, 180);
  } finally {
    watch.stop();
  }
});

test('each measure over its target gets a line, at its limit or far below it, and one within its target gets none', async (t) => {
  const { noteTimingCheckpoint, resetClockDisturbances, startMomentWatch, drainClockDisturbances, writeSlowMeasures } = await helper;
  const { startClock, stopClock, takeEndedClocks } = await import('../e2e/helpers/clockScope.js');
  let at = 5000;
  t.mock.method(performance, 'now', () => at);
  takeEndedClocks();
  resetClockDisturbances();
  const watch = startMomentWatch({ now: () => at, cpus: () => [], usage: () => ({ user: 0, system: 0 }) });
  t.after(watch.stop);
  const timed = async (ms) => { startClock(); at += ms; await stopClock(); };
  await timed(300); // 5,000 to 5,300
  noteTimingCheckpoint('chip-ready', 300);
  at += 700;
  await timed(1000); // 6,000 to 7,000
  at += 400;
  noteTimingCheckpoint('search-selection', 600); // read by hand inside that clock
  at += 600;
  await timed(90);
  noteTimingCheckpoint('close', 90);

  const lines = [];
  let reads = 0;
  // The page's clock is 1,000 ms behind the test's.
  const page = { evaluate: async () => { reads += 1; return { now: at - 1000, longTasks: [{ startTime: 4100, duration: 80 }, { startTime: 5500, duration: 120 }] }; } };
  const row = (metricId, checkpointKey, actual, targetMaximum) => ({ metricId, checkpointKey, actual, targetMaximum, hardCeiling: 1200, units: 'ms' });
  const written = await writeSlowMeasures(page, [
    row('family.chipMs', 'chip-ready', 300, 200),
    row('family.searchMs', 'search-selection', 600, 500),
    row('family.closeMs', 'close', 90, 100),
    row('family.equalMs', 'close', 100, 100),
    row('family.elsewhereMs', 'never-noted', 777, 500),
    { metricId: 'family.memoryBytes', actual: 9, targetMaximum: 1, units: 'bytes' },
  ], (line) => lines.push(line));

  assert.equal(reads, 1, 'the page is read once');
  assert.deepEqual(written.map((entry) => entry.metricId), ['family.chipMs', 'family.searchMs', 'family.elsewhereMs']);
  assert.deepEqual(lines, written.map((entry) => `[slow-measure] ${JSON.stringify(entry)}`));
  const [chip, search, elsewhere] = written;
  assert.deepEqual([chip.actualMs, chip.targetMs, chip.limitMs, chip.placedBy, chip.lookedOverMs], [300, 200, 1200, 'its clock', 300]);
  assert.deepEqual([chip.longTasks, chip.longestTaskMs, chip.longestTaskStartAfterStartMs], [1, 80, 100]);
  assert.deepEqual([search.placedBy, search.lookedOverMs, search.longTasks, search.longestTaskMs, search.longestTaskStartAfterStartMs], ['the clock around it', 1000, 1, 120, 500]);
  // Without a place in time nothing is claimed of it.
  assert.deepEqual(elsewhere, { metricId: 'family.elsewhereMs', actualMs: 777, targetMs: 500, limitMs: 1200, placedBy: null });
  assert.deepEqual(drainClockDisturbances().slowMeasures, written, 'and the report carries them');
  takeEndedClocks();
});

test('the slowest sample, judged at the end of the case, is looked up where it was taken', async (t) => {
  const { noteSample, noteTimingCheckpoint, resetClockDisturbances, writeSlowMeasures } = await helper;
  const { takeEndedClocks } = await import('../e2e/helpers/clockScope.js');
  let at = 5000;
  t.mock.method(performance, 'now', () => at);
  takeEndedClocks();
  resetClockDisturbances();
  noteSample('probeMs', 174.1); // another sample, less than 1 ms away
  at = 6000;
  noteSample('probeMs', 174.6); // ran from 5,825.4 to 6,000
  at = 23000;
  noteTimingCheckpoint('probeMs', 174.6); // the slowest, at the case's end
  const page = { evaluate: async () => ({ now: at, longTasks: [{ startTime: 5900, duration: 60 }, { startTime: 22900, duration: 80 }] }) };
  const [entry] = await writeSlowMeasures(page, [{ metricId: 'saves.probeMs', key: 'probeMs', actual: 174.6, targetMaximum: 90, hardCeiling: 136, units: 'ms' }], () => {}, async () => null);
  assert.deepEqual([entry.placedBy, entry.longTasks, entry.longestTaskMs, entry.longestTaskStartAfterStartMs], ['its note', 1, 60, 74.6]);
});

test('a run within its targets never touches the page, and a page that is gone costs no case its own result', async () => {
  const { noteTimingCheckpoint, resetClockDisturbances, writeSlowMeasures } = await helper;
  resetClockDisturbances();
  const page = { evaluate: async () => { throw new Error('Target closed'); } };
  assert.deepEqual(await writeSlowMeasures({ evaluate: () => assert.fail('read') }, [{ metricId: 'a.b', actual: 1, targetMaximum: 2, units: 'ms' }], () => {}), []);
  noteTimingCheckpoint('open', 30);
  const [entry] = await writeSlowMeasures(page, [{ metricId: 'a.b', key: 'open', actual: 30, targetMaximum: 2, units: 'ms' }], () => {});
  assert.equal(entry.pageUnavailable, 'Target closed');
  assert.equal(entry.longTasks, undefined);
  // Only the message's first line is written, and no more than 200 characters of it.
  const wordy = { evaluate: async () => { throw new Error(`${'x'.repeat(300)}\nat a place`); } };
  const [cut] = await writeSlowMeasures(wordy, [{ metricId: 'a.b', key: 'open', actual: 30, targetMaximum: 2, units: 'ms' }], () => {});
  assert.equal(cut.pageUnavailable, 'x'.repeat(200));
});

test('a page opened during the measure, or whose record is full, says what it cannot show', async () => {
  const { noteTimingCheckpoint, resetClockDisturbances, writeSlowMeasures } = await helper;
  resetClockDisturbances();
  await new Promise((resolve) => { setTimeout(resolve, 60); });
  noteTimingCheckpoint('first-page', 50);
  const page = { evaluate: async () => ({ now: 20, longTasks: Array.from({ length: 200 }, () => ({ startTime: 1, duration: 60 })) }) };
  const [entry] = await writeSlowMeasures(page, [{ metricId: 'a.b', key: 'first-page', actual: 50, targetMaximum: 2, units: 'ms' }], () => {});
  assert.ok(entry.pageBeganAfterStartMs > 0);
  assert.equal(entry.longTaskRecordFull, true);
});

test('the synthetic reports write the lines after the case, before anything of its page is gone', () => {
  const fixtures = read('tests/e2e/support/performanceFixtures.js');
  assert.match(fixtures, /recordMeasuredTiming\(budget, key, timingMs\) \{\n\s+noteTimingCheckpoint\(key, timingMs\);/u);
  const lines = fixtures.indexOf('await writeSlowMeasures(page, [');
  for (const name of ['editTagsApiConsecutivePerformance', 'editTagsSplitMergePerformance']) {
    assert.match(read(`tests/e2e/syntheticLargeLibrary/${name}.spec.js`), /const record = \(key, timingMs\) => \{\n\s+noteSample\(key, timingMs\);/u);
  }
  assert.ok(lines > fixtures.indexOf('timingsBeforeFailure: [...measuredTimings.values()]') && lines < fixtures.indexOf('buildSummaryCards(recorder.checkpoints, metricsPayload)'));
  assert.match(fixtures, /resetClockDisturbances\(\);\n\s+const programs = await startProgramTimes\(\);\n\s+const watch = startMomentWatch\(\{ programs \}\);/u);
  assert.match(fixtures, /\} finally \{\n\s+watch\.stop\(\);\n\s+await programs\?\.stop\(\);/u);
});
