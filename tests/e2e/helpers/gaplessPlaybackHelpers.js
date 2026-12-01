import { expectTimingBudget, performanceTimingBudget } from './timingBudget.js';

const PCM_SOCKET_PATH = '/playback/pcm';
const PLAYBACK_DIAGNOSTIC_HTTP_PATHS = new Set([
  '/playback/refs',
  '/playback/state',
  '/playback/state/handoff',
]);
export const LONG_WAVEFORM_TIMING_BUDGET = Object.freeze(
  performanceTimingBudget('gapless-playback.playbackBoundaryMs'),
);

function isPlaybackPcmSocket(url) {
  return new URL(url).pathname === PCM_SOCKET_PATH;
}

function parseControlFrame(payload) {
  if (typeof payload !== 'string') return null;
  const value = JSON.parse(payload);
  return value && typeof value === 'object' ? value : null;
}

// The player names a song on its socket by the opaque reference the server gave it (track_id). The
// server's own answers, observed from before the page loads (the fixture starts this observer), pair
// each reference with the song's path, so an observed control that names a reference is also named
// by that path, as every assertion reads it.
const TRACK_REFERENCE_PAIR = /"path":\s*("(?:[^"\\]|\\.)*"),\s*"track_id":\s*"([A-Za-z0-9_-]{22})"/g;

// One store per page, shared by every observer on it: one started later (after the album opened)
// still names the references the fixture's observer saw arrive.
const trackReferenceStores = new WeakMap();

function trackReferencePaths(page) {
  if (trackReferenceStores.has(page)) return trackReferenceStores.get(page);
  const paths = new Map();
  const failures = [];
  const store = {
    learn(response) {
      if (!/json|html/.test(response.headers?.()['content-type'] || '')) return;
      void response.text().then((text) => {
        for (const [, path, reference] of text.matchAll(TRACK_REFERENCE_PAIR)) paths.set(reference, JSON.parse(path));
      }, error => failures.push(`${response.url()}: ${error.message}`));
    },
    pathFor(reference) {
      const path = paths.get(reference);
      if (!path && failures.length) {
        throw new Error(`Track reference ${reference} has no known path; unread sources: ${failures.join('; ')}`);
      }
      return path || '';
    },
    named(control) {
      if (typeof control?.track !== 'string' || 'path' in control) return control;
      const path = this.pathFor(control.track);
      return path ? { ...control, path } : control;
    },
  };
  trackReferenceStores.set(page, store);
  return store;
}

function parsePcmFrame(payload) {
  if (typeof payload === 'string') return null;
  const bytes = payload instanceof Uint8Array ? payload : new Uint8Array(payload);
  if (bytes.byteLength < 24) return null;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (view.getUint8(0) !== 65 || view.getUint8(1) !== 72
      || view.getUint8(2) !== 80 || view.getUint8(3) !== 67) return null;
  const frameCount = view.getUint32(20, false);
  if (view.getUint8(4) === 2) {
    return {
      type: 'encoded',
      role: view.getUint8(5) === 0 ? 'current' : 'continuity',
      generation: view.getUint32(8, false),
      streamId: view.getUint32(12, false),
      sequence: view.getUint32(16, false),
      byteCount: frameCount,
    };
  }
  if (view.getUint8(4) !== 1 || frameCount <= 0
      || bytes.byteLength !== 24 + (frameCount * 8)) return null;
  const sampleCount = frameCount * 2;
  const samples = [];
  let finiteSamples = 0;
  let nonZeroSamples = 0;
  let peakSample = 0;
  for (let index = 0; index < sampleCount; index += 1) {
    const sample = view.getFloat32(24 + (index * 4), true);
    if (Number.isFinite(sample)) finiteSamples += 1;
    if (sample !== 0) nonZeroSamples += 1;
    peakSample = Math.max(peakSample, Math.abs(sample));
    if (samples.length < 32) samples.push(sample);
  }
  return {
    type: 'pcm',
    role: view.getUint8(5) === 0 ? 'current' : 'continuity',
    generation: view.getUint32(8, false),
    streamId: view.getUint32(12, false),
    sequence: view.getUint32(16, false),
    frameCount,
    finiteSamples,
    nonZeroSamples,
    peakSample,
    samples,
  };
}

export async function runWithPlaybackEventWindowAttachment({
  attach,
  events,
  streamId,
}, action) {
  try {
    return await action();
  } finally {
    const expectedStreamId = typeof streamId === 'function' ? streamId() : streamId;
    await attach({
      expectedStreamId: Number(expectedStreamId),
      events: events().map(({ samples, ...event }) => event),
    });
  }
}

export function summarizeTrackPlaybackEvidence({ after, events, path, renderer }) {
  const normalizedPath = String(path || '');
  const eventIndex = Math.max(0, Number(after?.eventIndex || 0));
  const relevantEvents = events.slice(eventIndex);
  const pathOpens = relevantEvents.filter((event) => (
    event.direction === 'sent'
      && event.type === 'open'
      && event.path === normalizedPath
  ));
  const rendererMatches = String(renderer?.path || '') === normalizedPath
    && Number(renderer?.generation || 0) > 0
    && Number(renderer?.currentStreamId || 0) > 0;
  const opened = pathOpens.find((event) => (
    rendererMatches
      && Number(event.generation) === Number(renderer.generation)
      && Number(event.streamId) === Number(renderer.currentStreamId)
  )) || (rendererMatches ? null : pathOpens[0]);
  const baselineMatches = !opened
    && rendererMatches
    && String(after?.path || '') === normalizedPath
    && Number(after?.generation || 0) === Number(renderer.generation)
    && Number(after?.streamId || 0) === Number(renderer.currentStreamId);
  const generation = Number(
    (rendererMatches ? renderer.generation : 0)
      || opened?.generation
      || (baselineMatches ? after.generation : 0),
  );
  const streamId = Number(
    (rendererMatches ? renderer.currentStreamId : 0)
      || opened?.streamId
      || (baselineMatches ? after.streamId : 0),
  );
  if (!generation || !streamId) return null;
  const productionPcm = renderer?.pcmEvidence
    && Number(renderer.pcmEvidence.generation) === generation
    && Number(renderer.pcmEvidence.streamId) === streamId
    ? renderer.pcmEvidence
    : null;
  const baselinePcmFrames = baselineMatches ? Number(after?.pcmFrames || 0) : 0;
  const baselineFiniteSamples = baselineMatches ? Number(after?.finiteSamples || 0) : 0;
  const baselineNonZeroSamples = baselineMatches ? Number(after?.nonZeroSamples || 0) : 0;
  const observedPcmFrames = Math.max(
    0,
    Number(productionPcm?.frames || 0) - baselinePcmFrames,
  );
  const observedFiniteSamples = Math.max(
    0,
    Number(productionPcm?.finiteSamples || 0) - baselineFiniteSamples,
  );
  const observedNonZeroSamples = Math.max(
    0,
    Number(productionPcm?.nonZeroSamples || 0) - baselineNonZeroSamples,
  );
  const evidence = {
    path: normalizedPath,
    generation,
    streamId,
    pcmFrames: observedPcmFrames,
    finiteSamples: observedFiniteSamples,
    nonZeroSamples: observedNonZeroSamples,
    peakSample: observedNonZeroSamples > 0 ? Number(productionPcm?.peakSample || 0) : 0,
    samples: Array.from(productionPcm?.samples || []).slice(0, 32),
    renderedFrameDelta: Number(renderer?.renderedFrame || 0)
      - (baselineMatches ? Number(after?.renderedFrame || 0) : 0),
    firstFrameAtMs: Number(renderer?.firstFrameAtMs || 0),
    observedAtMs: Number(renderer?.observedAtMs || 0),
  };
  if (Number(renderer?.generation || 0) !== generation
      || Number(renderer?.currentStreamId || 0) !== streamId) return null;
  return evidence;
}

async function readPlaybackRendererCheckpoint(page) {
  // parity-check: allow-read-only-measurement-evaluate -- exact current stream and renderer progress
  return page.evaluate(() => {
    if (typeof getStreamingPlaybackSnapshot !== 'function' || typeof state === 'undefined') {
      return {
        generation: 0, streamId: 0, renderedFrame: 0, firstFrameAtMs: 0,
        path: '', pcmEvidence: null,
      };
    }
    const snapshot = getStreamingPlaybackSnapshot();
    const pcmEvidence = snapshot.diagnostics?.renderedPcmEvidence || null;
    return {
      generation: Number(snapshot.generation || 0),
      currentStreamId: Number(
        pcmEvidence?.streamId
          || state.player?.streaming?.roles?.current?.streamId
          || 0,
      ),
      renderedFrame: Number(snapshot.renderedFrame || 0),
      firstFrameAtMs: Number(snapshot.diagnostics?.firstFrameAtMs || 0),
      observedAtMs: performance.now(),
      path: String(state.player?.current?.path || ''),
      pcmEvidence: pcmEvidence
        ? { ...pcmEvidence }
        : null,
    };
  });
}

export function observePlaybackPcmTraffic(page) {
  const trackReferences = trackReferencePaths(page);
  const sockets = [];
  const controls = [];
  const events = [];
  const receivedFrameDiagnostics = [];
  const waiters = new Set();
  const pendingPlaybackSessionRequests = new Set();
  const pendingSettleWaiters = new Set();
  let stopped = false;
  const matches = (control, criteria) => Object.entries(criteria)
    .every(([key, value]) => control[key] === value);
  const notifyWaiters = (control) => {
    for (const waiter of [...waiters]) {
      if (!matches(control, waiter.criteria)) continue;
      waiters.delete(waiter);
      clearTimeout(waiter.timeoutId);
      waiter.resolve({ ...control });
    }
  };
  const notifyPendingSettleChecks = () => {
    for (const waiter of pendingSettleWaiters) waiter.check();
  };
  const diagnosticRequest = (request) => {
    const pathname = new URL(request.url()).pathname;
    if (!PLAYBACK_DIAGNOSTIC_HTTP_PATHS.has(pathname)
        && !pathname.startsWith('/playback/session/')) return null;
    return { method: request.method(), pathname };
  };
  const onRequest = (request) => {
    const record = diagnosticRequest(request);
    if (record) {
      events.push({
        direction: 'sent',
        type: 'http-request',
        ...record,
        requestedAtEpochMs: Date.now(),
      });
    }
    if (record?.pathname.startsWith('/playback/session/')) {
      pendingPlaybackSessionRequests.add(request);
    }
  };
  const onResponse = (response) => {
    trackReferences.learn(response);
    const record = diagnosticRequest(response.request());
    if (!record) return;
    events.push({
      direction: 'received',
      type: 'http-response',
      ...record,
      status: response.status(),
      receivedAtEpochMs: Date.now(),
    });
  };
  const onRequestSettled = (request) => {
    if (!pendingPlaybackSessionRequests.delete(request)) return;
    notifyPendingSettleChecks();
  };
  const onRequestFailed = (request) => {
    onRequestSettled(request);
    const record = diagnosticRequest(request);
    if (!record) return;
    const failureText = String(request.failure()?.errorText || '');
    const failure = failureText.match(/\bnet::[A-Z0-9_]+\b/)?.[0] || 'request_failed';
    events.push({
      direction: 'received',
      type: 'http-failure',
      ...record,
      failure,
      receivedAtEpochMs: Date.now(),
    });
  };
  const onSocket = (socket) => {
    if (!isPlaybackPcmSocket(socket.url())) return;
    const record = { url: socket.url(), openedAtEpochMs: Date.now(), closedAtEpochMs: null };
    sockets.push(record);
    socket.on('framesent', ({ payload }) => {
      const control = trackReferences.named(parseControlFrame(payload));
      if (control) {
        const record = { ...control, sentAtEpochMs: Date.now() };
        controls.push(record);
        events.push({ direction: 'sent', ...record });
        notifyWaiters(record);
      }
    });
    socket.on('framereceived', ({ payload }) => {
      const control = parseControlFrame(payload);
      if (control) {
        events.push({ direction: 'received', ...control, receivedAtEpochMs: Date.now() });
        return;
      }
      const pcm = parsePcmFrame(payload);
      if (pcm) {
        events.push({ direction: 'received', ...pcm, receivedAtEpochMs: Date.now() });
      } else if (typeof payload !== 'string') {
        const bytes = payload instanceof Uint8Array ? payload : new Uint8Array(payload);
        receivedFrameDiagnostics.push({
          byteLength: bytes.byteLength,
          header: Array.from(bytes.subarray(0, Math.min(24, bytes.byteLength))),
        });
      }
    });
    socket.on('close', () => { record.closedAtEpochMs = Date.now(); });
  };
  page.on('websocket', onSocket);
  page.on('request', onRequest);
  page.on('response', onResponse);
  page.on('requestfinished', onRequestSettled);
  page.on('requestfailed', onRequestFailed);
  return {
    mark() {
      return controls.length;
    },
    eventMark() {
      return events.length;
    },
    async playbackMark() {
      const renderer = await readPlaybackRendererCheckpoint(page);
      return {
        eventIndex: events.length,
        ...renderer,
        pcmFrames: Number(renderer.pcmEvidence?.frames || 0),
        finiteSamples: Number(renderer.pcmEvidence?.finiteSamples || 0),
        nonZeroSamples: Number(renderer.pcmEvidence?.nonZeroSamples || 0),
        peakSample: Number(renderer.pcmEvidence?.peakSample || 0),
        samples: Array.from(renderer.pcmEvidence?.samples || []).slice(0, 32),
      };
    },
    snapshotSince(mark) {
      return controls.slice(mark).map((control) => ({ ...control }));
    },
    eventsSince(mark) {
      return events.slice(mark).map((event) => ({ ...event }));
    },
    socketCount() {
      return sockets.length;
    },
    activeSocketCount() {
      return sockets.filter((socket) => socket.closedAtEpochMs === null).length;
    },
    waitForControl(criteria, options = {}) {
      const existing = controls.find((control) => matches(control, criteria));
      if (existing) return Promise.resolve({ ...existing });
      return new Promise((resolve, reject) => {
        const waiter = { criteria: { ...criteria }, resolve, timeoutId: null };
        waiter.timeoutId = setTimeout(() => {
          waiters.delete(waiter);
          reject(new Error(`Playback PCM control was not observed: ${JSON.stringify(criteria)}`));
        }, options.timeout || 60000);
        waiters.add(waiter);
      });
    },
    async waitForTrackPlaybackEvidence({ after, path }, options = {}) {
      const minimumFrames = Math.max(1, Number(options.minimumFrames || 1));
      const timeout = Math.max(1, Number(options.timeout || 60000));
      const deadline = Date.now() + timeout;
      let lastTargetCandidate = null;
      let lastTargetRenderer = null;
      let sawTargetRenderer = false;
      while (Date.now() <= deadline) {
        const renderer = await readPlaybackRendererCheckpoint(page);
        const evidence = summarizeTrackPlaybackEvidence({ after, events, path, renderer });
        if (String(renderer.path || '') === String(path || '')) {
          sawTargetRenderer = true;
          lastTargetRenderer = renderer;
          lastTargetCandidate = evidence;
        } else if (sawTargetRenderer) {
          break;
        }
        if (evidence
            && evidence.pcmFrames >= minimumFrames
            && evidence.finiteSamples >= evidence.pcmFrames * 2
            && evidence.nonZeroSamples > 0
            && evidence.peakSample > 0
            && evidence.renderedFrameDelta > 0
            && evidence.firstFrameAtMs > 0) return evidence;
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
      const renderer = await readPlaybackRendererCheckpoint(page);
      const compactEvents = events.slice(-12).map(({ samples, ...event }) => event);
      throw new Error(
        `Exact playback evidence was not observed for ${JSON.stringify(path)}: `
        + JSON.stringify({
          events: compactEvents,
          malformedBinaryFrames: receivedFrameDiagnostics.slice(-3),
          lastTargetCandidate,
          lastTargetRenderer,
          renderer,
          socketCount: sockets.length,
        }),
      );
    },
    async waitForBackgroundSettled(options = {}) {
      if (stopped) return;
      const timeout = Number(options.timeout || 5000);
      const deadline = Date.now() + timeout;
      await page.waitForFunction(() => (
        typeof state === 'undefined'
        || Number(state.player?.decodedTrackPromises?.size || 0) === 0
      ), undefined, { timeout });
      if (stopped || pendingPlaybackSessionRequests.size === 0) return;
      await new Promise((resolve, reject) => {
        const waiter = { timeoutId: null, check: null, cancel: null };
        const settle = (error = null) => {
          if (!pendingSettleWaiters.delete(waiter)) return;
          if (waiter.timeoutId) clearTimeout(waiter.timeoutId);
          if (error) reject(error);
          else resolve();
        };
        waiter.check = () => {
          if (pendingPlaybackSessionRequests.size !== 0) return;
          settle();
        };
        waiter.cancel = () => settle();
        pendingSettleWaiters.add(waiter);
        waiter.timeoutId = setTimeout(() => {
          settle(new Error(
            `Playback background work did not settle within ${timeout} ms `
            + `(${pendingPlaybackSessionRequests.size} session requests pending).`,
          ));
        }, Math.max(0, deadline - Date.now()));
        waiter.check();
      });
    },
    stop() {
      stopped = true;
      page.off('websocket', onSocket);
      page.off('request', onRequest);
      page.off('response', onResponse);
      page.off('requestfinished', onRequestSettled);
      page.off('requestfailed', onRequestFailed);
      for (const waiter of pendingSettleWaiters) waiter.cancel();
      pendingSettleWaiters.clear();
      pendingPlaybackSessionRequests.clear();
      for (const waiter of waiters) {
        clearTimeout(waiter.timeoutId);
        waiter.resolve(null);
      }
      waiters.clear();
    },
  };
}

export function observeWaveformTraffic(page) {
  const trackReferences = trackReferencePaths(page);
  const requests = [];
  const waiters = new Set();
  const matches = (record, criteria) => (
    (!criteria.path || record.path === criteria.path)
    && (criteria.cachedOnly === undefined || record.cachedOnly === criteria.cachedOnly)
    && (criteria.priority === undefined || record.priority === criteria.priority)
    && (criteria.status === undefined || record.response?.status === criteria.status)
  );
  const notifyWaiters = (record) => {
    for (const waiter of [...waiters]) {
      const recordIndex = requests.indexOf(record);
      if (!record.response || recordIndex < waiter.afterMark
          || !matches(record, waiter.criteria)) continue;
      waiters.delete(waiter);
      clearTimeout(waiter.timeoutId);
      waiter.resolve({ ...record, response: { ...record.response } });
    }
  };
  const onRequest = (request) => {
    const url = new URL(request.url());
    if (request.method() !== 'GET' || url.pathname !== '/playback/waveform') return;
    requests.push({
      cachedOnly: url.searchParams.get('cachedOnly') === '1',
      priority: url.searchParams.get('priority') || '',
      path: String(url.searchParams.get('path') || trackReferences.pathFor(url.searchParams.get('track'))),
      requestedAtEpochMs: Date.now(),
      request,
      response: null,
    });
  };
  const onResponse = async (response) => {
    trackReferences.learn(response);
    const request = response.request();
    const record = requests.find((candidate) => candidate.request === request);
    if (!record) return;
    const receivedAtEpochMs = Date.now();
    let payload = null;
    try {
      // A playing song's build streams NDJSON lines; its last line is the complete waveform.
      const lines = (await response.text()).split('\n').filter((line) => line.trim());
      payload = lines.length ? JSON.parse(lines.at(-1)) : null;
    } catch {
      payload = null;
    }
    record.response = {
      payload,
      receivedAtEpochMs,
      status: response.status(),
    };
    notifyWaiters(record);
  };
  page.on('request', onRequest);
  page.on('response', onResponse);
  return {
    mark() {
      return requests.length;
    },
    snapshotSince(mark) {
      return requests.slice(mark).map(({ request, ...record }) => ({
        ...record,
        response: record.response ? { ...record.response } : null,
      }));
    },
    waitForResponse(criteria, options = {}) {
      const afterMark = Math.max(0, Number(options.afterMark || 0));
      const existing = requests.slice(afterMark)
        .find((record) => record.response && matches(record, criteria));
      if (existing) {
        const { request, ...record } = existing;
        return Promise.resolve({ ...record, response: { ...record.response } });
      }
      return new Promise((resolve, reject) => {
        const waiter = { afterMark, criteria: { ...criteria }, resolve, timeoutId: null };
        waiter.timeoutId = setTimeout(() => {
          waiters.delete(waiter);
          const seen = requests.slice(afterMark).map((record) => ({
            cachedOnly: record.cachedOnly,
            priority: record.priority,
            status: record.response?.status ?? 'no response',
          }));
          reject(new Error(
            `Waveform response was not observed: ${JSON.stringify(criteria)}; `
              + `requests since mark: ${JSON.stringify(seen)}`,
          ));
        }, options.timeout || 60000);
        waiters.add(waiter);
      });
    },
    stop() {
      page.off('request', onRequest);
      page.off('response', onResponse);
      for (const waiter of waiters) {
        clearTimeout(waiter.timeoutId);
        waiter.resolve(null);
      }
      waiters.clear();
    },
  };
}

export async function createPlaybackLifecycleObserver(page) {
  // parity-check: allow-read-only-measurement-evaluate -- retain production playback resources across a visible replacement click
  const handle = await page.evaluateHandle(() => {
    const engine = state.player?.streaming;
    const context = engine?.context;
    if (!context || !engine?.node || !engine?.socket) {
      throw new Error('Production streaming playback resources are unavailable.');
    }
    return {
      context,
      node: engine.node,
      socket: engine.socket,
    };
  });
  return {
    async checkpoint() {
      // parity-check: allow-read-only-measurement-evaluate -- compare retained resources without replacing or wrapping them
      return page.evaluate((observer) => {
        const engine = state.player?.streaming;
        return {
          contextState: String(engine?.context?.state || ''),
          sameContext: engine?.context === observer.context,
          sameNode: engine?.node === observer.node,
          sameSocket: engine?.socket === observer.socket,
        };
      }, handle);
    },
    async stop() {
      await handle.dispose();
    },
  };
}

export async function createStreamingReplacementDiagnosticsObserver(page) {
  // parity-check: allow-read-only-measurement-evaluate -- retain a bounded timeline for CI-only replacement diagnosis
  const handle = await page.evaluateHandle(() => {
    const startedAt = performance.now();
    const samples = [];
    let lastSignature = '';
    const sample = (source) => {
      const snapshot = typeof getStreamingPlaybackSnapshot === 'function'
        ? getStreamingPlaybackSnapshot()
        : null;
      const player = typeof state === 'undefined' ? null : state.player;
      const engine = player?.streaming;
      const ownership = player?.ownership;
      const diagnostics = snapshot?.diagnostics || {};
      const value = {
        activeRoles: [...(diagnostics.activeRoles || [])],
        bufferedFrames: { ...(diagnostics.bufferedFrames || {}) },
        continuityStreamId: Number(engine?.roles?.continuity?.streamId || 0),
        currentStreamId: Number(engine?.roles?.current?.streamId || 0),
        currentTime: Number(snapshot?.currentTime || 0),
        elapsedMs: Math.round((performance.now() - startedAt) * 10) / 10,
        engineLifecycle: {
          audioContextState: String(engine?.context?.state || ''),
          lifecycleEpoch: Number(engine?.lifecycleEpoch || 0),
          pendingStop: Boolean(engine?.stopPromise),
          pendingTransportRecovery: Boolean(engine?.pendingTransportRecovery),
          playerCurrentPresent: Boolean(player?.current),
          socketReadyState: Number(engine?.socket?.readyState ?? -1),
          startRequestId: Number(engine?.startRequestId || 0),
        },
        inFlightFrames: { ...(diagnostics.inFlightFrames || {}) },
        mode: String(snapshot?.mode || ''),
        ownership: {
          activeClaim: Boolean(ownership?.activeClaim),
          blockedReason: String(ownership?.blockedReason || ''),
          lockStatus: String(ownership?.lockStatus || ''),
          requestVersion: Number(ownership?.requestVersion || 0),
        },
        pendingPromotionStreamId: Number(engine?.pendingPromotion?.streamId || 0),
        pendingSeek: engine?.pendingSeek ? {
          currentStreamId: Number(engine.pendingSeek.currentStreamId || 0),
          kind: String(engine.pendingSeek.kind || ''),
          prepareSent: Boolean(engine.pendingSeek.prepareSent),
          streamId: Number(engine.pendingSeek.streamId || 0),
        } : null,
        source,
        underruns: Number(diagnostics.underruns || 0),
      };
      const signature = JSON.stringify({
        activeRoles: value.activeRoles,
        bufferedFrames: value.bufferedFrames,
        continuityStreamId: value.continuityStreamId,
        currentStreamId: value.currentStreamId,
        engineLifecycle: value.engineLifecycle,
        inFlightFrames: value.inFlightFrames,
        mode: value.mode,
        ownership: value.ownership,
        pendingPromotionStreamId: value.pendingPromotionStreamId,
        pendingSeek: value.pendingSeek,
        underruns: value.underruns,
      });
      if (signature !== lastSignature) {
        lastSignature = signature;
        samples.push(value);
        if (samples.length > 500) samples.shift();
      }
    };
    sample('initial');
    const intervalId = setInterval(() => sample('interval'), 10);
    return {
      finish() {
        clearInterval(intervalId);
        sample('final');
        return [...samples];
      },
    };
  });
  let finished = false;
  return {
    async finish() {
      if (finished) return [];
      finished = true;
      // parity-check: allow-read-only-measurement-evaluate -- stop and read the bounded CI playback observer without changing application state
      const samples = await handle.evaluate((observer) => observer.finish());
      await handle.dispose();
      return samples;
    },
  };
}

// What the listener sees and hears through a switch, read every 10 ms: the visible title and the stream that sounds.
export async function observeSwitchPresentation(page, titleSelector) {
  // parity-check: allow-read-only-measurement-evaluate -- repeated reading of a switch, changing nothing
  const handle = await page.evaluateHandle((selector) => {
    const samples = [];
    const sample = () => {
      const snapshot = getStreamingPlaybackSnapshot();
      const engine = state.player?.streaming;
      const currentPath = String(engine?.roles?.current?.track?.path || '');
      // A switch waits from the press: first for its song's rate (the pending start names the song),
      // then for its audio (the pending seek's continuity role).
      const pressedPath = String(engine?.pendingStart?.track?.path || '');
      samples.push({
        at: performance.now(),
        currentPath,
        currentStreamId: Number(engine?.roles?.current?.streamId || 0),
        currentTime: Number(snapshot.currentTime || 0),
        generation: Number(snapshot.generation || 0),
        mode: String(snapshot.mode || ''),
        paused: Boolean(snapshot.paused),
        switchingTo: engine?.pendingSeek ? String(engine.roles?.continuity?.track?.path || '')
          : (pressedPath !== currentPath ? pressedPath : ''),
        title: String(document.querySelector(selector)?.textContent || '').trim(),
      });
      if (samples.length > 12_000) samples.shift();
    };
    sample();
    const intervalId = setInterval(sample, 10);
    return {
      finish() {
        clearInterval(intervalId);
        sample();
        return samples;
      },
    };
  }, titleSelector);
  let finished = false;
  return {
    async finish() {
      if (finished) return [];
      finished = true;
      // parity-check: allow-read-only-measurement-evaluate -- stop and read the switch observer without changing application state
      const samples = await handle.evaluate((observer) => observer.finish());
      await handle.dispose();
      return samples;
    },
  };
}

// The outgoing song sounds up to the cut, where exactly one stream, the pressed song's, takes over:
// no stop, restart, underrun or silent frame between them, and never both.
export function assertSwitchKeepsSongSounding(expect, { before, after, pressed, samples }) {
  const cut = samples.findIndex((sample) => sample.currentStreamId !== before.currentStreamId);
  expect(cut, 'the previous song must still sound after the press').toBeGreaterThan(0);
  for (const sample of samples.slice(0, cut)) {
    expect(sample.paused, 'a press never pauses the playing song').toBe(false);
    expect(sample.mode, 'the playing song never stops or restarts to make way').toBe('playing');
    expect(sample.generation).toBe(before.generation);
  }
  // Half a second of waiting is long enough for the sounding song's place to have moved.
  if (cut >= 50) {
    expect(samples[cut - 1].currentTime, 'the previous song plays on while the switch waits')
      .toBeGreaterThan(samples[0].currentTime);
  }
  for (const sample of samples.slice(cut)) {
    expect(sample.currentPath, 'only the last pressed song follows').toBe(pressed.path);
  }
  expect(after.currentStreamId).toBe(samples.at(-1).currentStreamId);
  expect(after.generation).toBe(before.generation);
  expect(after.underruns).toBe(before.underruns);
  expect(after.lastError).toBeNull();
  expect(after.seekSilentFrames, 'no silent frame at the cut').toBe(0);
  for (const channel of ['left', 'right']) {
    const heard = Array.from(after.seekCapture?.outgoing?.[channel] || [])
      .slice(0, Number(after.seekCapture?.outgoing?.frames || 0));
    expect(
      heard.some((sample) => Math.abs(Number(sample)) > 0),
      'the previous song must be audible as the switch is reserved',
    ).toBe(true);
  }
  expect(after.renderedPcmEvidence?.streamId).toBe(after.currentStreamId);
  expect(after.renderedPcmEvidence?.nonZeroSamples).toBeGreaterThan(0);
  expect(after.renderedPcmEvidence?.peakSample).toBeGreaterThan(0);
  assertTitleFollowsSound(expect, { before, pressed, samples });
}

// The player keeps the playing song's title until the pressed song sounds, then shows the pressed
// one within 250 ms and keeps it.
export function assertTitleFollowsSound(expect, { before, pressed, samples }) {
  const cut = samples.findIndex((sample) => sample.currentStreamId !== before.currentStreamId);
  expect(cut, 'the pressed song must sound').toBeGreaterThan(0);
  // The desktop player reads "Artist - Title /", a phone's "Title".
  const showsPressed = ({ title }) => title === pressed.title
    || title.replace(/ \/$/, '').endsWith(` - ${pressed.title}`);
  const titled = samples.findIndex(showsPressed);
  expect(titled, 'the pressed title must be shown').toBeGreaterThanOrEqual(0);
  expect(titled, 'the pressed title shows only once its song sounds').toBeGreaterThanOrEqual(cut);
  expect(samples[titled].at - samples[cut].at, 'the pressed title shows as its song sounds').toBeLessThan(250);
  for (const sample of samples.slice(titled)) {
    expect(showsPressed(sample), `the pressed title stays, not ${JSON.stringify(sample.title)}`).toBe(true);
  }
}

export function findPromotedReplacementOpen(events, path) {
  for (const [openIndex, event] of events.entries()) {
    if (event.direction !== 'sent'
        || event.type !== 'open'
        || event.role !== 'continuity'
        || event.path !== path) continue;
    const relativePromotionIndex = events.slice(openIndex + 1).findIndex((candidate) => (
      candidate.direction === 'sent'
        && candidate.type === 'promote'
        && candidate.generation === event.generation
        && candidate.streamId === event.streamId
    ));
    if (relativePromotionIndex >= 0) {
      return {
        open: event,
        promotionIndex: openIndex + relativePromotionIndex + 1,
      };
    }
  }
  return null;
}

// The stream already prepared for the track at the click, promoted only once a refresh-only probe sent
// after the click was answered.
export function findPromotedPreparedReplacement(priorEvents, events, path) {
  const open = priorEvents.findLast((event) => (
    event.direction === 'sent'
      && event.type === 'open'
      && event.role === 'continuity'
      && event.path === path
  ));
  if (!open) return null;
  const ofStream = (event) => event.generation === open.generation && event.streamId === open.streamId;
  // Closed or already promoted, it was not prepared for that track at the click.
  if (priorEvents.some((event) => (
    event.direction === 'sent' && ['close', 'promote'].includes(event.type) && ofStream(event)
  ))) return null;
  const probeIndex = events.findIndex((event) => (
    event.direction === 'sent'
      && event.type === 'probe'
      && event.authorityOnly === true
      && event.path === path
  ));
  if (probeIndex < 0) return null;
  const answerIndex = events.findIndex((event, index) => (
    index > probeIndex
      && event.direction === 'received'
      && event.type === 'probe-result'
      && event.requestId === events[probeIndex].requestId
  ));
  if (answerIndex < 0) return null;
  const promotionIndex = events.findIndex((event) => (
    event.direction === 'sent' && event.type === 'promote' && ofStream(event)
  ));
  return promotionIndex > answerIndex ? { open, promotionIndex } : null;
}

// Owner-approved FTC-PLAYER-013 contract: "The replacement is either opened as continuity after the
// click, or is the stream already prepared for that track. In the second case a refresh-only probe is
// sent after the click and answered before that stream is promoted. Either way, every existing
// assertion stays: one second decoded before promotion, non-silent rendered samples of that stream,
// no underrun, same generation, socket, context and node."
export function assertActiveReplacementContract(expect, {
  activeSocketCount,
  afterDiagnostics,
  beforeDiagnostics,
  events,
  priorEvents = [],
  lifecycle,
  path,
  socketCount,
}) {
  const promotedReplacement = findPromotedReplacementOpen(events, path)
    || findPromotedPreparedReplacement(priorEvents, events, path);
  expect(
    promotedReplacement,
    'the selected track must be promoted from a continuity open after the click, or from its prepared stream once a refresh-only probe answered',
  ).toBeTruthy();
  const replacementOpen = promotedReplacement.open;
  // A prepared stream's audio arrived before the click.
  const beforePromotion = [...priorEvents, ...events.slice(0, promotedReplacement.promotionIndex)];
  const receivedBeforePromotion = beforePromotion
    .filter((event) => (
      event.direction === 'received'
        && event.type === 'pcm'
        && event.generation === replacementOpen.generation
        && event.streamId === replacementOpen.streamId
    ))
    .reduce((total, event) => total + Number(event.frameCount || 0), 0);
  const pcmBeforePromotion = beforePromotion.filter((event) => (
    event.direction === 'received'
      && event.type === 'pcm'
      && event.generation === replacementOpen.generation
      && event.streamId === replacementOpen.streamId
  ));
  const finiteSamplesBeforePromotion = pcmBeforePromotion
    .reduce((total, event) => total + Number(event.finiteSamples || 0), 0);
  const nonZeroSamplesBeforePromotion = pcmBeforePromotion
    .reduce((total, event) => total + Number(event.nonZeroSamples || 0), 0);
  const peakSampleBeforePromotion = Math.max(
    0,
    ...pcmBeforePromotion.map((event) => Number(event.peakSample || 0)),
  );
  const encodedBeforePromotion = beforePromotion.filter((event) => (
    event.direction === 'received'
      && event.type === 'encoded'
      && event.generation === replacementOpen.generation
      && event.streamId === replacementOpen.streamId
  ));
  if (encodedBeforePromotion.length) {
    // Encoded streams have no PCM on the wire; the engine counts what it decoded.
    expect(
      afterDiagnostics.cutoverPreparedFrames,
      'the selected replacement must decode one second of actual PCM before promotion',
    ).toBeGreaterThanOrEqual(replacementOpen.sampleRate);
  } else {
    expect(
      receivedBeforePromotion,
      'the selected replacement must receive one second of actual PCM before promotion',
    ).toBeGreaterThanOrEqual(replacementOpen.sampleRate);
    expect(finiteSamplesBeforePromotion).toBeGreaterThanOrEqual(receivedBeforePromotion * 2);
    expect(nonZeroSamplesBeforePromotion).toBeGreaterThan(0);
    expect(peakSampleBeforePromotion).toBeGreaterThan(0);
  }
  expect(afterDiagnostics.renderedPcmEvidence?.streamId).toBe(replacementOpen.streamId);
  expect(afterDiagnostics.renderedPcmEvidence?.nonZeroSamples).toBeGreaterThan(0);
  expect(afterDiagnostics.renderedPcmEvidence?.peakSample).toBeGreaterThan(0);
  expect(afterDiagnostics.underruns).toBe(beforeDiagnostics.underruns);
  expect(afterDiagnostics.generation).toBe(beforeDiagnostics.generation);
  expect(afterDiagnostics.paused).toBe(false);
  expect(afterDiagnostics.mode).toBe('playing');
  expect(afterDiagnostics.lastError).toBeNull();
  expect(socketCount).toBe(1);
  expect(activeSocketCount).toBe(1);
  expect(lifecycle.sameContext).toBe(true);
  expect(lifecycle.sameNode).toBe(true);
  expect(lifecycle.sameSocket).toBe(true);
  expect(lifecycle.contextState).toBe('running');
}

export async function waitForActivePlaybackWindow(page, startingTime, options = {}) {
  const seconds = Number(options.seconds || 1);
  await page.waitForFunction(({ start, requiredSeconds }) => {
    if (typeof getStreamingPlaybackSnapshot !== 'function') return false;
    const snapshot = getStreamingPlaybackSnapshot();
    return snapshot.paused === false
      && Number(snapshot.currentTime || 0) >= start + requiredSeconds;
  }, {
    requiredSeconds: seconds,
    start: Number(startingTime || 0),
  }, { timeout: options.timeout || 60000 });
  return readGaplessPlaybackDiagnostics(page);
}

export const MAX_SUSTAINED_PLAYBACK_WALL_OVERHEAD_MS = 1_000;

export function evaluateSustainedPlaybackTiming({
  elapsedMs,
  currentTimeDelta,
  requiredSeconds,
}) {
  const audibleDurationPassed = currentTimeDelta >= requiredSeconds;
  const wallClockOverheadMs = elapsedMs - (currentTimeDelta * 1_000);
  const wallClockPassed = wallClockOverheadMs <= MAX_SUSTAINED_PLAYBACK_WALL_OVERHEAD_MS;
  return {
    audibleDurationPassed,
    wallClockOverheadMs,
    wallClockPassed,
    passed: audibleDurationPassed && wallClockPassed,
  };
}

export async function measureSustainedPlaybackWindow(page, playbackEvidence, options = {}) {
  const seconds = Math.max(1, Number(options.seconds || 1));
  const timeout = options.timeout || 60000;
  await page.waitForFunction(() => {
    if (typeof getStreamingPlaybackSnapshot !== 'function' || typeof state === 'undefined') {
      return false;
    }
    const snapshot = getStreamingPlaybackSnapshot();
    const current = state.player?.streaming?.roles?.current || null;
    return snapshot.paused === false
      && snapshot.mode === 'playing'
      && !snapshot.diagnostics?.buffering
      && Number(current?.generation || 0) > 0
      && Number(current?.streamId || 0) > 0;
  }, undefined, { timeout });
  const before = await readGaplessPlaybackDiagnostics(page);
  const startedAtMs = Date.now();
  const eventMark = playbackEvidence.eventMark();
  const socketCount = playbackEvidence.socketCount();
  const after = await waitForActivePlaybackWindow(page, before.currentTime, {
    seconds,
    timeout,
  });
  const elapsedMs = Date.now() - startedAtMs;
  return {
    after,
    before,
    activeSocketCount: playbackEvidence.activeSocketCount(),
    currentStreamCloseCount: playbackEvidence.eventsSince(eventMark).filter((event) => (
      event.direction === 'sent'
        && event.type === 'close'
        && event.generation === before.generation
        && event.streamId === before.currentStreamId
    )).length,
    elapsedMs,
    socketCount,
    socketCountAfter: playbackEvidence.socketCount(),
    requiredSeconds: seconds,
  };
}

export function assertSustainedPlaybackContract(expect, measurement) {
  const {
    after,
    before,
    activeSocketCount,
    currentStreamCloseCount,
    elapsedMs,
    requiredSeconds,
    socketCount,
    socketCountAfter,
  } = measurement;
  const minimumRenderedFrames = Math.floor(requiredSeconds * before.sampleRate);
  const timing = evaluateSustainedPlaybackTiming({
    elapsedMs,
    currentTimeDelta: after.currentTime - before.currentTime,
    requiredSeconds,
  });

  expect(before.paused).toBe(false);
  expect(before.mode).toBe('playing');
  expect(before.generation).toBeGreaterThan(0);
  expect(before.currentStreamId).toBeGreaterThan(0);
  expect(after.paused).toBe(false);
  expect(after.mode).toBe('playing');
  expect(after.buffering).toBe(false);
  expect(after.generation).toBe(before.generation);
  expect(after.currentStreamId).toBe(before.currentStreamId);
  // Time adds up from frame counts, so compare at frame precision rather than float noise.
  expect(Math.round((after.currentTime - before.currentTime) * after.sampleRate))
    .toBeGreaterThanOrEqual(Math.round(requiredSeconds * after.sampleRate));
  expect(
    timing.wallClockPassed,
    `Playback accumulated ${Math.round(timing.wallClockOverheadMs)} ms of wall-clock stall.`,
  ).toBe(true);
  expect(after.renderedFrame - before.renderedFrame).toBeGreaterThanOrEqual(minimumRenderedFrames);
  expect(after.underruns).toBe(before.underruns);
  expect(after.lastError).toBeNull();
  expect(after.renderedPcmEvidence?.streamId).toBe(after.currentStreamId);
  expect(after.renderedPcmEvidence?.nonZeroSamples).toBeGreaterThan(0);
  expect(currentStreamCloseCount).toBe(0);
  expect(socketCountAfter).toBe(socketCount);
  expect(activeSocketCount).toBe(1);
}

export function assertPersistentWaveformCacheContract(expect, {
  rendered,
  requests,
  response,
}) {
  // The playing song asks once, and a persisted waveform answers that request from the cache.
  expect(requests).toHaveLength(1);
  expect(requests[0].priority).toBe('current');
  expect(requests[0].response?.status).toBe(200);
  expect(response.response.status).toBe(200);
  expect(response.response.payload?.sampleCount).toBe(720);
  expect(response.response.payload?.left).toHaveLength(720);
  expect(response.response.payload?.right).toHaveLength(720);
  expect(rendered.leftPeaks).toEqual(response.response.payload.left);
  expect(rendered.rightPeaks).toEqual(response.response.payload.right);
  expect(rendered.renderedAtEpochMs).toBeGreaterThanOrEqual(
    response.response.receivedAtEpochMs,
  );
}

/**
 * Forgets the songs this browser kept (`player-track-cache.js`), so the server-stream protocol a
 * test asserts is not replaced by a replay from a track an earlier test in the same profile kept.
 */
export async function forgetKeptStreamingTracks(page) {
  // The browser clears the origin's Cache Storage, as a user clearing site data does.
  const client = await page.context().newCDPSession(page);
  try {
    await client.send('Storage.clearDataForOrigin', {
      origin: new URL(page.url()).origin,
      storageTypes: 'cache_storage',
    });
  } finally {
    await client.detach();
  }
}

export async function readGaplessPlaybackDiagnostics(page) {
  // parity-check: allow-read-only-measurement-evaluate -- production bounded streaming diagnostics and worklet boundary capture
  return page.evaluate(() => {
    if (typeof getStreamingPlaybackSnapshot !== 'function' || typeof state === 'undefined') {
      throw new Error('Production streaming playback diagnostics are unavailable.');
    }
    const snapshot = getStreamingPlaybackSnapshot();
    const streaming = state.player?.streaming || {};
    const diagnostics = snapshot.diagnostics || {};
    const ownership = state.player?.ownership || {};
    const sampleRate = Number(snapshot.sampleRate);
    const roleDiagnostics = role => role ? {
      streamId: Number(role.streamId || 0),
      generation: Number(role.generation || 0),
      firstFrameNotified: Boolean(role.firstFrameNotified),
      metadataAccepted: Boolean(role.metadataAccepted),
      eosReceived: Boolean(role.eosReceived),
      initialCreditDeferred: Boolean(role.initialCreditDeferred),
      provisionalTotalFrames: Number(role.provisionalTotalFrames || 0),
      timelineStartFrame: Number(role.timelineStartFrame || 0),
      targetBufferFrames: Number(role.targetBufferFrames || 0),
    } : null;
    return {
      mode: String(snapshot.mode || ''),
      generation: Number(snapshot.generation || 0),
      currentTime: Number(snapshot.currentTime || 0),
      renderedFrame: Number(snapshot.renderedFrame || 0),
      paused: Boolean(snapshot.paused),
      src: String(snapshot.src || ''),
      sampleRate,
      activeRoles: [...(diagnostics.activeRoles || [])],
      bufferedFrames: { ...(diagnostics.bufferedFrames || {}) },
      inFlightFrames: { ...(diagnostics.inFlightFrames || {}) },
      currentCapacityFrames: Number(streaming.limits?.currentSeconds || 0) * sampleRate,
      continuityCapacityFrames: Number(streaming.limits?.continuitySeconds || 0) * sampleRate,
      underruns: Number(diagnostics.underruns || 0),
      cutoverPreparedFrames: Number(diagnostics.cutoverPreparedFrames || 0),
      buffering: Boolean(diagnostics.buffering),
      lastError: diagnostics.lastError || null,
      seekReadinessException: diagnostics.seekReadinessException || null,
      seekRequestedAtMs: Number(diagnostics.seekRequestedAtMs || 0),
      seekCommittedAtMs: Number(diagnostics.seekCommittedAtMs || 0),
      seekSilentFrames: Number(diagnostics.seekSilentFrames || 0),
      seekCapture: diagnostics.seekCapture || null,
      firstFrameAtEpochMs: diagnostics.firstFrameAtMs
        ? performance.timeOrigin + Number(diagnostics.firstFrameAtMs)
        : 0,
      firstFrameAtMs: Number(diagnostics.firstFrameAtMs || 0),
      roleOpenedAtMs: {
        current: Number(diagnostics.roleOpenedAtMs?.current || 0),
        continuity: Number(diagnostics.roleOpenedAtMs?.continuity || 0),
      },
      roleOpenedAtEpochMs: {
        current: diagnostics.roleOpenedAtMs?.current
          ? performance.timeOrigin + Number(diagnostics.roleOpenedAtMs.current)
          : 0,
        continuity: diagnostics.roleOpenedAtMs?.continuity
          ? performance.timeOrigin + Number(diagnostics.roleOpenedAtMs.continuity)
          : 0,
      },
      boundaryCapture: diagnostics.boundaryCapture || null,
      boundaryPadding: diagnostics.boundaryPadding
        ? JSON.parse(JSON.stringify(diagnostics.boundaryPadding))
        : null,
      currentStreamId: Number(streaming.roles?.current?.streamId || 0),
      continuityStreamId: Number(streaming.roles?.continuity?.streamId || 0),
      roleDiagnostics: {
        current: roleDiagnostics(streaming.roles?.current),
        continuity: roleDiagnostics(streaming.roles?.continuity),
      },
      pendingPromotionStreamId: Number(streaming.pendingPromotion?.streamId || 0),
      pendingPromotionPresent: Boolean(streaming.pendingPromotion),
      engineLifecycle: {
        audioContextState: String(streaming.context?.state || ''),
        lifecycleEpoch: Number(streaming.lifecycleEpoch || 0),
        pendingPromotion: Boolean(streaming.pendingPromotion),
        pendingSeek: Boolean(streaming.pendingSeek),
        pendingStop: Boolean(streaming.stopPromise),
        pendingTransportRecovery: Boolean(streaming.pendingTransportRecovery),
        playerCurrentPresent: Boolean(state.player?.current),
        socketReadyState: Number(streaming.socket?.readyState ?? -1),
        startRequestId: Number(streaming.startRequestId || 0),
      },
      ownership: {
        activeClaim: Boolean(ownership.activeClaim),
        blockedReason: String(ownership.blockedReason || ''),
        lockStatus: String(ownership.lockStatus || ''),
        requestVersion: Number(ownership.requestVersion || 0),
      },
      pcmEvidence: diagnostics.pcmEvidence ? { ...diagnostics.pcmEvidence } : null,
      renderedPcmEvidence: diagnostics.renderedPcmEvidence
        ? { ...diagnostics.renderedPcmEvidence }
        : null,
      decodedTrackCacheSize: Number(state.player?.decodedTrackCache?.size || 0),
    };
  });
}

export function assertLongWaveformTimingBudget(expect, waveform) {
  return expectTimingBudget(
    expect,
    Number(waveform.renderedAtMs) - Number(waveform.firstFrameAtMs),
    LONG_WAVEFORM_TIMING_BUDGET,
    'six-minute waveform render',
  );
}

export function assertNearEndSeekContract(expect, {
  activeSocketCount,
  controls,
  currentAlreadySelected = false,
  diagnostics,
  path,
  seekResult,
  socketCount,
  successorPath,
  expectedSeekCapture,
  preservedCurrentStreamId = 0,
  preservedContinuityStreamId = 0,
}) {
  expect(seekResult.seekRequestedAtMs, 'the engine must capture seek entry on performance.now').toBeGreaterThan(0);
  expect(diagnostics.seekRequestedAtMs).toBe(seekResult.seekRequestedAtMs);
  expect(seekResult.seekCommittedAtMs).toBeGreaterThanOrEqual(seekResult.seekRequestedAtMs);
  expect(seekResult.firstFrameAtMs).toBeGreaterThanOrEqual(seekResult.seekCommittedAtMs);
  expect(seekResult.seekSilentFrames, 'a visible seek must not render zero-filled frames').toBe(0);
  expect(diagnostics.seekSilentFrames).toBe(0);
  expect(
    seekResult.durationAfterSeek,
    'a prepared seek tail must not redefine the established whole-track duration',
  ).toBe(seekResult.durationBeforeSeek);
  expect(
    Math.abs(seekResult.timelineValueAfterSeek - seekResult.targetSeconds),
    'the visible waveform cursor must stay at the committed seek position',
  ).toBeLessThanOrEqual(0.25);
  expect(seekResult.seekCapture).toBeTruthy();
  expect(seekResult.seekCapture.outgoing.frames).toBeGreaterThan(0);
  expect(seekResult.seekCapture.incoming.frames).toBeGreaterThan(0);
  if (expectedSeekCapture) {
    expectChannelSamples(
      expect,
      seekResult.seekCapture.outgoing.left.slice(0, seekResult.seekCapture.outgoing.frames),
      Array(seekResult.seekCapture.outgoing.frames).fill(expectedSeekCapture.outgoing),
      'seek outgoing left',
      expectedSeekCapture.tolerance,
    );
    expectChannelSamples(
      expect,
      seekResult.seekCapture.outgoing.right.slice(0, seekResult.seekCapture.outgoing.frames),
      Array(seekResult.seekCapture.outgoing.frames).fill(expectedSeekCapture.outgoing),
      'seek outgoing right',
      expectedSeekCapture.tolerance,
    );
    expectChannelSamples(
      expect,
      seekResult.seekCapture.incoming.left.slice(0, seekResult.seekCapture.incoming.frames),
      Array(seekResult.seekCapture.incoming.frames).fill(expectedSeekCapture.incoming),
      'seek incoming left',
      expectedSeekCapture.tolerance,
    );
    expectChannelSamples(
      expect,
      seekResult.seekCapture.incoming.right.slice(0, seekResult.seekCapture.incoming.frames),
      Array(seekResult.seekCapture.incoming.frames).fill(expectedSeekCapture.incoming),
      'seek incoming right',
      expectedSeekCapture.tolerance,
    );
  }
  expect(seekResult.visibleReadinessErrors, 'near-end readiness must not surface an error').toEqual([]);
  expect(activeSocketCount, 'the production playback WebSocket must remain connected').toBe(1);
  expect(socketCount, 'the near-end seek must not replace the production playback WebSocket').toBe(1);
  expect(diagnostics.generation).toBe(seekResult.generation);
  expect(seekResult.currentPath).toBe(path);
  expect(seekResult.currentStreamId).toBeGreaterThan(0);
  expect(seekResult.currentStreamId).not.toBe(seekResult.continuityStreamIdBeforeSeek);
  expect(diagnostics.currentTime).toBeGreaterThanOrEqual(seekResult.targetSeconds - 0.25);
  expect(diagnostics.activeRoles).toContain('current');
  expect(diagnostics.activeRoles.length).toBeLessThanOrEqual(2);
  expect(diagnostics.activeRoles.every((role) => ['current', 'continuity'].includes(role))).toBe(true);
  expect(
    diagnostics.bufferedFrames.current + diagnostics.inFlightFrames.current,
  ).toBeLessThanOrEqual(diagnostics.currentCapacityFrames);
  expect(diagnostics.lastError?.source || '').not.toMatch(/seek|readiness/i);
  if (diagnostics.seekReadinessException && typeof diagnostics.seekReadinessException === 'object') {
    expect(diagnostics.seekReadinessException.visible).not.toBe(true);
  }

  const seekClose = controls.find((control) => (
    control.type === 'close' && control.reason === 'seek-replaced'
  ));
  if (preservedCurrentStreamId && preservedContinuityStreamId) {
    expect(seekClose, 'an in-ring forward seek must not discard prepared queued-next PCM')
      .toBeUndefined();
    expect(controls.find((control) => (
      control.type === 'open' && control.role === 'continuity' && control.path === path
    )), 'an in-ring forward seek must not open a replacement decoder').toBeUndefined();
    expect(controls.find((control) => control.type === 'promote'),
      'an in-ring forward seek must not promote either decoder role').toBeUndefined();
    expect(diagnostics.currentStreamId).toBe(preservedCurrentStreamId);
    expect(diagnostics.continuityStreamId).toBe(preservedContinuityStreamId);
    return;
  }
  if (seekResult.continuityStreamIdBeforeSeek) {
    expect(seekClose, 'an existing continuity stream must be closed before the prepared seek').toBeTruthy();
  }
  const seekCloseIndex = seekClose ? controls.indexOf(seekClose) : -1;
  const preparedSeek = controls.find((control, index) => (
    index > seekCloseIndex
      && control.type === 'open'
      && control.role === 'continuity'
      && control.path === path
  ));
  expect(preparedSeek).toBeTruthy();
  const preparedSeekIndex = controls.indexOf(preparedSeek);
  const selectedTrackOpen = controls.slice(0, preparedSeekIndex).findLast((control) => (
    control.type === 'open' && control.path === path
  ));
  if (!selectedTrackOpen) {
    expect(
      currentAlreadySelected,
      'the traffic window may omit the selected-track open only when current identity was verified before marking',
    ).toBe(true);
  } else if (selectedTrackOpen.role === 'continuity') {
    const selectedPromotion = controls.slice(0, seekCloseIndex).find((control) => (
      control.type === 'promote' && control.streamId === selectedTrackOpen.streamId
    ));
    expect(
      selectedPromotion,
      'a visibly selected replacement prepared as continuity must be promoted before its seek',
    ).toBeTruthy();
  } else {
    expect(selectedTrackOpen.role).toBe('current');
  }
  if (selectedTrackOpen) expect(preparedSeek.generation).toBe(selectedTrackOpen.generation);
  expect(preparedSeek.generation).toBe(seekResult.generation);
  if (seekClose) {
    expect(controls.indexOf(seekClose)).toBeLessThan(controls.indexOf(preparedSeek));
  }
  const promotion = controls.find((control) => (
    control.type === 'promote' && control.streamId === preparedSeek.streamId
  ));
  expect(promotion).toBeTruthy();
  const successorOpen = controls.find((control, index) => (
    index > controls.indexOf(promotion)
      && control.type === 'open'
      && control.role === 'continuity'
      && control.path === successorPath
      && control.generation === seekResult.generation
  ));
  expect(successorOpen, 'the queued successor is restored only after the prepared seek is promoted').toBeTruthy();
  expect(diagnostics.roleOpenedAtMs.continuity).toBeGreaterThanOrEqual(seekResult.firstFrameAtMs);
}

function expectChannelSamples(expect, actual, expected, label, tolerance) {
  expect(actual.length, `${label} sample count`).toBe(expected.length);
  for (let index = 0; index < expected.length; index += 1) {
    expect(
      Math.abs(Number(actual[index]) - Number(expected[index])),
      `${label}[${index}]`,
    ).toBeLessThanOrEqual(tolerance);
  }
}

export function assertGaplessBoundaryCapture(expect, capture, expected) {
  expect(capture).toBeTruthy();
  const tolerance = Number(expected?.tolerance || 0);
  for (const side of ['outgoing', 'incoming']) {
    expect(Number(capture[side]?.frames || 0)).toBeGreaterThan(0);
    expect(Number(capture[side]?.frames || 0)).toBeLessThanOrEqual(64);
    for (const channel of ['left', 'right']) {
      expectChannelSamples(
        expect,
        Array.from(capture[side]?.[channel] || []),
        Array.from(expected?.[side]?.[channel] || []),
        `${side}.${channel}`,
        tolerance,
      );
    }
  }
}

export function assertAudibleBoundaryCapture(expect, capture, expectedSigns = {}) {
  expect(capture).toBeTruthy();
  for (const side of ['outgoing', 'incoming']) {
    const frames = Number(capture[side]?.frames || 0);
    expect(frames).toBeGreaterThan(0);
    expect(frames).toBeLessThanOrEqual(64);
    for (const channel of ['left', 'right']) {
      const samples = Array.from(capture[side]?.[channel] || []).slice(0, frames);
      expect(samples).toHaveLength(frames);
      expect(samples.some((sample) => Math.abs(Number(sample)) > 0)).toBe(true);
      const expectedSign = Number(expectedSigns[side] || 0);
      if (expectedSign) {
        const mean = samples.reduce((total, sample) => total + Number(sample), 0) / samples.length;
        expect(Math.sign(mean)).toBe(expectedSign);
        expect(Math.abs(mean)).toBeGreaterThan(0.01);
      }
    }
  }
}

export async function waitForGaplessBoundary(page, options = {}) {
  try {
    await page.waitForFunction((expectedStreamId) => {
      if (typeof getStreamingPlaybackSnapshot !== 'function' || typeof state === 'undefined') {
        return false;
      }
      const snapshot = getStreamingPlaybackSnapshot();
      const streaming = state.player?.streaming || {};
      return Boolean(snapshot.diagnostics?.boundaryCapture)
        && !streaming.pendingPromotion
        && Number(streaming.roles?.current?.streamId || 0) === expectedStreamId;
    }, Number(options.expectedPromotedStreamId || 0), { timeout: options.timeout || 60000 });
  } catch (error) {
    let timer;
    const appendEvidence = evidence => {
      error.message += evidence;
      if (typeof error.stack === 'string' && !error.stack.includes(evidence)) error.stack += evidence;
    };
    try {
      const diagnostics = await Promise.race([
        readGaplessPlaybackDiagnostics(page),
        new Promise((resolve, reject) => {
          timer = setTimeout(() => reject(new Error('Diagnostic read exceeded 2500ms')), 2500);
        }),
      ]);
      const failureState = {
        expectedPromotedStreamId: Number(options.expectedPromotedStreamId || 0),
        generation: diagnostics.generation,
        mode: diagnostics.mode,
        currentTime: diagnostics.currentTime,
        paused: diagnostics.paused,
        currentStreamId: diagnostics.currentStreamId,
        continuityStreamId: diagnostics.continuityStreamId,
        pendingPromotionStreamId: diagnostics.pendingPromotionStreamId,
        pendingPromotionPresent: diagnostics.pendingPromotionPresent,
        boundaryCapturePresent: Boolean(diagnostics.boundaryCapture),
        activeRoles: diagnostics.activeRoles,
        bufferedFrames: diagnostics.bufferedFrames,
        inFlightFrames: diagnostics.inFlightFrames,
        underruns: diagnostics.underruns,
        lastError: diagnostics.lastError,
      };
      appendEvidence(`\nFinal gapless boundary state: ${JSON.stringify(failureState)}`);
    } catch (diagnosticError) {
      appendEvidence(`\nFinal gapless boundary state unavailable: ${diagnosticError.message}`);
    } finally {
      clearTimeout(timer);
    }
    throw error;
  }
  return readGaplessPlaybackDiagnostics(page);
}

// Whether the page holds a playback claim: a Play the server had not answered yet plays without one.
export async function pageHoldsPlaybackClaim(page) {
  // parity-check: allow-read-only-measurement-evaluate -- cleanup reads whether a give-back will follow
  return page.evaluate(() => Boolean(
    typeof state !== 'undefined' && state.player?.ownership?.activeClaim?.claimToken));
}
