const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {
  countedCollection,
  createInteractionCounter,
  measureScalePair,
} = require('../helpers/bounded-interaction-counter');

const runtime = path.resolve(__dirname, '../../../music_app/static/js/runtime');
const SOURCES = ['browser-dialog-helpers.js', 'shell-navigation-drawer.js', 'track-modal-lightbox-helpers.js'];

// The real watch, focus and topmost-window code over a page of `cards` gallery cards. Every query of the document or of
// a window is counted, and so is every element read of what the document returns.
function openPage(cards) {
  const counter = createInteractionCounter();
  const focused = [];
  let changed = null;
  let document;
  const node = (extra = {}) => {
    const classes = new Set();
    return {
      hidden: false, isConnected: true, parentElement: null, tabIndex: -1,
      classList: {
        contains: name => classes.has(name),
        toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
      },
      contains(other) { return other === this || Boolean(other) && other.parentElement === this; },
      closest(selector) { return selector.includes('[hidden]') && !this.hidden ? null : this; },
      getClientRects() { return this.hidden ? [] : [{}]; },
      hasAttribute: () => true,
      compareDocumentPosition: () => 4,
      focus() { document.activeElement = this; focused.push(this.name); },
      ...extra,
    };
  };
  const body = node({ name: 'body' });
  const gallery = node({ name: 'gallery', offsetWidth: 1000, clientWidth: 990 });
  const pageCards = Array.from({ length: cards }, () => node({ name: 'card' }));
  const windows = new Map();
  document = {
    body,
    activeElement: body,
    getElementById(id) {
      counter.count('domQueries');
      return id === 'albums-scroll' ? gallery : windows.get(id) || null;
    },
    querySelectorAll(selector) {
      counter.count('domQueries');
      return countedCollection(selector.includes('.track-modal') ? [...windows.values()] : pageCards, counter);
    },
  };
  const context = vm.createContext({
    console, document, state: { ui: {} },
    getComputedStyle: element => ({ zIndex: String(element.layer || 'auto'), opacity: '1', visibility: 'visible' }),
    MutationObserver: class {
      constructor(callback) { changed = callback; }
      observe() {}
    },
  });
  context.window = context;
  for (const file of SOURCES) vm.runInContext(fs.readFileSync(path.join(runtime, file), 'utf8'), context);
  const ids = [...vm.runInContext('BACKGROUND_OVERLAY_IDS', context)];
  ids.forEach((id, index) => {
    const overlay = node({ name: id, hidden: true, layer: index + 1 });
    const part = node({ name: `${id} part`, parentElement: overlay });
    overlay.querySelector = () => { counter.count('domQueries'); return part; };
    windows.set(id, overlay);
  });
  context.installBackgroundOverlayWatch();
  return {
    counter, focused, pageCards, windows: ids.length,
    row: id => node({ name: 'row', parentElement: windows.get(id) }),
    show(id, open) { windows.get(id).hidden = !open; changed(); },
  };
}

test('BI opening and closing big windows reads the fixed list of windows, whatever the gallery holds', async () => {
  await measureScalePair({
    id: 'js:runtime/shell-navigation-drawer.js#installBackgroundOverlayWatch',
    small: 20,
    large: 5000,
    run: async (cards) => {
      const page = openPage(cards);
      assert.equal(page.windows, 15);
      const card = page.pageCards.at(-1);
      card.focus();
      const measured = await page.counter.measure(() => {
        page.show('track-modal', true);
        const row = page.row('track-modal');
        row.focus();
        page.show('tag-editor-modal', true);
        // What opened the upper window is gone, so closing it looks for the window below.
        row.isConnected = false;
        page.show('tag-editor-modal', false);
        page.show('track-modal', false);
      });
      assert.deepEqual(page.focused, [
        'card', 'track-modal part', 'row', 'tag-editor-modal part', 'track-modal part', 'card',
      ]);
      return measured;
    },
    budgets: { domQueries: 215, itemsVisited: 15 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
  });
});
