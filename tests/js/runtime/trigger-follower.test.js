// What an open panel costs: a bounded number of watched elements however long the page, one read per frame while its
// trigger moves, and nothing before it opens or after it closes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');

const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/trigger-anchor.js'), 'utf8');

function openPanel(neighbours) {
  const counter = createInteractionCounter();
  const listeners = {};
  const frames = [];
  const observed = [];
  const parent = { isConnected: true };
  let left = 200;
  const anchor = {
    isConnected: true, parentElement: parent,
    getBoundingClientRect: () => { counter.count('itemsVisited'); return { left, right: left + 40, top: 10, bottom: 40, width: 40, height: 30 }; },
  };
  const row = Array.from({ length: neighbours }, () => ({ isConnected: true }));
  row.push(anchor);
  row.forEach((node, index) => Object.defineProperty(node, 'nextElementSibling', { get() { counter.count('domQueries'); return row[index + 1] || null; } }));
  parent.firstElementChild = row[0];
  const surface = { hidden: false, isConnected: true };
  const context = vm.createContext({
    addEventListener() {},
    document: { addEventListener: (type, listener) => { listeners[type] = listener; } },
    requestAnimationFrame: (callback) => { frames.push(callback); return frames.length; },
    ResizeObserver: class { observe(node) { observed.push(node); } disconnect() { observed.length = 0; } },
  });
  vm.runInContext(source, context);
  const movement = { transitionProperty: '--compact-rail-width', playState: 'running', effect: { getComputedTiming: () => ({ endTime: 420 }) } };
  return {
    counter, frames, observed,
    open: () => context.followTrigger(surface, anchor, () => counter.count('domMutations')),
    close: () => context.clearTriggerAnchor(surface),
    animate: event => listeners.animationstart(event),
    fold: (propertyName = movement.transitionProperty) => listeners.transitionrun({ propertyName, target: { getAnimations: () => [movement] } }),
    // One frame of the fold; `ends` finishes its transition.
    frame(by, ends = false) { left += by; if (ends) movement.playState = 'finished'; frames.shift()?.(); },
  };
}

test('bounded interaction: an open panel watches at most 64 elements and is placed once per frame of a fold', async () => {
  await measureScalePair({
    id: 'js:runtime/trigger-anchor.js#followTrigger',
    small: 20,
    large: 5000,
    run: async (neighbours) => {
      const page = openPanel(neighbours);
      return page.counter.measure(() => {
        page.open();
        assert.ok(page.observed.length <= 65, `${page.observed.length} watched`);
        page.fold();
        for (let frame = 0; frame < 25; frame += 1) page.frame(-10, frame === 24);
        for (let frame = 0; frame < 6; frame += 1) page.frame(0);
        assert.equal(page.frames.length, 0, 'the frames end with the movement');
        page.close();
        page.fold();
        assert.equal(page.frames.length, 0, 'nothing follows a closed panel');
      });
    },
    // The opening and 25 frames place the panel; two still frames and the opening read the trigger as well.
    budgets: { domMutations: 26, itemsVisited: 30, domQueries: 64 },
    growth: { metric: 'domMutations', largeMinusSmallMax: 0 },
  });
});

test('a movement that never ends, or only paints, starts no frame', () => {
  const page = openPanel(3);
  page.open();
  const endless = { transitionProperty: '', animationName: 'spin', playState: 'running', effect: { getComputedTiming: () => ({ endTime: Infinity }) } };
  page.animate({ animationName: 'spin', target: { getAnimations: () => [endless] } });
  page.fold('background-color');
  assert.equal(page.frames.length, 0);
  page.fold();
  assert.equal(page.frames.length, 1);
});
