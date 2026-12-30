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
const TREE = 'navigation-tree.js';
const BEFORE_FIX = path.join(ROOT, 'tests', 'e2e', 'first-page-before-fix', TREE);
// Which parts are main's; [bundle] is part of [js], [scripts] is every other script the two have in common.
const VERSIONS = {
  a_main: { css: true, js: true, bundle: true, templates: true },
  b_d2: {},
  // The control: Delivery 2 as it was before its text segmenter waited for the first path that is cut.
  b_before_fix: { beforeFix: true },
  f_main_scripts: { scripts: true },
  g_main_scripts_and_bundle: { scripts: true, bundle: true },
  h_main_css_and_html: { css: true, templates: true },
};
const ROUNDS = 25;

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

test.use({ longTaskEvidence: false, readsCoverBytes: false });

test('FTC-GALLERY-NAV-036 diagnostic: sustained gallery traversal retains bounded cover objects', async ({
  playwright, browserName, channel, launchOptions, headless, freshBrowserSession,
}) => {
  test.setTimeout(3000000);
  const own = Object.fromEntries(Object.entries(LIVE).map(([part, directory]) => [part, filesUnder(directory)]));
  const main = Object.fromEntries(Object.keys(LIVE).map((part) => [part, filesUnder(path.join(MAIN, part))]));
  const show = (parts) => {
    for (const [part, directory] of Object.entries(LIVE)) {
      const wanted = new Map(parts[part] ? main[part] : own[part]);
      if (part === 'js' && parts.scripts) {
        for (const [file, content] of main.js) if (file !== BUNDLE && wanted.has(file)) wanted.set(file, content);
      }
      if (part === 'js' && !parts.js) wanted.set(BUNDLE, (parts.bundle ? main : own).js.get(BUNDLE));
      // A style file only Delivery 2 has stays as an empty one while its page still asks for it.
      if (part === 'css' && parts.css && !parts.templates) {
        for (const file of own.css.keys()) if (!wanted.has(file)) wanted.set(file, Buffer.from('/* empty */\n'));
      }
      if (part === 'js' && parts.beforeFix) wanted.set(TREE, fs.readFileSync(BEFORE_FIX));
      const present = filesUnder(directory);
      for (const [file, content] of wanted) {
        if (present.get(file)?.equals(content)) continue;
        fs.mkdirSync(path.dirname(path.join(directory, file)), { recursive: true });
        fs.writeFileSync(path.join(directory, file), content);
      }
      for (const file of present.keys()) if (!wanted.has(file)) fs.rmSync(path.join(directory, file));
    }
  };
  // Every load is the first one of a browser process just started, as a visit's first page is.
  const load = async () => {
    const browser = await playwright[browserName].launch({ ...launchOptions, channel, headless });
    try {
      const session = await freshBrowserSession.create({ browser });
      const devtools = await session.context.newCDPSession(session.page);
      // A system without a clock of processor time gives the tasks' plain duration instead, and each load says so.
      const clock = await devtools.send('Performance.enable', { timeDomain: 'threadTicks' }).then(() => 'processor',
        () => devtools.send('Performance.enable').then(() => 'plain'));
      await session.page.goto('/?surface=albums', { waitUntil: 'domcontentloaded' });
      // The work of the page's main thread up to here, in ms: by the processor's clock, waiting for a busy machine is not in it.
      const { metrics } = await devtools.send('Performance.getMetrics');
      const spent = Object.fromEntries(metrics.map(({ name, value }) => [name, value * 1000]));
      await session.galleryActions.galleryPage.waitForFirstDecodedVisibleCover({ timeout: 30000 });
      const covers = await session.galleryActions.galleryPage.readDecodedVisibleCovers();
      const paint = await session.galleryActions.galleryPage.readFirstGalleryCoverPaint(covers.sources);
      // parity-check: allow-read-only-measurement-evaluate -- reads the browser's own timings
      const marks = await session.page.evaluate(async () => {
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
      marks.clock = clock;
      for (const name of ['TaskDuration', 'ScriptDuration', 'LayoutDuration', 'RecalcStyleDuration']) marks[name] = spent[name];
      return marks;
    } finally {
      await browser.close();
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
      const keys = Object.keys(measured[name][0] || {}).filter((key) => !['version', 'clock'].includes(key));
      print(`median ${name}`, { loads: measured[name].length, versions: new Set(measured[name].map((row) => row.version)).size,
        ...Object.fromEntries(keys.map((key) => [key, Math.round(median(measured[name].map((row) => row[key])) * 10) / 10])) });
    }
  } finally {
    show(VERSIONS.b_d2);
  }
  if (failures.length) throw new Error(`Not measured: ${failures.join(', ')}`);
});
