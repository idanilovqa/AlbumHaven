// TEMPORARY diagnostic (P1 responsiveness, to be reverted): records a Chrome trace and prints the
// renderer main thread's long tasks with what ran inside them.
const CATEGORIES = [
  'toplevel', 'devtools.timeline', 'disabled-by-default-devtools.timeline', 'v8.execute', 'blink', 'loading',
  'audio', 'media', 'fonts', 'disabled-by-default-fonts', 'navigation', 'blink.user_timing',
].join(',');

export async function startLongTaskTrace(page) {
  const browser = page.context().browser();
  await browser.startTracing(page, { categories: CATEGORIES.split(',') });
  return browser;
}

export async function printLongTaskTrace(browser, label, minMs = 80) {
  const buffer = await browser.stopTracing();
  const { traceEvents = [] } = JSON.parse(buffer.toString('utf8'));
  const names = new Map();
  for (const event of traceEvents) {
    if (event.ph === 'M' && event.name === 'thread_name') names.set(`${event.pid}:${event.tid}`, event.args?.name);
  }
  const mainThreads = new Set([...names].filter(([, name]) => name === 'CrRendererMain').map(([key]) => key));
  const complete = traceEvents.filter(event => event.ph === 'X' && mainThreads.has(`${event.pid}:${event.tid}`));
  const base = traceEvents.reduce((low, event) => (event.ts > 0 && event.ts < low ? event.ts : low), Infinity);
  const tasks = complete.filter(event => /RunTask$/.test(event.name) && event.dur >= minMs * 1000);
  const report = tasks.map((task) => {
    const end = task.ts + task.dur;
    const inner = complete
      .filter(event => event !== task && event.ts >= task.ts && event.ts + (event.dur || 0) <= end && event.dur >= 10000)
      .sort((a, b) => b.dur - a.dur)
      .slice(0, 25)
      .map(event => ({
        name: event.name,
        ms: Math.round(event.dur / 1000),
        data: JSON.stringify(event.args?.data || event.args || {}).slice(0, 220),
      }));
    return { pid: task.pid, atMs: Math.round((task.ts - base) / 1000), ms: Math.round(task.dur / 1000), inner };
  });
  const audio = traceEvents
    .filter(event => /audio|AudioContext|WebAudio|font/i.test(`${event.name} ${event.cat}`) && (event.dur || 0) >= 5000)
    .slice(0, 30)
    .map(event => ({ name: event.name, cat: event.cat, atMs: Math.round((event.ts - base) / 1000), ms: Math.round((event.dur || 0) / 1000), thread: names.get(`${event.pid}:${event.tid}`) }));
  console.log(`[long-task-trace] ${label} ${JSON.stringify({ tasks: report, audio })}`);
}
