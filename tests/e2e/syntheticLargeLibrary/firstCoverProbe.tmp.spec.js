// TEMPORARY measurement probe for FTC-GALLERY-NAV-036 (first visible decoded artwork). Throwaway branch
// only; never merge. Traces the context's very first root load (as NAV-036 measures it) and then cold
// and warm reloads, with a V8 CPU profile, writing each run's summary as soon as it finishes.
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';

import { test } from '../support/baseFixtures.js';
import { GalleryActions } from '../actions/index.js';
import { GalleryPage } from '../poms/index.js';
import { requirePostgresRuntimeEnv } from '../helpers/realAppBenchmarkHelpers.js';

const OUT = path.resolve('test-results/playwright-performance-targets/first-cover-probe');
const URL_UNDER_TEST = '/?surface=albums';
const MODES = ['first', 'cold', 'cold', 'cold', 'warm', 'warm', 'warm'];
const TRACE_CATEGORIES = [
  'devtools.timeline', 'disabled-by-default-devtools.timeline', 'v8', 'v8.execute',
  'disabled-by-default-v8.compile', 'disabled-by-default-v8.cpu_profiler', 'disabled-by-default-v8.gc',
  'loading', 'blink', 'blink.user_timing',
];

function readLongFrames(page) {
  return page.evaluate(async () => {
    const frames = await new Promise((resolve) => {
      if (!PerformanceObserver.supportedEntryTypes?.includes('long-animation-frame')) return resolve([]);
      const seen = [];
      const observer = new PerformanceObserver((list) => seen.push(...list.getEntries()));
      observer.observe({ type: 'long-animation-frame', buffered: true });
      setTimeout(() => { seen.push(...observer.takeRecords()); observer.disconnect(); resolve(seen); }, 50);
    });
    const nav = performance.getEntriesByType('navigation')[0];
    const at = (value) => Math.round(Number(value) || 0);
    return {
      nav: nav ? { responseEnd: at(nav.responseEnd), domInteractive: at(nav.domInteractive),
        domContentLoaded: at(nav.domContentLoadedEventEnd), htmlBytes: nav.decodedBodySize } : null,
      domNodes: document.getElementsByTagName('*').length,
      longFrames: frames.slice(0, 12).map((frame) => ({
        start: at(frame.startTime), duration: at(frame.duration), blocking: at(frame.blockingDuration),
        scripts: frame.scripts.slice(0, 6).map((script) => ({
          source: `${script.invokerType}:${String(script.sourceURL || script.invoker || '').replace(/^.*\/static\//, '')}`,
          fn: script.sourceFunctionName, duration: at(script.duration), forcedLayout: at(script.forcedStyleAndLayoutDuration),
        })),
      })),
    };
  });
}

test('first cover probe traces', async ({ page, browser }, testInfo) => {
  test.setTimeout(60 * 60 * 1000);
  requirePostgresRuntimeEnv('the first cover probe');
  fs.mkdirSync(OUT, { recursive: true });
  const runsFile = path.join(OUT, 'runs.jsonl');
  const cdp = await page.context().newCDPSession(page);
  let runIndex = 0;
  for (const mode of MODES) {
    runIndex += 1;
    const id = `${runIndex}-${mode}`;
    if (mode === 'cold') await cdp.send('Network.clearBrowserCache');
    const target = mode === 'first' ? page : await page.context().newPage();
    const gallery = new GalleryPage(target, testInfo);
    const actions = new GalleryActions(gallery);
    await browser.startTracing(undefined, { categories: TRACE_CATEGORIES });
    const started = performance.now();
    let error = null;
    try {
      await actions.goto(URL_UNDER_TEST);
      await gallery.waitForFirstDecodedVisibleCover({ timeout: 30000 });
    } catch (caught) {
      error = String(caught?.message || caught).slice(0, 400);
    }
    const firstCoverMs = Math.round(performance.now() - started);
    let facts = null;
    try { facts = await readLongFrames(target); } catch (caught) { error = error || String(caught).slice(0, 400); }
    const trace = await browser.stopTracing();
    fs.writeFileSync(path.join(OUT, `trace-${id}.json.gz`), zlib.gzipSync(trace));
    fs.appendFileSync(runsFile, `${JSON.stringify({ id, mode, error, galleryReadyMs: firstCoverMs, facts })}\n`);
    if (target !== page) await target.close();
  }
});
