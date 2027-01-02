const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
const { createCountedDom } = require('../helpers/counted-dom.js');

const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/floating-window.js'), 'utf8');

// A page that already holds `cardCount` cards, with one button a window opens from.
function page(counter, cardCount, innerWidth = 1280) {
  const { CountedElement, createElement } = createCountedDom(counter);
  const windowListeners = new Map();
  const covers = [new CountedElement('div', { hidden: true }), new CountedElement('div', { hidden: true })];
  const watched = [];
  const body = new CountedElement('body');
  countedCollection(Array.from({ length: cardCount }, () => new CountedElement('section')), counter).forEach(card => body.appendChild(card));
  const anchor = new CountedElement('button', { rect: { left: 1200, top: 60, right: 1240, bottom: 100, width: 40, height: 40 }, getClientRects: () => [1] });
  body.appendChild(anchor);
  const document = {
    body, activeElement: anchor,
    createElement(tagName) {
      const element = createElement(tagName);
      element.ownerDocument = document;
      element.rect = { left: 0, top: 0, right: 320, bottom: 160, width: 320, height: 160 };
      for (const part of ['.floating-window__bar', '.floating-window__body', '.floating-window__after-title']) element.selectors.set(part, new CountedElement('div'));
      return element;
    },
    querySelector(_selector) { counter.count('domQueries'); return null; },
    // The app's big windows, all closed.
    querySelectorAll(_selector) { counter.count('domQueries'); return covers; },
    addEventListener() {}, removeEventListener() {},
  };
  anchor.ownerDocument = document;
  const context = vm.createContext({
    document,
    window: {
      innerWidth, innerHeight: 800,
      addEventListener(type, listener) { counter.count('listeners'); windowListeners.set(type, listener); },
      removeEventListener(type) { windowListeners.delete(type); },
    },
    escapeHtml: String, requestAnimationFrame: callback => callback(),
    MutationObserver: class {
      constructor(callback) { this.callback = callback; }
      observe(target) { counter.count('observers'); watched.push({ target, observer: this }); }
      disconnect() { watched.length = 0; }
    },
    ButtonComponent: { renderActionButton: () => '<button data-close-floating-window="1"></button>' },
  });
  vm.runInContext(source, context);
  return { context, body, anchor, windowListeners, document, covers, watched };
}

test('a window opens under the button it came from, and Escape closes it and returns focus there', () => {
  const { context, body, anchor, windowListeners, document } = page(createInteractionCounter(), 3);
  let closed = 0;
  const opened = context.openFloatingWindow({ title: 'Add a site', bodyHtml: '<form></form>', anchor, onClose: () => { closed += 1; } });
  assert.equal(opened.element.getAttribute('aria-label'), 'Add a site');
  assert.match(opened.element.innerHTML, /<span class="floating-window__title" data-hover-label>Add a site<\/span>[\s\S]*<div class="floating-window__body"><form><\/form><\/div>/);
  // Its right edge under the button's right edge, 8px below it.
  assert.deepEqual([opened.element.style.left, opened.element.style.top], ['920px', '108px']);
  assert.equal(document.activeElement, opened.element);
  windowListeners.get('keydown')({ key: 'Escape', target: opened.element, preventDefault() {}, stopPropagation() {} });
  assert.equal(body.contains(opened.element), false);
  assert.equal(document.activeElement, anchor);
  assert.equal(closed, 1);
  assert.equal(windowListeners.size, 0);
});

test('at phone width the window is a bottom sheet over a backdrop, and a tap on the backdrop closes it', () => {
  const { context, body, anchor } = page(createInteractionCounter(), 3, 400);
  const { element } = context.openFloatingWindow({ title: 'Add a site', anchor });
  assert.equal(element.className, 'floating-window floating-window--sheet');
  const backdrop = body.children.at(-2);
  assert.equal(backdrop.className, 'floating-window-backdrop');
  backdrop.dispatch('click');
  assert.equal(body.contains(element) || body.contains(backdrop), false);
});

test('a big window opening over a floating window closes it; one already open under it does not', () => {
  const { context, body, anchor, covers, watched } = page(createInteractionCounter(), 0);
  covers[1].hidden = false;
  const { element } = context.openFloatingWindow({ title: 'Add a site', anchor });
  assert.deepEqual(watched.map(({ target }) => target), [covers[0]], 'only the closed one is watched');
  covers[0].hidden = false;
  watched[0].observer.callback([{ target: covers[0] }]);
  assert.equal(body.contains(element), false);
  assert.equal(watched.length, 0, 'nothing is watched once the window is closed');
});

test('bounded interaction: a resized page moves the open window back on screen, whatever the page holds', async () => {
  const run = async (cardCount) => {
    const counter = createInteractionCounter();
    const { context, anchor, windowListeners } = page(counter, cardCount);
    const { element } = context.openFloatingWindow({ title: 'Add a site', anchor });
    const resize = windowListeners.get('resize');
    const work = await counter.measure(() => {
      for (let step = 0; step < 10; step += 1) {
        context.window.innerWidth = 1200 - step * 20;
        element.rect = { ...element.rect, left: 920, right: 1240 };
        resize();
      }
    });
    assert.equal(element.style.left, '692px', 'the window stays 8px inside the narrowed page');
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/floating-window.js#openFloatingWindow',
    small: 20,
    large: 1000,
    run,
    budgets: { itemsVisited: 0, domQueries: 10, domMutations: 0, renderCommits: 0, nodesCreated: 0, listeners: 0, observers: 0 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
  });
});
