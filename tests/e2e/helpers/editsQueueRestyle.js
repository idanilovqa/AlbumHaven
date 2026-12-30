// Run-only, never merged: which elements a reopening of Settings restyles, and by which call and rule. Printed, not judged.
const TIMES = ['devtools.timeline', 'disabled-by-default-devtools.timeline', 'disabled-by-default-devtools.timeline.stack'];
const RULES = [...TIMES, 'disabled-by-default-devtools.timeline.invalidationTracking', 'disabled-by-default-blink.debug'];

// Each is added to the page as a style sheet: the part of the restyling that goes with it is that part's.
const STATES = [
  ['as it is', ''],
  ['the rows of the queue left empty', '.edits-queue-tables .album-track-table__row { content-visibility: hidden !important; }'],
  ['the rows of the queue drawn whole', '.edits-queue-tables .album-track-table__row { content-visibility: visible !important; }'],
  ['no gallery behind', '#albums-scroll { display: none !important; }'],
];

const called = (event) => {
  const stack = event.args?.beginData?.stackTrace || event.args?.data?.stackTrace || [];
  return stack.slice(0, 4).map((frame) => `${frame.functionName || '?'}:${frame.lineNumber}`).join(' < ');
};
const top = (map, count) => Object.fromEntries([...map].sort((a, b) => b[1] - a[1]).slice(0, count));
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

function rules(events) {
  const why = new Map();
  events.filter((event) => /InvalidationTracking$/.test(event.name)).forEach(({ name, args: { data = {} } }) => {
    add(why, [name.replace('InvalidationTracking', ''), data.nodeName, data.reason, data.changedClass, data.changedAttribute, data.changedPseudo,
      data.extraData, data.selectorPart].filter(Boolean).join(' | ').slice(0, 220));
  });
  const [spent, tried] = [new Map(), new Map()];
  events.filter((event) => event.name === 'SelectorStats').forEach((event) => {
    const timings = Object.values(event.args || {}).find((value) => value?.selector_timings)?.selector_timings || [];
    timings.forEach((timing) => {
      const name = String(timing.selector).slice(0, 200);
      add(spent, name, Number(timing['elapsed (us)'] || 0));
      add(tried, name, Number(timing.match_attempts || 0));
    });
  });
  return { why: top(why, 25), selectorsUs: top(spent, 25), selectorsTried: top(tried, 12),
    allSelectorsUs: Math.round([...spent.values()].reduce((sum, us) => sum + us, 0)) };
}

export async function lookAtTheRestyling({ page, print, reopen }) {
  const browser = page.context().browser();
  const elements = () => page.evaluate(() => {
    const count = (selector) => document.querySelectorAll(selector).length;
    return { page: count('*'), settings: count('#utility-modal *'), queue: count('.edits-queue-tables *'), rows: count('.edits-queue-tables .album-track-table__row'),
      insideRows: count('.edits-queue-tables .album-track-table__row *'), gallery: count('#albums-scroll *') };
  });
  print('elements', await elements());
  for (const [state, css] of STATES) {
    const sheet = css ? await page.addStyleTag({ content: css }) : null;
    // The first reopening of a state is not read: it draws what the style sheet changed.
    await reopen();
    for (const [label, categories, read] of [['times', TIMES, times], ['times again', TIMES, times], ['rules', RULES, rules]]) {
      await browser.startTracing(page, { categories });
      let events = [];
      try {
        await reopen();
      } finally {
        events = JSON.parse((await browser.stopTracing()).toString()).traceEvents;
      }
      print(`restyled, ${state}, ${label}`, read(events));
    }
    await sheet?.evaluate((node) => node.remove());
  }
}
