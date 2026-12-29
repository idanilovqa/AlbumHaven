// Evidence only, never merged. Main's page code, this commit's, and this commit's without one suspect each redraw the
// same views of the running app in turn, in one browser. Every version gets this app's pages and answers; only its
// scripts and styles differ, all served from disk here. node probePairedRedraw.cjs (settings in PROBE_*).
const path = require('node:path'); const fs = require('node:fs');

const TIMED = Number(process.env.PROBE_TIMED || 16);
const MODES = [...Array(1).fill('warm'), ...Array(TIMED).fill('timed'), ...Array(5).fill('trace'), ...Array(5).fill('profile'), ...Array(2).fill('selectors')];
const DEADLINE = Date.now() + Number(process.env.PROBE_MINUTES || 32) * 60000;
const TRACE = ['devtools.timeline', 'disabled-by-default-devtools.timeline', 'v8.execute', 'v8', 'blink.user_timing'];
const GROUPS = {
  script: /^(FunctionCall|EvaluateScript|v8\.callFunction|v8\.run|TimerFire|FireAnimationFrame|FireIdleCallback|EventDispatch|RunMicrotasks|XHR.*|V8\.Execute.*)$/,
  compile: /ompile/, gc: /GC/,
  style: /^(UpdateLayoutTree|RecalculateStyles|InvalidateLayout|ScheduleStyleRecalculation|StyleRecalc.*|ParseAuthorStyleSheet)$/,
  layout: /^(Layout|HitTest|IntersectionObserverController::computeIntersections)$/,
  paint: /^(PrePaint|Paint|PaintImage|Layerize|Commit|UpdateLayer|UpdateLayerTree|CompositeLayers|Decode.*|RasterTask)$/,
  html: /^ParseHTML$/,
};

const median = (list) => { const s = [...list].sort((a, b) => a - b); return s.length ? (s[(s.length - 1) >> 1] + s[s.length >> 1]) / 2 : NaN; };
const at = (list, share) => { const s = [...list].sort((a, b) => a - b); return s[Math.min(s.length - 1, Math.floor(share * s.length))]; };
const round = (value) => Math.round(value * 10) / 10;

function changed(source, from, to, expected) {
  const parts = source.split(from);
  if (parts.length - 1 !== expected) throw new Error(`expected ${expected} of ${from}, found ${parts.length - 1}`);
  return parts.join(to);
}
function versions(main, ours) {
  const css = (file, text) => (file.endsWith('css/runtime/alert-components.css')
    ? changed(text, '.album-card:has(.album-card__artbox-trigger:focus-visible)', '.probe-off', 2) : text);
  const marks = (file, text) => (file.endsWith('js/runtime-bundle.js')
    ? changed(changed(text, 'class="gallery-card__artist" data-hover-label>', 'class="gallery-card__artist">', 1),
      'aria-label="${escapeHtml(named)}" data-hover-label', 'aria-label="${escapeHtml(named)}"', 1) : text);
  return [
    { name: 'main', root: main }, { name: 'ours', root: ours },
    { name: 'ours-no-has', root: ours, edit: css }, { name: 'ours-no-marks', root: ours, edit: marks },
  ];
}

// Main-thread time by kind, each event without its children; and what the style and layout passes had to do.
function readTrace(events) {
  const mains = new Set(events.filter((e) => e.name === 'thread_name' && e.args?.name === 'CrRendererMain').map((e) => `${e.pid}:${e.tid}`));
  const threads = {};
  for (const e of events) if (e.ph === 'X' && mains.has(`${e.pid}:${e.tid}`)) (threads[`${e.pid}:${e.tid}`] ||= []).push(e);
  const busiest = Object.values(threads).sort((a, b) => b.length - a.length)[0] || [];
  busiest.sort((a, b) => a.ts - b.ts || (b.dur || 0) - (a.dur || 0));
  const sum = { script: 0, compile: 0, gc: 0, style: 0, layout: 0, paint: 0, html: 0, styled: 0, stylePasses: 0, layoutPasses: 0, laidOut: 0 };
  const open = [];
  const close = (e) => { const own = ((e.dur || 0) - e.inner) / 1000; const kind = Object.keys(GROUPS).find((k) => GROUPS[k].test(e.name)); if (kind) sum[kind] += own; };
  for (const e of busiest) {
    e.inner = 0;
    while (open.length && open.at(-1).ts + (open.at(-1).dur || 0) <= e.ts) close(open.pop());
    if (open.length) open.at(-1).inner += e.dur || 0;
    open.push(e);
    if (e.name === 'UpdateLayoutTree') { sum.stylePasses += 1; sum.styled += e.args?.elementCount || 0; }
    if (e.name === 'Layout') { sum.layoutPasses += 1; sum.laidOut += e.args?.beginData?.dirtyObjects || 0; }
  }
  while (open.length) close(open.pop());
  return sum;
}
function readSelectors(events) {
  const by = {};
  for (const e of events) for (const t of e.args?.selector_stats?.selector_timings || []) {
    const entry = by[t.selector] ||= [0, 0]; entry[0] += (t['elapsed (us)'] || 0) / 1000; entry[1] += t.match_attempts || 0;
  }
  return by;
}
// Own time and time with callees, per function, in ms.
function readProfile(profile) {
  const nodes = new Map(profile.nodes.map((n) => [n.id, { ...n, own: 0 }]));
  profile.samples.forEach((id, i) => { nodes.get(id).own += (profile.timeDeltas[i] || 0) / 1000; });
  const label = (n) => `${n.callFrame.functionName || '(anonymous)'} ${path.basename(n.callFrame.url || '').split('?')[0]}`.trim();
  const own = {}; const total = {};
  const walk = (id, above) => {
    const n = nodes.get(id); const name = label(n); const outer = !above.has(name);
    const inside = outer ? new Set(above).add(name) : above; let all = n.own;
    for (const child of n.children || []) all += walk(child, inside);
    own[name] = (own[name] || 0) + n.own; if (outer) total[name] = (total[name] || 0) + all;
    return all;
  };
  walk(profile.nodes[0].id, new Set());
  return { own, total };
}

// Runs in the page: armed before the action, it takes the action's own event as the start and ends two frames after
// the wanted view stands drawn.
function arm(want) {
  const probe = window.__probe = { requests: performance.getEntriesByType('resource').length };
  const begin = (event) => { if (event.type === 'keydown' && event.key !== 'Enter') return; probe.start ??= event.timeStamp; };
  for (const type of ['keydown', 'pointerdown']) window.addEventListener(type, begin, { capture: true });
  const frame = () => new Promise((resolve) => { requestAnimationFrame(() => resolve()); });
  probe.done = (async () => {
    const end = performance.now() + 20000; let shownAt;
    for (;;) {
      await frame();
      const view = state.view || {};
      const shown = String(view.selected_artist || '').trim() === want.artist && (want.query === undefined || String(view.query || '').trim() === want.query)
        && !state.busy && !state.ui?.activeViewRequestUrl && !state.ui?.pendingViewRequest
        && document.querySelector('#artist-groups .album-card');
      const answer = performance.getEntriesByType('resource').slice(probe.requests)
        .filter((entry) => new URL(entry.name).pathname === '/view-data' && entry.responseEnd > 0).at(-1);
      shownAt = probe.start !== undefined && shown ? shownAt ?? performance.now() : undefined;
      // A view the page already held asks for nothing: it counts from the action itself.
      if (shownAt !== undefined && (answer || performance.now() > shownAt + 1500)) {
        const drawn = shownAt; await frame(); await frame(); const painted = answer ? performance.now() : drawn;
        const count = (selector) => document.querySelectorAll(`#artist-groups ${selector}`).length;
        return {
          asked: answer ? 1 : 0, toRequest: answer ? answer.startTime - probe.start : 0, server: answer ? answer.responseEnd - answer.startTime : 0,
          answerToDrawn: drawn - (answer?.responseEnd ?? probe.start), answerToPainted: painted - (answer?.responseEnd ?? probe.start), whole: painted - probe.start,
          cards: count('.album-card'), covers: count('.album-card img'), genres: count('[data-metadata-pill-list]'),
          editions: count('.gallery-card__edition'), warnings: count('.gallery-source-action--duplicate, .small-alert--glyph'),
          marks: count('[data-hover-label]'), sections: count('[data-virtual-section-key]'), nodes: document.querySelectorAll('*').length,
        };
      }
      if (performance.now() > end) throw new Error(`view not shown: ${JSON.stringify({ want, start: probe.start, artist: view.selected_artist, query: view.query, busy: state.busy, answer: Boolean(answer) })}`);
    }
  })();
  probe.done.catch(() => {});
}
// One wheel: from its event to the frame in which the grid has drawn for the new position.
function armWheel() {
  const scroll = document.getElementById('albums-scroll'); const from = scroll.scrollTop; let start;
  scroll.addEventListener('wheel', (event) => { start = event.timeStamp; }, { once: true, passive: true });
  window.__wheel = (async () => {
    const end = performance.now() + 3000;
    while (performance.now() < end) {
      await new Promise((resolve) => { requestAnimationFrame(() => resolve()); });
      const grid = globalThis.__ALBUM_HAVEN_VIRTUAL_GRID__; const owner = Number(grid?.latestScroll?.renderRafOwner || 0);
      if (start !== undefined && scroll.scrollTop > from + 1 && owner && Number(grid.latestRender?.renderRafOwner || 0) === owner
        && Math.abs(Number(grid.latestRender.viewportTop) - scroll.scrollTop) <= 2) return performance.now() - start;
    }
    return null;
  })();
}

async function run() {
  const { chromium } = require('@playwright/test');
  const { main, ours, base, storage, out, launch } = JSON.parse(fs.readFileSync(process.env.PROBE_SETTINGS, 'utf8'));
  const browser = await chromium.launch({ headless: true, ...launch });
  const all = versions(main, ours); const draws = [];
  const kinds = { '.js': 'text/javascript', '.css': 'text/css' };
  for (const v of all) {
    const context = await browser.newContext({ baseURL: base, viewport: { width: 1440, height: 960 }, serviceWorkers: 'block', storageState: storage });
    v.page = await context.newPage(); v.errors = new Set(); v.missing = new Set(); v.failed = 0;
    v.page.on('pageerror', (error) => v.errors.add(error.message.slice(0, 200)));
    const files = new Map();
    await context.route((url) => url.pathname.startsWith('/static/') && /\.(js|css)$/.test(url.pathname), (route) => {
      const file = new URL(route.request().url()).pathname.slice(1);
      if (!files.has(file)) {
        const disk = path.join(v.root, 'music_app', file); let text = '';
        if (fs.existsSync(disk)) { text = fs.readFileSync(disk, 'utf8').replace(/\r\n/g, '\n'); if (v.edit) text = v.edit(file, text); } else v.missing.add(file);
        files.set(file, text);
      }
      return route.fulfill({ contentType: kinds[path.extname(file)], body: files.get(file) });
    });
    v.cdp = await context.newCDPSession(v.page); await v.cdp.send('Performance.enable'); await v.cdp.send('Profiler.enable');
    await v.cdp.send('Profiler.setSamplingInterval', { interval: 100 });
  }
  const metrics = async (v) => Object.fromEntries((await v.cdp.send('Performance.getMetrics')).metrics.map((m) => [m.name, m.value]));
  const cost = (a, b) => ({
    script: (b.ScriptDuration - a.ScriptDuration) * 1000, style: (b.RecalcStyleDuration - a.RecalcStyleDuration) * 1000,
    layout: (b.LayoutDuration - a.LayoutDuration) * 1000, task: (b.TaskDuration - a.TaskDuration) * 1000,
    stylePasses: b.RecalcStyleCount - a.RecalcStyleCount, layoutPasses: b.LayoutCount - a.LayoutCount,
  });
  const watched = async (v, mode, act) => {
    if (mode === 'trace') await browser.startTracing(v.page, { categories: TRACE });
    if (mode === 'selectors') await browser.startTracing(v.page, { categories: [...TRACE, 'disabled-by-default-blink.debug'] });
    if (mode === 'profile') await v.cdp.send('Profiler.start');
    let result; const extra = {};
    try { result = await act(); } finally {
      if (mode === 'trace' || mode === 'selectors') {
        const { traceEvents } = JSON.parse((await browser.stopTracing()).toString());
        if (mode === 'trace') extra.trace = readTrace(traceEvents); else extra.selectors = readSelectors(traceEvents);
      }
      if (mode === 'profile') extra.profile = readProfile((await v.cdp.send('Profiler.stop')).profile);
    }
    return { ...result, ...extra };
  };
  const view = (v, mode, want, act) => watched(v, mode, async () => {
    await v.page.evaluate(arm, want); const before = await metrics(v);
    await act();
    const seen = await v.page.evaluate(() => window.__probe.done);
    await v.page.waitForTimeout(250);
    if (seen.cards < 1) throw new Error(`no cards drawn: ${JSON.stringify(seen)}`);
    return { ...seen, ...cost(before, await metrics(v)) };
  });
  const draw = async (v, mode) => {
    const { page } = v;
    await page.goto('/', { waitUntil: 'load' });
    await page.waitForFunction(() => typeof state !== 'undefined' && state.view && !state.busy && !state.ui?.activeViewRequestUrl
      && document.querySelector('#artist-groups .album-card') && document.querySelector('#sidebar-list [data-sidebar-artist]'), null, { timeout: 30000 });
    await page.waitForTimeout(1200);
    const input = page.locator('#search-input'); await input.click(); await input.fill('Neal Morse');
    const search = await view(v, mode, { artist: 'Neal Morse', query: 'Neal Morse' }, () => input.press('Enter'));
    const box = await page.locator('#albums-scroll').boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    const wheel = await watched(v, mode, async () => {
      const before = await metrics(v); const steps = [];
      for (let i = 0; i < 4; i += 1) {
        await page.evaluate(armWheel); await page.mouse.wheel(0, 566); steps.push(await page.evaluate(() => window.__wheel)); await page.waitForTimeout(60);
      }
      return { step1: steps[0], step2: steps[1], step3: steps[2], step4: steps[3], ...cost(before, await metrics(v)) };
    });
    const row = page.locator('[data-sidebar-artist="Cosmic Cathedral"]').first(); await row.waitFor({ state: 'visible', timeout: 10000 });
    const tree = await view(v, mode, { artist: 'Cosmic Cathedral' }, () => row.click({ noWaitAfter: true }));
    return { search, wheel, tree };
  };

  for (let i = 0; i < MODES.length && Date.now() < DEADLINE; i += 1) {
    const order = all.map((_, n) => all[(n + i) % all.length]); if (i % 2) order.reverse();
    const together = {};
    for (const v of order) {
      if (v.failed >= 4) continue;
      try { together[v.name] = await draw(v, MODES[i]); v.failed = 0; } catch (error) { v.failed += 1; console.log(`draw ${i} ${MODES[i]} ${v.name} failed: ${String(error.message).slice(0, 700)}`); }
    }
    console.log(`round ${i + 1}/${MODES.length} ${MODES[i]}: cards ${order.map((v) => `${v.name} ${together[v.name]?.search.cards ?? '-'}+${together[v.name]?.tree.cards ?? '-'}`).join(', ')}`);
    draws.push({ mode: MODES[i], order: order.map((v) => v.name), ...together });
  }
  fs.mkdirSync(path.dirname(out), { recursive: true }); fs.writeFileSync(out, JSON.stringify(draws));
  for (const v of all) console.log(`${v.name}: page errors ${JSON.stringify([...v.errors])}, files it has not ${JSON.stringify([...v.missing])}`);
  await browser.close();
  report(draws, all.map((v) => v.name));
}

function report(draws, names) {
  const of = (mode) => draws.filter((d) => d.mode === mode && names.every((name) => d[name]));
  const first = of('timed')[0];
  if (first) for (const name of names) console.log(`${name}: first timed draw ${JSON.stringify({ search: first[name].search, tree: first[name].tree })}`);
  const line = (rows, stage, key, read) => {
    const values = Object.fromEntries(names.map((name) => [name, rows.map((d) => read(d[name][stage])).map(Number)]));
    const cells = names.map((name) => `${name} ${round(median(values[name]))} [${round(at(values[name], 0.25))}-${round(at(values[name], 0.75))}]`);
    const against = (a, b) => { const gaps = values[a].map((x, i) => x - values[b][i]); return `${a}-${b} ${round(median(gaps))} (more in ${gaps.filter((g) => g > 0).length}/${gaps.length})`; };
    console.log(`  ${key.padEnd(16)} ${cells.join(' | ')} || ${[against('ours', 'main'), against('ours', 'ours-no-has'), against('ours', 'ours-no-marks')].join(' | ')}`);
  };
  const timed = of('timed'); const traced = of('trace');
  for (const stage of ['search', 'wheel', 'tree']) {
    if (timed.length) {
      console.log(`== ${stage}: ${timed.length} timed draws each, ms (or counts), median [middle half] || paired differences`);
      const keys = Object.keys(timed[0].main[stage]);
      for (const key of keys) line(timed, stage, key, (x) => x[key]);
    }
    if (traced.length) {
      console.log(`== ${stage}: ${traced.length} traced draws each, main thread by kind`);
      for (const key of Object.keys(traced[0].main[stage].trace)) line(traced, stage, key, (x) => x.trace[key]);
    }
    const profiled = of('profile');
    for (const part of profiled.length ? ['own', 'total'] : []) {
      const mean = (name, fn) => profiled.reduce((sum, d) => sum + (d[name][stage].profile[part][fn] || 0), 0) / profiled.length;
      const functions = [...new Set(profiled.flatMap((d) => ['main', 'ours'].flatMap((name) => Object.keys(d[name][stage].profile[part]))))];
      const table = functions.map((fn) => [fn, mean('main', fn), mean('ours', fn)]).sort((a, b) => Math.abs(b[2] - b[1]) - Math.abs(a[2] - a[1])).slice(0, 28);
      console.log(`== ${stage}: script by function, ${part === 'own' ? 'own time' : 'with callees'}, mean ms of ${profiled.length} profiled draws, largest gaps first`);
      for (const [fn, a, b] of table) console.log(`  ${fn.padEnd(58)} main ${round(a)} ours ${round(b)} gap ${round(b - a)}`);
    }
    const styled = of('selectors');
    if (styled.length) {
      const mean = (name, s, n) => styled.reduce((sum, d) => sum + (d[name][stage].selectors[s]?.[n] || 0), 0) / styled.length;
      const all = [...new Set(styled.flatMap((d) => ['main', 'ours'].flatMap((name) => Object.keys(d[name][stage].selectors))))];
      const whole = (name) => round(all.reduce((sum, s) => sum + mean(name, s, 0), 0));
      console.log(`== ${stage}: style by selector, mean ms of ${styled.length} draws, main ${whole('main')} ours ${whole('ours')}, largest gaps first`);
      for (const s of all.sort((x, y) => Math.abs(mean('ours', y, 0) - mean('main', y, 0)) - Math.abs(mean('ours', x, 0) - mean('main', x, 0))).slice(0, 20)) {
        console.log(`  main ${mean('main', s, 0).toFixed(2)} ours ${mean('ours', s, 0).toFixed(2)} tries ${Math.round(mean('main', s, 1))}/${Math.round(mean('ours', s, 1))} ${s.slice(0, 200)}`);
      }
    }
  }
}

module.exports = { readTrace, readProfile, readSelectors, report, versions, arm, armWheel };
if (require.main === module) run().catch((error) => { console.error(error); process.exit(1); });
