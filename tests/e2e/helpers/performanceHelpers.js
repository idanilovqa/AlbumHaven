import { expect } from './clockExpect.js';
import { whileClockRuns } from './clockScope.js';
import { noteForcedCollectionEnd, noteMeasuredClock, sinceForcedCollectionEndMs } from './interactionDisturbance.js';

const POSTGRES_LIBRARY_BROWSE_SOURCE_FIELDS = [
  'view_data_source',
  'persistence_source',
  'source',
  'telemetry_source',
];

const POSTGRES_LIBRARY_BROWSE_FALLBACK_MARKER_FIELDS = [
  'json_cache_authoritative',
  'file_fixture',
  'cache_source',
];

// The JSON of every matching request the page sends during the action. Keyed by request: the page can render
// a response before Playwright delivers its 'response' event, so a response listener removed when the action
// ends missed a read the UI had already shown (FTC-UTIL-RULES-002P, PR Gates 47230804033).
export async function collectJsonResponsesDuringAction(page, matchesRequest, action) {
  const requests = [];
  const collectRequest = (request) => {
    if (matchesRequest(request)) requests.push(request);
  };

  page.on('request', collectRequest);
  try {
    await action();
  } finally {
    page.off('request', collectRequest);
  }
  return Promise.all(requests.map(async (request) => (await request.response())?.json()));
}

/**
 * Where an interaction's time went, read only when it was over budget: each request it sent (server
 * wait = response start minus request start), the browser's long tasks and long animation frames
 * (script, style and layout, render), and the page's own `album-haven:` phase marks, all in
 * milliseconds from the start. Observes only; nothing is intercepted.
 *
 * It also reads the browser's own timing of each pointer press, release and click (`inputs`: when the event
 * arrived, when its handlers ran, and `durationMs` up to the next paint after them; the browser reports none
 * for an event painted within 16 ms), when each press and click reached the page (`pointerEvents`) and, for
 * `hiddenSelector`, the moments that element's `hidden` changed, so a slow close shows whether the click, the
 * page or the wait was late. For `controlSelector` it notes, frame by frame, each change of that control: another
 * element in its place, a moved or resized box, or something else under its centre. Those are what Playwright's
 * click waits for (attached, stable, receives events), so a click that pressed late shows which one it waited on.
 *
 * With `sidebarSelectors`, it notes at the first press where the start-up hydration follow-up stood: `pending` (its
 * timer still runs), `sent`, `applied` (the tree holds more than the selected artist) or `dropped`.
 *
 * `cleanupSelector` names an element of the hidden surface that the app empties in its own clean-up after the hide:
 * the timeline then says when that clean-up's script ended, and when each of the first frames after the hide began.
 */
export async function observeInteractionBreakdown(
  page,
  { hiddenSelector = '', controlSelector = '', sidebarSelectors = null, cleanupSelector = '' } = {},
) {
  const startedAt = Date.now();
  const requests = [];
  const record = (request, failure = '') => {
    const timing = request.timing();
    const url = new URL(request.url());
    requests.push({
      method: request.method(),
      path: `${url.pathname}${url.search}`.slice(0, 160),
      type: request.resourceType(),
      startMs: Math.round(timing.startTime - startedAt),
      serverWaitMs: timing.responseStart >= 0 && timing.requestStart >= 0
        ? Math.round(timing.responseStart - timing.requestStart) : null,
      endMs: timing.responseEnd >= 0 ? Math.round(timing.startTime - startedAt + timing.responseEnd) : null,
      ...(failure ? { failure } : {}),
    });
  };
  const onFinished = (request) => record(request);
  const onFailed = (request) => record(request, request.failure()?.errorText || 'failed');
  page.on('requestfinished', onFinished);
  page.on('requestfailed', onFailed);
  // parity-check: allow-read-only-measurement-evaluate -- observe timing without changing application or window state
  const browser = await page.evaluateHandle(({ watchedSelector, controlSelector: control, sidebarSelectors: sidebar, cleanedSelector }) => {
    const observe = (type, sink, options = {}) => {
      if (typeof PerformanceObserver !== 'function' || !PerformanceObserver.supportedEntryTypes?.includes(type)) return null;
      const observer = new PerformanceObserver((list) => sink.push(...list.getEntries()));
      observer.observe({ type, buffered: false, ...options });
      return observer;
    };
    const tasks = [];
    const frames = [];
    const inputs = [];
    const hiddenChanges = [];
    const watched = watchedSelector ? document.querySelector(watchedSelector) : null;
    const hiddenObserver = watched
      ? new MutationObserver(() => hiddenChanges.push({ at: performance.now(), hidden: watched.hidden }))
      : null;
    hiddenObserver?.observe(watched, { attributes: true, attributeFilter: ['hidden'] });
    // An observer's callback runs once the script that made the change has returned, so this is the clean-up's end.
    const cleanupEnds = [];
    const cleaned = cleanedSelector ? document.querySelector(cleanedSelector) : null;
    const cleanupObserver = cleaned
      ? new MutationObserver(() => { if (watched?.hidden && !cleaned.childNodes.length) cleanupEnds.push(performance.now()); })
      : null;
    cleanupObserver?.observe(cleaned, { childList: true });
    const framesAfterHide = [];
    const pointerEvents = [];
    const followup = { atPress: null };
    const readFollowup = () => {
      if (state.ui.pendingStartupHydrationFollowup) return 'pending';
      const list = document.querySelector(sidebar.sidebarListSelector);
      const rows = list?.albumHavenSidebarArtistsSource?.length ?? document.querySelectorAll(sidebar.sidebarArtistSelector).length;
      if (list?.albumHavenSidebarArtistList?.windowed || rows > 1) return 'applied';
      return state.awaitingInitialDataRefresh || state.busy ? 'sent' : 'dropped';
    };
    const onPointerEvent = (event) => {
      pointerEvents.push({ type: event.type, sentAt: event.timeStamp, at: performance.now() });
      if (sidebar) followup.atPress ??= readFollowup();
    };
    const pointerEventTypes = ['mousedown', 'click'];
    pointerEventTypes.forEach((type) => window.addEventListener(type, onPointerEvent, { capture: true, passive: true }));
    const controlFrames = [];
    const controlWatch = { frame: 0, node: null, seen: '', frames: 0, longestGap: 0, lastAt: 0 };
    const readControlBox = (at) => {
      const node = document.querySelector(control);
      const box = node?.getBoundingClientRect();
      const shown = Boolean(box && box.width > 0 && box.height > 0);
      const under = shown ? document.elementFromPoint(box.left + (box.width / 2), box.top + (box.height / 2)) : null;
      const now = {
        replaced: controlWatch.frames > 0 && node !== controlWatch.node,
        box: shown ? [box.left, box.top, box.width, box.height].map((value) => Math.round(value * 100) / 100) : null,
        receivesEvents: Boolean(under && node.contains(under)),
      };
      controlWatch.node = node;
      const seen = JSON.stringify(now);
      if (seen !== controlWatch.seen && controlFrames.length < 40) controlFrames.push({ at, ...now });
      controlWatch.seen = seen;
    };
    const readFrame = (at) => {
      if (cleaned && watched?.hidden && framesAfterHide.length < 8) framesAfterHide.push({ at, calledAt: performance.now() });
      if (controlWatch.lastAt) controlWatch.longestGap = Math.max(controlWatch.longestGap, at - controlWatch.lastAt);
      controlWatch.lastAt = at;
      if (control) readControlBox(at);
      controlWatch.frames += 1;
      controlWatch.frame = controlWatch.frames < 240 ? requestAnimationFrame(readFrame) : 0;
    };
    if (control || cleaned) controlWatch.frame = requestAnimationFrame(readFrame);
    return {
      tasks,
      frames,
      inputs,
      hiddenChanges,
      hiddenObserver,
      cleanupEnds,
      cleanupObserver,
      framesAfterHide,
      pointerEvents,
      followup,
      stopPointerEvents: () => pointerEventTypes.forEach((type) => window.removeEventListener(type, onPointerEvent, { capture: true })),
      controlFrames,
      controlWatch,
      taskObserver: observe('longtask', tasks),
      frameObserver: observe('long-animation-frame', frames),
      // 16 ms is the shortest duration the browser reports for an event.
      inputObserver: observe('event', inputs, { durationThreshold: 16 }),
      startedAt: performance.now(),
      startedAtEpochMs: performance.timeOrigin + performance.now(),
    };
  }, { watchedSelector: hiddenSelector, controlSelector, sidebarSelectors, cleanedSelector: cleanupSelector });
  let clockStartedAt = null;
  return {
    // Called as the timed action begins: the timeline then says how long after it the press was sent to the page.
    noteClockStart() {
      clockStartedAt = Date.now();
    },
    // `cleanupFrames`: how many more frames to give a clean-up that has not ended yet, before reading.
    async stop({ cleanupFrames = 0 } = {}) {
      page.off('requestfinished', onFinished);
      page.off('requestfailed', onFailed);
      try {
        // parity-check: allow-read-only-measurement-evaluate -- read and release only this breakdown's observers
        const timeline = await browser.evaluate(async (sample, framesLeft) => {
          for (let frame = 0; frame < framesLeft && !sample.cleanupEnds.length; frame += 1) {
            await new Promise((resolve) => { requestAnimationFrame(resolve); });
          }
          const since = (time) => Math.round(time - sample.startedAt);
          const tasks = [...sample.tasks, ...(sample.taskObserver?.takeRecords() || [])];
          const frames = [...sample.frames, ...(sample.frameObserver?.takeRecords() || [])];
          const inputs = [...sample.inputs, ...(sample.inputObserver?.takeRecords() || [])];
          sample.taskObserver?.disconnect();
          sample.frameObserver?.disconnect();
          sample.inputObserver?.disconnect();
          sample.hiddenObserver?.disconnect();
          sample.cleanupObserver?.disconnect();
          sample.stopPointerEvents();
          cancelAnimationFrame(sample.controlWatch.frame);
          return {
            startedAtEpochMs: Math.round(sample.startedAtEpochMs),
            durationMs: since(performance.now()),
            inputs: inputs
              .filter((input) => ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].includes(input.name))
              .map((input) => ({
                name: input.name,
                startMs: since(input.startTime),
                handlersStartMs: since(input.processingStart),
                handlersEndMs: since(input.processingEnd),
                durationMs: Math.round(input.duration),
              })),
            pointerEvents: sample.pointerEvents.map((event) => ({ type: event.type, sentMs: since(event.sentAt), atMs: since(event.at) })),
            ...(sample.followup.atPress ? { startupFollowupAtPress: sample.followup.atPress } : {}),
            hiddenChanges: sample.hiddenChanges.map((change) => ({ atMs: since(change.at), hidden: change.hidden })),
            cleanupEndsMs: sample.cleanupEnds.map(since),
            framesAfterHide: sample.framesAfterHide.map((frame) => ({ frameMs: since(frame.at), calledMs: since(frame.calledAt) })),
            controlFrames: sample.controlFrames.map(({ at, ...frame }) => ({ atMs: since(at), ...frame })),
            controlFramesSeen: sample.controlWatch.frames,
            controlLongestFrameGapMs: Math.round(sample.controlWatch.longestGap),
            longTasks: tasks.map((task) => ({ startMs: since(task.startTime), durationMs: Math.round(task.duration) })),
            longFrames: frames.sort((a, b) => b.duration - a.duration).slice(0, 5).map((frame) => ({
              startMs: since(frame.startTime),
              durationMs: Math.round(frame.duration),
              blockingMs: Math.round(frame.blockingDuration || 0),
              styleAndLayoutMs: frame.styleAndLayoutStart
                ? Math.round(frame.startTime + frame.duration - frame.styleAndLayoutStart) : 0,
              renderMs: frame.renderStart ? Math.round(frame.startTime + frame.duration - frame.renderStart) : 0,
              scripts: [...(frame.scripts || [])].sort((a, b) => b.duration - a.duration).slice(0, 3).map((script) => (
                `${Math.round(script.duration)} ms ${script.invokerType} ${script.invoker} `
                + `${script.sourceFunctionName || '(anonymous)'} ${String(script.sourceURL || '').split('/').pop()}`
              )),
            })),
            marks: performance.getEntriesByType('mark')
              .filter((mark) => mark.name.startsWith('album-haven:') && mark.startTime >= sample.startedAt)
              .map((mark) => ({ name: mark.name, atMs: since(mark.startTime) })),
          };
        }, cleanupFrames);
        const press = timeline.pointerEvents.find(({ type }) => type === 'mousedown');
        return {
          ...timeline,
          ...(clockStartedAt !== null && press ? { pressAfterClockStartMs: timeline.startedAtEpochMs + press.sentMs - clockStartedAt } : {}),
          requests: requests.sort((a, b) => a.startMs - b.startMs),
        };
      } finally {
        await browser.dispose();
      }
    },
  };
}

/**
 * The page's image requests, from here on. `idle()` resolves once none is in flight, `pending()` counts those in
 * flight and `started()` all that began. Observes only; nothing is intercepted.
 */
export function watchImageRequests(page) {
  const inFlight = new Set();
  let waiting = [];
  let startedCount = 0;
  const started = (request) => {
    if (request.resourceType() !== 'image') return;
    startedCount += 1;
    inFlight.add(request);
  };
  const ended = (request) => {
    if (!inFlight.delete(request) || inFlight.size) return;
    waiting.forEach((resolve) => resolve());
    waiting = [];
  };
  page.on('request', started);
  page.on('requestfinished', ended);
  page.on('requestfailed', ended);
  return {
    pending: () => inFlight.size,
    started: () => startedCount,
    idle: () => (inFlight.size ? new Promise((resolve) => { waiting.push(resolve); }) : Promise.resolve()),
    stop() {
      page.off('request', started);
      page.off('requestfinished', ended);
      page.off('requestfailed', ended);
    },
  };
}

export async function collectResponseTrafficDuringAction(page, matchesResource, action) {
  const requests = [];
  const observedRequests = new Set();
  const responseBodyPromises = [];
  const collectRequest = (request) => {
    if (matchesResource(request)) {
      observedRequests.add(request);
      requests.push(request.url());
    }
  };
  const collectResponse = (response) => {
    if (!observedRequests.has(response.request()) || !matchesResource(response)) return;
    responseBodyPromises.push((async () => ({
      bodyBytes: (await response.body()).byteLength,
      status: response.status(),
      url: response.url(),
    }))());
  };

  page.on('request', collectRequest);
  page.on('response', collectResponse);
  let result;
  let actionError = null;
  try {
    result = await action();
  } catch (error) {
    actionError = error;
  } finally {
    page.off('request', collectRequest);
    page.off('response', collectResponse);
  }
  if (actionError) {
    await Promise.allSettled(responseBodyPromises);
    throw actionError;
  }
  return {
    requests,
    responses: await Promise.all(responseBodyPromises),
    result,
  };
}

export function isRootAlbumsViewDataResponse(response) {
  const url = new URL(response.url());
  return url.pathname === '/view-data'
    && url.searchParams.get('surface') === 'albums'
    && !url.searchParams.has('artist')
    && !url.searchParams.has('q')
    && !url.searchParams.has('payload_tier');
}

export function expectPostgresLibraryBrowseTelemetry(payload, expectedPayloadTier = null) {
  expect(payload.persistence_backend).toBe('postgres');
  expect(payload.persistence_seam).toBe('library_browse');
  expect(payload.view_data_source).toBe('postgres_library_browse');
  if (expectedPayloadTier !== null) {
    expect(payload.payload_tier).toBe(expectedPayloadTier);
  }

  expect(payload.persistence_backend).not.toBe('file');
  const sourceValues = POSTGRES_LIBRARY_BROWSE_SOURCE_FIELDS.map((field) => (
    String(payload[field] || '')
  ));
  expect(sourceValues.join(' ')).not.toMatch(/json|file|fixture|cache/i);
  for (const field of POSTGRES_LIBRARY_BROWSE_FALLBACK_MARKER_FIELDS) {
    expect(payload[field], `Expected ${field} to be absent on Postgres authoritative payloads.`).toBeUndefined();
  }
}

export function expectAtLeastOnePostgresLibraryBrowseTelemetryPayload(payloads, expectedPayloadTier = null) {
  expect(Array.isArray(payloads)).toBe(true);
  expect(payloads.length, 'Expected at least one matching root view-data response during app-open startup.').toBeGreaterThan(0);
  const authoritativePayload = payloads.find((payload) => (
    payload?.persistence_backend === 'postgres'
    && payload?.persistence_seam === 'library_browse'
    && payload?.view_data_source === 'postgres_library_browse'
  ));
  expect(
    authoritativePayload,
    'Expected at least one authoritative Postgres library-browse telemetry payload.',
  ).toBeTruthy();
  expectPostgresLibraryBrowseTelemetry(authoritativePayload, expectedPayloadTier);
  return authoritativePayload;
}

export async function collectGarbage(cdpSession) {
  if (!cdpSession) return;
  await cdpSession.send('HeapProfiler.enable');
  await cdpSession.send('HeapProfiler.collectGarbage');
  noteForcedCollectionEnd();
}

async function readMeasureMemory(page) {
  // parity-check: allow-read-only-measurement-evaluate -- browser memory measurement only
  return page.evaluate(async () => {
    if (typeof performance.measureUserAgentSpecificMemory !== 'function') {
      return null;
    }
    try {
      const result = await performance.measureUserAgentSpecificMemory();
      return {
        source: 'measureUserAgentSpecificMemory',
        bytes: Number(result?.bytes || 0),
      };
    } catch (error) {
      return {
        source: 'measureUserAgentSpecificMemory_error',
        bytes: 0,
        error: String(error && error.message ? error.message : error),
      };
    }
  });
}

async function readFallbackMemory(page, cdpSession) {
  if (cdpSession) {
    const metricsPayload = await cdpSession.send('Performance.getMetrics');
    const metricMap = new Map((metricsPayload.metrics || []).map((entry) => [entry.name, entry.value]));
    const heapBytes = Number(metricMap.get('JSHeapUsedSize') || 0);
    if (heapBytes > 0) {
      return {
        source: 'Performance.getMetrics:JSHeapUsedSize',
        bytes: heapBytes,
      };
    }
    const heapUsage = await cdpSession.send('Runtime.getHeapUsage');
    if (Number(heapUsage?.usedSize || 0) > 0) {
      return {
        source: 'Runtime.getHeapUsage',
        bytes: Number(heapUsage.usedSize || 0),
      };
    }
  }
  // parity-check: allow-read-only-measurement-evaluate -- browser heap metric read only
  return page.evaluate(() => ({
    source: 'performance.memory.usedJSHeapSize',
    bytes: Number(performance?.memory?.usedJSHeapSize || 0),
  }));
}

function isChromiumBrowser(page) {
  const browser = page.context().browser();
  if (!browser || typeof browser.browserType !== 'function') {
    return false;
  }
  const browserType = browser.browserType();
  return typeof browserType?.name === 'function' && browserType.name() === 'chromium';
}

export async function sampleIdleMemory(page, options = {}) {
  const sampleCount = Number(options.sampleCount || 1);
  const delayMs = Number(options.delayMs || 0);
  const cdpSession = isChromiumBrowser(page)
    ? await page.context().newCDPSession(page)
    : null;
  const samples = [];

  for (let index = 0; index < sampleCount; index += 1) {
    if (index > 0 && delayMs > 0) {
      await page.waitForTimeout(delayMs);
    }
    await collectGarbage(cdpSession);
    const measureMemory = await readMeasureMemory(page);
    const sample = measureMemory && measureMemory.bytes > 0
      ? measureMemory
      : await readFallbackMemory(page, cdpSession);
    samples.push({
      index,
      source: sample.source,
      bytes: Number(sample.bytes || 0),
      error: sample.error || null,
    });
  }

  return samples;
}

export async function sampleMemoryPoint(page) {
  const [sample] = await sampleIdleMemory(page, { sampleCount: 1 });
  return sample || {
    index: 0,
    source: 'unavailable',
    bytes: 0,
    error: null,
  };
}

export async function measureActionTime(action, readyCheck = null) {
  const collectionEndedBeforeStartMs = sinceForcedCollectionEndMs();
  const startedAt = Date.now();
  const { end } = await whileClockRuns(async () => {
    await action();
    if (readyCheck) {
      await readyCheck();
    }
  }, Date.now);
  const durationMs = end - startedAt;
  noteMeasuredClock({ kind: 'action', collectionEndedBeforeStartMs, durationMs });
  return durationMs;
}

/**
 * Times `action` to `readyCheck` plus two paints. `settle`, when given, is awaited after that time is taken and
 * the main-thread observation runs on until it holds, so work the page finishes after it is ready (rows a long
 * list adds over later frames) still counts against the freeze guard without counting toward the time.
 */
export async function measureInteractionToPaint(page, action, readyCheck = null, { settle = null } = {}) {
  const collectionEndedBeforeStartMs = sinceForcedCollectionEndMs();
  // parity-check: allow-read-only-measurement-evaluate -- observe timing without changing application or window state
  const measurement = await page.evaluateHandle(() => {
    const samples = [];
    const observer = typeof PerformanceObserver === 'function'
      && PerformanceObserver.supportedEntryTypes?.includes('longtask')
      ? new PerformanceObserver((list) => samples.push(...list.getEntries()))
      : null;
    observer?.observe({ type: 'longtask', buffered: false });
    // Long animation frames name the scripts behind a long task, so an over-budget failure shows its cause.
    const frames = [];
    const frameObserver = typeof PerformanceObserver === 'function'
      && PerformanceObserver.supportedEntryTypes?.includes('long-animation-frame')
      ? new PerformanceObserver((list) => frames.push(...list.getEntries()))
      : null;
    frameObserver?.observe({ type: 'long-animation-frame', buffered: false });
    return {
      observer,
      frameObserver,
      frames,
      samples,
      startedAt: performance.now(),
    };
  });
  try {
    const { end } = await whileClockRuns(async () => {
      await action();
      if (readyCheck) await readyCheck();
    }, async () => {
      let durationMs = null;
      if (settle) {
        // parity-check: allow-read-only-measurement-evaluate -- take the ready time after two paint opportunities
        durationMs = await measurement.evaluate(sample => new Promise((resolve) => {
          requestAnimationFrame(() => requestAnimationFrame(() => resolve(performance.now() - sample.startedAt)));
        }));
        await settle();
      }
      // parity-check: allow-read-only-measurement-evaluate -- finish timing after two paint opportunities
      return await measurement.evaluate((sample, readyMs) => new Promise((resolve) => {
        requestAnimationFrame(() => requestAnimationFrame(() => {
          const taskEntries = [...sample.samples, ...(sample.observer?.takeRecords() || [])];
          const longTasks = taskEntries.map(entry => entry.duration);
          const frames = [...sample.frames, ...(sample.frameObserver?.takeRecords() || [])];
          const durationMs = readyMs ?? performance.now() - sample.startedAt;
          // Diagnostics only, built after the time is taken: offsets are from the measurement start (tasks, frames)
          // or from the frame's own start (its phases), and null when the browser did not report that phase.
          const since = (origin, time) => (time ? Math.round(time - origin) : null);
          resolve({
            durationMs,
            longTaskCount: longTasks.length,
            maxLongTaskMs: Math.max(0, ...longTasks),
            longTasks: [...taskEntries]
              .sort((a, b) => b.duration - a.duration)
              .slice(0, 3)
              .map(task => ({
                startMs: since(sample.startedAt, task.startTime),
                durationMs: Math.round(task.duration),
                name: task.name || null,
                container: task.attribution?.[0]?.containerType || null,
              })),
            longFrames: frames
              .sort((a, b) => b.duration - a.duration)
              .slice(0, 3)
              .map(frame => ({
                durationMs: Math.round(frame.duration),
                renderMs: frame.renderStart ? Math.round(frame.startTime + frame.duration - frame.renderStart) : 0,
                startMs: since(sample.startedAt, frame.startTime),
                blockingDurationMs: Number.isFinite(frame.blockingDuration) ? Math.round(frame.blockingDuration) : null,
                firstUIEventMs: since(frame.startTime, frame.firstUIEventTimestamp),
                renderStartMs: since(frame.startTime, frame.renderStart),
                styleAndLayoutStartMs: since(frame.startTime, frame.styleAndLayoutStart),
                scriptCount: (frame.scripts || []).length,
                scriptMs: Math.round((frame.scripts || []).reduce((total, script) => total + script.duration, 0)),
                scripts: [...(frame.scripts || [])]
                  .sort((a, b) => b.duration - a.duration)
                  .slice(0, 5)
                  .map(script => `${Math.round(script.duration)} ms ${script.invokerType} ${script.invoker}`
                    + ` ${script.sourceFunctionName || '(anonymous)'} ${String(script.sourceURL || '').split('/').pop()}`
                    + `:${script.sourceCharPosition} forced layout ${Math.round(script.forcedStyleAndLayoutDuration || 0)} ms`),
              })),
          });
        }));
      }), durationMs);
    });
    noteMeasuredClock({
      kind: 'paint', collectionEndedBeforeStartMs, durationMs: end.durationMs, longTasks: end.longTaskCount, longestTaskMs: end.maxLongTaskMs,
    });
    return end;
  } finally {
    try {
      // parity-check: allow-read-only-measurement-evaluate -- release only this measurement's observer
      await measurement.evaluate(sample => {
        sample.observer?.disconnect();
        sample.frameObserver?.disconnect();
      });
    } finally {
      await measurement.dispose();
    }
  }
}

export async function samplePeakMemory(page, options = {}) {
  const idleSamples = await sampleIdleMemory(page, options);
  const peakBytes = Math.max(...idleSamples.map((sample) => Number(sample.bytes || 0)), 0);
  return {
    idleSamples,
    peakBytes,
    peakMb: peakBytes / (1024 * 1024),
  };
}

export function summarizePeakMemory(memorySummary) {
  const peakSample = [...(memorySummary?.idleSamples || [])]
    .sort((left, right) => Number(right.bytes || 0) - Number(left.bytes || 0))[0];
  return {
    bytes: Number(memorySummary?.peakBytes || 0),
    source: peakSample?.source || null,
    samples: memorySummary?.idleSamples || [],
  };
}

export function formatMegabytes(bytes) {
  return `${(Number(bytes || 0) / (1024 * 1024)).toFixed(1)} MB`;
}
