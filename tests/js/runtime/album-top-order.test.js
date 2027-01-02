const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');

const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/album-top-order.js'), 'utf8');
const ROW = 50;

// A page of plain objects that lays a grid out in one column of ROW-high places.
function load() {
  const counter = createInteractionCounter();
  const frames = [];
  const listenersOf = (listeners = {}) => ({
    listeners,
    addEventListener(type, listener) { counter.count('listeners'); listeners[type] = listener; },
    removeEventListener() {},
  });
  const classes = (names = new Set()) => ({ add: name => names.add(name), remove: name => names.delete(name), contains: name => names.has(name) });
  const element = (more = {}) => ({
    ...listenersOf(), dataset: {}, style: {}, children: [], offsetLeft: 0, offsetTop: 0, offsetWidth: 100, offsetHeight: ROW,
    scrollHeight: 0, clientHeight: 0, scrollTop: 0, classList: classes(), animate() {}, append() {}, remove() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 100, height: ROW }), ...more,
  });
  const gridOf = (count) => {
    const grid = element({
      insertBefore(fragment, item) { place(fragment, () => grid.children.indexOf(item)); },
    });
    const place = ({ items }, at) => {
      counter.count('domMutations');
      grid.children = grid.children.filter(child => !items.includes(child));
      grid.children.splice(at(), 0, ...items);
    };
    grid.children = Array.from({ length: count }, (_, index) => {
      const item = element({
        id: index + 1,
        after(fragment) { place(fragment, () => grid.children.indexOf(item) + 1); },
        querySelector() { counter.count('domQueries'); return { set textContent(value) { counter.count('domMutations'); item.number = value; }, getBoundingClientRect: item.getBoundingClientRect }; },
        getBoundingClientRect: () => ({ left: 0, top: item.offsetTop, width: 100, height: ROW }),
      });
      Object.defineProperty(item, 'offsetTop', { get: () => grid.children.indexOf(item) * ROW });
      return item;
    });
    return grid;
  };
  const document = { ...listenersOf(), documentElement: element(), createDocumentFragment: () => ({ append(...items) { this.items = items; } }) };
  const context = {
    AbortController, document, console, performance: { now: () => frames.length * 16 },
    window: { ...listenersOf(), matchMedia: () => ({ matches: false }) },
    getComputedStyle: () => ({ gridTemplateColumns: '100px', rowGap: '0px', overflowY: 'visible' }),
    scheduleBrowserAnimationFrame(callback) { counter.count('animationFrames'); return frames.push(callback); },
    cancelBrowserAnimationFrame() {}, scheduleBrowserTimeout() {}, clearBrowserTimeout() {}, escapeHtml: String,
    ButtonComponent: { renderButton: () => '' }, buildUtilityAlbumArtbox: () => '',
    ResizeObserver: class { constructor() { counter.count('observers'); } observe() {} disconnect() {} },
  };
  vm.createContext(context);
  vm.runInContext(source, context);
  return { context, counter, document, element, gridOf, frame() { frames.splice(0).forEach(run => run()); } };
}

function lift(page, count, at) {
  const grid = page.gridOf(count);
  const item = grid.children[at];
  const ended = [];
  page.context.carryAlbum({ clientX: 10, clientY: at * ROW + 10, pointerId: 1 }, { item, lifted: item, grid, onEnd: moved => ended.push(moved) });
  const move = (y) => page.document.listeners.pointermove({ pointerId: 1, buttons: 1, clientX: 10, clientY: y, stopPropagation() {} });
  return { grid, item, ended, move, drop: () => page.document.listeners.pointerup({ pointerId: 1 }) };
}

test('bounded interaction: moving an album one place does the same work in a top of 10 and of 2,000', async () => {
  await measureScalePair({
    id: 'js:runtime/album-top-order.js#carryAlbum', small: 10, large: 2000,
    budgets: { domQueries: 6, domMutations: 3, animationFrames: 3, requests: 0 }, growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
    async run(count) {
      const page = load();
      return page.counter.measure(() => {
        const { grid, ended, move, drop } = lift(page, count, 4);
        move(5 * ROW + 10);
        page.frame();
        drop();
        assert.deepEqual(grid.children.slice(3, 7).map(({ id }) => id), [4, 6, 5, 7]);
        assert.deepEqual(grid.children.slice(4, 6).map(({ number }) => number), ['5', '6']);
        assert.deepEqual(ended, [true]);
      });
    },
  });
});

test('bounded interaction: a carried album is drawn once a frame, however often the pointer reports', async () => {
  await measureScalePair({
    id: 'js:runtime/album-top-order.js#draw', small: 1, large: 500,
    budgets: { domQueries: 3, domMutations: 3, animationFrames: 1, requests: 0 }, growth: { metric: 'domMutations', largeMinusSmallMax: 0 },
    async run(moves) {
      const page = load();
      const { move } = lift(page, 20, 4);
      return page.counter.measure(() => {
        for (let index = 0; index < moves; index += 1) move(5 * ROW + 10);
        page.frame();
      });
    },
  });
});

test('bounded interaction: the small gallery installs the same listeners for 10 and for 2,000 albums', async () => {
  await measureScalePair({
    id: 'js:runtime/album-top-order.js#openAlbumTopArranging', small: 10, large: 2000,
    budgets: { listeners: 8, observers: 1, requests: 0 }, growth: { metric: 'listeners', largeMinusSmallMax: 0 },
    async run(count) {
      const page = load();
      const { context, document, element } = page;
      const view = element({ firstElementChild: page.gridOf(count) });
      const made = [view, element({ children: [element(), element()] })];
      const gallery = element({ after() {} });
      Object.assign(document, { getElementById: () => gallery, querySelector: () => element(), createElement: () => made.shift() });
      const albums = Array.from({ length: count }, (_, index) => ({ id: index + 1, title: 'Tide', artist: 'Fern', year: 2001 }));
      return page.counter.measure(() => { context.openAlbumTopArranging('t1', albums); });
    },
  });
});

test('the place a carried album came from is marked until it is let go', () => {
  const page = load();
  const { grid, item, move, drop } = lift(page, 6, 1);
  const marked = () => grid.children.filter(({ classList }) => classList.contains('is-carry-origin')).map(({ id }) => id);
  move(4 * ROW + 10);
  page.frame();
  assert.deepEqual(marked(), [3], 'the album that stands in its place meanwhile');
  move(1 * ROW + 10);
  page.frame();
  assert.deepEqual(marked(), []);
  assert.equal(grid.children[1], item);
  move(3 * ROW + 10);
  page.frame();
  drop();
  assert.deepEqual(marked(), []);
});

test('an album let go on its own place has not moved', () => {
  const page = load();
  const { ended, move, drop } = lift(page, 6, 1);
  move(4 * ROW + 10);
  page.frame();
  move(1 * ROW + 10);
  page.frame();
  drop();
  assert.deepEqual(ended, [false]);
});

test('Escape puts a carried album back where it was', () => {
  const page = load();
  const { grid, ended, move } = lift(page, 6, 1);
  move(4 * ROW + 10);
  page.frame();
  assert.equal(grid.children[4].id, 2);
  page.context.window.listeners.keydown({ key: 'Escape', preventDefault() {}, stopImmediatePropagation() {} });
  assert.deepEqual(grid.children.map(({ id }) => id), [1, 2, 3, 4, 5, 6]);
  assert.deepEqual(ended, [false]);
});

test('the albums of the Edit window sort as the server sorts them', () => {
  const { context } = load();
  const albums = [
    { id: 1, title: 'B', artist: 'The Beta', artist_sort: 'beta', year: 2001, released: '', position: 3 },
    { id: 2, title: 'A', artist: 'Alpha', artist_sort: 'alpha', year: 0, released: '', position: 1 },
    { id: 3, title: 'C', artist: 'Alpha', artist_sort: 'alpha', year: 2001, released: '2001-05-01', position: 2 },
  ];
  const ids = order => [...context.sortAlbumTopEntries(albums, order)].map(({ id }) => id);
  assert.deepEqual(ids('original'), [2, 3, 1]);
  assert.deepEqual(ids('year'), [3, 1, 2], 'a known date comes first, no year last');
  assert.deepEqual(ids('artist'), [3, 2, 1]);
  albums[2].own_place = 1;
  albums[0].own_place = 2;
  assert.deepEqual(ids('custom'), [3, 1, 2], 'an album without a place by hand is last');
});
