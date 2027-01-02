// The FloatingWindow without a page. tests/components/lastfmMatches.spec.js covers dragging, focus and placement.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');

const source = fs.readFileSync(path.resolve(__dirname, '../../../music_app/static/js/runtime/floating-window.js'), 'utf8');

function load(counter) {
  // A page part that counts the listeners it holds.
  const target = (more = {}) => {
    const listeners = new Map();
    return {
      ...more,
      addEventListener(type, handler) { counter.count('listeners'); listeners.set(handler, type); },
      removeEventListener(type, handler) { if (listeners.get(handler) === type) { counter.count('listeners', -1); listeners.delete(handler); } },
      dispatch(type) { for (const [handler, listened] of [...listeners]) if (listened === type) handler({}); },
    };
  };
  // The window's own listeners leave with it, so its elements do not count.
  const element = () => ({
    style: {}, classList: { contains: () => false }, setAttribute() {}, addEventListener() {}, remove() {}, append() {}, focus() {}, contains: () => false, closest: () => null,
    querySelector: () => element(), querySelectorAll: () => [],
    getBoundingClientRect: () => { counter.count('domQueries'); return { left: 0, top: 0, right: 40, bottom: 40, width: 400, height: 300 }; },
  });
  const window = target({ innerWidth: 1280, innerHeight: 800 });
  const document = target({ body: element(), querySelector: () => null, createElement: element, activeElement: null });
  const context = vm.createContext({ window, document, escapeHtml: String, requestAnimationFrame() {}, ButtonComponent: { renderActionButton: () => '' } });
  vm.runInContext(source, context);
  return { context, window, anchor: element() };
}

test('bounded interaction: opening one floating window after another keeps one set of listeners and a resize moves only the open one', async () => {
  let closed;
  await measureScalePair({
    id: 'js:runtime/floating-window.js#openFloatingWindow',
    small: 10,
    large: 1000,
    run: async (windows) => {
      closed = 0;
      const counter = createInteractionCounter();
      const { context, window, anchor } = load(counter);
      for (let index = 0; index < windows; index += 1) context.openFloatingWindow({ title: 'Song', anchor, onClose: () => { closed += 1; } });
      assert.equal(closed, windows - 1);
      const { domQueries } = await counter.measure(() => window.dispatch('resize'));
      return { listeners: counter.snapshot().listeners, domQueries };
    },
    budgets: { listeners: 3, domQueries: 2 },
    growth: { metric: 'listeners', largeMinusSmallMax: 0 },
  });
});

test('crossing the phone width closes the window once and leaves no listener', () => {
  const counter = createInteractionCounter();
  const { context, window, anchor } = load(counter);
  let closed = 0;
  context.openFloatingWindow({ title: 'Song', anchor, onClose: () => { closed += 1; } });
  window.innerWidth = 390;
  window.dispatch('resize');
  window.dispatch('resize');
  assert.equal(closed, 1);
  assert.equal(counter.snapshot().listeners, 0);
});
