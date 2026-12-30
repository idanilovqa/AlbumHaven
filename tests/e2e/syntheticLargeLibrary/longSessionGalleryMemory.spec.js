// Run-only evidence, never merged: which part of the first page carries the difference from main.
// One app and one machine; the page's files are swapped under it (its asset versions follow their content), so every
// version is served by the same server: main's page here is main's styles, scripts and templates.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import { test } from '../support/performanceFixtures.js';

const ROOT = process.cwd();
const MAIN = path.join(ROOT, 'tests', 'e2e', 'first-page-main');
const LIVE = {
  css: path.join(ROOT, 'music_app', 'static', 'css'),
  js: path.join(ROOT, 'music_app', 'static', 'js'),
  templates: path.join(ROOT, 'music_app', 'templates'),
};
const BUNDLE = 'runtime-bundle.js';
// Which parts are main's; [bundle] is part of [js].
const VERSIONS = {
  a_main: { css: true, js: true, bundle: true, templates: true },
  b_d2: {},
  c_main_css: { css: true },
  d_main_html: { templates: true },
  e_main_bundle: { bundle: true },
};
const ROUNDS = 10;
const TRACED = 3;
const PAGE_CATEGORIES = ['devtools.timeline', 'disabled-by-default-devtools.timeline', 'blink', 'loading', 'v8',
  'disabled-by-default-v8.compile', 'blink.user_timing'];
const SPANS = ['ParseHTML', 'ParseAuthorStyleSheet', 'UpdateLayoutTree', 'Layout', 'PrePaint', 'Paint', 'EvaluateScript',
  'v8.compile', 'v8.run', 'FunctionCall', 'MajorGC', 'MinorGC', 'RunTask'];

function filesUnder(directory) {
  return new Map(fs.readdirSync(directory, { recursive: true, withFileTypes: true }).filter((entry) => entry.isFile())
    .map((entry) => {
      const file = path.join(entry.parentPath, entry.name);
      return [path.relative(directory, file), fs.readFileSync(file)];
    }));
}

function median(values) {
  const sorted = values.filter(Number.isFinite).sort((left, right) => left - right);
  const middle = sorted.length >> 1;
  return !sorted.length ? null : sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

function events(buffer) {
  const parsed = JSON.parse(buffer.toString('utf8'));
  return parsed.traceEvents || parsed;
}

// The page's main thread up to its DOMContentLoaded: how long each kind of work took, in ms.
function pageWork(all) {
  const parsing = new Map();
  for (const event of all) {
    if (event.name === 'ParseHTML' && event.ph === 'X') {
      const thread = `${event.pid}:${event.tid}`;
      parsing.set(thread, (parsing.get(thread) || 0) + event.dur);
    }
  }
  const [thread] = [...parsing].sort((left, right) => right[1] - left[1])[0] || [];
  const mine = all.filter((event) => `${event.pid}:${event.tid}` === thread);
  const loaded = Math.max(...mine.filter((event) => event.name === 'domContentLoadedEventEnd').map((event) => event.ts));
  const work = {};
  for (const name of SPANS) {
    const spans = mine.filter((event) => event.ph === 'X' && event.name === name && event.ts <= loaded);
    work[name] = [Math.round(spans.reduce((sum, event) => sum + event.dur, 0) / 100) / 10, spans.length];
  }
  return work;
}

function selectorCosts(all) {
  const costs = new Map();
  for (const event of all) {
    for (const row of event.args?.selector_stats?.selector_timings || []) {
      const cost = costs.get(row.selector) || { us: 0, tried: 0, fast: 0, matched: 0 };
      cost.us += row['elapsed (us)'] || 0;
      cost.tried += row.match_attempts || 0;
      cost.fast += row.fast_reject_count || 0;
      cost.matched += row.match_count || 0;
      costs.set(row.selector, cost);
    }
  }
  const rows = [...costs].map(([selector, cost]) => ({ selector, ...cost }));
  return { selectors: rows.length, us: rows.reduce((sum, row) => sum + row.us, 0),
    has: rows.filter((row) => row.selector.includes(':has(')).reduce((sum, row) => sum + row.us, 0),
    top: rows.sort((left, right) => right.us - left.us).slice(0, 60) };
}

test.use({ longTaskEvidence: false, readsCoverBytes: false });

test('FTC-GALLERY-NAV-036 diagnostic: sustained gallery traversal retains bounded cover objects', async ({
  browser, freshBrowserSession,
}) => {
  test.setTimeout(3000000);
  const own = Object.fromEntries(Object.entries(LIVE).map(([part, directory]) => [part, filesUnder(directory)]));
  const main = Object.fromEntries(Object.keys(LIVE).map((part) => [part, filesUnder(path.join(MAIN, part))]));
  const show = (parts) => {
    for (const [part, directory] of Object.entries(LIVE)) {
      const wanted = new Map(parts[part] ? main[part] : own[part]);
      if (part === 'js' && !parts.js) wanted.set(BUNDLE, (parts.bundle ? main : own).js.get(BUNDLE));
      // A style file only Delivery 2 has stays as an empty one while its page still asks for it.
      if (part === 'css' && parts.css && !parts.templates) {
        for (const file of own.css.keys()) if (!wanted.has(file)) wanted.set(file, Buffer.from('/* empty */\n'));
      }
      const present = filesUnder(directory);
      for (const [file, content] of wanted) {
        if (present.get(file)?.equals(content)) continue;
        fs.mkdirSync(path.dirname(path.join(directory, file)), { recursive: true });
        fs.writeFileSync(path.join(directory, file), content);
      }
      for (const file of present.keys()) if (!wanted.has(file)) fs.rmSync(path.join(directory, file));
    }
  };
  const load = async (categories = null) => {
    const session = await freshBrowserSession.create();
    try {
      if (categories) await browser.startTracing(undefined, { categories });
      let marks;
      try {
        await session.page.goto('/?surface=albums');
        await session.galleryActions.galleryPage.waitForFirstDecodedVisibleCover({ timeout: 30000 });
        const covers = await session.galleryActions.galleryPage.readDecodedVisibleCovers();
        const paint = await session.galleryActions.galleryPage.readFirstGalleryCoverPaint(covers.sources);
        // parity-check: allow-read-only-measurement-evaluate -- reads the browser's own timings
        marks = await session.page.evaluate(async () => {
          const buffered = (type) => new Promise((resolve) => {
            const found = [];
            new PerformanceObserver((list) => found.push(...list.getEntries())).observe({ type, buffered: true });
            setTimeout(() => resolve(found), 60);
          });
          const frames = await buffered('long-animation-frame');
          const nav = performance.getEntriesByType('navigation')[0];
          const files = performance.getEntriesByType('resource').filter((entry) => entry.name.includes('/static/'));
          const css = files.filter((entry) => entry.name.includes('.css'));
          const bundle = files.find((entry) => entry.name.includes('/runtime-bundle.js'));
          const end = (rows) => Math.max(0, ...rows.map((entry) => entry.responseEnd));
          return {
            version: new URL(bundle.name).search, htmlBytes: nav.decodedBodySize,
            cssBytes: css.reduce((sum, entry) => sum + entry.decodedBodySize, 0), bundleBytes: bundle.decodedBodySize,
            requests: files.length, firstByte: nav.responseStart, htmlEnd: nav.responseEnd, cssEnd: end(css),
            bundleEnd: bundle.responseEnd, domInteractive: nav.domInteractive,
            domContentLoaded: nav.domContentLoadedEventEnd,
            firstPaint: performance.getEntriesByName('first-paint')[0]?.startTime ?? null,
            firstLayoutStart: frames[0]?.styleAndLayoutStart || null,
            firstLayoutMs: frames[0]?.styleAndLayoutStart
              ? frames[0].startTime + frames[0].duration - frames[0].styleAndLayoutStart : null,
          };
        });
        marks.cover = paint?.renderTime ?? null;
      } finally {
        if (categories) marks = { marks, trace: events(await browser.stopTracing()) };
      }
      return marks;
    } finally {
      await session.context.close();
    }
  };
  const print = (label, value) => console.log(`FIRST-PAGE ${label} ${JSON.stringify(value)}`);
  // Swapped in, then loaded once unmeasured: the server reads, versions and compresses the new files then.
  const settle = async (name) => {
    show(VERSIONS[name]);
    await new Promise((resolve) => { setTimeout(resolve, 1500); });
    return (await load()).version;
  };
  const measured = Object.fromEntries(Object.keys(VERSIONS).map((name) => [name, []]));
  const failures = [];
  const attempt = async (label, work) => {
    try {
      await work();
    } catch (error) {
      failures.push(label);
      print(`FAILED ${label}`, String(error?.message || error).slice(0, 600));
    }
  };
  print('machine', { cpu: os.cpus()[0]?.model, cores: os.cpus().length });
  try {
    const names = Object.keys(VERSIONS);
    for (let round = 0; round < ROUNDS; round += 1) {
      const turned = names.map((_name, index) => names[(index + round) % names.length]);
      for (const name of round % 2 ? turned.reverse() : turned) {
        await attempt(`${name} ${round}`, async () => {
          const version = await settle(name);
          const marks = await load();
          if (marks.version !== version) throw new Error('The files changed between the two loads.');
          measured[name].push(marks);
          print(`load ${name} ${round}`, marks);
        });
      }
    }
    for (const name of names) {
      const keys = Object.keys(measured[name][0] || {}).filter((key) => key !== 'version');
      print(`median ${name}`, { loads: measured[name].length, versions: new Set(measured[name].map((row) => row.version)).size,
        ...Object.fromEntries(keys.map((key) => [key, Math.round(median(measured[name].map((row) => row[key])) * 10) / 10])) });
    }
    for (let round = 0; round < TRACED; round += 1) {
      for (const name of round % 2 ? [...names].reverse() : names) {
        await attempt(`trace ${name} ${round}`, async () => {
          await settle(name);
          print(`work ${name} ${round}`, pageWork((await load(PAGE_CATEGORIES)).trace));
        });
      }
    }
    for (const name of ['a_main', 'b_d2', 'b_d2', 'a_main']) {
      await attempt(`selectors ${name}`, async () => {
        await settle(name);
        print(`selectors ${name}`, selectorCosts((await load([...PAGE_CATEGORIES, 'disabled-by-default-blink.debug'])).trace));
      });
    }
  } finally {
    show(VERSIONS.b_d2);
  }
  if (failures.length) throw new Error(`Not measured: ${failures.join(', ')}`);
});
