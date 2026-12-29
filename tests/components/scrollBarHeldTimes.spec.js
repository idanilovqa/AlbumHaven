const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

// Evidence only, never merged: what one step of a held bar costs, with the list's script before the cure, now, and
// before it again (the noise). HELD_BAR_BEFORE names the older script.
test.use({
  launchOptions: async ({ launchOptions }, use) => use({ ...launchOptions, ignoreDefaultArgs: ['--hide-scrollbars'] }),
  viewport: { width: 1280, height: 900 },
});
const NOW = path.resolve(__dirname, '../../music_app/static/js/runtime/problematic-files-virtual-list.js');
const BEFORE = process.env.HELD_BAR_BEFORE;
const ROUNDS = 10;
const STEPS = 60;
const window_work = [];
const middle = (values) => [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)];
const share = (values, at) => [...values].sort((a, b) => a - b)[Math.min(values.length - 1, Math.floor(values.length * at))];

// A page of its own each time: the lists' script listens on its window.
async function drag(context, script, lists, rows) {
  const page = await context.newPage();
  await page.setContent(`<!doctype html><html><head><style>body{margin:0;font:14px sans-serif}
    .row{display:grid;grid-template-columns:2fr 1fr 1fr 2fr 1fr 160px;gap:8px;padding:8px;border-top:1px solid #444}
    .row span{overflow-wrap:anywhere}</style></head><body>
    <div id="scroller" style="height:880px;overflow-y:scroll">${Array.from({ length: lists }, (_, at) => `<h3>Section ${at}</h3><div class="list"></div>`).join('')}</div>
    </body></html>`);
  // Each frame's work of the lists, with the layout it leaves to the browser.
  await page.evaluate(() => {
    const scroller = document.getElementById('scroller');
    const ask = window.requestAnimationFrame.bind(window);
    window.frames = new Map();
    window.requestAnimationFrame = (work) => ask((time) => {
      const began = performance.now();
      work(time);
      void scroller.scrollHeight;
      window.frames.set(time, (window.frames.get(time) || 0) + performance.now() - began);
    });
  });
  await page.addScriptTag({ path: script });
  const bar = await page.evaluate((count) => {
    const scroller = document.getElementById('scroller');
    document.querySelectorAll('.list').forEach((node, at) => {
      const items = Array.from({ length: count }, (_, index) => ({ key: `${at}-${index}`,
        title: index % 5 === 4 ? 'the long way round the quiet harbour '.repeat(6) : `Quiet Harbour ${index}` }));
      const list = ProblematicFilesVirtualList.create({ list: node, rowStride: 38, renderRow: (item) => `<div class="row" data-row="${item.key}">
        <span>Harbor Lights - Night Ferry</span><span>${item.key}</span><span>Title</span><span>${item.title}</span><span>MusicBrainz</span>
        <span><button>Approve</button><button>Undo</button></span></div>` });
      list.render(items, '');
    });
    const box = scroller.getBoundingClientRect();
    return { width: scroller.offsetWidth - scroller.clientWidth, right: box.right, top: box.top, height: box.height };
  }, rows);
  await page.waitForTimeout(300);
  const x = bar.right - bar.width / 2;
  await page.mouse.move(x, bar.top + 25);
  await page.mouse.down();
  const cdp = await context.newCDPSession(page);
  await cdp.send('Performance.enable');
  const metrics = async () => Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map(({ name, value }) => [name, value]));
  const began = await metrics();
  await page.evaluate(() => window.frames.clear());
  for (let step = 1; step <= STEPS; step += 1) {
    // Down through the whole content, then back up in smaller steps, as a hand looking for a place.
    const at = step <= STEPS / 2 ? step / (STEPS / 2) : 1 - (step - STEPS / 2) / STEPS;
    await page.mouse.move(x, bar.top + 25 + at * (bar.height - 50));
    await page.waitForTimeout(25);
  }
  const times = await page.evaluate(() => [...window.frames.values()]);
  const ended = await metrics();
  window_work.push({ script, ...Object.fromEntries(['LayoutCount', 'RecalcStyleCount', 'LayoutDuration', 'RecalcStyleDuration', 'ScriptDuration', 'TaskDuration'].map((name) => [name, ended[name] - began[name]])) });
  await page.mouse.up();
  await page.close();
  return times;
}

for (const [name, lists, rows] of [['one long list', 1, 8000], ['sixteen lists', 16, 1000]]) {
  test(`HELD-BAR-TIMES: ${name}`, async ({ context }) => {
    test.setTimeout(240_000);
    const seen = { before: [], now: [], again: [] };
    const rounds = [];
    for (let round = 0; round < ROUNDS; round += 1) {
      const medians = {};
      const order = [['before', 'now', 'again'], ['now', 'again', 'before'], ['again', 'before', 'now']][round % 3];
      for (const which of order) {
        const times = await drag(context, which === 'now' ? NOW : BEFORE, lists, rows);
        seen[which].push(...times);
        medians[which] = middle(times);
      }
      rounds.push(medians);
    }
    const told = Object.fromEntries(Object.entries(seen).map(([which, times]) => [which, { frames: times.length,
      medianMs: middle(times).toFixed(2), p95Ms: share(times, 0.95).toFixed(2), slowestMs: Math.max(...times).toFixed(2) }]));
    const more = middle(rounds.map(({ before, now }) => now - before));
    const noise = middle(rounds.map(({ before, again }) => Math.abs(again - before)));
    console.log(`[held-bar-times] ${JSON.stringify({ name, ...told, nowLessBeforeMs: more.toFixed(3), noiseMs: noise.toFixed(3) })}`);
    const work = {};
    for (const [which, script] of [['before', BEFORE], ['now', NOW]]) {
      const own = window_work.filter((one) => one.script === script);
      work[which] = Object.fromEntries(Object.keys(own[0]).filter((key) => key !== 'script').map((key) => [key, Number(middle(own.map((one) => one[key])).toFixed(3))]));
    }
    window_work.length = 0;
    console.log(`[held-bar-work] ${JSON.stringify({ name, work })}`);
    expect(seen.now.length).toBeGreaterThan(STEPS);
  });
}
