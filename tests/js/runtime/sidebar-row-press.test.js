const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// A rebuild of the tree's rows waits while a row is pressed (FTC-SEARCH-NAV-031): a row replaced between the press
// and the release takes the click with it. These cases hold the decision and its bounds; the browser's own click
// is checked in tests/components/artistTreePressSurvivesRebuild.spec.js.
const repoRoot = path.join(__dirname, '..', '..', '..');
const read = relativePath => fs.readFileSync(path.join(repoRoot, relativePath), 'utf8');
const template = read('music_app/templates/components/navigation-tree-item.html');
const markupSources = [
  'music_app/static/js/navigation-tree.js',
  'music_app/static/js/runtime/view-state-helpers.js',
  'music_app/static/js/runtime/browser-navigation-helpers.js',
  'music_app/static/js/runtime/browser-scheduling-helpers.js',
  'music_app/static/js/runtime/render-markup-helpers.js',
].map(read);

const artists = names => names.map(artist => ({ artist, artist_display: artist, count: 1 }));
const SHOWN = ['Belle Stars', 'Ben Del Maestro'];
const ARRIVED = [...SHOWN, 'Watcher Spirit Composer'];
const rowsIn = markup => [...String(markup).matchAll(/data-sidebar-artist="([^"]*)"/g)].map(match => match[1]);

// The tree's list element and everything a press can reach: its own listeners, the document's and the window's,
// and the timers the page was asked for.
class TreeElement {
  constructor(page) {
    this.page = page;
    this.dataset = {};
    this.writes = [];
    this.hidden = false;
    this.scrollTop = 0;
    this.clientHeight = 720;
    this.ownerDocument = page.document;
  }
  set innerHTML(value) { this.writes.push(value); }
  get innerHTML() { return this.writes.at(-1) ?? ''; }
  addEventListener(type, listener) { this.page.listeners.push({ on: 'list', type, listener }); }
  closest() { return null; }
  contains() { return false; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  getBoundingClientRect() { return { top: 0, bottom: 720, width: 240, height: 720 }; }
}

function openPage({ withSidebarOwner = false, sidebar = artists(SHOWN) } = {}) {
  const page = { listeners: [], timers: [], frames: [] };
  page.window = {
    location: { href: 'http://localhost:5000/', origin: 'http://localhost:5000' },
    setTimeout(callback, delay) { page.timers.push({ callback, delay }); return page.timers.length; },
    requestAnimationFrame(callback) { page.frames.push(callback); return page.frames.length; },
    addEventListener(type, listener) { page.listeners.push({ on: 'window', type, listener }); },
  };
  page.document = {
    defaultView: page.window,
    activeElement: null,
    getElementById(id) {
      if (id === 'sidebar-list') return page.list;
      return id === 'navigation-tree-item-template' ? { textContent: template } : null;
    },
    querySelector() { return null; },
    addEventListener(type, listener, capture) { page.listeners.push({ on: 'document', type, listener, capture }); },
  };
  page.list = new TreeElement(page);
  const context = {
    appBootstrap: { getInitialView: () => ({ surface: { active: 'albums' }, artists_sidebar: sidebar }) },
    document: page.document,
    window: page.window,
    state: { view: {} },
    HTMLElement: TreeElement,
    URL, URLSearchParams, Intl, Map, Set, WeakMap, console,
  };
  vm.createContext(context);
  markupSources.forEach(source => vm.runInContext(source, context));
  if (withSidebarOwner) {
    delete context.state;
    vm.runInContext(`${read('music_app/static/js/runtime/core-state-and-helpers.js')}
      ;globalThis.__renderSidebar = renderSidebar; globalThis.__state = state;`, context);
  }
  page.context = context;
  page.listener = (on, type) => page.listeners.find(entry => entry.on === on && entry.type === type);
  page.fire = (on, type, event = {}) => page.listener(on, type).listener(event);
  page.pressRow = () => page.fire('list', 'pointerdown', {
    target: { closest: selector => (selector === '.artist-link' ? {} : null) },
  });
  page.runTimers = () => { while (page.timers.length) page.timers.shift().callback(); };
  // The tree's owner: it holds the latest list and names its own draw as the render's redraw.
  page.redraws = 0;
  page.latest = SHOWN;
  page.redraw = () => { page.redraws += 1; page.draw(page.latest); };
  page.draw = names => context.renderSidebarListMarkup(
    page.list, { surface: { active: 'albums' } }, artists(names),
    { allArtistsActiveOverride: true, redraw: page.redraw },
  );
  return page;
}

function openTree() {
  const page = openPage();
  page.draw(SHOWN);
  return page;
}

test('with no row pressed, a render replaces the rows in the same step and asks for no timer', () => {
  const page = openTree();
  page.draw(ARRIVED);
  assert.deepEqual(rowsIn(page.list.innerHTML), ARRIVED);
  assert.equal(page.list.writes.length, 2);
  assert.equal(page.timers.length, 0);
  assert.equal(page.redraws, 0);
});

test('the press listeners are bound once, however often the tree is drawn: one on the list, the two ways a press ends on the document, one on the window', () => {
  const page = openTree();
  page.draw(SHOWN);
  page.draw(ARRIVED);
  assert.deepEqual(
    page.listeners.map(({ on, type, capture }) => `${on}:${type}${capture === true ? ':capture' : ''}`).sort(),
    ['document:pointercancel:capture', 'document:pointerup:capture', 'list:pointerdown', 'window:blur'],
  );
});

test('a pressed row keeps its rows through every rebuild asked for meanwhile', () => {
  const page = openTree();
  page.pressRow();
  assert.equal(page.draw(ARRIVED), false);
  assert.equal(page.draw([...ARRIVED, 'Watcher Owner']), false);
  assert.equal(page.list.writes.length, 1, 'the rows under the press are not written');
  assert.deepEqual(rowsIn(page.list.innerHTML), SHOWN);
  assert.equal(page.timers.length, 0, 'nothing is scheduled while the press lasts');
});

for (const [name, end] of [
  ['its release', page => page.fire('document', 'pointerup')],
  ['the browser cancelling it', page => page.fire('document', 'pointercancel')],
  ['the window losing focus', page => page.fire('window', 'blur')],
]) {
  test(`a held rebuild is drawn once, in a later step, after ${name}`, () => {
    const page = openTree();
    page.pressRow();
    page.latest = ARRIVED;
    page.draw(ARRIVED);
    end(page);
    assert.equal(page.redraws, 0, 'the release itself draws nothing: its click comes first');
    assert.deepEqual(page.timers.map(timer => timer.delay), [0]);
    page.runTimers();
    assert.equal(page.redraws, 1);
    assert.deepEqual(rowsIn(page.list.innerHTML), ARRIVED);
    // The press is over: the next render is not held, and a second end asks for nothing.
    end(page);
    assert.equal(page.timers.length, 0);
    assert.equal(page.draw(SHOWN), true);
  });
}

test('a press that held nothing ends without a timer or a redraw', () => {
  const page = openTree();
  page.pressRow();
  page.fire('document', 'pointerup');
  assert.equal(page.timers.length, 0);
  assert.equal(page.redraws, 0);
  assert.equal(page.draw(ARRIVED), true);
});

test('a release with no press, and a press outside the rows, hold nothing', () => {
  const page = openTree();
  page.fire('document', 'pointerup');
  page.fire('list', 'pointerdown', { target: { closest: () => null } });
  assert.equal(page.draw(ARRIVED), true);
  assert.deepEqual(rowsIn(page.list.innerHTML), ARRIVED);
  assert.equal(page.timers.length, 0);
});

test('the side bar render leaves a pressed tree as drawn and draws the new tree when the press ends', () => {
  const page = openPage({ withSidebarOwner: true });
  const { context } = page;
  context.__renderSidebar();
  page.frames.length = 0;
  const drawn = page.list.dataset.sidebarStructureSignature;
  assert.deepEqual(rowsIn(page.list.innerHTML), SHOWN);

  page.pressRow();
  context.__state.view.artists_sidebar = artists(ARRIVED);
  context.__renderSidebar();
  assert.equal(page.list.writes.length, 1, 'the rows under the press are not written');
  assert.equal(page.list.dataset.sidebarStructureSignature, drawn, 'the tree is still recorded as the one drawn');
  assert.equal(page.frames.length, 0, 'a held render schedules no follow-up frame');

  page.fire('document', 'pointerup');
  assert.equal(page.list.writes.length, 1);
  page.runTimers();
  assert.deepEqual(rowsIn(page.list.innerHTML), ARRIVED);
  assert.notEqual(page.list.dataset.sidebarStructureSignature, drawn);
  assert.equal(page.timers.length, 0);
});

test('the side bar render with no row pressed draws a new tree in the same step', () => {
  const page = openPage({ withSidebarOwner: true });
  const { context } = page;
  context.__renderSidebar();
  context.__state.view.artists_sidebar = artists(ARRIVED);
  context.__renderSidebar();
  assert.deepEqual(rowsIn(page.list.innerHTML), ARRIVED);
  assert.equal(page.timers.length, 0);
});
