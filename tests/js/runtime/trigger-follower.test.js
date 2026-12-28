// What an open panel costs: a bounded number of watched elements however long the page, one read per frame while its
// trigger moves, and nothing before it opens or after it closes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');

const read = name => fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime', name), 'utf8');

// A trigger in a row of `neighbours` elements. Counted: reads of its box, steps along the row, placings of its panel,
// observers and frames.
function openPage(neighbours) {
  const counter = createInteractionCounter();
  const listeners = {};
  const frames = [];
  const observed = [];
  const reports = {};
  const parent = { isConnected: true };
  let left = 600;
  const box = () => ({ left, right: left + 40, top: 10, bottom: 40, width: 40, height: 30 });
  const anchor = {
    isConnected: true, parentElement: parent, scrollWidth: 90, clientWidth: 40, scrollHeight: 30, clientHeight: 30, textContent: 'A label cut off',
    getBoundingClientRect: () => { counter.count('itemsVisited'); return box(); },
    getAttribute: () => '', hasAttribute: () => false, closest: () => anchor, contains: () => false,
  };
  const row = Array.from({ length: neighbours }, () => ({ isConnected: true }));
  row.push(anchor);
  row.forEach((node, index) => Object.defineProperty(node, 'nextElementSibling', { get() { counter.count('domQueries'); return row[index + 1] || null; } }));
  parent.firstElementChild = row[0];
  const listen = (type, listener) => { listeners[type] = listener; };
  const observer = name => class {
    constructor(report) { counter.count('observers'); reports[name] = report; }
    observe(node) { if (name === 'resize') observed.push(node); }
    disconnect() { if (name === 'resize') observed.length = 0; }
  };
  const context = vm.createContext({
    addEventListener: listen,
    document: {
      addEventListener: listen, documentElement: { clientWidth: 1200, clientHeight: 800 }, body: { appendChild() {} },
      createElement: () => ({ isConnected: true, offsetWidth: 80, setAttribute() {}, style: {} }),
    },
    requestAnimationFrame: (callback) => { counter.count('animationFrames'); frames.push(callback); return frames.length; },
    ResizeObserver: observer('resize'),
    IntersectionObserver: observer('box'),
  });
  vm.runInContext(read('trigger-anchor.js'), context);
  const surface = { hidden: false, isConnected: true };
  const movement = { transitionProperty: '--compact-rail-width', playState: 'running', effect: { getComputedTiming: () => ({ endTime: 420 }) } };
  return {
    anchor, box, context, counter, frames, listeners, observed, reports,
    open: () => context.followTrigger(surface, anchor, () => counter.count('domMutations')),
    close: () => context.clearTriggerAnchor(surface),
    move: (by) => { left += by; },
    fold: (propertyName = movement.transitionProperty) => listeners.transitionrun({ propertyName, target: { getAnimations: () => [movement] } }),
    endFold: () => { movement.playState = 'finished'; },
    paint: () => frames.shift()?.(),
  };
}

test('bounded interaction: an open panel watches at most 64 elements and is placed once per event or frame that moves its trigger', async () => {
  const run = async (neighbours) => {
    const page = openPage(neighbours);
    return page.counter.measure(() => {
      page.open();
      assert.ok(page.observed.length <= 65, `${page.observed.length} watched`);
      page.reports.resize([{ target: page.anchor }]);
      for (let step = 0; step < 10; step += 1) { page.move(-5); page.listeners.scroll({ type: 'scroll' }); }
      page.listeners.resize({ type: 'resize' });
      page.fold();
      for (let frame = 0; frame < 25; frame += 1) {
        page.move(-10);
        if (frame === 24) page.endFold();
        page.paint();
      }
      page.paint();
      page.paint();
      assert.equal(page.frames.length, 0, 'the frames end with the movement');
      page.move(8);
      page.reports.box([{ boundingClientRect: page.box() }]);
      for (let frame = 0; frame < 3; frame += 1) page.paint();
      assert.equal(page.frames.length, 0, 'a movement found late is followed until it stands still');
      page.close();
      page.fold();
      page.listeners.scroll({ type: 'scroll' });
      assert.equal(page.frames.length, 0, 'nothing follows a closed panel');
    });
  };
  for (const owner of ['<top-level>', 'followFrames', 'followNextFrame', 'followTrigger', 'watchTriggerBox']) {
    await measureScalePair({
      id: `js:runtime/trigger-anchor.js#${owner}`,
      small: 20,
      large: 5000,
      run,
      // Placed by the opening, ten scrolls, the resize, 25 frames of the fold and one late frame; the trigger's box is
      // read for each of them and for the first report and the still frames.
      budgets: { domMutations: 38, itemsVisited: 43, domQueries: 64, observers: 4, animationFrames: 30 },
      growth: { metric: 'domMutations', largeMinusSmallMax: 0 },
    });
  }
});

test('bounded interaction: a hover label reads one element and watches at most 64 at any page length', async () => {
  await measureScalePair({
    id: 'js:runtime/hover-label.js#<top-level>',
    small: 20,
    large: 5000,
    run: async (neighbours) => {
      const page = openPage(neighbours);
      vm.runInContext(read('hover-label.js'), page.context);
      return page.counter.measure(() => {
        for (let pass = 0; pass < 10; pass += 1) {
          page.listeners.pointerover({ type: 'pointerover', pointerType: 'mouse', target: page.anchor });
          assert.ok(page.observed.length > 0, 'the label follows its element');
          page.listeners.pointerout({ relatedTarget: null });
          assert.equal(page.observed.length, 0, 'a hidden label follows nothing');
        }
      });
    },
    budgets: { itemsVisited: 20, domQueries: 640, observers: 10, animationFrames: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('a movement that never ends, or only paints, starts no frame', () => {
  const page = openPage(3);
  page.open();
  const endless = { transitionProperty: '', animationName: 'spin', playState: 'running', effect: { getComputedTiming: () => ({ endTime: Infinity }) } };
  page.listeners.animationstart({ animationName: 'spin', target: { getAnimations: () => [endless] } });
  page.fold('background-color');
  assert.equal(page.frames.length, 0);
  page.fold();
  assert.equal(page.frames.length, 1);
});
