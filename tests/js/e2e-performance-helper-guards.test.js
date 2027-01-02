const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { EventEmitter } = require('node:events');
const { pathToFileURL } = require('node:url');

const repoRoot = path.resolve(__dirname, '..', '..');

function readRepoFile(relativePath) {
  return fs.readFileSync(path.join(repoRoot, relativePath), 'utf8');
}

test('gapless boundary keeps the controls as the replacement opens and reads the page before its slow comparison', () => {
  const spec = readRepoFile('tests/e2e/performance/gaplessPlayback.spec.js');
  const boundaryStep = spec.slice(
    spec.indexOf("'Capture the same-quantum lossless boundary from the production worklet'"),
    spec.indexOf("stepLogger.step('Honor a visible near-end seek"),
  );
  const replacementWait = boundaryStep.indexOf("path: replacement.path");
  const keptAtOnce = boundaryStep.indexOf('}).then(() => traffic.snapshotSince(0))');
  const slowComparison = boundaryStep.indexOf('assertGaplessBoundaryCapture(expect');
  const settledDiagnostics = boundaryStep.indexOf(
    'const settledDiagnostics = await readGaplessPlaybackDiagnostics(page)',
  );
  const controlSnapshot = boundaryStep.lastIndexOf('traffic.snapshotSince(0)');

  assert.ok(replacementWait >= 0);
  assert.ok(settledDiagnostics >= 0);
  assert.ok(controlSnapshot >= 0);
  assert.ok(replacementWait < keptAtOnce);
  assert.ok(keptAtOnce < settledDiagnostics);
  assert.ok(settledDiagnostics < controlSnapshot);
  assert.ok(controlSnapshot < slowComparison);
  assert.match(boundaryStep, /expect\(settledDiagnostics\.continuityStreamId\)/);
});

class PlaybackEvidencePage extends EventEmitter {
  async waitForFunction() {}
}

class PlaybackEvidenceSocket extends EventEmitter {
  url() {
    return 'ws://127.0.0.1:4173/playback/pcm';
  }
}

function playbackSessionRequest(pathname = '/playback/session/now-playing') {
  return {
    failure: () => ({ errorText: 'net::ERR_FAILED secret-token C:\\private\\track.flac' }),
    method: () => 'POST',
    url: () => `http://127.0.0.1:4173${pathname}`,
  };
}

async function loadPlaybackEvidenceHelpers() {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  return import(helperUrl);
}

async function loadPlaybackEvidenceObserver() {
  return (await loadPlaybackEvidenceHelpers()).observePlaybackPcmTraffic;
}

test('playback evidence records received metadata and EOS timestamps', async () => {
  const observePlaybackPcmTraffic = await loadPlaybackEvidenceObserver();
  const page = new PlaybackEvidencePage();
  const observer = observePlaybackPcmTraffic(page);
  const socket = new PlaybackEvidenceSocket();
  page.emit('websocket', socket);
  const mark = observer.eventMark();

  socket.emit('framereceived', {
    payload: JSON.stringify({ type: 'metadata', generation: 3, streamId: 9 }),
  });
  socket.emit('framereceived', {
    payload: JSON.stringify({ type: 'eos', generation: 3, streamId: 9 }),
  });

  const events = observer.eventsSince(mark);
  assert.deepEqual(events.map(({ receivedAtEpochMs, ...event }) => event), [
    { direction: 'received', type: 'metadata', generation: 3, streamId: 9 },
    { direction: 'received', type: 'eos', generation: 3, streamId: 9 },
  ]);
  assert.ok(events.every((event) => Number.isFinite(event.receivedAtEpochMs)));
  observer.stop();
});

test('playback evidence records safe ownership request statuses without credentials or media paths', async () => {
  const observePlaybackPcmTraffic = await loadPlaybackEvidenceObserver();
  const page = new PlaybackEvidencePage();
  const observer = observePlaybackPcmTraffic(page);
  const request = {
    method: () => 'PUT',
    postData: () => JSON.stringify({ claimToken: 'secret-token', path: 'C:\\private\\track.flac' }),
    url: () => 'http://127.0.0.1:4173/playback/state?client_id=secret-client',
  };
  const mark = observer.eventMark();

  page.emit('request', request);
  page.emit('response', { request: () => request, status: () => 409 });

  const events = observer.eventsSince(mark);
  assert.deepEqual(events.map(({ receivedAtEpochMs, requestedAtEpochMs, ...event }) => event), [
    { direction: 'sent', type: 'http-request', method: 'PUT', pathname: '/playback/state' },
    {
      direction: 'received',
      type: 'http-response',
      method: 'PUT',
      pathname: '/playback/state',
      status: 409,
    },
  ]);
  assert.ok(events.every((event) => (
    Number.isFinite(event.requestedAtEpochMs) || Number.isFinite(event.receivedAtEpochMs)
  )));
  assert.doesNotMatch(JSON.stringify(events), /secret-token|secret-client|private|track\.flac/);
  observer.stop();
});

test('playback evidence records only a sanitized request failure type', async () => {
  const observePlaybackPcmTraffic = await loadPlaybackEvidenceObserver();
  const page = new PlaybackEvidencePage();
  const observer = observePlaybackPcmTraffic(page);
  const request = playbackSessionRequest();
  const mark = observer.eventMark();

  page.emit('request', request);
  page.emit('requestfailed', request);

  const events = observer.eventsSince(mark);
  assert.deepEqual(events.map(({ receivedAtEpochMs, requestedAtEpochMs, ...event }) => event), [
    {
      direction: 'sent',
      type: 'http-request',
      method: 'POST',
      pathname: '/playback/session/now-playing',
    },
    {
      direction: 'received',
      type: 'http-failure',
      method: 'POST',
      pathname: '/playback/session/now-playing',
      failure: 'net::ERR_FAILED',
    },
  ]);
  assert.doesNotMatch(JSON.stringify(events), /secret-token|private|track\.flac/);
  observer.stop();
});

test('gapless near-end boundary verification retains the successor protocol event window', () => {
  const spec = readRepoFile('tests/e2e/performance/gaplessPlayback.spec.js');
  const nearEndStep = spec.slice(
    spec.indexOf("stepLogger.step('Honor a visible near-end seek"),
    spec.indexOf("stepLogger.step('Replace active Album Details playback"),
  );

  assert.ok(nearEndStep.indexOf('const nearEndEventMark = traffic.eventMark()')
    < nearEndStep.indexOf('trackModalActions.playTrackAt(nearEndIndex)'));
  assert.ok(nearEndStep.indexOf('runWithPlaybackEventWindowAttachment({')
    < nearEndStep.indexOf('trackModalActions.playTrackAt(nearEndIndex)'));
  assert.match(nearEndStep, /events: \(\) => traffic\.eventsSince\(nearEndEventMark\)/);
  assert.match(nearEndStep, /streamId: \(\) => preparedSuccessorStreamId/);
  assert.match(nearEndStep, /testInfo\.attach\('near-end-successor-protocol-events'/);
  assert.doesNotMatch(nearEndStep, /waitForStreamingContinuity\(nearEndSuccessor\.path[\s\S]*waitForStreamingContinuity\(nearEndSuccessor\.path/);
  assert.match(nearEndStep, /waitForControl\(\{[\s\S]*type: 'promote',[\s\S]*streamId: preparedNearEndDiagnostics\.continuityStreamId/);
});

test('seek completion is bound to the requested current track identity', () => {
  const actions = readRepoFile('tests/e2e/actions/globalPlayerActions.js');
  const helper = readRepoFile('tests/e2e/helpers/gaplessPlaybackHelpers.js');
  const player = readRepoFile('tests/e2e/poms/globalPlayer.js');

  assert.match(actions, /currentPath === expected\.currentPath/);
  assert.match(actions, /currentStreamId === expected\.currentStreamId/);
  assert.match(actions, /currentStreamId !== expected\.continuityStreamId/);
  assert.match(actions, /completion\.currentPath/);
  assert.match(actions, /completion\.currentStreamId/);
  assert.match(helper, /expect\(seekResult\.currentPath\)\.toBe\(path\)/);
  assert.match(helper, /expect\(seekResult\.currentStreamId\)\.not\.toBe\(seekResult\.continuityStreamIdBeforeSeek\)/);
  assert.match(player, /currentPath: String\(current\?\.track\?\.path \|\| ''\)/);
  assert.match(player, /currentStreamId: Number\(current\?\.streamId \|\| 0\)/);
});

test('gapless buffered seek verification preserves both decoder roles without replacement', () => {
  const helper = readRepoFile('tests/e2e/helpers/gaplessPlaybackHelpers.js');
  const spec = readRepoFile('tests/e2e/performance/gaplessPlayback.spec.js');

  assert.match(helper, /an in-ring forward seek must not discard prepared queued-next PCM/);
  assert.match(helper, /an in-ring forward seek must not open a replacement decoder/);
  assert.match(helper, /an in-ring forward seek must not promote either decoder role/);
  assert.match(spec, /preservedCurrentStreamId: preparedNearEndDiagnostics\.currentStreamId/);
  assert.match(spec, /preservedContinuityStreamId: preparedNearEndDiagnostics\.continuityStreamId/);
  assert.match(spec, /preservedCurrentStreamId: preparedDiagnostics\.currentStreamId/);
  assert.match(spec, /preservedContinuityStreamId: preparedDiagnostics\.continuityStreamId/);
});

test('playback event window is attached when boundary observation throws', async () => {
  const { runWithPlaybackEventWindowAttachment } = await loadPlaybackEvidenceHelpers();
  const boundaryError = new Error('boundary observation failed');
  let attachedEvents = null;

  await assert.rejects(
    runWithPlaybackEventWindowAttachment({
      attach: async (events) => { attachedEvents = events; },
      events: () => [
        { direction: 'sent', type: 'open', streamId: 8 },
        { direction: 'sent', type: 'open', streamId: 9 },
        { direction: 'received', type: 'pcm', streamId: 9, samples: [0.25] },
        { direction: 'sent', type: 'open', streamId: 10 },
      ],
      streamId: 9,
    }, async () => { throw boundaryError; }),
    (error) => error === boundaryError,
  );
  assert.deepEqual(attachedEvents, {
    expectedStreamId: 9,
    events: [
      { direction: 'sent', type: 'open', streamId: 8 },
      { direction: 'sent', type: 'open', streamId: 9 },
      { direction: 'received', type: 'pcm', streamId: 9 },
      { direction: 'sent', type: 'open', streamId: 10 },
    ],
  });
});

test('playback event attachment resolves a lazy successor stream identity at failure time', async () => {
  const { runWithPlaybackEventWindowAttachment } = await loadPlaybackEvidenceHelpers();
  let preparedSuccessorStreamId = 0;
  let attachedEvents = null;

  await runWithPlaybackEventWindowAttachment({
    attach: async (events) => { attachedEvents = events; },
    events: () => [],
    streamId: () => preparedSuccessorStreamId,
  }, async () => {
    preparedSuccessorStreamId = 23;
  });

  assert.deepEqual(attachedEvents, { expectedStreamId: 23, events: [] });
});

test('playback evidence background settlement waits for finished and failed session requests', async () => {
  const observePlaybackPcmTraffic = await loadPlaybackEvidenceObserver();

  for (const completionEvent of ['requestfinished', 'requestfailed']) {
    const page = new PlaybackEvidencePage();
    const observer = observePlaybackPcmTraffic(page);
    const request = playbackSessionRequest();
    page.emit('request', request);
    let settled = false;
    const settlement = observer.waitForBackgroundSettled({ timeout: 1000 })
      .then(() => { settled = true; });

    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(settled, false, `pending request must block before ${completionEvent}`);

    page.emit(completionEvent, request);
    await settlement;
    assert.equal(settled, true);
    observer.stop();
  }
});

test('playback evidence background settlement keeps one timeout budget across both stages', async () => {
  const observePlaybackPcmTraffic = await loadPlaybackEvidenceObserver();
  const page = new PlaybackEvidencePage();
  const observer = observePlaybackPcmTraffic(page);
  page.emit('request', playbackSessionRequest());
  const originalNow = Date.now;
  const originalSetTimeout = global.setTimeout;
  const scheduledDelays = [];
  let now = 1000;
  Date.now = () => now;
  page.waitForFunction = async () => { now = 5990; };
  global.setTimeout = (callback, delay, ...args) => {
    scheduledDelays.push(delay);
    return originalSetTimeout(callback, 0, ...args);
  };

  try {
    await assert.rejects(
      observer.waitForBackgroundSettled({ timeout: 5000 }),
      /did not settle within 5000 ms/,
    );
    assert.deepEqual(scheduledDelays, [10]);
  } finally {
    Date.now = originalNow;
    global.setTimeout = originalSetTimeout;
    observer.stop();
  }
});

test('playback evidence observer removes every page listener on stop', async () => {
  const observePlaybackPcmTraffic = await loadPlaybackEvidenceObserver();
  const page = new PlaybackEvidencePage();
  const observer = observePlaybackPcmTraffic(page);
  page.emit('request', playbackSessionRequest());
  const settlement = observer.waitForBackgroundSettled({ timeout: 1000 });

  for (const event of ['websocket', 'request', 'response', 'requestfinished', 'requestfailed']) {
    assert.equal(page.listenerCount(event), 1, `${event} listener must be installed`);
  }

  observer.stop();
  await settlement;

  for (const event of ['websocket', 'request', 'response', 'requestfinished', 'requestfailed']) {
    assert.equal(page.listenerCount(event), 0, `${event} listener must be removed`);
  }
});

test('root gallery continuation uses the approved 800/1200 timing contract', () => {
  const spec = readRepoFile(
    'tests/e2e/syntheticLargeLibrary/artistTreeScrollNavigation.spec.js',
  );

  assert.match(
    spec,
    /performanceTimingBudget\(\s*'artist-tree-scroll-navigation\.continuationCommittedMs',?\s*\)/,
  );
  assert.match(
    spec,
    /evaluateTimingBudget\(\s*continuationDuration,\s*CONTINUATION_COMMITTED_BUDGET,?\s*\)/,
  );
  assert.match(spec, /expectTimingBudgetOutcome\(expect, continuationTiming,/);
  assert.doesNotMatch(spec, /continuationDuration\)\.toBeLessThan\(3000\)/);
});

test('gallery traversal gates memory and decoded-cover timings in PR and soak modes', () => {
  const spec = readRepoFile(
    'tests/e2e/syntheticLargeLibrary/longSessionGalleryMemory.spec.js',
  );

  for (const metric of ['firstVisibleDecodedMs', 'windowRecoveryMs']) {
    assert.match(
      spec,
      new RegExp(`performanceTimingBudget\\(\\s*'gallery-artwork-diversity\\.${metric}'`),
    );
  }
  assert.match(spec, /catch \(error\) \{\s*firstVisibleDecodedError = error;\s*\}/);
  assert.match(
    spec,
    /if \(firstVisibleDecodedError\) \{\s*expectTimingBudgetOutcome\(\s*expect,\s*firstVisibleDecodedTiming,/,
  );
  assert.match(spec, /expectTimingBudgetOutcome\(expect, firstVisibleDecodedTiming,/);
  assert.match(spec, /expectTimingBudgetOutcome\(expect, slowestWindowRecoveryTiming,/);
  assert.match(spec, /const TRAVERSAL_STEPS = SOAK_MODE \? 400 : 160/);
  assert.match(spec, /const TRAVERSAL_CYCLES = SOAK_MODE \? 2 : 1/);
  assert.match(spec, /firstVisibleCoverReadinessGated: true/);
  assert.match(spec, /windowRecoveryBudgetGated: true/);
  assert.match(spec, /memoryBoundsGated: true/);
  assert.doesNotMatch(spec, /DIAGNOSTIC ONLY/);
  assert.doesNotMatch(spec, /diagnosticOnly: true/);

  const firstStart = spec.indexOf('const firstVisibleDecodedStartedAt = performance.now();');
  const navigation = spec.indexOf("await galleryActions.goto('/?surface=albums');");
  const firstElapsed = spec.indexOf('performance.now() - firstVisibleDecodedStartedAt');
  const firstWindow = spec.indexOf(
    'await galleryActions.galleryPage.waitForFirstDecodedVisibleCover',
    firstStart,
  );
  const fullyHydrated = spec.indexOf('await navigationPanelActions.waitForSidebarFullyHydrated');
  const baselineWindow = spec.indexOf('const baselineWindow = await galleryActions.galleryPage.waitForDecodedProductionCardWindow');
  const baselineCheckpoint = spec.indexOf("checkpoint('baseline'");
  assert.ok(firstStart < navigation, 'first decoded artwork timing must begin before navigation');
  assert.ok(navigation < firstWindow, 'first decoded artwork wait must follow navigation');
  assert.ok(firstWindow < firstElapsed,
    'first decoded artwork timing must include its decoded-cover wait');
  assert.ok(firstElapsed < baselineCheckpoint,
    'first decoded artwork timing must stop before diagnostic sampling');
  assert.ok(firstElapsed < fullyHydrated,
    'first decoded artwork timing must stop before full startup hydration');
  assert.ok(fullyHydrated < baselineWindow,
    'the memory baseline must wait for the fully hydrated gallery');
  const firstWindowSource = spec.slice(firstWindow, firstElapsed);
  const baselineWindowSource = spec.slice(baselineWindow, baselineCheckpoint);
  assert.doesNotMatch(firstWindowSource, /waitForDecodedProductionCardWindow/);
  assert.match(baselineWindowSource, /requireEveryExpectedCoverDecoded:\s*true/);

  const traversalStart = spec.indexOf('const traverse = async');
  const traversalEnd = spec.indexOf('\n  try {', traversalStart);
  const traversal = spec.slice(traversalStart, traversalEnd);
  assert.match(
    traversal,
    /const windowState = await waitForDecodedWindow\(\s*phase,\s*step,\s*coverStartedAt,?\s*\);/,
    'every traversal step must await and time a decoded visible window',
  );
  assert.match(spec, /allowIntentionalNoCoverWindow: true/);
  assert.match(spec, /requireEveryExpectedCoverDecoded: true/);
  assert.match(spec, /retiredObjectUrls: previewCache\?\.retiredObjectUrls\?\.size/);
  assert.match(
    spec,
    /expect\(result\.gallery\.cachePersistence\.retiredObjectUrls\)\.toBeLessThanOrEqual\(/,
    'deferred blob revocation must remain bounded by live gallery image consumers',
  );
  assert.match(traversal, /checkpoint\(phase, step, windowState\)/,
    'sparse memory checkpoints must reuse the already timed decoded window');
  assert.doesNotMatch(traversal, /page\.evaluate\(readDecodedProductionCardWindow/,
    'snapshot-only windows cannot prove decoded recovery');
});

test('app-open diagnostics retain every true-cold startup phase', () => {
  const helper = readRepoFile('tests/e2e/helpers/appOpenAllArtistsHelpers.js');
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/appOpenAllArtists.spec.js');

  for (const field of [
    'navigationRequestStartMs',
    'serverResponseMs',
    'appShellRenderMs',
    'initialUiFeedbackMs',
    'rootPayloadReadyMs',
    'treeReadyMs',
    'galleryReadyMs',
    'firstDecodedArtworkMs',
  ]) {
    assert.match(helper, new RegExp(`${field}:`));
  }
  assert.match(helper, /performance\.getEntriesByType\('paint'\)/);
  assert.match(helper, /performance\.getEntriesByType\('resource'\)/);
  assert.match(helper, /slowSameOriginResources/);
  assert.match(helper, /transferSize/);
  assert.match(helper, /data-cover-decoded-at-ms/);
  assert.match(helper, /querySelectorAll\(selectors\.coverImageSelector\)/);
  assert.match(helper, /filter\(\(element\) => element\.hasAttribute\('data-cover-decoded-at-ms'\)\)/);
  assert.match(spec, /coverImageSelector:\s*galleryActions\.galleryPage\.albumCard\.coverImageSelector/);
  assert.match(spec, /startupDiagnostics\.phases\.treeReadyMs\s*=\s*fullSidebarProof\.treeReadyAtMs/);
  assert.match(spec, /startupPhases:\s*startupDiagnostics\.phases/);
});

function readExportedFunction(source, signature, nextSignature) {
  const start = source.indexOf(signature);
  const end = source.indexOf(nextSignature, start + signature.length);
  assert.notEqual(start, -1, `Expected ${signature} to exist.`);
  assert.notEqual(end, -1, `Expected ${nextSignature} to follow ${signature}.`);
  return source.slice(start, end);
}

test('playback evidence requires exact-track rendered samples instead of decoder ingress', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { summarizeTrackPlaybackEvidence } = await import(helperUrl);
  const evidence = summarizeTrackPlaybackEvidence({
    after: {
      eventIndex: 0,
      generation: 2,
      path: 'C:/Music/previous.flac',
      renderedFrame: 256,
      streamId: 7,
    },
    events: [
      {
        direction: 'sent', type: 'open', path: 'C:/Music/track.flac',
        generation: 7, streamId: 19, role: 'current',
      },
      {
        direction: 'received', type: 'pcm', generation: 7, streamId: 19,
        frameCount: 2, finiteSamples: 4, nonZeroSamples: 4, peakSample: 0.75,
        samples: [0.25, -0.25, 0.75, -0.75],
      },
    ],
    path: 'C:/Music/track.flac',
    renderer: {
      currentStreamId: 19,
      generation: 7,
      renderedFrame: 384,
      firstFrameAtMs: 12,
      pcmEvidence: {
        finiteSamples: 4, frames: 2, generation: 7, nonZeroSamples: 4,
        peakSample: 0.75, samples: [0.25, -0.25, 0.75, -0.75], streamId: 19,
      },
    },
  });

  assert.equal(evidence.path, 'C:/Music/track.flac');
  assert.equal(evidence.streamId, 19);
  assert.equal(evidence.generation, 7);
  assert.equal(evidence.pcmFrames, 2);
  assert.equal(evidence.finiteSamples, 4);
  assert.equal(evidence.nonZeroSamples, 4);
  assert.equal(evidence.peakSample, 0.75);
  assert.equal(evidence.renderedFrameDelta, 384);
  assert.deepEqual(evidence.samples, [0.25, -0.25, 0.75, -0.75]);
});

test('playback evidence reuses verified buffered samples but requires new rendered progress', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { summarizeTrackPlaybackEvidence } = await import(helperUrl);
  const evidence = summarizeTrackPlaybackEvidence({
    after: {
      eventIndex: 5,
      finiteSamples: 8,
      generation: 3,
      nonZeroSamples: 6,
      path: 'C:/Music/buffered.flac',
      pcmFrames: 4,
      peakSample: 0.8,
      renderedFrame: 1024,
      samples: [0.8, -0.8],
      streamId: 11,
    },
    events: [],
    path: 'C:/Music/buffered.flac',
    renderer: {
      currentStreamId: 11,
      firstFrameAtMs: 10,
      generation: 3,
      path: 'C:/Music/buffered.flac',
      pcmEvidence: {
        finiteSamples: 12, frames: 6, generation: 3, nonZeroSamples: 10,
        peakSample: 0.8, samples: [0.8, -0.8], streamId: 11,
      },
      renderedFrame: 1152,
    },
  });

  assert.equal(evidence.pcmFrames, 2);
  assert.equal(evidence.finiteSamples, 4);
  assert.equal(evidence.nonZeroSamples, 4);
  assert.equal(evidence.peakSample, 0.8);
  assert.equal(evidence.renderedFrameDelta, 128);
  assert.deepEqual(evidence.samples, [0.8, -0.8]);
});

test('playback evidence rejects decoder ingress when rendered samples are absent', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { summarizeTrackPlaybackEvidence } = await import(helperUrl);
  const evidence = summarizeTrackPlaybackEvidence({
    after: { eventIndex: 0, renderedFrame: 0 },
    events: [{
      direction: 'received',
      finiteSamples: 256,
      frameCount: 128,
      generation: 4,
      nonZeroSamples: 250,
      peakSample: 0.4,
      role: 'current',
      samples: [0.4, -0.4],
      streamId: 9,
      type: 'pcm',
    }],
    path: 'C:/Music/current.flac',
    renderer: {
      currentStreamId: 9,
      firstFrameAtMs: 20,
      generation: 4,
      path: 'C:/Music/current.flac',
      renderedFrame: 128,
    },
  });

  assert.equal(evidence.generation, 4);
  assert.equal(evidence.streamId, 9);
  assert.equal(evidence.pcmFrames, 0);
  assert.equal(evidence.nonZeroSamples, 0);
  assert.equal(evidence.renderedFrameDelta, 128);
});

test('playback evidence accepts bounded production PCM diagnostics when decoder delivery preceded observation', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { summarizeTrackPlaybackEvidence } = await import(helperUrl);
  const evidence = summarizeTrackPlaybackEvidence({
    after: { eventIndex: 0, renderedFrame: 0 },
    events: [],
    path: 'C:/Music/burst.flac',
    renderer: {
      currentStreamId: 14,
      firstFrameAtMs: 30,
      generation: 6,
      path: 'C:/Music/burst.flac',
      pcmEvidence: {
        finiteSamples: 96000,
        frames: 48000,
        generation: 6,
        nonZeroSamples: 95980,
        peakSample: 0.7,
        samples: [0.7, -0.7],
        streamId: 14,
      },
      renderedFrame: 256,
    },
  });

  assert.equal(evidence.pcmFrames, 48000);
  assert.equal(evidence.finiteSamples, 96000);
  assert.equal(evidence.nonZeroSamples, 95980);
  assert.equal(evidence.peakSample, 0.7);
  assert.equal(evidence.renderedFrameDelta, 256);
});

test('playback evidence rejects silent rendered output despite non-silent decoder ingress', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { summarizeTrackPlaybackEvidence } = await import(helperUrl);
  const evidence = summarizeTrackPlaybackEvidence({
    after: { eventIndex: 0, renderedFrame: 0 },
    events: [{
      direction: 'received', finiteSamples: 512, frameCount: 256, generation: 9,
      nonZeroSamples: 500, peakSample: 0.7, samples: [0.7, -0.7], streamId: 31,
      type: 'pcm',
    }],
    path: 'C:/Music/silent-output.flac',
    renderer: {
      currentStreamId: 31, firstFrameAtMs: 60, generation: 9,
      path: 'C:/Music/silent-output.flac', renderedFrame: 256,
      pcmEvidence: {
        finiteSamples: 512, frames: 256, generation: 9, nonZeroSamples: 0,
        peakSample: 0, samples: [0, 0], streamId: 31,
      },
    },
  });

  assert.equal(evidence.pcmFrames, 256);
  assert.equal(evidence.finiteSamples, 512);
  assert.equal(evidence.nonZeroSamples, 0);
  assert.equal(evidence.peakSample, 0);
  assert.deepEqual(evidence.samples, [0, 0]);
});

test('playback evidence prefers the exact rendered identity over a later same-path continuity open', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { summarizeTrackPlaybackEvidence } = await import(helperUrl);
  const evidence = summarizeTrackPlaybackEvidence({
    after: { eventIndex: 0, renderedFrame: 0 },
    events: [{
      direction: 'sent', generation: 8, path: 'C:/Music/reused.flac',
      role: 'continuity', streamId: 22, type: 'open',
    }],
    path: 'C:/Music/reused.flac',
    renderer: {
      currentStreamId: 21,
      firstFrameAtMs: 40,
      generation: 8,
      path: 'C:/Music/reused.flac',
      pcmEvidence: {
        finiteSamples: 512,
        frames: 256,
        generation: 8,
        nonZeroSamples: 500,
        peakSample: 0.6,
        samples: [0.6, -0.6],
        streamId: 21,
      },
      renderedFrame: 256,
    },
  });

  assert.equal(evidence.streamId, 21);
  assert.equal(evidence.pcmFrames, 256);
  assert.equal(evidence.renderedFrameDelta, 256);
});

test('playback evidence checkpoint and baseline share the currentStreamId schema', () => {
  const source = readRepoFile('tests/e2e/helpers/gaplessPlaybackHelpers.js');
  const checkpoint = readExportedFunction(
    source,
    'async function readPlaybackRendererCheckpoint(page) {',
    'export function observePlaybackPcmTraffic(page) {',
  );
  const baseline = readExportedFunction(
    source,
    '    async playbackMark() {',
    '    snapshotSince(mark) {',
  );

  assert.match(checkpoint, /currentStreamId:/);
  assert.match(baseline, /\.\.\.renderer/);
  assert.match(baseline, /renderer\.pcmEvidence\?\.frames/);
  assert.doesNotMatch(checkpoint, /\n\s*streamId:/);
});

test('playback evidence never reuses samples from an older same-path stream', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { summarizeTrackPlaybackEvidence } = await import(helperUrl);
  const evidence = summarizeTrackPlaybackEvidence({
    after: {
      eventIndex: 0, finiteSamples: 96000, generation: 4, nonZeroSamples: 90000,
      path: 'C:/Music/replay.flac', pcmFrames: 48000, peakSample: 0.8,
      renderedFrame: 48000, samples: [0.8, -0.8], streamId: 8,
    },
    events: [],
    path: 'C:/Music/replay.flac',
    renderer: {
      currentStreamId: 9, firstFrameAtMs: 50, generation: 5,
      observedAtMs: 75, path: 'C:/Music/replay.flac', renderedFrame: 128,
    },
  });

  assert.equal(evidence.pcmFrames, 0);
  assert.equal(evidence.nonZeroSamples, 0);
  assert.equal(evidence.renderedFrameDelta, 128);
});

test('Utility Loops proves the exact media source decodes to finite non-silent samples', () => {
  const actions = readRepoFile('tests/e2e/actions/utilityLoopsActions.js');
  const pom = readRepoFile('tests/e2e/poms/utilityLoopEntryCard.js');
  const helper = readRepoFile('tests/e2e/helpers/loopPlaybackEvidence.js');
  const decoder = readRepoFile('tests/e2e/support/decode_audio_evidence.py');
  const spec = readRepoFile('tests/e2e/specs/loops.functional.spec.js');

  assert.match(actions, /async readDecodedLoopSampleEvidence\(loopId/);
  assert.doesNotMatch(actions, /\.evaluate\s*\(/);
  assert.doesNotMatch(pom, /decodeAudioData/);
  assert.match(actions, /authenticatedPageGet\(this\.utilityLoopsTab\.page, snapshot\.src\)/);
  assert.match(actions, /decodeAudioSampleEvidence/);
  assert.match(helper, /resolvePlaywrightPython/);
  assert.match(helper, /windowsHide:\s*true/);
  assert.match(decoder, /imageio_ffmpeg\.get_ffmpeg_exe/);
  assert.match(decoder, /finite_samples/);
  assert.match(decoder, /nonzero_samples/);
  assert.match(spec, /readDecodedLoopSampleEvidence/);
  assert.match(spec, /nonZeroSamples\)\.toBeGreaterThan\(0\)/);
});

test('every E2E spec that claims streaming playback requires exact sample evidence', () => {
  const e2eRoot = path.join(repoRoot, 'tests', 'e2e');
  const pendingDirectories = [e2eRoot];
  const playbackSpecs = [];
  while (pendingDirectories.length) {
    const directory = pendingDirectories.pop();
    for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
      const absolutePath = path.join(directory, entry.name);
      if (entry.isDirectory()) {
        pendingDirectories.push(absolutePath);
      } else if (entry.name.endsWith('.spec.js')) {
        const source = fs.readFileSync(absolutePath, 'utf8');
        if (/\b(?:playTrackAt(?:AndWaitFor\w+)?|playLoopByName|seekToSeconds|waitForCurrentTrack)\s*\(/.test(source)
            || /waitForPlaybackState\s*\(\s*\{[^}]*paused:\s*false/s.test(source)
            || /togglePlaybackWithSpace\s*\(\s*\{\s*paused:\s*false/.test(source)) {
          playbackSpecs.push(path.relative(repoRoot, absolutePath).replaceAll('\\', '/'));
        }
      }
    }
  }
  assert.ok(playbackSpecs.length >= 8, 'Expected the playback-spec inventory to find existing coverage.');

  for (const relativePath of playbackSpecs) {
    const spec = readRepoFile(relativePath);
    assert.match(spec, /playbackEvidence/, `${relativePath} must use the auto playback-evidence fixture.`);
    assert.match(
      spec,
      /waitForTrackPlaybackEvidence/,
      `${relativePath} must resolve exact-track PCM and renderer evidence.`,
    );
    assert.match(spec, /nonZeroSamples/, `${relativePath} must reject silent-only media.`);
    assert.match(spec, /renderedFrameDelta/, `${relativePath} must prove renderer advancement.`);
  }

  const fixtures = readRepoFile('tests/e2e/support/baseFixtures.js');
  assert.match(fixtures, /playbackEvidence: async \(\{ page \}, use\)/);
  assert.match(fixtures, /observePlaybackPcmTraffic\(page\)/);
  assert.match(fixtures, /observer\.stop\(\)/);
});

test('performance response collection propagates JSON parse failures', () => {
  const source = readRepoFile('tests/e2e/helpers/performanceHelpers.js');
  const collector = readExportedFunction(
    source,
    'export async function collectJsonResponsesDuringAction',
    'export function isRootAlbumsViewDataResponse',
  );

  // Keyed by the request sent during the action, then its response read whenever Playwright delivers it.
  assert.match(collector, /page\.on\('request', collectRequest\)/);
  assert.match(collector, /\(await request\.response\(\)\)\?\.json\(\)/);
  assert.doesNotMatch(collector, /\.json\(\)\.catch/);
  assert.doesNotMatch(collector, /__response_json_error/);
});

test('Postgres telemetry collection rejects a missing authoritative payload without a first-payload fallback', () => {
  const source = readRepoFile('tests/e2e/helpers/performanceHelpers.js');
  const assertion = readExportedFunction(
    source,
    'export function expectAtLeastOnePostgresLibraryBrowseTelemetryPayload',
    'async function collectGarbage',
  );

  assert.match(assertion, /expect\(\s*authoritativePayload,[\s\S]*?\)\.toBeTruthy\(\)/);
  assert.doesNotMatch(assertion, /return payloads\[0\]/);
  assert.doesNotMatch(assertion, /if \(!authoritativePayload\)/);
});

test('app-open specs share strict production startup-authority evidence', () => {
  const helper = readRepoFile('tests/e2e/helpers/realAppBenchmarkHelpers.js');
  const appOpenSpec = readRepoFile('tests/e2e/syntheticLargeLibrary/appOpenAllArtists.spec.js');
  const rootBrowseSpec = readRepoFile('tests/e2e/syntheticLargeLibrary/rootAlbumBrowse.spec.js');

  assert.match(helper, /export async function collectRootBrowseStartupAuthorityEvidence\(/);
  assert.match(helper, /export function expectRootBrowseStartupAuthorityEvidence\(/);
  assert.match(helper, /response\.request\(\)\.resourceType\(\) === 'document'/);
  assert.match(helper, /parseProductionBootstrapPayload/);
  for (const spec of [appOpenSpec, rootBrowseSpec]) {
    assert.match(spec, /collectRootBrowseStartupAuthorityEvidence\(page,/);
    assert.match(spec, /expectRootBrowseStartupAuthorityEvidence\(startupAuthorityEvidence\)/);
    assert.match(spec, /expectNoUnexpectedRuntimeFailures\(/);
    assert.match(spec, /testArtifacts\.getRuntimeLogs\(\)/);
    assert.doesNotMatch(spec, /if \(startupRootPayloads\.length > 0\)/);
  }
});

test('artist-family benchmark explicitly submits the empty query before awaiting restored browse', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/artistFamilyResponsiveness.spec.js');
  const clearStep = spec.slice(spec.indexOf('const clearSearchReadyMs ='), spec.indexOf('const finalIdleMemory ='));
  assert.match(clearStep, /clearSearch\(\{ submitWithEnter: true \}\)/);
  assert.match(clearStep, /waitForQuery\('', \{ timeout: 60000 \}\)/);
  assert.match(clearStep, /waitForUrlWithoutQueryParameter\('q', \{ timeout: 10000 \}\)/);
});

test('artist-family click-to-response timings exclude tree and gallery preparation work', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/artistFamilyResponsiveness.spec.js');

  const treeTimingStart = spec.indexOf('const treeNealSelectionMs =');
  const treeTimingEnd = spec.indexOf("key: 'tree-neal-selection'", treeTimingStart);
  const treePreparation = spec.lastIndexOf('await navigationPanelActions.openArtistTree();', treeTimingStart);
  assert.ok(treePreparation >= 0 && treePreparation < treeTimingStart);
  assert.match(
    spec.slice(treePreparation + 'await navigationPanelActions.openArtistTree();'.length, treeTimingStart),
    /^\s*$/,
  );
  const treeTiming = spec.slice(treeTimingStart, treeTimingEnd);
  assert.match(treeTiming, /clickVisibleSidebarArtistByName\(EXPECTED_FAMILY\.primary\)/);
  assert.doesNotMatch(treeTiming, /selectSidebarArtistByName|openArtistTree/);

  for (const [index, timingName] of [[0, 'firstAlbumOpenMs'], [6, 'secondAlbumOpenMs']]) {
    const timingStart = spec.indexOf(`const ${timingName} =`);
    const timingEnd = spec.indexOf('recordTimingCheckpoint', timingStart);
    const preparation = spec.lastIndexOf(
      `await galleryActions.prepareAlbumDetailsByHeadingAndIndex(EXPECTED_FAMILY.primary, ${index});`,
      timingStart,
    );
    assert.ok(preparation >= 0 && preparation < timingStart);
    const preparationStatement = `await galleryActions.prepareAlbumDetailsByHeadingAndIndex(EXPECTED_FAMILY.primary, ${index});`;
    assert.match(spec.slice(preparation + preparationStatement.length, timingStart), /^\s*$/);
    const timing = spec.slice(timingStart, timingEnd);
    assert.match(
      timing,
      new RegExp(`clickVisibleAlbumDetailsByHeadingAndIndex\\(EXPECTED_FAMILY\\.primary, ${index}\\)`),
    );
    assert.doesNotMatch(timing, /prepareAlbumDetailsByHeadingAndIndex|scrollIntoViewIfNeeded/);
  }
});

test('artist-family benchmark keeps browser mechanics outside the scenario spec', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/artistFamilyResponsiveness.spec.js');
  const artistFamilyActions = readRepoFile('tests/e2e/actions/artistFamilyActions.js');
  const searchToolbarActions = readRepoFile('tests/e2e/actions/searchToolbarActions.js');
  const benchmarkHelpers = readRepoFile('tests/e2e/helpers/realAppBenchmarkHelpers.js');

  assert.doesNotMatch(spec, /\b(?:async\s+)?function\s+[A-Za-z_$][\w$]*\s*\(/);
  assert.doesNotMatch(spec, /page\.(?:addInitScript|locator|waitForFunction)\s*\(/);
  assert.match(
    spec,
    /recordSubmissionBoundary:[\s\S]*?searchSubmittedAt = Date\.now\(\)[\s\S]*?const searchGalleryReadyMs[\s\S]*?await searchToolbarActions\.waitForQuery\(SEARCH_QUERY[\s\S]*?await artistFamilyActions\.waitForViewReady\(EXPECTED_FAMILY\.primary[\s\S]*?await artistFamilyActions\.waitForVisible[\s\S]*?await galleryActions\.waitForAlbumVisibleUnderHeading\(\s*EXPECTED_FAMILY\.resonance,\s*RESONANCE_ALBUM[\s\S]*?return Date\.now\(\) - searchSubmittedAt/,
  );
  const searchGalleryTimingStart = spec.indexOf('const searchGalleryReadyMs');
  const searchGalleryTimingEnd = spec.indexOf(
    "await stepLogger.step('Capture the Neal Morse runtime snapshot",
    searchGalleryTimingStart,
  );
  assert.ok(searchGalleryTimingStart >= 0 && searchGalleryTimingEnd > searchGalleryTimingStart);
  assert.doesNotMatch(spec.slice(searchGalleryTimingStart, searchGalleryTimingEnd), /measureActionTime/);
  assert.doesNotMatch(spec, /\b(?:localStorage|sessionStorage)\b/);
  assert.match(artistFamilyActions, /async waitForViewReady\(/);
  assert.match(artistFamilyActions, /async waitForPrimaryAndRelatedFilterActive\(/);
  assert.match(searchToolbarActions, /async waitForUrlWithoutQueryParameter\(/);
  assert.match(benchmarkHelpers, /export async function enterAndWaitForPostgresBrowseWarmRoot\(/);
});

test('idle-memory pre-measurement readiness uses the fixture detail-cycle count', () => {
  const spec = readRepoFile('tests/e2e/performance/idleMemory.spec.js');

  assert.match(
    spec,
    /scrollGalleryToMiddle\(\);\s*await galleryActions\.waitForVisibleGalleryCoversLoaded\(\{\s*minimumCount:\s*fixture\.detailModalOpenCount,\s*\}\);/,
  );
  assert.match(
    spec,
    /await trackModalActions\.close\(\);\s*await galleryActions\.waitForVisibleGalleryCoversLoaded\(\{\s*minimumCount:\s*fixture\.detailModalOpenCount,\s*\}\);/,
  );
});

test('utility and cover actions consume POM locators instead of constructing selectors', () => {
  const actionFiles = [
    'coverLookupActions.js',
    'utilityAppearanceActions.js',
    'utilityIntegrationsActions.js',
    'utilityLogHistoryActions.js',
    'utilityLoopsActions.js',
    'utilityProblematicFilesActions.js',
    'utilityRulesActions.js',
  ];

  for (const fileName of actionFiles) {
    const source = readRepoFile(`tests/e2e/actions/${fileName}`);
    assert.doesNotMatch(source, /\.locator\s*\(/, `${fileName} must leave selector ownership in POMs.`);
    assert.doesNotMatch(
      source,
      /querySelector(?:All)?\s*\(\s*(?:['"`]|String\.raw)/,
      `${fileName} must receive browser-polling selectors from POMs.`,
    );
  }

  const coverLookup = readRepoFile('tests/e2e/poms/coverLookup.js');
  const loopEntryCard = readRepoFile('tests/e2e/poms/utilityLoopEntryCard.js');
  const problematicFilesTab = readRepoFile('tests/e2e/poms/utilityProblematicFilesTab.js');
  assert.match(coverLookup, /this\.activeLocalCoverImage\s*=/);
  assert.match(loopEntryCard, /entryByName\(name\)/);
  assert.match(problematicFilesTab, /this\.detailProblemReasons\s*=/);
});

test('Problematic Files network evidence settles readiness and summary together before listener cleanup', () => {
  const source = readRepoFile('tests/e2e/helpers/utilityPerformanceHelpers.js');
  const helper = readExportedFunction(
    source,
    'export async function measureProblematicFilesSettingsOpenWithNetworkEvidence',
    'export async function measureRulesOpen',
  );

  assert.match(helper, /waitForResponse\([\s\S]*?\{ timeout \}\)/);
  assert.match(helper, /await Promise\.allSettled/);
  assert.match(helper, /page\.off\('request', recordDetailRequest\)/);
  assert.doesNotMatch(helper, /await summaryResponsePromise/);
});

test('scan metadata search readiness is one atomic page condition with exact evidence asserted after timing', () => {
  const pom = readRepoFile('tests/e2e/poms/scanPage.js');
  const actions = readRepoFile('tests/e2e/actions/scanPageActions.js');
  const spec = readRepoFile('tests/e2e/scanPerformance/scanPerformance.spec.js');
  const observerStart = pom.indexOf('async waitForSearchReadiness(');
  const observerEnd = pom.indexOf('\n  async ', observerStart + 1);
  const observer = pom.slice(
    observerStart,
    observerEnd >= 0 ? observerEnd : pom.length,
  );

  assert.ok(observerStart >= 0, 'ScanPage must own one atomic search-readiness observer.');
  assert.match(observer, /page\.waitForFunction\(/);
  assert.match(observer, /performance\.now\(\)/);
  assert.match(observer, /snapshot/);
  assert.match(observer, /query/);
  assert.match(observer, /loaderVisible/);
  assert.match(observer, /sidebarArtistNames/);
  assert.match(observer, /allArtistsVisibleCount/);
  assert.match(observer, /selectedArtistName/);
  assert.match(observer, /selectedArtistHref/);
  assert.match(observer, /galleryHeadings/);
  assert.match(observer, /albumCards/);
  assert.match(observer, /coverSettled/);
  assert.match(observer, /expectedAlbumCount/);
  assert.doesNotMatch(observer, /waitForTimeout/);
  assert.match(actions, /waitForSearchReadiness\(expected, options\)/);
  assert.match(actions, /readPerformanceNow\(\)/);

  const searchStepStart = spec.indexOf(
    "Search from Scan Page and wait for the complete Artist 001 result view",
  );
  const searchStepEnd = spec.indexOf(
    "Reopen Scan Page and choose Artist 002",
    searchStepStart,
  );
  const searchStep = spec.slice(searchStepStart, searchStepEnd);
  assert.ok(searchStepStart >= 0 && searchStepEnd > searchStepStart);
  assert.match(
    searchStep,
    /searchSubmittedAt\s*=\s*await scanPageActions\.readPerformanceNow\(\)/,
  );
  assert.match(
    searchStep,
    /scanPageActions\.waitForSearchReadiness\(\{[\s\S]*expectedQuery:\s*BACKGROUND_BROWSE_QUERY/,
  );
  assert.match(searchStep, /expectedSidebarArtistNames:\s*BACKGROUND_BROWSE_ARTIST_NAMES/);
  assert.match(searchStep, /expectedSelectedArtistName:\s*METADATA_ARTIST_NAME/);
  assert.match(searchStep, /expectedAlbumCount:\s*10/);
  assert.match(
    searchStep,
    /searchReadiness\.completedAtMs\s*-\s*searchSubmittedAt/,
  );
  assert.match(searchStep, /searchReadiness\.snapshot\.query/);
  assert.match(searchStep, /searchReadiness\.snapshot\.sidebarArtistNames/);
  assert.match(searchStep, /searchReadiness\.snapshot\.allArtistsVisibleCount/);
  assert.match(searchStep, /searchReadiness\.snapshot\.selectedArtistName/);
  assert.match(searchStep, /searchReadiness\.snapshot\.selectedArtistHref/);
  assert.match(
    searchStep,
    /new URL\([\s\S]*searchReadiness\.snapshot\.selectedArtistHref,[\s\S]*searchReadiness\.snapshot\.url/,
  );
  assert.doesNotMatch(searchStep, /\bpage\.url\(\)/);
  assert.match(searchStep, /searchReadiness\.snapshot\.galleryHeadings/);
  assert.match(searchStep, /searchReadiness\.snapshot\.albumCards/);
  assert.match(
    spec,
    /performanceTimingBudget\('scan-metadata\.searchReadyMs'\)/,
  );
  assert.match(searchStep, /SCAN_METADATA_SEARCH_BUDGET/);
});

// P9-PERFTEST-005: each scan target evaluates against ids of its own; scan-interaction.responseMs is scan-page's.
test('scan targets do not share the one-second interaction budget id', () => {
  const spec = readRepoFile('tests/e2e/scanPerformance/scanPerformance.spec.js');
  assert.equal((spec.match(/'scan-interaction\.responseMs'/g) || []).length, 1);
  // A recorded outcome is evaluated against the budget of the id it records.
  const recorded = [...spec.matchAll(/recordTerminalTimingOutcome\('([a-z-]+\.[A-Za-z]+)', '[A-Za-z]+', expectTimingBudget\(\s*expect\.soft,\s*[^,]+,\s*scanTimingBudget\('([a-z-]+\.[A-Za-z]+)'\),/g)];
  for (const [, recordedId, budgetId] of recorded) assert.equal(budgetId, recordedId);
  assert.deepEqual(recorded.map((match) => match[1]), [
    'scan-cold.activeBackStableMs',
    'scan-cold.activeBackReadyMs',
    'scan-cold.resumeBrowseStableMs',
    'scan-cold.resumeBrowseReadyMs',
    'scan-metadata.cachedBrowseReadyMs',
    'scan-metadata.cachedBrowseStableMs',
  ]);
});

test('Scan Page Back requires an immediate stable complete top gallery', () => {
  const spec = readRepoFile('tests/e2e/scanPerformance/scanPerformance.spec.js');
  const actions = readRepoFile('tests/e2e/actions/scanPageActions.js');
  const backStepStart = spec.indexOf(
    'const restoredBackObservation = await scanPageActions.startGalleryExitObservation()',
  );
  const backStepEnd = spec.indexOf(
    'expectTerminalScanStatus(terminalStatus',
    backStepStart,
  );
  const backStep = spec.slice(backStepStart, backStepEnd);

  assert.ok(backStepStart >= 0 && backStepEnd > backStepStart);
  assert.match(backStep, /measureActionTime\(/);
  assert.match(backStep, /scanPageActions\.clickBack\(\)/);
  assert.match(backStep, /scanPageActions\.waitForBrowseContext\(/);
  assert.match(backStep, /scanPageActions\.finishGalleryExitObservation\(restoredBackObservation\)/);
  assert.match(backStep, /restoredBackExit\.firstReadyMs/);
  assert.match(backStep, /SCAN_PAGE_INTERACTION_BUDGET/);
  assert.doesNotMatch(backStep, /waitForTimeout/);
  assert.match(actions, /result\.finalSample\.loaderVisible\)\.toBe\(false\)/);
  assert.match(actions, /result\.finalSample\.scrollTop\)\.toBe\(0\)/);
  assert.match(actions, /result\.finalSample\.headings\.length\)\.toBeGreaterThan\(0\)/);
  assert.match(actions, /result\.finalSample\.cards\.length\)\.toBeGreaterThan\(0\)/);
  assert.match(actions, /card\.albumKey && card\.title && card\.coverSettled/);
  assert.match(actions, /result\.invalidSamples[\s\S]*toEqual\(\[\]\)/);
});

test('focused search browse resolves its timing budget from the central authority', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/searchBrowse.spec.js');

  assert.match(
    spec,
    /performanceTimingBudget\('search-browse\.searchBrowseReadyMs'\)/,
  );
  assert.match(spec, /recordTerminalTimingOutcome\(\s*SEARCH_BROWSE_BUDGET\.metricId/);
  assert.match(spec, /recordContractCompletion\(\)/);
  assert.match(spec, /recordSubmissionBoundary/);
  assert.match(spec, /Date\.now\(\)\s*-\s*searchSubmittedAt/);
  assert.doesNotMatch(spec, /measureActionTime/);
  assert.doesNotMatch(spec, /benchmarkValidation\s*:/);
});

test('focused search browse measures first-use and repeated artist readiness from each submission', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/searchBrowse.spec.js');

  assert.match(spec, /coldSearchAutoSelectionPromise = navigationPanelActions[\s\S]*?\.then\(\(\) => Date\.now\(\) - searchSubmittedAt\)/);
  assert.match(spec, /coldSearchGalleryReadyPromise = Promise\.all\([\s\S]*?\.then\(\(\) => Date\.now\(\) - searchSubmittedAt\)/);
  assert.match(spec, /warmSearchAutoSelectionPromise = navigationPanelActions[\s\S]*?\.then\(\(\) => Date\.now\(\) - warmSearchSubmittedAt\)/);
  assert.match(spec, /warmSearchGalleryReadyPromise = Promise\.all\([\s\S]*?\.then\(\(\) => Date\.now\(\) - warmSearchSubmittedAt\)/);
  assert.match(spec, /coldSearchAutoSelectionMs = await coldSearchAutoSelectionPromise/);
  assert.match(spec, /coldSearchGalleryReadyMs = await coldSearchGalleryReadyPromise/);
  assert.match(spec, /coldSearchCoversMs = Date\.now\(\) - searchSubmittedAt/);
  assert.match(spec, /let warmSearchSubmittedAt = 0/);
  assert.match(spec, /warmSearchAutoSelectionMs = await warmSearchAutoSelectionPromise/);
  assert.match(spec, /warmSearchGalleryReadyMs = await warmSearchGalleryReadyPromise/);
  assert.match(spec, /warmSearchCoversMs = Date\.now\(\) - warmSearchSubmittedAt/);
  assert.match(spec, /key: 'cold-search-visible-covers'/);
  assert.match(spec, /key: 'warm-search-visible-covers'/);
  assert.match(spec, /clearSearch[\s\S]*clickAllArtists[\s\S]*waitForPostgresBrowseWarmRoot/);
});

test('direct Artist Tree timing anchors highlight and gallery readiness to the click and measures covers separately', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/allArtistsResponsiveness.spec.js');
  const measurementStart = spec.indexOf('const selectedArtistStartedAt = startClock();');
  // Both ends wait in the page from before the click, so drawing a quick answer's gallery does not hold them back.
  const sharedEnd = spec.indexOf('return performance.now() - selectedArtistStartedAt;', measurementStart);
  const ends = spec.indexOf('[selectedArtistSelectionMs, selectedArtistGalleryMs] = await Promise.all([', sharedEnd);
  const highlightWait = spec.indexOf('endOf(navigationPanelActions.waitForSidebarSelection(selectedArtistName', ends);
  const galleryWait = spec.indexOf('endOf(galleryActions.waitForSelectedArtistGallery(selectedArtistName', highlightWait);
  const click = spec.indexOf('selectSidebarArtistAtAndVerify(navigationPanelActions', galleryWait);
  const galleryTiming = spec.indexOf(']);', click);
  const coversWait = spec.indexOf('await galleryActions.waitForVisibleGalleryCoversLoaded(', galleryTiming);
  const coversTiming = spec.indexOf('selectedArtistCoversMs = performance.now() - selectedArtistStartedAt;', coversWait);

  assert.ok(measurementStart >= 0, 'the click must own one shared timing origin');
  assert.ok(click > measurementStart, 'the click must follow the shared timing origin');
  assert.ok(sharedEnd > measurementStart && ends > sharedEnd, 'both ends must be read from the shared timing origin');
  assert.ok(highlightWait > ends && click > highlightWait, 'highlight timing must end at visible selection, watched for from before the click');
  assert.ok(galleryWait > highlightWait && click > galleryWait, 'gallery timing must end at structural readiness, watched for from before the click');
  assert.ok(coversWait > galleryTiming && coversTiming > coversWait, 'decoded-cover timing must remain separate');
  assert.match(spec, /key: 'selected-artist-visible-covers'/);
  assert.match(spec, /selectedArtistCoversMs,/);
  assert.doesNotMatch(spec, /Artist\[10\]/);
});

test('search auto-selection timing stops at the visible tree selection before full query settlement', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/allArtistsResponsiveness.spec.js');
  const measurementStart = spec.indexOf('const searchAutoSelectionMs =');
  const selectionWait = spec.indexOf(
    'await navigationPanelActions.waitForSidebarSelection(',
    measurementStart,
  );
  const queryWait = spec.indexOf(
    'await searchToolbarActions.waitForQuery(SEARCH_QUERY',
    measurementStart,
  );
  const checkpoint = spec.indexOf(
    'await searchAllArtistsLocalReport.recordTimingCheckpoint({',
    measurementStart,
  );
  const measurementSection = spec.slice(measurementStart, queryWait);

  assert.ok(measurementStart >= 0);
  assert.ok(selectionWait > measurementStart, 'visible selection must close the timed readiness check');
  assert.ok(queryWait > selectionWait && checkpoint > queryWait,
    'full query settlement must happen after auto-selection timing and before reporting');
  assert.match(measurementSection, /waitForSidebarSelection[\s\S]*?\)\s*\)\s*\);\s*$/);
});

// P9-PERFTEST-004: no budget id is recorded by two targets; selected-artist records only its own.
test('selected-artist records only selected-artist budget ids', () => {
  const selectedArtist = readRepoFile('tests/e2e/syntheticLargeLibrary/selectedArtist.spec.js');
  const budgetIds = [...selectedArtist.matchAll(/performanceTimingBudget\(\s*[`'"]([^`'"]+)[`'"]/g)]
    .map((match) => match[1]);
  assert.ok(budgetIds.length >= 6);
  assert.deepEqual(budgetIds.filter((metricId) => !metricId.startsWith('selected-artist.')), []);
});

test('focused selected-artist and root browse reports own complete terminal timing evidence', () => {
  const selectedArtist = readRepoFile('tests/e2e/syntheticLargeLibrary/selectedArtist.spec.js');
  const rootBrowse = readRepoFile('tests/e2e/syntheticLargeLibrary/rootAlbumBrowse.spec.js');
  const fixtures = readRepoFile('tests/e2e/support/performanceFixtures.js');

  for (const metricId of [
    'selected-artist.selectedArtistApiMs',
    'selected-artist.albumDetailsOpenMs',
    'selected-artist.tagEditorFocusMs',
    'selected-artist.tagEditorTypingMs',
    'selected-artist.tagEditorCancelMs',
    'selected-artist.notificationDrawerOpenMs',
    'selected-artist.notificationDrawerCloseMs',
    'selected-artist.galleryReturnMs',
    'selected-artist.coldHomeMs',
    'selected-artist.albumDetailsCloseMs',
    'root-album-browse.rootAlbumBrowseApiMs',
  ]) {
    assert.match(`${selectedArtist}\n${rootBrowse}\n${fixtures}`, new RegExp(metricId.replaceAll('.', '\\.')));
  }
  // The fifth is the Album Details close, a row since it was judged without one; two more write the longest browser
  // task of each interaction and of that close.
  assert.equal((selectedArtist.match(/recordTerminalTimingOutcome\(/g) || []).length, 7);
  assert.match(selectedArtist, /measureInteractionToPaint/);
  assert.match(selectedArtist, /maxLongTaskMs/);
  assert.match(selectedArtist, /recordContractCompletion\(\)/);
  assert.equal((rootBrowse.match(/recordTerminalTimingOutcome\(/g) || []).length, 1);
  assert.match(rootBrowse, /recordContractCompletion\(\)/);
});

// P9-PERFTEST-003: utility-rules is the one Rules target; it took over the focused target's Rules API checks.
test('utility-rules records all five approved Rules timing IDs and checks the Rules API response', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/utilitiesResponsiveness.spec.js');
  const benchmarks = readRepoFile('tests/e2e/helpers/syntheticPerformanceBenchmark.js');
  const rulesBenchmark = benchmarks.slice(
    benchmarks.indexOf('export const UTILITY_RULES_LOCAL_BENCHMARK'),
    benchmarks.indexOf('export const', benchmarks.indexOf('export const UTILITY_RULES_LOCAL_BENCHMARK') + 1),
  );

  assert.match(rulesBenchmark, /id: 'utility-rules-local-managed-chrome'/);
  for (const key of ['rulesReadyMs', 'loopsReadyMs', 'logHistoryReadyMs', 'integrationsReadyMs', 'appearanceReadyMs']) {
    assert.match(rulesBenchmark, new RegExp(`key: '${key}'`));
  }
  assert.match(spec, /evaluateUtilityRulesLocalBenchmark\(rawMetrics\)/);
  assert.match(spec, /expect\(rulesPayload\.ok\)\.toBe\(true\)/);
  assert.match(spec, /Array\.isArray\(rulesPayload\.ignored_version_keys\)/);
  assert.equal(fs.existsSync(path.join(repoRoot, 'tests/e2e/syntheticLargeLibrary/utilityRules.spec.js')), false);
});

test('cached and add-album scan cases publish their measured timing as terminal evidence', () => {
  const spec = readRepoFile('tests/e2e/scanPerformance/scanPerformance.spec.js');
  const fixtures = readRepoFile('tests/e2e/support/performanceFixtures.js');

  assert.match(`${spec}\n${fixtures}`, /scan-cached\.startupReadyMs/);
  assert.match(`${spec}\n${fixtures}`, /scan-add-album\.uiUpdatedMs/);
  assert.match(spec, /scanCachedLocalReport\.recordTerminalTimingOutcome\(/);
  assert.match(spec, /scanCachedLocalReport\.recordContractCompletion\(\)/);
  assert.match(spec, /scanAddAlbumLocalReport\.recordTerminalTimingOutcome\(/);
  assert.match(spec, /scanAddAlbumLocalReport\.recordContractCompletion\(\)/);
});

test('Scan Page gallery-exit readiness requires consecutive stable card signatures and finishes from the latest observed sample', () => {
  const pom = readRepoFile('tests/e2e/poms/scanPage.js');
  const observerStart = pom.indexOf('async startGalleryExitObservation(');
  const observerEnd = pom.indexOf('\n  async ', observerStart + 1);
  const observer = pom.slice(
    observerStart,
    observerEnd >= 0 ? observerEnd : pom.length,
  );

  assert.ok(observerStart >= 0, 'ScanPage must own the gallery-exit observation state machine.');
  assert.match(observer, /latestSample/);
  assert.match(observer, /candidateReadySignature/);
  assert.match(observer, /candidateReadySampleCount/);
  assert.match(
    observer,
    /JSON\.stringify\(\{[\s\S]*cardKeys:\s*cards\.map\(\(card\)\s*=>\s*card\.albumKey\)[\s\S]*headings[\s\S]*scrollTop:\s*sample\.scrollTop[\s\S]*\}\)/,
    'The stable signature must preserve ordered visible card keys, headings, and scroll position.',
  );
  assert.match(observer, /candidateReadySampleCount\s*\+=\s*1/);
  assert.match(observer, /candidateReadySampleCount\s*=\s*1/);
  assert.match(observer, /candidateReadySampleCount\s*>=\s*2/);
  assert.match(
    observer,
    /candidateReadySignature\s*=\s*null[\s\S]*candidateReadySampleCount\s*=\s*0/,
    'A changed, expanded, or invalid visible-card signature must reset candidate readiness.',
  );
  assert.match(observer, /latestSample\s*=\s*sample/);
  assert.match(observer, /finalSample:\s*latestSample/);
  assert.doesNotMatch(observer, /const finalSample\s*=\s*readSample\(\)/);
  assert.match(observer, /invalidSamples:\s*\[\.\.\.result\.invalidSamples\]/);
});

test('Scan Page gallery-exit visual readiness proves a post-action reveal or generation advance on painted frames', () => {
  const pom = readRepoFile('tests/e2e/poms/scanPage.js');
  const observerStart = pom.indexOf('async startGalleryExitObservation(');
  const observerEnd = pom.indexOf('\n  async ', observerStart + 1);
  const observer = pom.slice(
    observerStart,
    observerEnd >= 0 ? observerEnd : pom.length,
  );

  assert.ok(observerStart >= 0, 'ScanPage must own the gallery-exit observation state machine.');
  assert.match(
    observer,
    /initialRenderGeneration\s*=\s*Number\([\s\S]*__ALBUM_HAVEN_VIRTUAL_GRID__[\s\S]*latestRender[\s\S]*renderGeneration/,
    'The observer must capture the retained gallery render generation before the Browse action.',
  );
  assert.match(
    observer,
    /initialCoverGeneration\s*=\s*Number\([\s\S]*__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__[\s\S]*generation/,
    'The observer must capture the retained gallery cover generation before the Browse action.',
  );
  assert.match(
    observer,
    /renderGeneration:\s*Number\([\s\S]*__ALBUM_HAVEN_VIRTUAL_GRID__[\s\S]*latestRender[\s\S]*renderGeneration/,
  );
  assert.match(
    observer,
    /coverGeneration:\s*Number\([\s\S]*__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__[\s\S]*generation/,
  );
  assert.match(
    observer,
    /foregroundIdle:\s*[\s\S]*__ALBUM_HAVEN_GALLERY_COVER_SCHEDULER__[\s\S]*foregroundIdle/,
    'Foreground-idle state should remain in samples for failure diagnostics.',
  );
  assert.match(
    observer,
    /observedGalleryHidden/,
    'The observer must remember that the retained gallery was hidden behind Scan Page.',
  );
  const readyExpression = observer.match(
    /const ready\s*=\s*([\s\S]*?);\s*if\s*\(result\.firstReadyAt/,
  );
  assert.ok(readyExpression, 'The observer must define an explicit visual-readiness expression.');
  assert.match(
    readyExpression[1],
    /observedGalleryHidden\s*&&\s*galleryVisible/,
    'A stable hidden-to-visible retained gallery transition is post-action readiness evidence.',
  );
  assert.match(
    readyExpression[1],
    /sample\.renderGeneration\s*>\s*initialRenderGeneration[\s\S]*sample\.coverGeneration\s*>\s*initialCoverGeneration/,
    'A newly rendered gallery must still advance both render and cover generations.',
  );
  assert.doesNotMatch(
    readyExpression[1],
    /sample\.foregroundIdle/,
    'Decoded, settled post-action covers are visually ready even while unrelated scheduler work keeps foregroundIdle false.',
  );
  assert.match(
    observer,
    /JSON\.stringify\(\{[\s\S]*coverGeneration:\s*sample\.coverGeneration[\s\S]*renderGeneration:\s*sample\.renderGeneration[\s\S]*\}\)/,
    'A later render or cover generation must invalidate an in-progress readiness candidate.',
  );
  assert.match(
    observer,
    /const readSample\s*=\s*\(\s*sampleSource[\s\S]*sampleSource\s*===\s*['"]animation-frame['"][\s\S]*candidateReadySampleCount\s*\+=\s*1/,
    'Only an animation-frame sample may advance an existing readiness candidate.',
  );
  assert.match(
    observer,
    /requestAnimationFrame\([\s\S]*readSample\(\s*['"]animation-frame['"]\s*\)[\s\S]*requestAnimationFrame/,
    'Readiness must be confirmed by distinct recursively scheduled paint frames.',
  );
  assert.doesNotMatch(observer, /new MutationObserver\(\s*readSample\s*\)/);
  assert.doesNotMatch(observer, /setInterval\(\s*readSample/);
});

test('Problematic Files runtime partition accepts only one-to-one production-authenticated cover aborts', async () => {
  const moduleUrl = pathToFileURL(path.join(
    repoRoot,
    'tests/e2e/helpers/utilityPerformanceHelpers.js',
  )).href;
  const { partitionProblematicFilesRuntimeLogs } = await import(moduleUrl);
  const authenticatedAbort = {
    kind: 'requestfailed',
    type: 'net::ERR_ABORTED',
    method: 'GET',
    url: 'http://127.0.0.1:4173/cover/privateAlbumReference0?size=480&v=secret',
    coverRequestId: 'gallery-cover-session-1',
  };
  const window = {
    sequenceBefore: 8,
    sequenceAfter: 9,
    preemptions: [{
      requestId: 'gallery-cover-session-1',
      normalizedUrl: 'http://127.0.0.1:4173/cover',
      reason: 'foreground-promotion',
      sequence: 9,
    }],
  };

  assert.deepEqual(
    partitionProblematicFilesRuntimeLogs([], { sequenceBefore: 0, sequenceAfter: 0, preemptions: [] }),
    { acceptedIntentionalCoverAborts: [], acceptedIntentionalViewAborts: [], unexpectedRuntimeErrors: [] },
    'the benchmark must not require a cancellation',
  );
  const accepted = partitionProblematicFilesRuntimeLogs([authenticatedAbort], window);
  assert.equal(accepted.acceptedIntentionalCoverAborts.length, 1);
  assert.deepEqual(accepted.unexpectedRuntimeErrors, []);
  const acceptedModalPreemption = partitionProblematicFilesRuntimeLogs([authenticatedAbort], {
    ...window,
    preemptions: [{ ...window.preemptions[0], reason: 'utility-modal-preemption' }],
  });
  assert.equal(acceptedModalPreemption.acceptedIntentionalCoverAborts.length, 1);
  assert.deepEqual(acceptedModalPreemption.unexpectedRuntimeErrors, []);

  const rejectedVariants = [
    { ...authenticatedAbort, type: 'net::ERR_FAILED' },
    { ...authenticatedAbort, method: 'POST' },
    { ...authenticatedAbort, coverRequestId: 'unmatched' },
    { ...authenticatedAbort, url: 'http://127.0.0.1:4173/cover-preview?path=private' },
  ];
  for (const entry of rejectedVariants) {
    const result = partitionProblematicFilesRuntimeLogs([entry], window);
    assert.deepEqual(result.acceptedIntentionalCoverAborts, []);
    assert.deepEqual(result.unexpectedRuntimeErrors, [entry]);
  }

  const staleSequence = partitionProblematicFilesRuntimeLogs([authenticatedAbort], {
    ...window,
    sequenceBefore: 9,
  });
  assert.deepEqual(staleSequence.unexpectedRuntimeErrors, [authenticatedAbort]);
  const wrongReason = partitionProblematicFilesRuntimeLogs([authenticatedAbort], {
    ...window,
    preemptions: [{ ...window.preemptions[0], reason: 'intentional-preemption' }],
  });
  assert.deepEqual(wrongReason.unexpectedRuntimeErrors, [authenticatedAbort]);
  const wrongDiagnosticRequestId = partitionProblematicFilesRuntimeLogs([authenticatedAbort], {
    ...window,
    preemptions: [{ ...window.preemptions[0], requestId: 'gallery-cover-session-2' }],
  });
  assert.deepEqual(wrongDiagnosticRequestId.unexpectedRuntimeErrors, [authenticatedAbort]);
  const wrongDiagnosticRoute = partitionProblematicFilesRuntimeLogs([authenticatedAbort], {
    ...window,
    preemptions: [{ ...window.preemptions[0], normalizedUrl: 'http://127.0.0.1:4173/cover-preview' }],
  });
  assert.deepEqual(wrongDiagnosticRoute.unexpectedRuntimeErrors, [authenticatedAbort]);
  const duplicateFailure = partitionProblematicFilesRuntimeLogs(
    [authenticatedAbort, authenticatedAbort],
    window,
  );
  assert.equal(duplicateFailure.acceptedIntentionalCoverAborts.length, 1);
  assert.deepEqual(duplicateFailure.unexpectedRuntimeErrors, [authenticatedAbort]);
  const duplicateDiagnostic = partitionProblematicFilesRuntimeLogs([authenticatedAbort], {
    ...window,
    preemptions: [window.preemptions[0], { ...window.preemptions[0] }],
  });
  assert.deepEqual(duplicateDiagnostic.unexpectedRuntimeErrors, [authenticatedAbort]);
  const multiplyReasonedDiagnostic = partitionProblematicFilesRuntimeLogs([authenticatedAbort], {
    ...window,
    preemptions: [
      window.preemptions[0],
      { ...window.preemptions[0], reason: 'utility-modal-preemption' },
    ],
  });
  assert.deepEqual(multiplyReasonedDiagnostic.unexpectedRuntimeErrors, [authenticatedAbort]);
  const pageError = { kind: 'pageerror', type: 'error', text: 'boom' };
  assert.deepEqual(
    partitionProblematicFilesRuntimeLogs([pageError], window).unexpectedRuntimeErrors,
    [pageError],
  );

  const startupViewAbort = {
    kind: 'requestfailed',
    type: 'net::ERR_ABORTED',
    method: 'GET',
    url: 'http://127.0.0.1:4173/view-data?surface=albums&omit_sidebar=1',
  };
  const viewWindow = {
    sequenceBefore: 0,
    sequenceAfter: 1,
    preemptions: [{
      normalizedUrl: '/view-data?surface=albums&omit_sidebar=1',
      reason: 'utility-modal-preemption',
      sequence: 1,
    }],
  };
  const acceptedViewAbort = partitionProblematicFilesRuntimeLogs(
    [startupViewAbort],
    { sequenceBefore: 0, sequenceAfter: 0, preemptions: [] },
    viewWindow,
  );
  assert.deepEqual(acceptedViewAbort.acceptedIntentionalViewAborts, [startupViewAbort]);
  assert.deepEqual(acceptedViewAbort.unexpectedRuntimeErrors, []);
  assert.deepEqual(
    partitionProblematicFilesRuntimeLogs(
      [startupViewAbort],
      { sequenceBefore: 0, sequenceAfter: 0, preemptions: [] },
      {
        ...viewWindow,
        preemptions: [{ ...viewWindow.preemptions[0], normalizedUrl: '/view-data?surface=artists' }],
      },
    ).unexpectedRuntimeErrors,
    [startupViewAbort],
  );
  assert.deepEqual(
    partitionProblematicFilesRuntimeLogs(
      [startupViewAbort, startupViewAbort],
      { sequenceBefore: 0, sequenceAfter: 0, preemptions: [] },
      viewWindow,
    ).unexpectedRuntimeErrors,
    [startupViewAbort],
    'one production diagnostic may authenticate only one failed request',
  );
});

test('playback-start degradation compares repeated equal-length tracks instead of the mixed length probes', async () => {
  const moduleUrl = pathToFileURL(path.join(
    repoRoot,
    'tests/e2e/helpers/playbackStartPerformanceHelpers.js',
  )).href;
  const { summarizePlaybackStartAttempts } = await import(moduleUrl);
  const attempts = [
    { label: 'cold short', elapsedMs: 100, diagnostics: {} },
    { label: 'cold long', elapsedMs: 5000, diagnostics: {} },
    { label: 'medium A', cohort: 'repeated-use', elapsedMs: 200, diagnostics: {} },
    { label: 'medium B', cohort: 'repeated-use', elapsedMs: 220, diagnostics: {} },
    { label: 'medium C', cohort: 'repeated-use', elapsedMs: 240, diagnostics: {} },
    { label: 'medium D', cohort: 'repeated-use', elapsedMs: 400, diagnostics: {} },
    { label: 'medium E', cohort: 'repeated-use', elapsedMs: 420, diagnostics: {} },
    { label: 'medium F', cohort: 'repeated-use', elapsedMs: 440, diagnostics: {} },
  ];

  const summary = summarizePlaybackStartAttempts(attempts);

  assert.equal(summary.maximumMs, 5000);
  assert.equal(summary.earlyMedianMs, 220);
  assert.equal(summary.lateMedianMs, 420);
  assert.equal(summary.degradationMs, 200);

  assert.throws(
    () => summarizePlaybackStartAttempts(attempts.slice(0, -1)),
    /requires at least 6 repeated-use samples, received 5/,
  );
});

test('playback-start approved budget separates target, grace, hard failure, and repeated-use degradation', async () => {
  const moduleUrl = pathToFileURL(path.join(
    repoRoot,
    'tests/e2e/helpers/playbackStartPerformanceHelpers.js',
  )).href;
  const {
    MAX_PLAYBACK_START_DEGRADATION_MS,
    PLAYBACK_START_TIMING_BUDGET,
    evaluatePlaybackStartBudget,
  } = await import(moduleUrl);

  assert.deepEqual({ ...PLAYBACK_START_TIMING_BUDGET }, {
    contractName: 'local',
    metricId: 'playback-start.maximumStartMs',
    targetMaximum: 900,
    graceMs: 200,
    hardCeiling: 1100,
  });
  assert.equal(MAX_PLAYBACK_START_DEGRADATION_MS, 400);

  const targetMet = evaluatePlaybackStartBudget({
    maximumMs: 900,
    degradationMs: 400,
  });
  const graceUsed = evaluatePlaybackStartBudget({
    maximumMs: 1000,
    degradationMs: -25,
  });
  const hardFailure = evaluatePlaybackStartBudget({
    maximumMs: 1101,
    degradationMs: 401,
  });
  const missingDegradation = evaluatePlaybackStartBudget({
    maximumMs: 900,
    degradationMs: null,
  });

  assert.equal(targetMet.maximumStart.status, 'target-met');
  assert.equal(targetMet.degradation.status, 'target-met');
  assert.equal(targetMet.passed, true);
  assert.equal(graceUsed.maximumStart.status, 'grace-used');
  assert.equal(graceUsed.degradation.status, 'target-met');
  assert.equal(graceUsed.passed, true);
  assert.equal(hardFailure.maximumStart.status, 'hard-fail');
  assert.equal(hardFailure.degradation.status, 'hard-fail');
  assert.equal(hardFailure.passed, false);
  assert.equal(missingDegradation.degradation.status, 'hard-fail');
  assert.equal(missingDegradation.passed, false);
});

test('sustained playback timing rejects wall-clock stalls even when audible time eventually catches up', async () => {
  const moduleUrl = pathToFileURL(path.join(
    repoRoot,
    'tests/e2e/helpers/gaplessPlaybackHelpers.js',
  )).href;
  const {
    MAX_SUSTAINED_PLAYBACK_WALL_OVERHEAD_MS,
    evaluateSustainedPlaybackTiming,
  } = await import(moduleUrl);

  assert.equal(MAX_SUSTAINED_PLAYBACK_WALL_OVERHEAD_MS, 1_000);
  assert.deepEqual(evaluateSustainedPlaybackTiming({
    elapsedMs: 60_500,
    currentTimeDelta: 60,
    requiredSeconds: 60,
  }), {
    audibleDurationPassed: true,
    wallClockOverheadMs: 500,
    wallClockPassed: true,
    passed: true,
  });
  assert.deepEqual(evaluateSustainedPlaybackTiming({
    elapsedMs: 63_001,
    currentTimeDelta: 60,
    requiredSeconds: 60,
  }), {
    audibleDurationPassed: true,
    wallClockOverheadMs: 3_001,
    wallClockPassed: false,
    passed: false,
  });
  assert.equal(evaluateSustainedPlaybackTiming({
    elapsedMs: 60_000,
    currentTimeDelta: 59.5,
    requiredSeconds: 60,
  }).passed, false);
});

test('reload continuity E2E measures explicit Play startup and a long uninterrupted window', () => {
  const spec = readRepoFile('tests/e2e/specs/playerReloadAutoplayAllowed.spec.js');

  assert.match(spec, /LONG_SUSTAINED_PLAYBACK_SECONDS = 60/);
  assert.match(spec, /expectTimingBudget\([\s\S]*PLAYBACK_START_TIMING_BUDGET/);
  assert.match(spec, /const explicitPlayMark = await playbackEvidence\.playbackMark\(\)/);
  assert.match(spec, /const explicitPlayStartedAtMs = await page\.evaluate/);
  // Press to sound ends at the song's first rendered frame, through the shared click-to-sound rule.
  assert.match(spec, /clickToSoundTiming\(\{[\s\S]*startedAtMs: explicitPlayStartedAtMs[\s\S]*evidence,/);
  assert.doesNotMatch(spec, /observedAtMs - explicitPlayStartedAtMs/);
  assert.match(spec, /seconds: LONG_SUSTAINED_PLAYBACK_SECONDS/);
});

test('playback-start spec and report retain the owner-approved budget without the intentional gate', () => {
  const spec = readRepoFile('tests/e2e/performance/albumPlaybackStart.spec.js');
  const fixtures = readRepoFile('tests/e2e/support/performanceFixtures.js');

  assert.match(spec, /evaluatePlaybackStartBudget\(summary\)/);
  assert.match(spec, /expectTimingBudgetOutcome/);
  assert.doesNotMatch(spec, /Intentional RED diagnostic/);
  assert.match(fixtures, /recordBudget\(nextBudget\)/);
  assert.match(
    fixtures,
    /Target \$\{maximumBudget\.targetMaximum\} ms \| hard ceiling \$\{maximumBudget\.hardCeiling\} ms/,
  );
  assert.doesNotMatch(fixtures, /pending-owner-approval/);
});

test('playback-start timing ends at the pressed song\'s first rendered frame once the UI shows it playing', async () => {
  const moduleUrl = pathToFileURL(path.join(
    repoRoot,
    'tests/e2e/helpers/playbackStartPerformanceHelpers.js',
  )).href;
  const { measureAlbumTrackPlaybackStart } = await import(moduleUrl);
  const track = { path: 'generated/album/track.mp3', title: 'Measured track' };
  let waitForFunctionCalls = 0;
  let browserCompletion = null;
  const originalState = globalThis.state;
  const originalSnapshot = globalThis.getPlayerPlaybackSnapshot;
  const originalStreamingSnapshot = globalThis.getStreamingPlaybackSnapshot;
  const setPlayback = ({ path = track.path, title = track.title, paused = false, currentTime = 0.02 } = {}) => {
    globalThis.state = {
      player: {
        current: { path, title },
        streaming: {
          limits: { currentSeconds: 12, continuitySeconds: 5 },
          roles: { current: { streamId: 1 }, continuity: null },
          pendingPromotion: null,
        },
      },
    };
    globalThis.getPlayerPlaybackSnapshot = () => ({ paused, currentTime, duration: 60 });
    globalThis.getStreamingPlaybackSnapshot = () => ({
      mode: paused ? 'paused' : 'playing',
      generation: 1,
      currentTime,
      paused,
      sampleRate: 48_000,
      diagnostics: {
        activeRoles: ['current'],
        bufferedFrames: { current: 0, continuity: 0 },
        inFlightFrames: { current: 0, continuity: 0 },
        firstFrameAtMs: 10,
        roleOpenedAtMs: { current: 1, continuity: 0 },
      },
    });
  };

  const page = {
    async evaluate(callback) {
      return callback();
    },
    async waitForFunction(callback, expected) {
      waitForFunctionCalls += 1;
      setPlayback({ path: 'generated/album/wrong.mp3' });
      assert.equal(callback(expected), false);
      setPlayback({ title: 'Wrong title' });
      assert.equal(callback(expected), false);
      setPlayback({ paused: true });
      assert.equal(callback(expected), false);
      setPlayback({ currentTime: 0.019 });
      assert.equal(callback(expected), false);
      setPlayback();
      browserCompletion = callback(expected);
      assert.equal(typeof browserCompletion?.completedAtMs, 'number');
      return {
        async jsonValue() {
          return browserCompletion;
        },
        async dispose() {},
      };
    },
  };

  try {
    const result = await measureAlbumTrackPlaybackStart({
      page,
      trackModalActions: {
        async playTrackAt(_rowIndex, options) {
          await options.recordClickBoundary();
          return track;
        },
      },
      globalPlayerActions: {
        async waitForCurrentTrack() {
          throw new Error('Current-track and playback-state waits must be one browser condition.');
        },
        async waitForPlaybackState() {
          throw new Error('Current-track and playback-state waits must be one browser condition.');
        },
      },
      traffic: {
        mark() {
          return 0;
        },
        async playbackMark() {
          return { eventIndex: 0, renderedFrame: 0 };
        },
        async waitForTrackPlaybackEvidence() {
          return {
            path: track.path,
            pcmFrames: 1,
            finiteSamples: 2,
            nonZeroSamples: 2,
            peakSample: 0.5,
            renderedFrameDelta: 128,
            firstFrameAtMs: browserCompletion.completedAtMs,
            observedAtMs: browserCompletion.completedAtMs + 25,
          };
        },
        snapshotSince() {
          return [];
        },
      },
      rowIndex: 3,
      label: 'measured track',
      minimumCurrentTime: 0.02,
    });

    assert.equal(waitForFunctionCalls, 1);
    assert.equal(result.completedAtMs, browserCompletion.completedAtMs, 'the first rendered frame ends it');
    assert.equal(result.elapsedMs, result.completedAtMs - result.startedAtMs);
    assert.equal(result.observedAtMs, browserCompletion.completedAtMs + 25, 'the later reading is only reported');
  } finally {
    if (originalState === undefined) delete globalThis.state;
    else globalThis.state = originalState;
    if (originalSnapshot === undefined) delete globalThis.getPlayerPlaybackSnapshot;
    else globalThis.getPlayerPlaybackSnapshot = originalSnapshot;
    if (originalStreamingSnapshot === undefined) delete globalThis.getStreamingPlaybackSnapshot;
    else globalThis.getStreamingPlaybackSnapshot = originalStreamingSnapshot;
  }
});

test('playback-start eager-role classification uses browser monotonic role timing', async () => {
  const moduleUrl = pathToFileURL(path.join(
    repoRoot,
    'tests/e2e/helpers/playbackStartPerformanceHelpers.js',
  )).href;
  const { classifyEagerPlaybackRoles } = await import(moduleUrl);
  const openControls = [{
    type: 'open',
    role: 'continuity',
    path: 'generated/album/next.mp3',
    sentAtEpochMs: 1000,
  }];
  const selectedPath = 'generated/album/current.mp3';

  assert.deepEqual(classifyEagerPlaybackRoles({
    openControls,
    selectedPath,
    firstFrameAtMs: 1001,
    roleOpenedAtMs: { current: 900, continuity: 1002 },
  }), []);
  assert.deepEqual(classifyEagerPlaybackRoles({
    openControls,
    selectedPath,
    firstFrameAtMs: 1001,
    roleOpenedAtMs: { current: 900, continuity: 999 },
  }), ['continuity']);
});

test('shared cover-preemption partition accepts only one authenticated render-generation abort', async () => {
  const moduleUrl = pathToFileURL(path.join(
    repoRoot,
    'tests/e2e/helpers/utilityPerformanceHelpers.js',
  )).href;
  const helperModule = await import(moduleUrl);
  assert.equal(
    typeof helperModule.partitionAuthenticatedCoverPreemptionRuntimeLogs,
    'function',
    'the strict cover-abort partition must be shared beyond Problematic Files',
  );
  const { partitionAuthenticatedCoverPreemptionRuntimeLogs } = helperModule;
  const authenticatedAbort = {
    kind: 'requestfailed',
    type: 'net::ERR_ABORTED',
    method: 'GET',
    url: 'http://127.0.0.1:4173/cover/privateAlbumReference0?size=480&v=secret',
    coverRequestId: 'gallery-cover-render-1',
  };
  const window = {
    sequenceBefore: 40,
    sequenceAfter: 42,
    preemptions: [{
      requestId: 'gallery-cover-render-1',
      normalizedUrl: 'http://127.0.0.1:4173/cover',
      reason: 'render-generation-preemption',
      sequence: 41,
    }],
  };

  const accepted = partitionAuthenticatedCoverPreemptionRuntimeLogs([authenticatedAbort], window);
  assert.deepEqual(accepted.acceptedIntentionalCoverAborts, [authenticatedAbort]);
  assert.deepEqual(accepted.unexpectedRuntimeErrors, []);

  const rejectedCases = [
    {
      label: 'wrong reason',
      runtimeLogs: [authenticatedAbort],
      coverPreemptionWindow: {
        ...window,
        preemptions: [{ ...window.preemptions[0], reason: 'intentional-preemption' }],
      },
      unexpected: [authenticatedAbort],
    },
    {
      label: 'wrong request route',
      runtimeLogs: [{ ...authenticatedAbort, url: 'http://127.0.0.1:4173/cover-preview?path=private' }],
      coverPreemptionWindow: window,
      unexpected: [{ ...authenticatedAbort, url: 'http://127.0.0.1:4173/cover-preview?path=private' }],
    },
    {
      label: 'wrong diagnostic route',
      runtimeLogs: [authenticatedAbort],
      coverPreemptionWindow: {
        ...window,
        preemptions: [{ ...window.preemptions[0], normalizedUrl: 'http://127.0.0.1:4173/cover-preview' }],
      },
      unexpected: [authenticatedAbort],
    },
    {
      label: 'wrong method',
      runtimeLogs: [{ ...authenticatedAbort, method: 'POST' }],
      coverPreemptionWindow: window,
      unexpected: [{ ...authenticatedAbort, method: 'POST' }],
    },
    {
      label: 'duplicate failures',
      runtimeLogs: [authenticatedAbort, authenticatedAbort],
      coverPreemptionWindow: window,
      unexpected: [authenticatedAbort],
      acceptedCount: 1,
    },
    {
      label: 'duplicate diagnostics',
      runtimeLogs: [authenticatedAbort],
      coverPreemptionWindow: {
        ...window,
        preemptions: [window.preemptions[0], { ...window.preemptions[0] }],
      },
      unexpected: [authenticatedAbort],
    },
    {
      label: 'unmatched request id',
      runtimeLogs: [{ ...authenticatedAbort, coverRequestId: 'gallery-cover-render-2' }],
      coverPreemptionWindow: window,
      unexpected: [{ ...authenticatedAbort, coverRequestId: 'gallery-cover-render-2' }],
    },
    {
      label: 'sequence at the excluded lower bound',
      runtimeLogs: [authenticatedAbort],
      coverPreemptionWindow: { ...window, sequenceBefore: 41 },
      unexpected: [authenticatedAbort],
    },
    {
      label: 'sequence beyond the upper bound',
      runtimeLogs: [authenticatedAbort],
      coverPreemptionWindow: { ...window, sequenceAfter: 40 },
      unexpected: [authenticatedAbort],
    },
  ];
  for (const rejectedCase of rejectedCases) {
    const result = partitionAuthenticatedCoverPreemptionRuntimeLogs(
      rejectedCase.runtimeLogs,
      rejectedCase.coverPreemptionWindow,
    );
    assert.equal(
      result.acceptedIntentionalCoverAborts.length,
      rejectedCase.acceptedCount || 0,
      rejectedCase.label,
    );
    assert.deepEqual(result.unexpectedRuntimeErrors, rejectedCase.unexpected, rejectedCase.label);
  }
});

test('App Open uses the shared strict cover partition before its separate benchmark assertion', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/appOpenAllArtists.spec.js');
  const assignedPartition = spec.match(
    /const\s+([A-Za-z_$][\w$]*)\s*=\s*partitionAuthenticatedCoverPreemptionRuntimeLogs\(\s*testArtifacts\.getRuntimeLogs\(\),\s*coverPreemptionWindow,?\s*\)/,
  );
  const destructuredPartition = spec.match(
    /const\s+\{[^}]*\bunexpectedRuntimeErrors\b[^}]*\}\s*=\s*partitionAuthenticatedCoverPreemptionRuntimeLogs\(\s*testArtifacts\.getRuntimeLogs\(\),\s*coverPreemptionWindow,?\s*\)/,
  );
  const partitionCall = spec.indexOf('partitionAuthenticatedCoverPreemptionRuntimeLogs(');
  const runtimeAssertion = spec.indexOf('expectNoUnexpectedRuntimeFailures(', partitionCall);
  const benchmarkAssertion = spec.indexOf('benchmarkEvaluation.failures', runtimeAssertion);

  assert.ok(
    assignedPartition || destructuredPartition,
    'App Open must retain the shared partition result for its runtime-failure assertion',
  );
  if (assignedPartition) {
    assert.match(
      spec,
      new RegExp(`expectNoUnexpectedRuntimeFailures\\(\\s*${assignedPartition[1]}\\.unexpectedRuntimeErrors,`),
    );
  } else {
    assert.match(spec, /expectNoUnexpectedRuntimeFailures\(\s*unexpectedRuntimeErrors,/);
  }
  assert.ok(partitionCall >= 0, 'App Open must use the shared strict cover-preemption partition');
  assert.ok(runtimeAssertion > partitionCall, 'App Open must assert the partitioned runtime failures');
  assert.ok(
    benchmarkAssertion > runtimeAssertion,
    'benchmark failures must remain a separate assertion after runtime-error partitioning',
  );
  assert.match(
    spec,
    /expect\(\s*benchmarkEvaluation\.failures,\s*benchmarkEvaluation\.failures\.join\('\\n'\),\s*\)\.toEqual\(\[\]\)/,
  );
});

test('Root Album Browse authenticates cover preemption before strict runtime validation', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/rootAlbumBrowse.spec.js');
  const importedNames = [...spec.matchAll(/import\s*\{([\s\S]*?)\}\s*from\s*['"][^'"]+['"];/g)]
    .map((match) => match[1])
    .join('\n');
  const snapshots = [...spec.matchAll(
    /const\s+([A-Za-z_$][\w$]*)\s*=\s*await\s+readGalleryCoverPreemptionSnapshot\(page\)/g,
  )];
  const gotoCall = spec.indexOf("galleryActions.goto('/')");
  const visibleReadinessCall = spec.indexOf('waitForVisibleGalleryCoversLoaded(');
  const assignedPartition = spec.match(
    /const\s+([A-Za-z_$][\w$]*)\s*=\s*partitionAuthenticatedCoverPreemptionRuntimeLogs\(\s*testArtifacts\.getRuntimeLogs\(\),\s*([A-Za-z_$][\w$]*),?\s*\)/,
  );
  const timingCheckpoint = spec.indexOf('recordTimingCheckpoint({');
  const partitionCall = spec.indexOf('partitionAuthenticatedCoverPreemptionRuntimeLogs(');
  const runtimeAssertion = spec.indexOf('expectNoUnexpectedRuntimeFailures(', partitionCall);

  assert.match(importedNames, /\breadGalleryCoverPreemptionSnapshot\b/);
  assert.match(importedNames, /\bpartitionAuthenticatedCoverPreemptionRuntimeLogs\b/);
  assert.equal(snapshots.length, 2, 'Root Album Browse must capture one pre-navigation and one post-readiness snapshot');
  assert.ok(snapshots[0].index < gotoCall, 'the preemption baseline must be captured before root navigation');
  assert.ok(
    snapshots[1].index > visibleReadinessCall,
    'the closing preemption snapshot must be captured after visible root readiness',
  );
  assert.ok(
    assignedPartition,
    'Root Album Browse must retain the shared partition result for its runtime-failure assertion',
  );
  assert.ok(partitionCall > snapshots[1].index, 'runtime logs must be partitioned after the closing snapshot');
  assert.ok(runtimeAssertion > partitionCall, 'strict runtime validation must follow authenticated partitioning');
  assert.match(
    spec,
    new RegExp(`expectNoUnexpectedRuntimeFailures\\(\\s*${assignedPartition?.[1] || 'missingPartition'}\\.unexpectedRuntimeErrors,`),
  );
  assert.ok(timingCheckpoint >= 0, 'Root Album Browse must keep its timing checkpoint');
  assert.ok(timingCheckpoint < runtimeAssertion, 'timing evidence must remain separate from runtime-error validation');
  assert.match(spec, /timingMs:\s*rootAlbumBrowseApiMs/);
});

test('Problematic Files records timing classification before strict runtime-error partitioning', () => {
  const spec = readRepoFile('tests/e2e/utilityProblematicFiles/utilityProblematicFiles.spec.js');
  const helper = readRepoFile('tests/e2e/helpers/utilityPerformanceHelpers.js');
  const fixture = readRepoFile('tests/e2e/support/baseFixtures.js');
  const timingCheckpoint = spec.indexOf('recordTimingCheckpoint({');
  const readinessClassification = spec.indexOf("key: 'problematic-files-focused-readiness-contract'");
  const retainedMetrics = spec.indexOf('setMetricsPayload({');
  const hardAssertion = spec.indexOf('expectTimingBudgetOutcome(');
  const runtimePartition = spec.indexOf('partitionProblematicFilesRuntimeLogs(');

  assert.ok(timingCheckpoint >= 0);
  assert.ok(readinessClassification > timingCheckpoint);
  assert.ok(runtimePartition > readinessClassification);
  assert.ok(retainedMetrics > readinessClassification);
  assert.ok(hardAssertion > retainedMetrics, 'hard failure must retain structured timing evidence before throwing');
  assert.match(spec, /performanceTimingBudget\('problematic-files-focused\.readyMs'\)/);
  assert.match(spec, /const READY_TARGET_MS = READY_BUDGET\.targetMaximum;/);
  assert.match(spec, /const READY_GRACE_MS = READY_BUDGET\.graceMs;/);
  assert.match(spec, /evaluateTimingBudget\(readyMs, READY_BUDGET\)/);
  assert.match(spec, /readinessPerformanceStatus: readinessOutcome\.status/);
  assert.match(spec, /formatTimingBudgetOutcome\(/);
  assert.match(helper, /preemptionBefore = await readGalleryCoverPreemptionSnapshot\(page\)/);
  assert.match(helper, /preemptionAfter = await readGalleryCoverPreemptionSnapshot\(page\)/);
  assert.match(fixture, /coverRequestId: String\(headers\['x-album-haven-cover-request-id'\] \|\| ''\)/);
});

test('completed response timing waits for the last byte and uses the relative response end', async () => {
  const { readCompletedResponseDurationMs } = await import(pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/utilityPerformanceHelpers.js'),
  ).href);
  let finish;
  let finished = false;
  const completion = new Promise((resolve) => { finish = resolve; });
  const result = readCompletedResponseDurationMs({
    finished: async () => { await completion; finished = true; return null; },
    request: () => ({
      failure: () => null,
      timing: () => {
        assert.equal(finished, true);
        return { startTime: 1750000000000, responseEnd: 912.75 };
      },
    }),
  });
  finish();
  assert.equal(await result, 912.75);
});

test('completed response timing rejects unfinished, failed and malformed samples', async () => {
  const { readCompletedResponseDurationMs } = await import(pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/utilityPerformanceHelpers.js'),
  ).href);
  for (const timing of [
    undefined, {}, { startTime: 1, responseEnd: undefined },
    { startTime: 1, responseEnd: null }, { startTime: 1, responseEnd: -1 },
    { startTime: 1, responseEnd: NaN }, { startTime: 1, responseEnd: Infinity },
    { startTime: 1, responseEnd: '12' }, { startTime: -1, responseEnd: 12 },
    { startTime: NaN, responseEnd: 12 },
  ]) {
    await assert.rejects(readCompletedResponseDurationMs({
      finished: async () => null,
      request: () => ({ failure: () => null, timing: () => timing }),
    }), /timing/i);
  }
  await assert.rejects(readCompletedResponseDurationMs({
    finished: async () => new Error('transport aborted'),
  }), /transport aborted/);
  await assert.rejects(readCompletedResponseDurationMs({
    finished: async () => null,
    request: () => ({ failure: () => ({ errorText: 'net::ERR_ABORTED' }) }),
  }), /net::ERR_ABORTED/);
});

test('broad Problematic Files benchmark retains timing classification before its direct hard assertion', () => {
  const spec = readRepoFile('tests/e2e/utilityProblematicFiles/utilitiesResponsiveness.spec.js');
  const evaluation = spec.indexOf('const problematicReadyOutcome = evaluateTimingBudget(');
  const retainedMetrics = spec.indexOf('utilityProblematicFilesLocalReport.setMetricsPayload({');
  const hardAssertion = spec.indexOf('expectTimingBudgetOutcome(');

  assert.ok(evaluation >= 0);
  assert.ok(retainedMetrics > evaluation);
  assert.ok(hardAssertion > retainedMetrics, 'hard failure must retain the benchmark payload before throwing');
  assert.match(spec, /problematicReadyPerformanceStatus: problematicReadyOutcome\.status/);
  const coldStart = spec.indexOf("Measure the API response of the page's first Problematic Files open");
  const coldEnd = spec.indexOf('await galleryActions.goto();', coldStart);
  const coldBlock = spec.slice(coldStart, coldEnd);
  assert.ok(spec.indexOf('await galleryActions.goto();') < coldStart);
  assert.ok(coldEnd > coldStart, 'A document navigation must discard frontend state before the warm-server open.');
  const captureStart = spec.indexOf('capture = observeProblematicDetails(page)');
  const warmOpen = spec.indexOf("stepLogger.step('Open Settings and wait for Problematic Files to become ready'");
  assert.ok(captureStart > coldEnd, 'Rapid-jump evidence must observe only the document retained after the cold reset.');
  assert.ok(warmOpen > captureStart, 'Install evidence capture before the retained document opens Problematic Files.');
  assert.match(coldBlock, /measureProblematicFilesSettingsOpenWithNetworkEvidence\(/);
  assert.match(coldBlock, /readCompletedResponseDurationMs\(coldResponse\)/);
  assert.match(coldBlock, /await coldResponse\.text\(\)/);
  assert.match(coldBlock, /new TextEncoder\(\)\.encode\(coldResponseBody\)\.byteLength/);
  assert.match(coldBlock, /projection_cache_status[^\n]+toBe\('indexed'\)/);
  // The list is paged (BUGFIX-14): the cold open reads one page, and the dataset contract is checked on the
  // pages the list loads as it scrolls to its end.
  assert.match(coldBlock, /summaryRequestCount, 'One first page only'\)\.toBe\(1\)/);
  assert.doesNotMatch(spec, /completeSummaryResponse/);
  assert.match(spec, /scrollListToEnd\(\)[\s\S]{0,1200}evaluateProblematicFilesDatasetContract\(/);
  assert.match(coldBlock, /coldInitialDetail\.key\)\.toBe\(coldFirstSummaryItem\.key\)/);
  assert.doesNotMatch(spec, /page\.goto\(PROBLEMATIC_FILES_PATHNAME/);
  assert.doesNotMatch(spec, /page\.request\.get/);
});

test('replacement evidence follows the promoted open when an earlier same-track stream was superseded', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { findPromotedReplacementOpen } = await import(helperUrl);
  const pathValue = 'C:/Music/replacement.flac';
  const events = [
    { direction: 'sent', type: 'open', role: 'continuity', path: pathValue, generation: 1, streamId: 2 },
    { direction: 'sent', type: 'close', generation: 1, streamId: 2, reason: 'replacement-target' },
    { direction: 'sent', type: 'open', role: 'continuity', path: pathValue, generation: 1, streamId: 3 },
    { direction: 'sent', type: 'promote', generation: 1, streamId: 3 },
  ];

  assert.deepEqual(findPromotedReplacementOpen(events, pathValue), {
    open: events[2],
    promotionIndex: 3,
  });
});


test('FTC-PLAYER-013 takes a prepared stream only after its refresh-only probe answered, with every other assertion', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { assertActiveReplacementContract } = await import(helperUrl);
  const expect = (actual, message) => ({
    toBe: (wanted) => assert.equal(actual, wanted, message),
    toBeNull: () => assert.equal(actual, null, message),
    toBeTruthy: () => assert.ok(actual, message),
    toBeGreaterThan: (least) => assert.ok(actual > least, message),
    toBeGreaterThanOrEqual: (least) => assert.ok(actual >= least, message),
  });
  const track = 'C:/Music/prepared.flac';
  const stream = { generation: 1, streamId: 2 };
  const open = {
    direction: 'sent', type: 'open', role: 'continuity', path: track, sampleRate: 48_000, ...stream,
  };
  const decoded = {
    direction: 'received', type: 'pcm', frameCount: 48_000, finiteSamples: 96_000, nonZeroSamples: 9, peakSample: 0.5,
    ...stream,
  };
  const probe = { direction: 'sent', type: 'probe', requestId: 9, path: track, authorityOnly: true };
  const answer = { direction: 'received', type: 'probe-result', requestId: 9 };
  const promote = { direction: 'sent', type: 'promote', ...stream };
  const run = ({ prior = [open, decoded], events = [probe, answer, promote], after = {} } = {}) => (
    assertActiveReplacementContract(expect, {
      activeSocketCount: 1,
      socketCount: 1,
      beforeDiagnostics: { underruns: 0, generation: 1 },
      afterDiagnostics: {
        underruns: 0, generation: 1, paused: false, mode: 'playing', lastError: null,
        renderedPcmEvidence: { streamId: 2, nonZeroSamples: 9, peakSample: 0.5 },
        ...after,
      },
      events,
      priorEvents: prior,
      lifecycle: { sameContext: true, sameNode: true, sameSocket: true, contextState: 'running' },
      path: track,
    })
  );

  run();
  run({ prior: [], events: [open, decoded, promote] });
  const refused = {
    'no probe after the click': { events: [promote] },
    'a probe before the click': { prior: [open, decoded, probe, answer], events: [promote] },
    'a probe that reads the rate': { events: [{ ...probe, authorityOnly: false }, answer, promote] },
    'no answer': { events: [probe, promote] },
    'another probe answered': { events: [probe, { ...answer, requestId: 8 }, promote] },
    'promoted before the answer': { events: [probe, promote, answer] },
    'not prepared for that track': { prior: [{ ...open, path: 'C:/Music/other.flac' }, decoded] },
    'a prepared stream already closed': { prior: [open, decoded, { ...promote, type: 'close' }] },
    'under a second decoded': { prior: [open, { ...decoded, frameCount: 47_999 }] },
    'another stream sounding': { after: { renderedPcmEvidence: { streamId: 3, nonZeroSamples: 9, peakSample: 0.5 } } },
    'an underrun': { after: { underruns: 1 } },
    'a new generation': { after: { generation: 2 } },
  };
  for (const [name, change] of Object.entries(refused)) {
    assert.throws(() => run(change), assert.AssertionError, name);
  }
});

test('FTC-PLAYER-028/029 switch evidence rejects silence, a restart, a wrong song and a title that does not stay', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/gaplessPlaybackHelpers.js'),
  ).href;
  const { assertSwitchKeepsSongSounding } = await import(helperUrl);
  const expect = (actual, message) => ({
    toBe: (wanted) => assert.equal(actual, wanted, message),
    toBeNull: () => assert.equal(actual, null, message),
    toBeGreaterThan: (least) => assert.ok(actual > least, message),
    toBeGreaterThanOrEqual: (least) => assert.ok(actual >= least, message),
    toBeLessThan: (most) => assert.ok(actual < most, message),
  });
  const pressed = { path: 'new.mp3', title: 'New Song' };
  const run = ({ waiting = {}, playsOn = true, last = {}, after = {} } = {}) => {
    const samples = Array.from({ length: 60 }, (_, index) => ({
      at: index * 10, currentPath: 'old.mp3', currentStreamId: 1, currentTime: playsOn ? index / 100 : 0,
      generation: 1, mode: 'playing', paused: false, title: 'Artist - Old Song /', ...waiting,
    }));
    samples.push({
      at: 600, currentPath: pressed.path, currentStreamId: 2, currentTime: 0, generation: 1, mode: 'playing',
      paused: false, title: 'Artist - New Song /', ...last,
    });
    assertSwitchKeepsSongSounding(expect, {
      before: { currentStreamId: 1, generation: 1, underruns: 0 },
      after: {
        currentStreamId: 2, generation: 1, underruns: 0, lastError: null, seekSilentFrames: 0,
        seekCapture: { outgoing: { frames: 1, left: [0.2], right: [0.2] } },
        renderedPcmEvidence: { streamId: 2, nonZeroSamples: 4, peakSample: 0.5 },
        ...after,
      },
      pressed,
      samples,
    });
  };

  run();
  const refused = {
    'a pause': { waiting: { paused: true } },
    'a restart': { waiting: { generation: 2 } },
    'a wait for audio': { waiting: { mode: 'buffering' } },
    'a place that stands still': { playsOn: false },
    'another song': { last: { currentPath: 'other.mp3' } },
    'the old title back': { last: { title: 'Artist - Old Song /' } },
    'the pressed title before its song sounds': { waiting: { title: 'Artist - New Song /' } },
    'a title that only contains it': { last: { title: 'Artist - Brand New Song /' } },
    'an underrun': { after: { underruns: 1 } },
    'silence before the switch': { after: { seekCapture: { outgoing: { frames: 1, left: [0], right: [0] } } } },
    'a silent new song': { after: { renderedPcmEvidence: { streamId: 2, nonZeroSamples: 0, peakSample: 0 } } },
  };
  for (const [name, change] of Object.entries(refused)) {
    assert.throws(() => run(change), assert.AssertionError, name);
  }
});

test('new gallery and cold saved-loop playback cases own their exact sample evidence', () => {
  const gallery = readRepoFile('tests/e2e/specs/galleryInteractionRegressions.spec.js');
  const loops = readRepoFile('tests/e2e/specs/loops.functional.spec.js');
  const cases = [
    gallery.split('test(TABLE_CASE', 2)[1].split('test(WARNING_CASE', 1)[0],
    loops.split("test('FTC-UTIL-LOOPS-028", 2)[1].split('test(`${CASE_ID}', 1)[0],
  ];
  for (const source of cases) {
    assert.match(source, /async\s*\(\s*\{[^}]*playbackEvidence/s);
    assert.match(source, /playbackEvidence\.playbackMark\(/);
    assert.match(source, /waitForTrackPlaybackEvidence\(\{[^}]*after:[^}]*path:/s);
    assert.match(source, /nonZeroSamples\)\.toBeGreaterThan\(0\)/);
    assert.match(source, /renderedFrameDelta\)\.toBeGreaterThan\(0\)/);
  }
  assert.match(cases[0], /const row=ui\.rows\.filter\(\{hasText:'Clean Signal'\}\)\.first\(\);[\s\S]*?const trackPath=await ui\.readTrackPath\(row\);/);
  assert.match(cases[1], /path: track\.path/);
});


test('populated search timer includes selected album identity and visible cover readiness', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/searchBrowse.spec.js');
  const start = spec.indexOf('const searchPopulatedReadyMs = await stepLogger.step(');
  const end = spec.indexOf("await stepLogger.step('Clear the first-use search", start);
  assert.ok(start >= 0 && end > start);
  const timedReadiness = spec.slice(start, end);
  const terminal = timedReadiness.indexOf('return coldSearchCoversMs;');
  assert.doesNotMatch(timedReadiness, /waitForAlbumVisibleUnderHeading|scrollTo/);
  for (const requiredWait of [
    'coldSearchAutoSelectionMs = await coldSearchAutoSelectionPromise',
    'coldSearchGalleryReadyMs = await coldSearchGalleryReadyPromise',
    'await expect(expectedCover).toBeInViewport(',
    '.readCoverImageReadinessByArtistAndAlbum(searchQuery, expectedAlbums[0])',
    'await galleryActions.waitForVisibleGalleryCoversLoaded(',
  ]) {
    const wait = timedReadiness.indexOf(requiredWait);
    assert.ok(wait >= 0 && wait < terminal, `${requiredWait} must complete inside the populated timer`);
  }
  const expectedIdentity = spec.indexOf('const expectedAlbums =');
  const materializeArtist = spec.indexOf('await galleryActions.waitForDisplayedArtistSections([searchQuery])');
  const materializeAlbum = spec.indexOf('await galleryActions.waitForFirstAlbumVisibleUnderHeading(searchQuery)');
  assert.ok(materializeArtist >= 0 && materializeArtist < materializeAlbum);
  assert.ok(materializeAlbum < expectedIdentity);
  assert.ok(expectedIdentity < spec.indexOf('const searchReadyMs ='));
  assert.match(spec, /performanceTimingBudget\('search-browse\.searchPopulatedReadyMs'\)/);
  assert.match(spec, /recordTerminalTimingOutcome\(\s*SEARCH_POPULATED_BUDGET\.metricId/);
});
test('cover candidate readiness uses locator auto-wait without polling backoff', () => {
  const source = readRepoFile('tests/e2e/actions/coverLookupActions.js');
  const helper = readExportedFunction(
    source,
    '  async waitForRemoteCandidateCountAtLeast(',
    '  async waitForRemoteCandidateId(',
  );

  assert.match(helper, /remoteCoverCards\.nth\(Number\(minimumCount\) - 1\)/);
  assert.match(helper, /toBeVisible\(/);
  assert.doesNotMatch(helper, /expect\.poll/);
});

test('cover lookup times the first decoded candidate before Spotify save setup', () => {
  const spec = readRepoFile('tests/e2e/syntheticLargeLibrary/coverLookupPerformance.spec.js');

  assert.match(
    spec,
    /readyCandidate = candidates\[0\][\s\S]*?waitForRemoteCandidateDecoded\(readyCandidate\.id\)[\s\S]*?candidateReadyMs = performance\.now\(\) - lookupStartedAt[\s\S]*?readRemoteCandidateEvidence\(readyCandidate\.id\)/,
  );
  assert.match(
    spec,
    /candidateReadyMs = performance\.now\(\) - lookupStartedAt[\s\S]*?selectedCandidate = candidates\.find\([\s\S]*?spotify/,
  );
});

test('generated preview storage timings start at search submission', () => {
  const spec = readRepoFile('tests/e2e/specs/generatedPreviewStorage.functional.spec.js');
  const relocation = spec.slice(
    spec.indexOf("stepLogger.step('Relocate to custom storage"),
    spec.indexOf('await galleryActions.clickAlbumDetailsByAlbumName(ALBUM)'),
  );

  assert.match(
    relocation,
    /recordSubmissionBoundary\(\)\s*\{\s*searchSubmittedAt = performance\.now\(\);\s*\}/,
  );
  assert.match(relocation, /galleryReadyMs = performance\.now\(\) - searchSubmittedAt/);
  assert.match(relocation, /firstDecodedCoverMs = performance\.now\(\) - searchSubmittedAt/);
  assert.doesNotMatch(relocation, /searchStartedAt/);
});

test('generated preview storage fails closed on a dirty prior relocation', () => {
  const spec = readRepoFile('tests/e2e/specs/generatedPreviewStorage.functional.spec.js');
  const helper = spec.slice(
    spec.indexOf('async function openIdleStorageSettings'),
    spec.indexOf('async function selectStorage'),
  );

  assert.match(helper, /const activeStates = \['queued', 'running', 'cancel_requested'\]/);
  assert.match(helper, /const cleanStates = \['idle', 'completed'\]/);
  assert.match(helper, /!cleanStates\.includes\(state\.operation_state\)/);
  assert.match(helper, /state\.requested_mode !== null/);
  assert.match(helper, /state\.failed_count !== 0/);
  assert.match(helper, /Preview storage baseline is not clean: \$\{JSON\.stringify\(state\)\}/);
  assert.doesNotMatch(helper, /authenticatedPagePost|\/retry|retryableStates/);
});

test('loop expiry E2E releases playback ownership before long clock advances', () => {
  const spec = readRepoFile('tests/e2e/specs/loop-edit-expiry.functional.spec.js');
  const savedLoopStart = spec.indexOf('await utilityLoopsActions.playLoopByName(SAVED_LOOP_NAME)');
  const savedLoopEnd = spec.indexOf('await globalPlayerActions.installLoopEditExpiryClock()');
  const renewalStart = spec.indexOf('await globalPlayerActions.pauseLoopEditExpiryClockBeforeRenewal()');
  const renewalEnd = spec.indexOf('await globalPlayerActions.resumeLoopEditExpiryClock()');

  assert.ok(savedLoopStart >= 0 && savedLoopEnd > savedLoopStart);
  assert.ok(renewalStart >= 0 && renewalEnd > renewalStart);
  const savedLoopStep = spec.slice(savedLoopStart, savedLoopEnd);
  const renewalStep = spec.slice(renewalStart, renewalEnd);

  assert.doesNotMatch(savedLoopStep, /globalPlayerActions\.resumeIfPaused\(\)/);
  assert.match(
    renewalStep,
    /dragLoopBoundary\('end', 0\.8\)[\s\S]*?pauseToReleasePlaybackClaim\(\)[\s\S]*?advanceLoopEditExpiryClock\(299000\)[\s\S]*?dragLoopBoundary\('end', 0\.75\)[\s\S]*?advanceLoopEditExpiryClock\(299000\)/,
  );
});

test('click to sound ends at the pressed song\'s first rendered frame, never at a silent or other song\'s', async () => {
  const helperUrl = pathToFileURL(
    path.join(repoRoot, 'tests/e2e/helpers/playbackStartPerformanceHelpers.js'),
  ).href;
  const { clickToSoundTiming } = await import(helperUrl);
  const pressed = 'C:/Music/pressed.flac';
  const heard = {
    path: pressed, pcmFrames: 2, finiteSamples: 4, nonZeroSamples: 4, peakSample: 0.5,
    firstFrameAtMs: 1_900, observedAtMs: 2_430,
  };
  const timing = (evidence, stateCompletedAtMs = 1_950) => clickToSoundTiming({
    path: pressed, startedAtMs: 1_000, stateCompletedAtMs, evidence,
  });

  assert.deepEqual(timing(heard), { completedAtMs: 1_900, elapsedMs: 900, observedAtMs: 2_430 },
    'the first frame decides; the later reading is only reported');
  assert.throws(() => timing({ ...heard, nonZeroSamples: 0, peakSample: 0 }), /silent/);
  assert.throws(() => timing({ ...heard, finiteSamples: 2 }), /not stereo/);
  assert.throws(() => timing({ ...heard, path: 'C:/Music/previous.flac' }), /not the pressed song/);
  assert.throws(() => timing(null), /not the pressed song/);
  assert.throws(() => timing({ ...heard, firstFrameAtMs: 900 }), /no first frame after the click/);
  assert.throws(() => timing({ ...heard, firstFrameAtMs: 0 }), /no first frame after the click/);
  assert.throws(() => timing(heard, 0), /never showed the pressed song playing/);
});
