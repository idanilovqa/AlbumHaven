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
// Which parts are main's; [bundle] is part of [js], [scripts] is every other script the two have in common.
const VERSIONS = {
  a_main: { css: true, js: true, bundle: true, templates: true },
  b_d2: {},
  f_main_scripts: { scripts: true },
  g_main_scripts_and_bundle: { scripts: true, bundle: true },
};
const ROUNDS = 16;
const PROFILES = path.join(ROOT, 'test-results', 'regression-gates', 'pictures', 'first-page-profiles.json');
const SAMPLE_MICROSECONDS = 100;

// The source file each line of a bundle came from.
function bundleModules(content) {
  let module = BUNDLE;
  return content.toString('utf8').split('\n').map((line) => {
    if (line.startsWith('// BEGIN ')) module = path.basename(line.slice(9).trim());
    return module;
  });
}

// Milliseconds up to `until` (the profile's clock): each function's own (`self`), and with what it called (`total`,
// once per stack), and each source file's own.
function readProfile(profile, until, modules) {
  const nodes = new Map(profile.nodes.map((node) => [node.id, node]));
  const parents = new Map(profile.nodes.flatMap((node) => (node.children || []).map((child) => [child, node.id])));
  const places = new Map();
  const place = (id) => {
    if (!places.has(id)) {
      const { functionName, url, lineNumber } = nodes.get(id).callFrame;
      const file = path.basename(url.split('?')[0]);
      const source = file === BUNDLE ? modules[lineNumber] || file : file || '-';
      const above = parents.get(id);
      const name = functionName || (above && url ? `(in ${nodes.get(above).callFrame.functionName || 'top'})` : '(top)');
      places.set(id, { source, key: `${name} ${source}` });
    }
    return places.get(id);
  };
  if (!(until > profile.startTime && until < profile.endTime)) throw new Error('The page was not ready within the profile.');
  const result = { self: {}, total: {}, file: {} };
  const add = (map, key, value) => { map[key] = (map[key] || 0) + value; };
  let at = profile.startTime;
  profile.samples.forEach((id, index) => {
    at += profile.timeDeltas[index];
    const next = profile.timeDeltas[index + 1];
    if (at > until || !(next > 0)) return;
    const ms = next / 1000;
    add(result.self, place(id).key, ms);
    add(result.file, place(id).source, ms);
    const seen = new Set();
    for (let node = id; node; node = parents.get(node)) seen.add(place(node).key);
    seen.forEach((key) => add(result.total, key, ms));
  });
  return result;
}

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
  const load = async (modules = null) => {
    const browser = await playwright[browserName].launch({ ...launchOptions, channel, headless });
    try {
      const session = await freshBrowserSession.create({ browser });
      const devtools = await session.context.newCDPSession(session.page);
      // A system without a clock of processor time gives the tasks' plain duration instead, and each load says so.
      const clock = await devtools.send('Performance.enable', { timeDomain: 'threadTicks' }).then(() => 'processor',
        () => devtools.send('Performance.enable').then(() => 'plain'));
      if (modules) {
        // A small file of the same server first: the page then loads in the process the profile was started in.
        await session.page.goto('/static/css/scrollbar.css');
        await devtools.send('Profiler.enable');
        await devtools.send('Profiler.setSamplingInterval', { interval: SAMPLE_MICROSECONDS });
        await devtools.send('Profiler.start');
      }
      await session.page.goto('/?surface=albums', { waitUntil: 'domcontentloaded' });
      // The work of the page's main thread up to here, in ms: by the processor's clock, waiting for a busy machine is not in it.
      const { metrics } = await devtools.send('Performance.getMetrics');
      const spent = Object.fromEntries(metrics.map(({ name, value }) => [name, value * 1000]));
      const profiled = modules ? readProfile((await devtools.send('Profiler.stop')).profile, spent.DomContentLoaded * 1000, modules) : null;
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
      if (profiled) marks.profiled = profiled;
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
  const modules = Object.fromEntries(Object.entries(VERSIONS).map(([name, parts]) => [
    name, bundleModules((parts.js || parts.bundle ? main : own).js.get(BUNDLE))]));
  const profiles = Object.fromEntries(Object.keys(VERSIONS).map((name) => [name, {}]));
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
          const { profiled, ...marks } = await load(modules[name]);
          if (!Object.keys(profiled.file).some((file) => file.startsWith('virtual-artist-grid'))) throw new Error('The profile holds no page.');
          if (marks.version !== version) throw new Error('The files changed between the two loads.');
          measured[name].push(marks);
          profiles[name][round] = profiled;
          print(`load ${name} ${round}`, marks);
        });
      }
    }
    fs.mkdirSync(path.dirname(PROFILES), { recursive: true });
    fs.writeFileSync(PROFILES, JSON.stringify(profiles));
    // The bundle alone: both versions have main's other scripts. The median of the rounds' differences, in ms.
    const [ours, mains] = [profiles.f_main_scripts, profiles.g_main_scripts_and_bundle];
    const rounds = Object.keys(ours).filter((round) => mains[round]);
    for (const kind of ['file', 'self', 'total']) {
      const keys = new Set(rounds.flatMap((round) => [...Object.keys(ours[round][kind]), ...Object.keys(mains[round][kind])]));
      const rows = [...keys].map((key) => {
        const differences = rounds.map((round) => (ours[round][kind][key] || 0) - (mains[round][kind][key] || 0));
        return [key, Math.round(median(differences) * 100) / 100, differences.filter((value) => value > 0).length];
      }).sort((left, right) => right[1] - left[1]);
      rows.slice(0, 40).forEach((row) => print(`bundle ${kind}`, row));
      rows.slice(-8).forEach((row) => print(`bundle ${kind} less`, row));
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
