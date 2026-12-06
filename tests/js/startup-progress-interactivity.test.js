const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function loadStartupProgress({ appCopyMarker = null } = {}) {
  const frames = new Map();
  let nextFrameId = 0;
  const fill = { style: {} };
  const percentLabel = { textContent: '' };
  const bar = { hidden: false, setAttribute() {} };
  const meter = { hidden: false };
  const error = { hidden: true };
  const retry = { addEventListener() {}, focus() {} };
  const content = { inert: false };
  const root = {
    dataset: { startupProgress: '25' },
    hidden: true,
    querySelector(selector) {
      return {
        '.progress-fill': fill,
        '[role="progressbar"]': bar,
        '[data-startup-meter]': meter,
        '[data-startup-percent]': percentLabel,
        '[data-startup-error]': error,
        '[data-startup-retry]': retry,
      }[selector];
    },
  };
  const window = {
    addEventListener() {},
    cancelAnimationFrame(id) { frames.delete(id); },
    location: { reload() {} },
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame(callback) {
      const id = ++nextFrameId;
      frames.set(id, callback);
      return id;
    },
  };
  const document = {
    addEventListener() {},
    body: { children: [root, content] },
    querySelector: selector => (selector.startsWith('meta[name="album-haven-app-copy"]')
      ? (appCopyMarker === null ? null : { getAttribute: name => (name === 'content' ? appCopyMarker : null) })
      : root),
  };
  const sourcePath = path.resolve(__dirname, '../../music_app/static/js/startup-progress.js');
  vm.runInNewContext(fs.readFileSync(sourcePath, 'utf8'), { document, window });
  const runNextFrame = (timestamp) => {
    const next = frames.entries().next().value;
    assert.ok(next, 'expected a queued animation frame');
    frames.delete(next[0]);
    next[1](timestamp);
  };
  return {
    content,
    controller: window.AlbumHavenStartupProgress,
    fill,
    percentLabel,
    root,
    runNextFrame,
    startupMarks: window.__ALBUM_HAVEN_STARTUP_MARKS__,
  };
}

test('startup progress records the first visible feedback boundary', () => {
  const ui = loadStartupProgress();

  assert.equal(ui.startupMarks.length, 1);
  assert.equal(ui.startupMarks[0].name, 'startup_ui_feedback_visible');
  assert.equal(typeof ui.startupMarks[0].atMs, 'number');
});

test('startup completion releases the usable app at once and holds the full bar on top', () => {
  const ui = loadStartupProgress();
  ui.runNextFrame(0);
  assert.equal(ui.root.hidden, false);
  assert.equal(ui.content.inert, true);
  assert.equal(ui.root.dataset.startupFinishing, undefined);

  ui.controller.finish();
  // The app is ready: input reaches it while the bar finishes its ease on top.
  assert.equal(ui.content.inert, false);
  assert.equal(ui.root.dataset.startupFinishing, '');
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(16);
  ui.runNextFrame(716);
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(732);
  ui.runNextFrame(748);
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(916);
  ui.runNextFrame(932);
  ui.runNextFrame(948);

  assert.equal(ui.root.hidden, true);
  assert.equal(ui.content.inert, false);
});

test('a page answered from the device copy hides the bar at once when the app is ready', () => {
  const ui = loadStartupProgress({ appCopyMarker: 'cache' });
  ui.runNextFrame(0);
  assert.equal(ui.root.hidden, false);
  assert.equal(ui.content.inert, true);

  ui.controller.finish();

  assert.equal(ui.content.inert, false);
  assert.equal(ui.percentLabel.textContent, '100%');
  ui.runNextFrame(16);
  ui.runNextFrame(32);
  assert.equal(ui.root.hidden, true);
});

test('a page the server answered, also one marked for the copy, keeps the closing ease', () => {
  const ui = loadStartupProgress({ appCopyMarker: 'network' });
  ui.runNextFrame(0);
  ui.controller.finish();
  ui.runNextFrame(16);
  ui.runNextFrame(32);

  assert.equal(ui.root.hidden, false);
  assert.notEqual(ui.percentLabel.textContent, '100%');
});

test('a finishing startup overlay never takes pointer events', () => {
  const css = fs.readFileSync(path.resolve(__dirname, '../../music_app/static/css/startup-progress.css'), 'utf8');
  assert.match(css, /\.startup-progress\[data-startup-finishing\][^{]*\{[^}]*pointer-events:\s*none/);
});

test('a reset startup overlay blocks input again until the next finish', () => {
  const ui = loadStartupProgress();
  ui.runNextFrame(0);
  ui.controller.finish();
  ui.controller.reset();
  assert.equal(ui.root.dataset.startupFinishing, undefined);
  ui.controller.show(50);
  assert.equal(ui.content.inert, true);
});

test('startup completion animates the visible bar to 100 before hiding', () => {
  const ui = loadStartupProgress();
  ui.runNextFrame(100);
  ui.controller.show(75);
  ui.runNextFrame(200);
  ui.runNextFrame(550);
  const widthBeforeFinish = Number.parseFloat(ui.fill.style.width);

  ui.controller.finish();

  assert.equal(ui.root.hidden, false);
  assert.equal(ui.percentLabel.textContent, `${Math.round(widthBeforeFinish)}%`);
  assert.equal(Number.parseFloat(ui.fill.style.width), widthBeforeFinish);
  ui.runNextFrame(600);
  ui.runNextFrame(1300);
  assert.equal(ui.root.hidden, false);
  assert.equal(ui.percentLabel.textContent, '100%');
  assert.equal(ui.fill.style.width, '100.000%');
  ui.runNextFrame(1316);
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(1332);
  assert.equal(ui.root.hidden, false);
  ui.runNextFrame(1500);
  ui.runNextFrame(1516);
  ui.runNextFrame(1532);
  assert.equal(ui.root.hidden, true);
});

test('startup progress keeps moving between real bootstrap milestones', () => {
  const ui = loadStartupProgress();
  ui.runNextFrame(0);
  ui.controller.show(70);
  ui.runNextFrame(100);
  ui.runNextFrame(600);
  const firstWidth = Number.parseFloat(ui.fill.style.width);
  ui.runNextFrame(950);
  ui.runNextFrame(1100);
  ui.runNextFrame(1450);

  assert.ok(Number.parseFloat(ui.fill.style.width) > firstWidth);
  assert.ok(Number.parseFloat(ui.fill.style.width) < 100);
});

test('bounded interaction: startup progress animation frames stay constant beside 200 page regions', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('./helpers/bounded-interaction-counter.js');
  const { createCountedDom } = require('./helpers/counted-dom.js');
  const run = async (regions) => {
    const counter = createInteractionCounter();
    const { CountedElement } = createCountedDom(counter);
    const frames = [];
    const fill = new CountedElement('DIV');
    const percentLabel = new CountedElement('SPAN');
    const bar = new CountedElement('DIV');
    const elements = { '.progress-fill': fill, '[role="progressbar"]': bar, '[data-startup-percent]': percentLabel,
      '[data-startup-error]': new CountedElement('DIV'), '[data-startup-retry]': new CountedElement('BUTTON') };
    const root = new CountedElement('DIV', { dataset: { startupProgress: '50' } });
    root.querySelector = selector => { counter.count('domQueries'); return elements[selector]; };
    const window = {
      addEventListener() {},
      cancelAnimationFrame() {},
      location: { reload() {} },
      matchMedia: () => ({ matches: false }),
      requestAnimationFrame(callback) { counter.count('animationFrames'); frames.push(callback); return frames.length; },
    };
    const document = {
      addEventListener() {},
      body: { children: countedCollection([root, ...Array.from({ length: regions }, () => ({ inert: false }))], counter) },
      querySelector: () => root,
    };
    vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, '../../music_app/static/js/startup-progress.js'), 'utf8'), { document, window });
    frames.shift()(0);
    const work = await counter.measure(() => {
      for (let frame = 1; frame <= 10; frame += 1) frames.shift()(frame * 16);
    });
    assert.equal(root.hidden, false);
    assert.ok(Number(bar.getAttribute('aria-valuenow')) > 25, 'the bar advances toward 50%');
    return work;
  };
  await measureScalePair({
    id: 'js:startup-progress.js#animate',
    small: 2,
    large: 200,
    run,
    budgets: { itemsVisited: 0, domQueries: 10, domMutations: 20, animationFrames: 10 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('a load shows only the bar even when the page arrives with a failure message showing', () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const vm = require('node:vm');
  const source = fs.readFileSync(path.join(__dirname, '..', '..', 'music_app', 'static', 'js', 'startup-progress.js'), 'utf8');
  const element = (extra = {}) => ({ hidden: false, style: {}, dataset: {}, setAttribute() {}, focus() {}, addEventListener() {}, ...extra });
  const error = element({ hidden: false });
  const meter = element({ hidden: true });
  const fill = element();
  const root = element({ hidden: false, dataset: { startupProgress: '50' } });
  root.querySelector = (selector) => ({
    '[role="progressbar"]': element(), '[data-startup-meter]': meter, '[data-startup-percent]': element(),
    '[data-startup-error]': error, '[data-startup-retry]': element(), '.progress-fill': fill,
  })[selector];
  const document = { querySelector: (s) => (s === '[data-startup-progress]' ? root : null), body: { children: [] }, addEventListener() {} };
  const window = { requestAnimationFrame: () => 1, cancelAnimationFrame() {}, matchMedia: () => ({ matches: false }), addEventListener() {}, performance: { now: () => 0 } };
  vm.runInNewContext(source, { window, document, Number, Math, Map, Array });
  assert.equal(error.hidden, true, 'no failure message beside the running bar');
  assert.equal(meter.hidden, false, 'the bar shows');
});
