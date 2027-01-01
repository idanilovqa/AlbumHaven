const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');
const { mountLooseTracksShell } = require('./helpers/looseTracksShell.js');

// Repeatedly opening library-wide Loose Tracks, going back to the Artists tree and scrolling must not leave
// listeners, observers, timers, frame loops or rows behind, and must not get slower cycle by cycle. The page is
// the real Loose Tracks owner (openNonAlbumModal / closeNonAlbumModal) inside the real mobile page outlet.
test.use({ trace: 'off', screenshot: 'off' });

const ROWS = 3000;
const CYCLES = 12;
const MOBILE = { width: 375, height: 812 };
const DESKTOP = { width: 1440, height: 900 };
const staticRoot = path.resolve(__dirname, '../../music_app/static');

// The library page's own stylesheets, in its order.
const indexStylesheets = () => [...new Set(fs.readFileSync(path.resolve(__dirname, '../../music_app/templates/index.html'), 'utf8')
  .match(/css\/[\w/-]+\.css/g))].filter(file => fs.existsSync(path.join(staticRoot, file)));

const settled = page => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(
  () => requestAnimationFrame(() => setTimeout(resolve, 0))))));

// Waits for the CSS transitions running now, and fails with their names when one does not end.
const transitionsEnded = page => page.evaluate((limitMs) => {
  const running = document.getAnimations().filter(animation => animation instanceof CSSTransition);
  return Promise.race([
    Promise.allSettled(running.map(animation => animation.finished)),
    new Promise((_, reject) => setTimeout(() => reject(new Error(`Transitions still running after ${limitMs} ms, before the opening: ${
      running.filter(animation => animation.playState !== 'finished').map(animation => animation.transitionProperty).join(', ')}`)), limitMs)),
  ]).then(() => {});
}, 5000);

// Counts what outlives a cycle: listeners on window/document/media queries (node listeners die with their
// nodes), connected observers, pending timers and requestAnimationFrame callbacks per idle second.
const probeScript = () => {
  const live = { globalListeners: 0, observers: 0, timeouts: new Set(), intervals: new Set(), raf: 0 };
  const isGlobal = target => target === window || target === document || target instanceof MediaQueryList;
  const keys = new WeakMap();
  const add = EventTarget.prototype.addEventListener;
  const remove = EventTarget.prototype.removeEventListener;
  const keyOf = (type, options) => `${type}|${typeof options === 'boolean' ? options : Boolean(options?.capture)}`;
  EventTarget.prototype.addEventListener = function addEventListener(type, listener, options) {
    if (listener && isGlobal(this) && !options?.once) {
      let map = keys.get(this);
      if (!map) keys.set(this, map = new Map());
      const key = keyOf(type, options);
      if (!map.has(key)) map.set(key, new Set());
      if (!map.get(key).has(listener)) { map.get(key).add(listener); live.globalListeners += 1; }
    }
    return add.call(this, type, listener, options);
  };
  EventTarget.prototype.removeEventListener = function removeEventListener(type, listener, options) {
    if (keys.get(this)?.get(keyOf(type, options))?.delete(listener)) live.globalListeners -= 1;
    return remove.call(this, type, listener, options);
  };
  for (const name of ['ResizeObserver', 'IntersectionObserver', 'MutationObserver']) {
    const Original = window[name];
    window[name] = class extends Original {
      observe(...args) { if (!this.counted) { this.counted = true; live.observers += 1; } return super.observe(...args); }
      disconnect() { if (this.counted) { this.counted = false; live.observers -= 1; } return super.disconnect(); }
    };
  }
  const setTimeoutOriginal = window.setTimeout;
  const clearTimeoutOriginal = window.clearTimeout;
  window.setTimeout = (callback, ...rest) => {
    const id = setTimeoutOriginal(() => { live.timeouts.delete(id); if (typeof callback === 'function') callback(); }, ...rest);
    live.timeouts.add(id);
    return id;
  };
  window.clearTimeout = (id) => { live.timeouts.delete(id); clearTimeoutOriginal(id); };
  const setIntervalOriginal = window.setInterval;
  window.setInterval = (...args) => { const id = setIntervalOriginal(...args); live.intervals.add(id); return id; };
  const clearIntervalOriginal = window.clearInterval;
  window.clearInterval = (id) => { live.intervals.delete(id); clearIntervalOriginal(id); };
  const rafOriginal = window.requestAnimationFrame;
  window.requestAnimationFrame = (callback) => { live.raf += 1; return rafOriginal(callback); };
  window.leakProbe = async () => {
    const rafBefore = live.raf;
    await new Promise(resolve => setTimeoutOriginal(resolve, 500));
    return {
      globalListeners: live.globalListeners, observers: live.observers, timeouts: live.timeouts.size,
      intervals: live.intervals.size, idleFrames: live.raf - rafBefore, elements: document.getElementsByTagName('*').length,
      historyLength: history.length,
    };
  };
};

const looseTracksShown = () => document.getElementById('non-album-modal').hidden === false
  && document.querySelectorAll('#non-album-modal [data-track-row-path]').length > 0;
const looseTracksClosed = () => document.getElementById('non-album-modal').hidden;

async function timedClick(page, selector, settled) {
  return page.evaluate(async ({ selector, settled }) => {
    const done = new Function(`return (${settled})()`);
    const start = performance.now();
    document.querySelector(selector).click();
    while (!done()) {
      if (performance.now() - start > 20000) throw new Error(`${selector} did not settle`);
      await new Promise(resolve => requestAnimationFrame(resolve));
    }
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    return performance.now() - start;
  }, { selector, settled: settled.toString() });
}

async function scrollLooseTracks(page) {
  return page.evaluate(async () => {
    const outlet = document.getElementById('mobile-page-outlet');
    const scroller = outlet.hidden ? document.querySelector('#non-album-modal .non-album-modal-table-wrap') : outlet;
    let worst = 0;
    let last = performance.now();
    for (let step = 0; step < 30; step += 1) {
      scroller.scrollTop += step < 15 ? 900 : -900;
      await new Promise(resolve => requestAnimationFrame(resolve));
      const now = performance.now();
      worst = Math.max(worst, now - last);
      last = now;
    }
    return worst;
  });
}

async function runCycles(page, cdp, { viewportFor }) {
  const samples = [];
  for (let cycle = 0; cycle < CYCLES; cycle += 1) {
    await page.setViewportSize(viewportFor(cycle));
    const openMs = await timedClick(page, '[data-navigation-mode="collections"]', looseTracksShown);
    const worstScrollFrameMs = await scrollLooseTracks(page);
    const backMs = await timedClick(page, '[data-navigation-mode="artists"]', looseTracksClosed);
    await cdp.send('HeapProfiler.collectGarbage');
    const { metrics } = await cdp.send('Performance.getMetrics');
    const metric = name => metrics.find(entry => entry.name === name).value;
    samples.push({
      cycle, width: viewportFor(cycle).width, openMs: Math.round(openMs), backMs: Math.round(backMs),
      worstScrollFrameMs: Math.round(worstScrollFrameMs), nodes: metric('Nodes'), listeners: metric('JSEventListeners'),
      heapMB: Number((metric('JSHeapUsedSize') / 1048576).toFixed(2)), ...(await page.evaluate(() => window.leakProbe())),
    });
  }
  console.log(`Loose Tracks navigation cycles:\n${samples.map(sample => JSON.stringify(sample)).join('\n')}`);
  return samples;
}

function expectBounded(samples) {
  // Cycle 0 pays first-render costs; every later cycle returns to the cycle-1 baseline.
  const [, baseline, ...rest] = samples;
  for (const sample of rest) {
    expect(sample.globalListeners, `cycle ${sample.cycle} global listeners`).toBeLessThanOrEqual(baseline.globalListeners);
    expect(sample.observers, `cycle ${sample.cycle} observers`).toBeLessThanOrEqual(baseline.observers);
    expect(sample.intervals, `cycle ${sample.cycle} intervals`).toBeLessThanOrEqual(baseline.intervals);
    expect(sample.timeouts, `cycle ${sample.cycle} pending timeouts`).toBeLessThanOrEqual(baseline.timeouts + 1);
    expect(sample.idleFrames, `cycle ${sample.cycle} idle animation frames`).toBeLessThanOrEqual(2);
    expect(sample.historyLength, `cycle ${sample.cycle} history entries`).toBeLessThanOrEqual(baseline.historyLength);
    expect(sample.nodes, `cycle ${sample.cycle} DOM nodes`).toBeLessThanOrEqual(baseline.nodes * 1.02 + 50);
    expect(sample.listeners, `cycle ${sample.cycle} event listeners`).toBeLessThanOrEqual(baseline.listeners + 10);
    expect(sample.heapMB, `cycle ${sample.cycle} JS heap`).toBeLessThanOrEqual(baseline.heapMB * 1.25 + 1);
  }
  const median = values => [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)];
  const early = samples.slice(1, 4);
  const late = samples.slice(-3);
  for (const key of ['openMs', 'backMs']) {
    expect(median(late.map(sample => sample[key])), `${key} late vs early cycles`)
      .toBeLessThanOrEqual(median(early.map(sample => sample[key])) * 1.5 + 30);
  }
}

for (const scenario of [
  { name: 'phone width', viewportFor: () => MOBILE },
  { name: 'desktop width', viewportFor: () => DESKTOP },
  { name: 'crossing the phone breakpoint each cycle', viewportFor: cycle => (cycle % 2 ? DESKTOP : MOBILE) },
]) {
  test(`Loose Tracks open, back and scroll cycles stay bounded at ${scenario.name}`, async ({ page }) => {
    test.setTimeout(180000);
    await page.setViewportSize(scenario.viewportFor(0));
    const errors = await mountLooseTracksShell(page, Array.from({ length: ROWS }, (_, index) => ({
      path: `/fixture/loose-${index}.flac`, title: `Loose track ${index}`, artist: index % 3 ? `Fixture artist ${index % 40}` : '',
      year_label: '1999', duration_seconds: 180, exception_type: index % 2 ? 'Interview' : '',
    })), { beforeLoad: probeScript });
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Performance.enable');
    const samples = await runCycles(page, cdp, scenario).catch((error) => { throw new Error(`${error.message}
page errors: ${errors.join(' | ')}`); });
    expect(errors).toEqual([]);
    for (const sample of samples) expect(sample.nodes).toBeGreaterThan(ROWS * 3);
    expectBounded(samples);
  });
}

// One opening restyles the gallery's cards whole once, as the page takes their place. Its other style passes reach a
// few named parts of a card at most: a ":has() ... *" rule makes each of them restyle every element of every card.
// Counted in elements, not time; 100 rows are drawn in one piece, so none arrive later. Adding the stylesheets moves
// --player-height, which :root animates and every element inherits: each frame of that restyles the whole page, and a
// fast machine opened Loose Tracks before it was over (7143 elements). So what runs before the opening ends first. Without genres or Latin titles on the cards the opening restyled 2132 elements.
// With a rating, plays and Love on every Loose Tracks row (22 elements a row, not 12) the page's own pass restyles 714
// elements where it restyled 602; the cards' passes stay as they were (307 and 1161 for 60 cards): 2183, measured
// beside the version without those columns on 2027-01-01.
const RESTYLED_AT_MOST = 2200;
test('opening Loose Tracks on a phone restyles whole gallery cards once', async ({ page, browser }) => {
  await page.setViewportSize(MOBILE);
  const errors = await mountLooseTracksShell(page, Array.from({ length: 100 }, (_, index) => ({
    path: `/fixture/loose-${index}.flac`, title: `Loose track ${index}`, artist: `Fixture artist ${index % 40}`,
    year_label: '1999', duration_seconds: 180,
  })));
  for (const file of indexStylesheets()) await page.addStyleTag({ path: path.join(staticRoot, file) });
  await page.addScriptTag({ path: path.join(staticRoot, 'js/runtime/gallery-card-component.js') });
  const restyled = async (cards) => {
    const elements = await page.evaluate((count) => {
      const gallery = document.getElementById('albums-scroll');
      gallery.innerHTML = Array.from({ length: count }, (_, index) => buildGalleryCardHtml({ identity: `card-${index}`,
        title: `Fixture album ${index}`, artist: 'Fixture artist', year: '1999', trackCount: 11, lengthDisplay: '44:10',
        sourceCategories: ['main'], displayMode: 'cards', artboxHtml: '<div class="album-artbox"><span></span></div>' })).join('');
      return gallery.querySelectorAll('*').length;
    }, cards);
    await transitionsEnded(page);
    await settled(page);
    await browser.startTracing(page, { categories: ['disabled-by-default-devtools.timeline', 'devtools.timeline'] });
    await page.evaluate(() => openNonAlbumModal({ libraryWide: true }));
    await settled(page);
    const { traceEvents } = JSON.parse((await browser.stopTracing()).toString());
    await page.evaluate(() => closeNonAlbumModal());
    await settled(page);
    return { elements, restyled: traceEvents.filter(event => event.name === 'UpdateLayoutTree')
      .reduce((sum, event) => sum + (event.args?.elementCount || 0), 0) };
  };
  await restyled(0);
  const opening = await restyled(60);
  expect(opening.elements, 'the cards were drawn').toBeGreaterThan(600);
  expect(opening.restyled, `elements restyled beside ${opening.elements} elements of cards`).toBeLessThanOrEqual(RESTYLED_AT_MOST);
  expect(errors).toEqual([]);
});
