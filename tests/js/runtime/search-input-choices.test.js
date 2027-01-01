const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');

const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/search-input.js'), 'utf8');

// The real list of choices under a search field, on nodes that count what is drawn.
function load(count) {
  const counter = createInteractionCounter();
  const node = (fields = {}) => ({ hidden: false, value: '', children: [], attributes: {}, listeners: {}, ...fields,
    setAttribute(name, value) { this.attributes[name] = value; }, removeAttribute(name) { delete this.attributes[name]; },
    addEventListener(name, listener) { this.listeners[name] = listener; },
    replaceChildren(...rows) { this.children = rows; counter.count('renderCommits'); } });
  const input = node();
  const list = node({ hidden: true, id: 'choices' });
  const field = node({ querySelector: selector => (selector === '[role="listbox"]' ? list : input) });
  const context = vm.createContext({ AbortController, document: {
    addEventListener() {}, querySelectorAll: () => [],
    createElement: () => { counter.count('nodesCreated'); return node(); },
  } });
  vm.runInContext(source, context);
  const choices = countedCollection(Array.from({ length: count }, (_, index) => ({ value: index, label: `Language ${index}` })), counter);
  context.attachSearchChoices(field, { choices: () => choices, onChoose() {} });
  return { counter, input };
}

test('bounded: a keystroke in a field of choices reads each name once and draws the list once', async () => {
  await measureScalePair({
    id: 'js:runtime/search-input.js#attachSearchChoices',
    small: 5,
    large: 22,
    run: async (count) => {
      const { counter, input } = load(count);
      input.value = 'lang';
      return counter.measure(() => input.listeners.input());
    },
    budgets: { itemsVisited: 22, nodesCreated: 22, renderCommits: 1, requests: 0 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 17 },
  });
});
