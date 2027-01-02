const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');

const SOURCE = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/hover-label.js'), 'utf8');

// An element with a note in a row of `neighbours` others. Counted: every element read and every timer set.
function openPage(neighbours = 0) {
  const counter = createInteractionCounter();
  const listeners = {};
  const timers = new Map();
  const labels = [];
  let keyboard = false;
  const element = (attributes) => ({
    isConnected: true, scrollWidth: 40, clientWidth: 40, scrollHeight: 20, clientHeight: 20, textContent: '~2.5M',
    getBoundingClientRect: () => { counter.count('itemsVisited'); return { left: 1190, right: 1230, top: 700, bottom: 720 }; },
    getAttribute: (name) => attributes[name] ?? null, hasAttribute: (name) => name in attributes,
    closest() { return this; }, contains: () => false, matches: () => keyboard,
  });
  const row = Array.from({ length: neighbours }, () => element({ 'data-hover-note': 'Another' }));
  const context = vm.createContext({
    escapeHtml: (value) => String(value).replaceAll('&', '&amp;').replaceAll('"', '&quot;'),
    setTimeout: (callback) => { counter.count('timers'); timers.set(timers.size + 1, callback); return timers.size; },
    clearTimeout: (id) => timers.delete(id),
    document: {
      addEventListener: (type, listener) => { listeners[type] = listener; },
      querySelectorAll: () => { counter.count('domQueries'); return row; },
      documentElement: { clientWidth: 1280, clientHeight: 740 },
      body: { appendChild: (label) => labels.push(label) },
      createElement: () => ({ offsetWidth: 280, offsetHeight: 60, style: {}, classes: new Set(), setAttribute() {},
        classList: { toggle(name, on) { labels[0].classes[on ? 'add' : 'delete'](name); } } }),
    },
  });
  vm.runInContext(SOURCE, context);
  return {
    context, counter, element, labels, listeners, timers,
    setKeyboard: (value) => { keyboard = value; },
    rest: () => { for (const [id, callback] of [...timers]) { timers.delete(id); callback(); } },
  };
}

test('a note shows whole after a rest, above its element when there is no room below, and goes when the pointer leaves', () => {
  const { element, labels, listeners, rest } = openPage();
  const count = element({ 'data-hover-note': 'Estimated.\nThis performer: 765' });
  listeners.pointerover({ type: 'pointerover', pointerType: 'mouse', target: count });
  assert.equal(labels.length, 0, 'crossing a column of counts flashes nothing');
  rest();
  assert.equal(labels[0].textContent, 'Estimated.\nThis performer: 765');
  assert.equal(labels[0].hidden, false);
  assert.ok(labels[0].classes.has('hover-label--note'));
  assert.deepEqual([labels[0].style.left, labels[0].style.top], ['992px', '636px']);
  listeners.pointerout({ relatedTarget: null });
  assert.equal(labels[0].hidden, true);
});

test('a note left before its rest is over never shows, nor does one a press or a touch landed on', () => {
  const { element, labels, listeners, rest, setKeyboard } = openPage();
  const count = element({ 'data-hover-note': 'A note' });
  listeners.pointerover({ type: 'pointerover', pointerType: 'mouse', target: count });
  listeners.pointerout({ relatedTarget: null });
  listeners.pointerover({ type: 'pointerover', pointerType: 'touch', target: count });
  listeners.focusin({ type: 'focusin', target: count });
  rest();
  assert.equal(labels.length, 0);
  setKeyboard(true);
  listeners.focusin({ type: 'focusin', target: count });
  rest();
  assert.equal(labels[0].textContent, 'A note');
});

test('a label shows only for text its box cuts off, and a note is safe inside its attributes', () => {
  const { context, element, labels, listeners } = openPage();
  const title = element({ 'data-hover-label': '' });
  listeners.pointerover({ type: 'pointerover', pointerType: 'mouse', target: title });
  assert.equal(labels.length, 0);
  title.scrollWidth = 90;
  listeners.pointerover({ type: 'pointerover', pointerType: 'mouse', target: title });
  assert.equal(labels[0].textContent, '~2.5M');
  assert.equal(labels[0].classes.has('hover-label--note'), false);
  assert.equal(context.hoverNoteAttributes('"Quoted" & more'),
    ' data-hover-note="&quot;Quoted&quot; &amp; more" aria-description="&quot;Quoted&quot; &amp; more"');
});

test('bounded interaction: a hover label reads one element at any page length', async () => {
  await measureScalePair({
    id: 'js:runtime/hover-label.js#<top-level>',
    small: 20,
    large: 5000,
    run: async (neighbours) => {
      const { counter, element, listeners, rest } = openPage(neighbours);
      const count = element({ 'data-hover-note': 'A note' });
      return counter.measure(() => {
        for (let pass = 0; pass < 10; pass += 1) {
          listeners.pointerover({ type: 'pointerover', pointerType: 'mouse', target: count });
          rest();
          listeners.pointerout({ relatedTarget: null });
        }
      });
    },
    budgets: { itemsVisited: 10, domQueries: 0, timers: 10 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});
