// TEMPORARY measurement probe for 6.6.4 (startup time to gallery ready). Throwaway branch only; never merge.
// Successor of the 6.6.3 bundleProbe: traces only, with a V8 CPU profile, and every run's summary written
// as soon as that run finishes (the 6.6.3 probe lost its summary to a ReferenceError at the very end).
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';

import { test } from '../support/performanceFixtures.js';
import { GalleryActions } from '../actions/index.js';
import { GalleryPage } from '../poms/index.js';
import { readStartupDiagnostics } from '../helpers/appOpenAllArtistsHelpers.js';

const OUT = process.env.STARTUP_PROBE_OUT || path.resolve('test-results/playwright-performance-targets/startup-probe');
const ARTIST = 'Neal Morse';
const SCENARIOS = [
  { name: 'root', url: '/', ready: (g) => g.waitForInitialAllArtistsSections({ requireScrollable: false, timeout: 180000 }) },
  {
    name: 'artist',
    url: `/?surface=albums&artist=${encodeURIComponent(ARTIST)}`,
    ready: (g) => g.waitForSelectedArtistGallery(ARTIST, { timeout: 180000 }),
  },
];
const PASSES = (process.env.STARTUP_PROBE_PASSES || 'desktop,phone').split(',');
const MODES = ['cold', 'cold', 'cold', 'warm', 'warm', 'warm'];
const TRACE_CATEGORIES = [
  'devtools.timeline', 'disabled-by-default-devtools.timeline', 'v8', 'v8.execute',
  'disabled-by-default-v8.compile', 'disabled-by-default-v8.cpu_profiler', 'loading', 'blink',
  'blink.user_timing',
];

// Phone proxy: 4x main-thread CPU slowdown, ~9 Mbps down / 1.5 Mbps up, 60 ms RTT.
async function applyThrottle(context, page, pass) {
  if (pass !== 'phone') return;
  const session = await context.newCDPSession(page);
  await session.send('Emulation.setCPUThrottlingRate', { rate: 4 });
  await session.send('Network.enable');
  await session.send('Network.emulateNetworkConditions', {
    offline: false, latency: 60, downloadThroughput: (9000 * 1024) / 8, uploadThroughput: (1500 * 1024) / 8,
  });
}

function readPageFacts(page) {
  return page.evaluate(() => {
    const sameOrigin = performance.getEntriesByType('resource')
      .filter((e) => new URL(e.name, location.href).origin === location.origin)
      .map((e) => {
        const url = new URL(e.name, location.href);
        return {
          path: `${url.pathname}${url.search.length > 120 ? `${url.search.slice(0, 120)}…` : url.search}`,
          initiator: e.initiatorType,
          start: Math.round(e.startTime),
          requestStart: Math.round(e.requestStart),
          responseStart: Math.round(e.responseStart),
          responseEnd: Math.round(e.responseEnd),
          transferSize: e.transferSize,
          decodedBodySize: e.decodedBodySize,
        };
      });
    const nav = performance.getEntriesByType('navigation')[0];
    const imgs = [...document.images];
    return {
      domNodes: document.getElementsByTagName('*').length,
      galleryNodes: document.querySelector('#artist-groups')?.getElementsByTagName('*').length ?? null,
      sidebarNodes: document.querySelector('#sidebar-list')?.getElementsByTagName('*').length ?? null,
      albumCards: document.querySelectorAll('.album-card').length,
      artistSections: document.querySelectorAll('#artist-groups .artist-section').length,
      images: imgs.length,
      imagesComplete: imgs.filter((i) => i.complete && i.naturalWidth > 0).length,
      htmlBytes: nav?.decodedBodySize ?? null,
      navigation: nav ? {
        responseStart: Math.round(nav.responseStart),
        responseEnd: Math.round(nav.responseEnd),
        domInteractive: Math.round(nav.domInteractive),
        domContentLoadedEventEnd: Math.round(nav.domContentLoadedEventEnd),
        loadEventEnd: Math.round(nav.loadEventEnd),
      } : null,
      fcp: Math.round(performance.getEntriesByName('first-contentful-paint')[0]?.startTime ?? -1),
      resources: sameOrigin,
    };
  });
}

test('startup probe traces', async ({ page, browser }, testInfo) => {
  test.setTimeout(3 * 60 * 60 * 1000);
  fs.mkdirSync(OUT, { recursive: true });
  const runsFile = path.join(OUT, 'runs.jsonl');
  const context = page.context();
  // Warm the server once so the first measured run does not pay server cold start.
  await page.goto('/');
  await page.waitForTimeout(3000);
  // Save each scenario's HTML once with a size breakdown of its largest blocks.
  for (const scenario of SCENARIOS) {
    // Same-origin fetch from the signed-in page, so the session cookie goes along.
    const html = await page.evaluate(async (url) => (await fetch(url, { credentials: 'same-origin' })).text(), scenario.url);
    fs.writeFileSync(path.join(OUT, `page-${scenario.name}.html`), html);
    const blocks = [];
    const re = /<(script|style|template|div|nav|ul|section|aside|main)([^>]*)>/giu;
    let m;
    while ((m = re.exec(html))) {
      const tag = m[1].toLowerCase();
      const close = html.indexOf(`</${tag}>`, re.lastIndex);
      if (tag !== 'script' && tag !== 'style' && tag !== 'template') continue;
      if (close < 0) continue;
      blocks.push({ tag, attrs: m[2].trim().slice(0, 120), bytes: close - re.lastIndex });
    }
    const ids = [...html.matchAll(/id="([^"]+)"/gu)].length;
    fs.writeFileSync(path.join(OUT, `page-${scenario.name}.json`), JSON.stringify({
      bytes: html.length, ids, blocks: blocks.sort((a, b) => b.bytes - a.bytes).slice(0, 25),
    }, null, 1));
  }
  const cdp = await context.newCDPSession(page);
  for (const pass of PASSES) {
    for (const scenario of SCENARIOS) {
      let runIndex = 0;
      for (const mode of MODES) {
        runIndex += 1;
        const id = `${pass}-${scenario.name}-${runIndex}-${mode}`;
        if (mode === 'cold') await cdp.send('Network.clearBrowserCache');
        await browser.startTracing(undefined, { categories: TRACE_CATEGORIES });
        const probe = await context.newPage();
        await applyThrottle(context, probe, pass);
        const galleryActions = new GalleryActions(new GalleryPage(probe, testInfo));
        const started = Date.now();
        let error = null;
        let diagnostics = null;
        let facts = null;
        try {
          await galleryActions.goto(scenario.url);
          await scenario.ready(galleryActions);
        } catch (caught) {
          error = String(caught?.message || caught).slice(0, 500);
        }
        const wallMs = Date.now() - started;
        try {
          diagnostics = await readStartupDiagnostics(probe, {
            coverImageSelector: galleryActions.galleryPage.albumCard.coverImageSelector,
          });
          facts = await readPageFacts(probe);
        } catch (caught) {
          error = error || String(caught?.message || caught).slice(0, 500);
        }
        const trace = await browser.stopTracing();
        fs.writeFileSync(path.join(OUT, `trace-${id}.json.gz`), zlib.gzipSync(trace));
        const marks = diagnostics?.metrics?.marks || {};
        fs.appendFileSync(runsFile, `${JSON.stringify({
          id, pass, scenario: scenario.name, mode, wallMs, error,
          galleryReadyMs: diagnostics?.phases?.galleryReadyMs ?? null,
          phases: diagnostics?.phases ?? null,
          marks: Object.fromEntries(Object.entries(marks).map(([k, v]) => [k, v?.atMs ?? null])),
          facts,
        })}\n`);
        await probe.close();
      }
    }
  }
});
