// Run-only, never merged: what the page does when the queue is drawn anew. Printed, not judged.
const TIMES = ['devtools.timeline', 'v8', 'disabled-by-default-devtools.timeline', 'disabled-by-default-devtools.timeline.stack'];

const called = (event) => {
  const stack = event.args?.beginData?.stackTrace || event.args?.data?.stackTrace || [];
  return stack.slice(0, 4).map((frame) => `${frame.functionName || '?'}:${frame.lineNumber}`).join(' < ');
};
const add = (map, key, value = 1) => map.set(key, (map.get(key) || 0) + value);

function times(events) {
  const passes = events.filter((event) => ['UpdateLayoutTree', 'Layout'].includes(event.name) && event.ph === 'X');
  const from = Math.min(...passes.map((event) => event.ts));
  const total = (name) => Math.round(events.filter((event) => event.name === name && event.ph === 'X').reduce((sum, event) => sum + event.dur / 1000, 0));
  return {
    total: Object.fromEntries(['UpdateLayoutTree', 'Layout', 'PrePaint', 'Paint', 'Layerize', 'Commit'].map((name) => [name, total(name)])),
    passes: passes.sort((a, b) => b.dur - a.dur).slice(0, 10).map((event) => ({ name: event.name, atMs: Math.round((event.ts - from) / 1000),
      ms: Math.round(event.dur / 100) / 10, elements: event.args?.elementCount ?? event.args?.beginData?.dirtyObjects, by: called(event) })),
  };
}

// The page's own thread, each moment counted once, for the innermost thing it did: style, layout, script, HTML, memory.
const KINDS = [['style', /^UpdateLayoutTree$/], ['layout', /^Layout$/], ['html', /^ParseHTML$/], ['memory', /GC/],
  ['script', /^(FunctionCall|EvaluateScript|FireAnimationFrame|EventDispatch|RunMicrotasks|TimerFire|v8\.|V8\.)/], ['paint', /^(PrePaint|Paint|Layerize|Commit)$/]];
function shares(events) {
  const thread = events.find((event) => event.name === 'UpdateLayoutTree' && event.args?.beginData);
  const own = events.filter((event) => event.ph === 'X' && event.dur && event.pid === thread?.pid && event.tid === thread?.tid
    && KINDS.some(([, names]) => names.test(event.name))).sort((a, b) => a.ts - b.ts || b.dur - a.dur);
  const spent = new Map();
  const open = [];
  own.forEach((event) => {
    while (open.length && open.at(-1).ts + open.at(-1).dur <= event.ts) open.pop();
    const kind = ([name]) => name;
    const of = ({ name }) => kind(KINDS.find(([, names]) => names.test(name)));
    if (open.length) add(spent, of(open.at(-1)), -event.dur);
    add(spent, of(event), event.dur);
    open.push(event);
  });
  return Object.fromEntries([...spent].map(([name, us]) => [name, Math.round(us / 100) / 10]));
}

export async function lookAtTheRestyling({ page, print, leave, come }) {
  const browser = page.context().browser();
  // The first return after the page was loaded is not read.
  await leave();
  await come();
  for (const look of [1, 2, 3]) {
    await leave();
    await page.waitForTimeout(1000);
    await browser.startTracing(page, { categories: TIMES });
    let events = [];
    try {
      await come();
    } finally {
      events = JSON.parse((await browser.stopTracing()).toString()).traceEvents;
    }
    print(`back from another tab, look ${look}`, { shares: shares(events), ...times(events) });
  }
}
