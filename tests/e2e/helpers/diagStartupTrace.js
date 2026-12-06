// THROWAWAY diagnostic (not for main): traces app startup navigations and prints the long
// renderer main-thread tasks with their nested events, to name unattributed long-frame time.
const CATEGORIES = [
  'toplevel', 'devtools.timeline', 'disabled-by-default-devtools.timeline', 'v8', 'v8.execute',
  'blink', 'loading', 'disabled-by-default-v8.gc', 'blink.user_timing', 'netlog', 'renderer.scheduler',
  'disabled-by-default-devtools.timeline.frame', 'benchmark', 'navigation', 'fonts', 'disabled-by-default-fonts', 'cppgc', 'disabled-by-default-cppgc', 'blink_gc', 'disabled-by-default-blink_gc', 'v8.gc',
];

async function readStream(cdp, handle) {
  let out = '';
  for (;;) {
    const chunk = await cdp.send('IO.read', { handle, size: 1 << 20 });
    out += chunk.base64Encoded ? Buffer.from(chunk.data, 'base64').toString('utf8') : chunk.data;
    if (chunk.eof) break;
  }
  await cdp.send('IO.close', { handle });
  return out;
}

function summarize(trace, label) {
  const events = Array.isArray(trace) ? trace : trace.traceEvents;
  const threadNames = new Map();
  for (const e of events) {
    if (e.ph === 'M' && e.name === 'thread_name') threadNames.set(`${e.pid}:${e.tid}`, e.args?.name);
  }
  const navStart = events.find((e) => e.name === 'navigationStart' && e.args?.data?.isLoadingMainFrame
    && /^http/.test(e.args?.data?.documentLoaderURL || ''));
  const pid = navStart?.pid;
  const mains = [...threadNames].filter(([key, name]) => name === 'CrRendererMain' && (!pid || key.startsWith(`${pid}:`)));
  const lines = [`[diag-trace ${label}] navStart pid=${pid} mains=${mains.map(([k]) => k).join(',')}`];
  const t0 = navStart?.ts || 0;
  const ms = (us) => Math.round(us / 1000);
  for (const [key] of mains) {
    const thread = events.filter((e) => `${e.pid}:${e.tid}` === key && e.ph === 'X' && Number.isFinite(e.dur));
    const tasks = thread.filter((e) => /RunTask|ThreadControllerImpl::RunTask|ThreadPool_RunTask/.test(e.name) && e.dur > 80000 && e.ts >= t0);
    const outer = tasks.filter((t) => !tasks.some((o) => o !== t && o.ts <= t.ts && o.ts + o.dur >= t.ts + t.dur && (o.ts < t.ts || o.dur > t.dur)));
    for (const task of outer.slice(0, 6)) {
      lines.push(`[diag-trace ${label}] TASK ${task.name} start=${ms(task.ts - t0)} dur=${ms(task.dur)} src=${JSON.stringify(task.args?.src_func || task.args?.src || '')}`);
      const inner = thread.filter((e) => e !== task && e.ts >= task.ts && e.ts + e.dur <= task.ts + task.dur + 1 && e.dur >= 10000);
      for (const e of inner.slice(0, 60)) {
        const d = e.args?.data || e.args?.beginData || {};
        const detail = [d.url, d.functionName, d.type, d.frame && '', d.stackTrace?.[0]?.functionName, e.args?.type, e.args?.usedHeapSizeBefore, e.args?.data?.usedHeapSizeBefore, e.args?.epoch, e.args?.forced]
          .filter((v) => v !== undefined && v !== null && v !== '').map(String).join(' ').slice(0, 160);
        lines.push(`[diag-trace ${label}]   +${ms(e.ts - task.ts)} ${ms(e.dur)}ms ${e.cat} ${e.name} ${detail}`);
      }
    }
  }
  // Font events on every thread and process, with their arguments, to name the family being matched.
  const fontEvents = events.filter((e) => /font/i.test(e.cat || '') && e.ts >= t0 && (e.dur || 0) >= 1000);
  for (const e of fontEvents.slice(0, 40)) {
    lines.push(`[diag-trace ${label}] FONT +${ms(e.ts - t0)} ${ms(e.dur)}ms ${e.name} ${threadNames.get(`${e.pid}:${e.tid}`) || e.tid} ${JSON.stringify(e.args || {}).slice(0, 300)}`);
  }
  return lines.join('\n');
}

export async function traceStartupNavigations(page, url, waitForFirstCover, count = 8) {
  const browser = page.context().browser();
  const storageState = await page.context().storageState();
  for (let i = 1; i <= count; i += 1) {
    const context = i === 1 ? page.context() : await browser.newContext({ storageState, baseURL: undefined });
    const target = i === 1 ? page : await context.newPage();
    const cdp = await context.newCDPSession(target);
    await cdp.send('Tracing.start', {
      transferMode: 'ReturnAsStream',
      traceConfig: { includedCategories: CATEGORIES, recordMode: 'recordContinuously' },
    });
    const started = performance.now();
    await target.goto(i === 1 ? url : new URL(url, page.url() === 'about:blank' ? process.env.BASE_URL : page.url()).href);
    let firstCoverMs = null;
    try {
      await waitForFirstCover(target);
      firstCoverMs = Math.round(performance.now() - started);
    } catch {
      firstCoverMs = 'timeout';
    }
    await target.waitForTimeout(500);
    const complete = new Promise((resolve) => cdp.once('Tracing.tracingComplete', resolve));
    await cdp.send('Tracing.end');
    const { stream } = await complete;
    const trace = JSON.parse(await readStream(cdp, stream));
    const dom = await target.evaluate(() => ({ nodes: document.getElementsByTagName('*').length, text: document.body.innerText.length, fonts: (() => {
      const seen = new Map();
      for (const el of document.querySelectorAll('body *')) {
        if (![...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue;
        if (!el.getClientRects().length) continue;
        const cs = getComputedStyle(el);
        const key = `${cs.fontFamily}|${cs.fontWeight}|${cs.fontStyle}`;
        if (!seen.has(key)) seen.set(key, `${el.tagName.toLowerCase()}.${String(el.className).split(' ')[0]}`);
      }
      return [...seen].map(([key, where]) => `${key} @${where}`);
    })(), defaultFontUsers: (() => {
      // Every element (form controls and placeholders included) still on a named family other than the page stack,
      // whether or not it is visible, with whether it is rendered and what text it would shape.
      const base = getComputedStyle(document.body).fontFamily;
      const out = [];
      for (const el of document.querySelectorAll('body *')) {
        const cs = getComputedStyle(el);
        if (cs.fontFamily === base || el.tagName === 'svg' || el.closest('svg')) continue;
        const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent.trim()).join(' ');
        const text = own || el.getAttribute('placeholder') || (el.tagName === 'INPUT' || el.tagName === 'SELECT' ? String(el.value || '') : '');
        if (!text) continue;
        const parentSame = el.parentElement && getComputedStyle(el.parentElement).fontFamily === cs.fontFamily && !own;
        if (parentSame) continue;
        out.push(`${cs.fontFamily} <${el.tagName.toLowerCase()} id=${el.id} class=${String(el.className).slice(0, 60)}> rendered=${el.getClientRects().length > 0 && cs.visibility !== 'hidden'} text=${JSON.stringify(text.slice(0, 30))}`);
      }
      return out.slice(0, 40);
    })() }));
    console.log('[diag-trace defaultFontUsers] ' + JSON.stringify(dom.defaultFontUsers, null, 1));
    console.log('[diag-trace nav' + i + '] firstCoverMs=' + firstCoverMs + ' dom=' + JSON.stringify(dom));
    console.log(summarize(trace, 'nav' + i));
    await cdp.detach();
    if (i > 1) await context.close();
  }
}
