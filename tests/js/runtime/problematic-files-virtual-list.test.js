const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const sourcePath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'problematic-files-virtual-list.js',
);

function loadVirtualList({ ResizeObserver, getComputedStyle, innerHeight = 800, addEventListener = () => {}, removeEventListener = () => {} } = {}) {
  const frames = [];
  const context = {
    window: {
      ResizeObserver,
      getComputedStyle,
      innerHeight,
      requestAnimationFrame(callback) {
        frames.push(callback);
        return frames.length;
      },
      cancelAnimationFrame() {},
      addEventListener,
      removeEventListener,
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(sourcePath, 'utf8'), context, { filename: sourcePath });
  return { api: context.window.ProblematicFilesVirtualList, frames };
}

function createList(overrides = {}) {
  const listeners = new Map();
  const document = { activeElement: null };
  class Element {
    constructor(tagName) {
      this.tagName = tagName;
      this.ownerDocument = document;
      this.children = [];
      this.parentNode = null;
      this.attributes = {};
      this.dataset = {};
      this.style = { cssText: '' };
    }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    getAttribute(name) { return this.attributes[name] ?? null; }
    get firstElementChild() { return this.children[0] || null; }
    get nextElementSibling() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] || null; }
    contains(node) { return node === this || this.children.some(child => child.contains(node)); }
    closest(selector) {
      const attribute = selector.match(/^\[([^\]]+)\]$/)?.[1];
      return attribute && this.getAttribute(attribute) !== null ? this : this.parentNode?.closest(selector) || null;
    }
    focus() { document.activeElement = this; }
    remove() {
      if (!this.parentNode) return;
      if (this.contains(document.activeElement)) document.activeElement = null;
      this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1);
      this.parentNode = null;
    }
    insertBefore(node, reference) {
      if (node === reference) return node;
      node.remove();
      const index = reference === null ? this.children.length : this.children.indexOf(reference);
      assert.ok(index >= 0, 'reference must belong to the parent');
      this.children.splice(index, 0, node);
      node.parentNode = this;
      return node;
    }
    replaceChildren(...nodes) {
      [...this.children].forEach(node => node.remove());
      nodes.forEach(node => this.insertBefore(node, null));
    }
    get innerHTML() { return this.children.map(child => child.outerHTML).join(''); }
    get outerHTML() {
      const attributes = { ...this.attributes };
      if (this.className) attributes.class = this.className;
      if (this.style.cssText) attributes.style = this.style.cssText;
      const markup = Object.entries(attributes).map(([name, value]) => ` ${name}="${value}"`).join('');
      return `<${this.tagName}${markup}>${this.innerHTML}</${this.tagName}>`;
    }
  }
  document.createElement = tagName => {
    if (tagName !== 'template') return new Element(tagName);
    const content = new Element('fragment');
    return { content, set innerHTML(html) {
      const matches = [...html.matchAll(/<([a-z]+)([^>]*)><\/\1>/g)];
      assert.ok(matches.length && matches.map(([whole]) => whole).join('') === html, 'fixture expects empty rendered elements');
      content.replaceChildren(...matches.map(([, tagName, attributes]) => {
        const element = new Element(tagName);
        for (const [, name, value] of attributes.matchAll(/([\w-]+)="([^"]*)"/g)) element.setAttribute(name, value);
        return element;
      }));
    } };
  };
  return Object.assign(new Element('div'), {
    clientHeight: 340,
    clientWidth: 320,
    dataset: {},
    scrollLeft: 0,
    scrollTop: 0,
    addEventListener(type, callback) {
      listeners.set(type, callback);
    },
    removeEventListener(type, callback) {
      if (listeners.get(type) === callback) listeners.delete(type);
    },
    emit(type, event = {}) {
      listeners.get(type)?.(event);
    },
    listenerCount() {
      return listeners.size;
    },
    ...overrides,
  });
}

function makeItems(count) {
  return Array.from({ length: count }, (_value, index) => ({ key: `album-${index}` }));
}

function mountedKeys(html) {
  return [...html.matchAll(/data-problematic-album-key="([^"]+)"/g)].map((match) => match[1]);
}

test('vertical window mounts a bounded overscanned subset of 706 rows', () => {
  const { api } = loadVirtualList();
  const list = createList();
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
  });

  virtualList.render(makeItems(706), 'album-0');

  assert.deepEqual(mountedKeys(list.innerHTML), makeItems(11).map((item) => item.key));
  assert.equal(list.dataset.problematicMountedCount, '11');
  assert.equal(list.dataset.problematicVirtualStart, '0');
  assert.equal(list.dataset.problematicVirtualEnd, '11');
  assert.match(list.innerHTML, /data-problematic-virtual-spacer="after"/);
});

test('a row\'s attached lines mount, stay under it and unmount with it', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  const virtualList = api.create({
    list,
    rowStride: 34,
    overscan: 0,
    renderRow: item => `<div data-problematic-album-key="${item.key}"></div>`
      + (item.key === 'album-1' ? `<div data-attached-line="${item.key}"></div>` : ''),
  });
  virtualList.render(makeItems(40), '');
  const order = () => list.children.map(node => node.getAttribute('data-problematic-album-key')
    || (node.getAttribute('data-attached-line') && `line ${node.getAttribute('data-attached-line')}`)
    || node.getAttribute('data-problematic-virtual-spacer'));
  assert.deepEqual(order().slice(0, 5), ['before', 'album-0', 'album-1', 'line album-1', 'album-2']);

  list.scrollTop = 34 * 20;
  list.emit('scroll');
  frames.shift()();
  assert.equal(order().includes('line album-1'), false, 'it unmounts with its row');
  list.scrollTop = 0;
  list.emit('scroll');
  frames.shift()();
  assert.deepEqual(order().slice(0, 5), ['before', 'album-0', 'album-1', 'line album-1', 'album-2']);
});

test('scroll schedules one range update and keeps mounted rows bounded', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
  });
  virtualList.render(makeItems(706), 'album-0');

  list.scrollTop = 6800;
  list.emit('scroll');
  list.emit('scroll');
  assert.equal(frames.length, 1);
  frames.shift()();

  const keys = mountedKeys(list.innerHTML);
  assert.ok(keys.length <= 17);
  assert.ok(keys.includes('album-100'));
  assert.ok(Number(list.dataset.problematicVirtualStart) > 0);
});

test('near-end scrolling requests another page while keeping mounted rows bounded', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  let pageRequests = 0;
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
    onNearEnd() { pageRequests += 1; },
  });
  virtualList.render(makeItems(50), 'album-0');
  assert.equal(pageRequests, 0);

  list.scrollTop = 50 * 68;
  list.emit('scroll');
  frames.shift()();

  assert.equal(pageRequests, 1);
  assert.ok(Number(list.dataset.problematicMountedCount) <= 17);
});

test('pagination prefetches several viewports before the visible list end', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  let pageRequests = 0;
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
    onNearEnd() { pageRequests += 1; },
  });
  virtualList.render(makeItems(50), 'album-0');
  assert.equal(pageRequests, 0);

  list.scrollTop = 25 * 68;
  list.emit('scroll');
  frames.shift()();

  assert.equal(pageRequests, 1);
  assert.ok(Number(list.dataset.problematicVirtualEnd) < 50, 'prefetch happens before the user reaches the temporary end');
});

// FTC-UTIL-PROBLEMS-016 bounds the pages a fresh list reads ahead by this extent: four screens past the visible end.
test('the list reads ahead exactly to its read-ahead extent and no further', () => {
  const { api, frames } = loadVirtualList();
  const extent = api.readAheadExtent({ offset: 0, viewport: 600 });
  assert.equal(extent, 9 + 36, 'nine visible rows of 68 px, then four screens');
  assert.equal(api.readAheadExtent({ offset: 0, viewport: 60 }), 1 + 6, 'at least the overscan');
  for (const [loaded, asks] of [[extent, 1], [extent + 1, 0]]) {
    const list = createList({ clientHeight: 600 });
    let pageRequests = 0;
    api.create({ list, renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
      onNearEnd() { pageRequests += 1; } }).render(makeItems(loaded), 'album-0');
    while (frames.length) frames.shift()();
    assert.equal(pageRequests > 0, Boolean(asks), `${loaded} loaded rows ${asks ? 'ask' : 'never ask'} for the next page`);
  }
});

// FTC-UTIL-PROBLEMS-016: a list sized by its rows (an empty "Searching..." list is short) showed eight of nine
// search matches for a frame, then all nine once it had grown. The render mounts the settled window at once.
test('a list that grows as its rows mount shows every row that fits in the same render', () => {
  const { api } = loadVirtualList();
  const list = createList();
  Object.defineProperty(list, 'clientHeight', {
    // As tall as its mounted rows, up to the 612 px the panel gives it; an empty list is two rows tall.
    get() { return Math.min(612, Math.max(136, 68 * list.children.filter((child) => child.getAttribute('data-problematic-album-key')).length)); },
  });
  const rows = [];
  api.create({ list, renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>` })
    .render(makeItems(9), '');
  for (const child of list.children) if (child.getAttribute('data-problematic-album-key')) rows.push(child.getAttribute('data-problematic-album-key'));
  assert.deepEqual(rows, makeItems(9).map((item) => item.key));
  assert.equal(list.dataset.problematicMountedCount, '9');
});

test('reveal scrolls an offscreen selected row into the mounted range', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
  });
  virtualList.render(makeItems(706), 'album-0');

  virtualList.reveal('album-700');
  assert.ok(list.scrollTop > 0);
  frames.shift()();
  assert.ok(mountedKeys(list.innerHTML).includes('album-700'));
});

test('initial render reveals an offscreen selected row', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
  });

  virtualList.render(makeItems(706), 'album-700');
  assert.ok(mountedKeys(list.innerHTML).includes('album-700'), 'selected row must be mounted before render returns');
  frames.shift()();

  assert.ok(list.scrollTop > 0);
  assert.ok(mountedKeys(list.innerHTML).includes('album-700'));
});

test('a row strip that scrolls sideways is windowed horizontally', () => {
  const { api } = loadVirtualList({
    getComputedStyle: () => ({ display: 'flex', flexDirection: 'row', overflowX: 'auto', overflowY: 'hidden' }),
  });
  const list = createList();
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
  });

  virtualList.render(makeItems(706), 'album-0');

  assert.equal(list.dataset.problematicVirtualAxis, 'horizontal');
  assert.ok(mountedKeys(list.innerHTML).length < 20);
  assert.match(list.innerHTML, /style="width:/);
});

test('a column the page scrolls (the phone Settings page) is windowed against the screen, whatever scrolls it', () => {
  const documentListeners = new Map();
  let pageScroll = 0;
  const { api, frames } = loadVirtualList({
    innerHeight: 700,
    getComputedStyle: () => ({ display: 'flex', flexDirection: 'column', overflowX: 'visible', overflowY: 'visible' }),
  });
  const list = createList({ getBoundingClientRect: () => ({ top: 120 - pageScroll }) });
  list.ownerDocument.addEventListener = (type, callback, options) => {
    assert.equal(options.capture, true, 'a scroll of any element that moves the page reaches the list');
    documentListeners.set(type, callback);
  };
  list.ownerDocument.removeEventListener = (type) => documentListeners.delete(type);
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
  });

  virtualList.render(makeItems(706), 'album-0');
  assert.equal(list.dataset.problematicVirtualAxis, 'vertical');
  assert.match(list.innerHTML, /style="height:0px"/);
  assert.match(list.innerHTML, new RegExp(`style="height:${(706 - 17) * 68}px"`), 'the column keeps the full height');
  assert.equal(list.listenerCount(), 1, 'the list itself listens only for keys');

  // Scrolling the page to the end mounts the last rows.
  pageScroll = 120 + 706 * 68 - 700;
  documentListeners.get('scroll')();
  frames.shift()();
  const keys = mountedKeys(list.innerHTML);
  assert.equal(keys.at(-1), 'album-705');
  assert.ok(keys.length < 30);
  virtualList.dispose();
  assert.equal(documentListeners.size, 0);
});

// Twelve open kinds of the Edits Queue stand below one another in one page: each mounted a screen of rows wherever it
// stood, 364 rows in all, while the first alone filled the screen.
test('lists far below the screen of a long page mount a few rows, and a whole screen of them before they are seen', () => {
  const PAGE = { innerHeight: 900, stride: 37, screen: Math.ceil(900 / 37) + 6, few: 7 };
  let pageScroll = 0;
  const { api, frames } = loadVirtualList({
    innerHeight: PAGE.innerHeight,
    getComputedStyle: () => ({ display: 'block', overflowX: 'visible', overflowY: 'visible' }),
  });
  const documentListeners = [];
  const lists = Array.from({ length: 12 }, (_unused, index) => {
    const list = createList({ getBoundingClientRect: () => ({ top: 120 + index * (50 * PAGE.stride + 40) - pageScroll }) });
    list.ownerDocument.addEventListener = (_type, callback) => documentListeners.push(callback);
    const virtualList = api.create({ list, rowStride: PAGE.stride,
      renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>` });
    virtualList.render(makeItems(50), '');
    return { list, virtualList, top: 120 + index * (50 * PAGE.stride + 40) };
  });
  const mounted = () => lists.map(({ list }) => mountedKeys(list.innerHTML).length);
  const settle = () => { while (frames.length) frames.shift()(); };
  assert.deepEqual(mounted(), [PAGE.screen, ...Array(11).fill(PAGE.few)], 'the first fills the screen');

  // The room of the rows not mounted is kept, so nothing below moves when they mount.
  assert.match(lists[5].list.innerHTML, new RegExp(`style="height:${(50 - PAGE.few) * PAGE.stride}px"`));

  // Whatever is on screen after any scroll step is mounted, the start of the next list a screen ahead.
  for (pageScroll = 0; pageScroll < lists[4].top; pageScroll += 150) {
    documentListeners.forEach((listener) => listener({ type: 'scroll' }));
    settle();
    lists.forEach(({ list, top }, index) => {
      const place = top - pageScroll;
      if (place < 0 || place > PAGE.innerHeight) return;
      assert.equal(mountedKeys(list.innerHTML).length, PAGE.screen, `list ${index} at ${place}px`);
    });
    assert.ok(mounted().reduce((sum, count) => sum + count, 0) <= 200, `${mounted()} at ${pageScroll}px`);
  }

  // What stood above goes away without a scroll: the list told so has its rows in the same frame.
  const later = lists[9];
  assert.equal(mountedKeys(later.list.innerHTML).length, PAGE.few);
  pageScroll = later.top - 200;
  later.virtualList.moved();
  settle();
  assert.equal(mountedKeys(later.list.innerHTML).length, PAGE.screen);

  // A row that is not mounted is still brought in.
  pageScroll = 0;
  lists[11].virtualList.reveal('album-40');
  assert.ok(mountedKeys(lists[11].list.innerHTML).includes('album-40'));
});

test('a pass that keeps the list\'s rows says nothing of changed rows; one that mounts or removes some says it once', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  let changes = 0;
  const virtualList = api.create({ list, onRowsChanged: () => { changes += 1; },
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>` });
  virtualList.render(makeItems(706), '');
  assert.equal(changes, 1);

  list.emit('scroll');
  frames.splice(0).forEach((frame) => frame());
  assert.equal(changes, 1, 'the same rows');

  list.scrollTop = 20_000;
  list.emit('scroll');
  frames.splice(0).forEach((frame) => frame());
  assert.equal(changes, 2, 'other rows, told once');
});

test('a render draws again only the mounted rows whose content changed, and a scroll compares none', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  const drawn = [];
  let compared = 0;
  const virtualList = api.create({ list, rowVersion: (item) => { compared += 1; return item.state; },
    renderRow: (item) => { drawn.push(item.key); return `<button data-problematic-album-key="${item.key}"></button>`; } });
  const rows = makeItems(40).map((item) => ({ ...item, state: 'pending' }));
  virtualList.render(rows, '');
  const mounted = [...list.children];
  drawn.length = 0;

  virtualList.render(rows.map((row, index) => ({ ...row, state: index === 2 ? 'approved' : row.state })), '');
  assert.deepEqual(drawn, [rows[2].key]);
  assert.deepEqual(mounted.map((node, index) => list.children[index] === node).filter((same) => !same).length, 1, 'every other row keeps its node');

  compared = 0;
  list.emit('scroll');
  frames.splice(0).forEach((frame) => frame());
  assert.equal(compared, 0);
});

test('while its scroll bar is held a list takes in no rows read ahead, and lists them once the bar is let go', () => {
  const pageListeners = new Map();
  const { api, frames } = loadVirtualList({
    addEventListener: (type, callback) => pageListeners.set(type, callback),
    removeEventListener: (type) => pageListeners.delete(type),
  });
  const list = createList();
  Object.assign(list, { clientLeft: 0, clientTop: 0, clientWidth: 285, scrollHeight: 5000,
    getBoundingClientRect: () => ({ left: 0, right: 300, top: 0, bottom: 600 }) });
  const virtualList = api.create({ list, renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>` });
  const spacerAfter = () => list.children.at(-1).style.cssText;
  virtualList.render(makeItems(100), '');
  const before = spacerAfter();

  // A press on a row is no press on the bar.
  pageListeners.get('pointerdown')({ target: list, clientX: 100, clientY: 50 });
  assert.equal(pageListeners.has('pointermove'), false);

  pageListeners.get('pointerdown')({ target: list, clientX: 292, clientY: 50 });
  virtualList.render(makeItems(150), 'album-0', { ahead: true, pushes: false, footer: 'Loading more results' });
  frames.splice(0).forEach((frame) => frame());
  assert.equal(spacerAfter(), before, 'the bar stays as long as it was');
  // The pointer moves with the bar, and a script's own scroll of the area ends: still held.
  pageListeners.get('pointermove')({ type: 'pointermove', buttons: 1 });
  pageListeners.get('scrollend')?.({ type: 'scrollend', target: list });
  frames.splice(0).forEach((frame) => frame());
  assert.equal(spacerAfter(), before);

  // The move that tells of the release does no work of its own: the lists draw in the next frame.
  pageListeners.get('pointermove')({ type: 'pointermove', buttons: 0 });
  assert.equal(spacerAfter(), before);
  assert.equal(frames.length, 1);
  frames.splice(0).forEach((frame) => frame());
  assert.equal(list.children.at(-1).textContent, 'Loading more results', 'with the status line that came with them');
  assert.notEqual(list.children.at(-2).style.cssText, before, 'the rows read ahead are listed');
  assert.equal(pageListeners.has('pointermove'), false);
  virtualList.dispose();
});

test('a render that only changes listed rows lets no waiting row in, and one that brings a new row lists them all', () => {
  const pageListeners = new Map();
  const { api, frames } = loadVirtualList({
    addEventListener: (type, callback) => pageListeners.set(type, callback),
    removeEventListener: (type) => pageListeners.delete(type),
  });
  const list = createList();
  Object.assign(list, { clientLeft: 0, clientTop: 0, clientWidth: 285, scrollHeight: 5000,
    getBoundingClientRect: () => ({ left: 0, right: 300, top: 0, bottom: 600 }) });
  const virtualList = api.create({ list, rowVersion: (item) => item.state || '',
    renderRow: (item) => `<button data-problematic-album-key="${item.key}">${item.state || ''}</button>` });
  const spacerAfter = () => list.children.at(-1).style.cssText;
  virtualList.render(makeItems(100), '');
  const before = spacerAfter();
  pageListeners.get('pointerdown')({ target: list, clientX: 292, clientY: 50 });
  virtualList.render(makeItems(150), '', { ahead: true, pushes: false });
  frames.splice(0).forEach((frame) => frame());
  assert.equal(spacerAfter(), before, 'the rows read ahead wait');

  // A listed row changes: the 50 rows still wait.
  virtualList.render(makeItems(150).map((item, at) => (at === 1 ? { ...item, state: 'decided' } : item)), '');
  frames.splice(0).forEach((frame) => frame());
  assert.equal(spacerAfter(), before, 'a changed row lets no waiting row in');

  // A row nobody held: the list itself changed, so everything is listed.
  virtualList.render([...makeItems(150), { key: 'album-new' }], '');
  frames.splice(0).forEach((frame) => frame());
  assert.notEqual(spacerAfter(), before);
  virtualList.dispose();
});

// A list of 50 rows and 300 px of other content below it, in a page of 700 px scrolled to its very end: the list's end
// is on screen, and no scroll down can take it off. `arrive` brings rows read ahead.
function pageAtItsEnd({ renderRow = (item) => `<button data-problematic-album-key="${item.key}"></button>` } = {}) {
  const pageListeners = new Map();
  const listeners = new Map();
  const loaded = loadVirtualList({
    innerHeight: 700,
    getComputedStyle: (node) => ({ display: 'block', overflowX: 'visible', overflowY: node === scroller ? 'auto' : 'visible' }),
    addEventListener: (type, callback) => pageListeners.set(type, callback),
    removeEventListener: (type) => pageListeners.delete(type),
  });
  const height = () => list.children.reduce((sum, node) => sum + Number(/height:(\d+)px/.exec(node.style.cssText)?.[1] ?? 68), 0);
  const scroller = { scrollTop: 0, clientLeft: 0, clientWidth: 285, clientHeight: 700, parentElement: null,
    get scrollHeight() { return 120 + height() + 300; },
    getBoundingClientRect: () => ({ left: 0, right: 300, top: 0, bottom: 700 }),
    contains: () => true, hasAttribute: () => false, setAttribute() {}, removeAttribute() {}, querySelector: () => null,
    addEventListener: (type, callback) => listeners.set(type, callback),
    removeEventListener: (type, callback) => { if (listeners.get(type) === callback) listeners.delete(type); } };
  const list = createList({ parentElement: scroller, getBoundingClientRect: () => {
    const top = 120 - scroller.scrollTop;
    return { top, bottom: top + height(), height: height() };
  } });
  Object.assign(list.ownerDocument, { addEventListener() {}, removeEventListener() {} });
  const virtualList = loaded.api.create({ list, renderRow });
  virtualList.render(makeItems(50), '');
  const settle = () => { while (loaded.frames.length) loaded.frames.shift()(); };
  const toEnd = () => { scroller.scrollTop = scroller.scrollHeight - 700; virtualList.sync(); };
  toEnd();
  return { ...loaded, list, scroller, listeners, pageListeners, virtualList, settle, toEnd,
    arrive: (rows = makeItems(100)) => { virtualList.render(rows, '', { ahead: true }); settle(); },
    listed: () => (height() / 68) };
}

for (const [name, push] of Object.entries({
  'a wheel turn': ({ listeners }) => listeners.get('wheel')({ deltaY: 100 }),
  'a finger moving up': ({ listeners }) => {
    listeners.get('touchstart')({ type: 'touchstart', touches: [{ clientY: 400 }] });
    listeners.get('touchmove')({ type: 'touchmove', touches: [{ clientY: 380 }] });
  },
  'Page Down': ({ listeners }) => listeners.get('keydown')({ key: 'PageDown', target: {} }),
  'the scroll bar let go there': ({ scroller, pageListeners }) => {
    pageListeners.get('pointerdown')({ target: scroller, clientX: 292, clientY: 690 });
    pageListeners.get('pointerup')({ type: 'pointerup' });
  },
})) {
  test(`rows waiting below a list's end are listed by one more push at the page's very end: ${name}`, () => {
    const page = pageAtItsEnd();
    assert.equal(page.listeners.size, 0, 'nothing waits: nothing listens');
    page.arrive();
    assert.equal(page.listed(), 50, 'the page stands still until then');
    assert.equal(page.listeners.size, 4);

    push(page);
    page.settle();
    assert.equal(page.listed(), 100);
    assert.equal(page.listeners.size, 0);
    page.virtualList.dispose();
  });
}

test('rows waiting below a list\'s end stay waiting for a push up, a zoom, a key typed in a field, and away from the page\'s end', () => {
  const page = pageAtItsEnd();
  page.arrive();
  const { listeners, scroller } = page;
  listeners.get('wheel')({ deltaY: -100 });
  listeners.get('wheel')({ deltaY: 100, ctrlKey: true });
  listeners.get('touchstart')({ type: 'touchstart', touches: [{ clientY: 380 }] });
  listeners.get('touchmove')({ type: 'touchmove', touches: [{ clientY: 400 }] });
  listeners.get('keydown')({ key: 'ArrowUp', target: {} });
  listeners.get('keydown')({ key: 'End', target: { closest: () => ({}) } });
  scroller.scrollTop -= 100;
  listeners.get('wheel')({ deltaY: 100 });
  assert.equal(page.frames.length, 0);
  page.virtualList.sync();
  assert.equal(page.listed(), 50);
  page.virtualList.dispose();
  assert.equal(listeners.size, 0);
});

test('a scroll bar let go at the page\'s very end also lists the rows that come after it, until the page is scrolled up', () => {
  const letGo = ({ scroller, pageListeners, settle }) => {
    pageListeners.get('pointerdown')({ target: scroller, clientX: 292, clientY: 690 });
    pageListeners.get('pointerup')({ type: 'pointerup' });
    settle();
  };
  const stayed = pageAtItsEnd();
  letGo(stayed);
  stayed.arrive();
  assert.equal(stayed.listed(), 100);

  const left = pageAtItsEnd();
  letGo(left);
  left.scroller.scrollTop -= 200;
  left.virtualList.sync();
  left.toEnd();
  left.arrive();
  assert.equal(left.listed(), 50);
  [stayed, left].forEach(({ virtualList }) => virtualList.dispose());
});

test('rows a render brings above the first one on screen leave it where it is, and nothing else moves the list', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  const virtualList = api.create({ list, renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>` });
  const rows = makeItems(100);
  const came = (prefix, count) => Array.from({ length: count }, (_value, index) => ({ key: `${prefix}-${index}` }));
  const scrollTo = (top) => {
    list.scrollTop = top;
    list.emit('scroll');
    frames.splice(0).forEach((frame) => frame());
  };
  virtualList.render(rows, '', { ahead: true, pushes: false });

  // Row 50 is the first on screen, 10 px of it scrolled away. Three rows come above it, two below.
  scrollTo(50 * 68 + 10);
  const listed = [...rows.slice(0, 30), ...came('above', 3), ...rows.slice(30, 80), ...came('below', 2), ...rows.slice(80)];
  virtualList.render(listed, '', { ahead: true, pushes: false });
  assert.equal(list.scrollTop, 53 * 68 + 10);
  assert.ok(mountedKeys(list.innerHTML).includes('album-50'));

  // The same rows again, rows only below, the first row moved down the list, and rows gone: the list stays.
  const moved = [...listed.filter(({ key }) => key !== 'album-50'), { key: 'album-50' }];
  for (const next of [listed, [...listed, ...came('last', 5)], [...moved, ...came('later', 5)], rows.slice(10)]) {
    virtualList.render(listed, '');
    scrollTo(53 * 68 + 10);
    virtualList.render(next, '', { ahead: true, pushes: false });
    assert.equal(list.scrollTop, 53 * 68 + 10);
  }

  // At the top the rows that came are shown.
  scrollTo(0);
  virtualList.render([...came('first', 3), ...listed], '');
  assert.equal(list.scrollTop, 0);
  assert.equal(mountedKeys(list.innerHTML)[0], 'first-0');
  virtualList.dispose();
});

test('dispose removes listeners and cancels later rendering', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
  });
  virtualList.render(makeItems(706), 'album-0');
  assert.equal(list.listenerCount(), 2);

  list.emit('scroll');
  virtualList.dispose();
  assert.equal(list.listenerCount(), 0);
  assert.equal(list.dataset.problematicMountedCount, undefined);
  assert.equal(frames.length, 1);
});

test('viewport observer remounts hidden-to-visible rows once and releases its exact viewport', () => {
  let notify;
  let observed;
  let disconnects = 0;
  class ResizeObserver {
    constructor(callback) { notify = callback; }
    observe(target) { observed = target; }
    disconnect() { disconnects += 1; }
  }
  const { api, frames } = loadVirtualList({ ResizeObserver });
  const list = createList({ clientHeight: 0 });
  const virtualList = api.create({ list, renderRow: item => `<button data-problematic-album-key="${item.key}"></button>` });
  virtualList.render(makeItems(706), '');
  assert.equal(observed, list);
  assert.equal(mountedKeys(list.innerHTML).length, 7);
  list.clientHeight = 476;
  notify(); notify();
  assert.equal(frames.length, 1);
  frames.shift()();
  assert.equal(mountedKeys(list.innerHTML).length, 13);
  virtualList.dispose();
  assert.equal(disconnects, 1);
  notify();
  assert.equal(frames.length, 0);
});

test('new offscreen selection mounts synchronously before detail consumers observe its key', () => {
  const { api } = loadVirtualList();
  const list = createList();
  const virtualList = api.create({ list, renderRow: item => `<button data-problematic-album-key="${item.key}"></button>` });
  virtualList.render(makeItems(706), 'album-700');
  assert.ok(mountedKeys(list.innerHTML).includes('album-700'));
  assert.ok(list.scrollTop > 0);
});

test('unchanged virtual geometry and metadata produce no redundant writes', () => {
  const { api } = loadVirtualList();
  const list = createList();
  let metadataWrites = 0;
  list.dataset = new Proxy({}, { set(target, key, value) { metadataWrites += 1; target[key] = value; return true; } });
  const virtualList = api.create({ list, renderRow: item => `<button data-problematic-album-key="${item.key}"></button>` });
  const items = makeItems(706);
  virtualList.render(items, '');
  let geometryWrites = 0;
  for (const spacer of [list.children[0], list.children.at(-1)]) {
    let cssText = spacer.style.cssText;
    Object.defineProperty(spacer.style, 'cssText', { get: () => cssText, set: value => { geometryWrites += 1; cssText = value; } });
  }
  metadataWrites = 0;
  virtualList.render(items, '');
  assert.equal(metadataWrites, 0);
  assert.equal(geometryWrites, 0);
});

test('a hidden list remounts its visible overscan after element resize without a window resize', () => {
  const observers = [];
  class ResizeObserver {
    constructor(callback) { this.callback = callback; this.disconnected = false; observers.push(this); }
    observe(target) { this.target = target; }
    disconnect() { this.disconnected = true; }
  }
  const { api, frames } = loadVirtualList({ ResizeObserver });
  const list = createList({ clientHeight: 0 });
  const virtualList = api.create({
    list,
    renderRow: item => `<button data-problematic-album-key="${item.key}"></button>`,
  });
  virtualList.render(makeItems(20), '');
  assert.equal(frames.length, 0);
  assert.deepEqual(mountedKeys(list.innerHTML), makeItems(7).map(item => item.key));
  assert.equal(observers.length, 1);
  assert.equal(observers[0].target, list);

  list.clientHeight = 476;
  observers[0].callback([{ target: list }]);
  observers[0].callback([{ target: list }]);
  assert.equal(frames.length, 1, 'element resize notifications share one scheduled render');
  frames.shift()();
  assert.deepEqual(mountedKeys(list.innerHTML), makeItems(13).map(item => item.key));
  assert.equal(list.dataset.problematicMountedCount, '13');

  virtualList.dispose();
  assert.equal(observers[0].disconnected, true);
  observers[0].callback([{ target: list }]);
  assert.equal(frames.length, 0, 'a late observer callback cannot revive a disposed list');
  assert.equal(list.dataset.problematicMountedCount, undefined);
});


test('an unchanged scheduled range does not rewrite spacer geometry or diagnostic metadata', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  const virtualList = api.create({
    list,
    renderRow: item => `<button data-problematic-album-key="${item.key}"></button>`,
  });
  virtualList.render(makeItems(20), 'album-0');
  const originalNodes = [...list.children];
  let styleWrites = 0;
  for (const spacer of list.children.filter(node => node.getAttribute('data-problematic-virtual-spacer'))) {
    let cssText = spacer.style.cssText;
    Object.defineProperty(spacer.style, 'cssText', {
      get: () => cssText,
      set(value) { styleWrites++; cssText = value; },
    });
  }
  let metadataWrites = 0;
  list.dataset = new Proxy(list.dataset, {
    set(target, key, value) { metadataWrites++; target[key] = value; return true; },
  });
  list.emit('scroll');
  frames.shift()();
  assert.equal(styleWrites, 0);
  assert.equal(metadataWrites, 0);
  assert.deepEqual(list.children, originalNodes);
});

test('range observations share the production default stride and overscan', () => {
  const { api } = loadVirtualList();
  assert.deepEqual(JSON.parse(JSON.stringify(api.calculateRange({ count: 21, offset: 732, viewport: 696 }))), { start: 4, end: 21 });
});

test('utility navigation ownership avoids mutation records for an unchanged owner', () => {
  const writes = [];
  const dataset = new Proxy({}, { set(target, key, value) { writes.push([key, value]); target[key] = value; return true; } });
  const elements = { list: { dataset }, tabs: [], overlay: { setAttribute() {} }, detail: { classList: { remove() {} } } };
  const context = vm.createContext({ state: { utility: { activeTab: 'problematic-files' } }, getUtilityModalElements: () => elements });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/utility-renderers-and-actions.js'), 'utf8'), context);
  context.syncUtilityTabAlignment = () => {};
  context.renderProblematicFiles = () => {};
  context.renderUtilityLoops = () => {};
  context.renderUtilityModalContent();
  context.renderUtilityModalContent();
  assert.deepEqual(writes, [['utilityNavigationOwner', 'problematic-files']]);
  context.state.utility.activeTab = 'loops';
  context.renderUtilityModalContent();
  assert.deepEqual(writes, [['utilityNavigationOwner', 'problematic-files'], ['utilityNavigationOwner', 'loops']]);
});

test('bounded interaction: a held scroll bar works once, as it is let go, and only for the rows on screen of 706', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const run = async (cardinality) => {
    const counter = createInteractionCounter();
    const pageListeners = new Map();
    const { api, frames } = loadVirtualList({
      addEventListener: (type, callback) => pageListeners.set(type, callback),
      removeEventListener: (type) => pageListeners.delete(type),
    });
    const list = createList();
    Object.assign(list, { clientLeft: 0, clientTop: 0, clientWidth: 285, scrollHeight: 5000,
      getBoundingClientRect: () => ({ left: 0, right: 300, top: 0, bottom: 600 }) });
    const virtualList = api.create({ list, renderRow: (item) => {
      counter.count('renderCommits');
      return `<button data-problematic-album-key="${item.key}"></button>`;
    } });
    virtualList.render(makeItems(20), '');
    pageListeners.get('pointerdown')({ target: list, clientX: 292, clientY: 50 });
    virtualList.render(countedCollection(makeItems(cardinality), counter), '', { ahead: true, pushes: false });
    frames.splice(0).forEach((frame) => frame());
    const work = await counter.measure(() => {
      const move = pageListeners.get('pointermove');
      for (let moves = 0; moves < cardinality; moves += 1) move({ type: 'pointermove', buttons: 1 });
      assert.equal(frames.length, 0, 'the moves of a held bar do nothing');
      move({ type: 'pointermove', buttons: 0 });
      counter.count('animationFrames', frames.length);
      frames.splice(0).forEach((frame) => frame());
    });
    assert.equal(pageListeners.has('pointermove'), false);
    assert.match(list.children.at(-1).style.cssText, new RegExp(`:${(cardinality - 11) * 68}px`), 'the waiting rows are listed');
    virtualList.dispose();
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/problematic-files-virtual-list.js#pressBar',
    small: 50,
    large: 706,
    run,
    budgets: { itemsVisited: 11, animationFrames: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('bounded interaction: list scroll mounts only the next window of 706 Problematic Files rows', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const run = async (cardinality) => {
    const counter = createInteractionCounter();
    const { api, frames } = loadVirtualList();
    const list = createList();
    const createElement = list.ownerDocument.createElement;
    list.ownerDocument.createElement = (tagName) => {
      counter.count('nodesCreated');
      return createElement(tagName);
    };
    for (const method of ['insertBefore', 'replaceChildren']) {
      const original = list[method].bind(list);
      list[method] = (...args) => {
        counter.count('domMutations');
        return original(...args);
      };
    }
    const virtualList = api.create({
      list,
      renderRow: (item) => {
        const markup = `<button data-problematic-album-key="${item.key}"></button>`;
        counter.count('renderCommits');
        counter.count('markupBytes', markup.length);
        return markup;
      },
    });
    virtualList.render(countedCollection(makeItems(cardinality), counter), '');
    const work = await counter.measure(() => {
      list.scrollTop = 30 * 68;
      list.emit('scroll');
      list.emit('scroll');
      counter.count('animationFrames', frames.length);
      frames.splice(0).forEach(frame => frame());
    });
    assert.deepEqual(mountedKeys(list.innerHTML), Array.from({ length: 17 }, (_value, index) => `album-${index + 24}`));
    virtualList.dispose();
    return work;
  };
  await measureScalePair({
    id: 'js:runtime/problematic-files-virtual-list.js#create',
    small: 50,
    large: 706,
    run,
    budgets: { itemsVisited: 17, renderCommits: 17, nodesCreated: 17, domMutations: 17, markupBytes: 935, animationFrames: 1 },
    growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
  });
});

test('bounded interaction: pushes at the end of a page work once, and only for the rows on screen of 706', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter.js');
  const run = async (cardinality) => {
    const counter = createInteractionCounter();
    const page = pageAtItsEnd();
    page.arrive(countedCollection(makeItems(cardinality), counter));
    const { listeners, scroller, frames } = page;
    const work = await counter.measure(() => {
      scroller.scrollTop -= 100;
      for (let turns = 0; turns < cardinality; turns += 1) listeners.get('wheel')({ deltaY: 100 });
      assert.equal(frames.length, 0, 'away from the page\'s end a push does nothing');
      scroller.scrollTop += 100;
      for (let turns = 0; turns < cardinality; turns += 1) listeners.get('wheel')({ deltaY: 100 });
      counter.count('animationFrames', frames.length);
      page.settle();
    });
    assert.equal(page.listed(), cardinality);
    page.virtualList.dispose();
    return work;
  };
  // The listeners, and the one frame they ask for.
  for (const owner of ['watchPushDown', 'schedule']) {
    await measureScalePair({
      id: `js:runtime/problematic-files-virtual-list.js#${owner}`,
      small: 100,
      large: 706,
      run,
      budgets: { itemsVisited: 23, animationFrames: 1 },
      growth: { metric: 'itemsVisited', largeMinusSmallMax: 0 },
    });
  }
});

test('every row the list mounts, a scroll\'s included, is handed to onRowMounted once with its item', () => {
  // FTC-UTIL-PROBLEMS-007: a row a scroll mounted had no record of what it showed, so the next render redrew it.
  const { api, frames } = loadVirtualList();
  const list = createList();
  const mounted = [];
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
    onRowMounted: (row, item, selected) => mounted.push([row.getAttribute('data-problematic-album-key'), item.key, selected]),
  });
  const items = makeItems(706);
  virtualList.render(items, 'album-0');
  list.scrollTop = 6800;
  list.emit('scroll');
  frames.shift()();
  virtualList.render(items, 'album-0');

  const keys = mountedKeys(list.innerHTML);
  assert.ok(keys.includes('album-100'));
  assert.deepEqual(mounted.filter(([key]) => keys.includes(key)), keys.map(key => [key, key, key === 'album-0']));
  assert.equal(new Set(mounted.map(([key]) => key)).size, mounted.length, 'a mounted row is handed over once');
});

// A failed page is asked for again by the user's scroll to the list's end, never by a render there (which would
// ask a failing server without end), so the list says which of the two brought it to its end.
test('reaching the end of the list says whether a scroll or a render got there', () => {
  const { api, frames } = loadVirtualList();
  const list = createList();
  const reports = [];
  const virtualList = api.create({
    list,
    renderRow: (item) => `<button data-problematic-album-key="${item.key}"></button>`,
    onNearEnd(report) { reports.push(report?.scrolled); },
  });
  // Each step's reports, taken as it ends: a render may make more than one pass.
  const reported = () => reports.splice(0);
  virtualList.render(makeItems(5), 'album-0');
  const rendered = reported();
  assert.ok(rendered.length > 0, 'a short list is at its end as soon as it is rendered');
  assert.deepEqual(rendered.filter(scrolled => scrolled !== false), [], 'and no scroll got it there');

  list.emit('scroll', { type: 'scroll' });
  while (frames.length) frames.shift()();
  assert.deepEqual(reported(), [true], 'the pass after a scroll says so, once');

  virtualList.render(makeItems(5), 'album-0');
  const renderedAgain = reported();
  assert.ok(renderedAgain.length > 0);
  assert.deepEqual(renderedAgain.filter(scrolled => scrolled !== false), [], 'a render after the scroll is a render again');
});
