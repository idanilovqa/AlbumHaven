const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/album-track-table-scale.js'), 'utf8');

function eventTarget(extra = {}) {
  const listeners = new Map();
  return Object.assign({
    addEventListener(type, listener) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(listener);
    },
    emit(type, touches = [], target = null) {
      const event = { type, touches, target, cancelable: true, prevented: false, stopped: false,
        preventDefault() { this.prevented = true; }, stopImmediatePropagation() { this.stopped = true; } };
      for (const listener of listeners.get(type) || []) listener(event);
      return event;
    },
  }, extra);
}

// A row 40px tall at scale 1 whose top sits at 200px less the outlet's scroll; it grows with the scale.
function harness({ savedPercent = 100, mobile = true } = {}) {
  const counts = { styleWrites: 0, rowReads: 0, frames: 0 };
  const saved = [];
  const style = { value: '', setProperty(name, value) { counts.styleWrites += 1; this.value = value; } };
  const outlet = eventTarget({ dataset: {}, scrollTop: 0 });
  const row = {
    getBoundingClientRect() {
      counts.rowReads += 1;
      const scale = Number(style.value || 1);
      return { top: 200 * scale - outlet.scrollTop, height: 40 * scale };
    },
  };
  const target = { closest: selector => (selector.includes('.album-track-table') ? row : null) };
  const document = eventTarget({ hidden: false, documentElement: { style },
    getElementById: id => (id === 'mobile-page-outlet' ? outlet : null) });
  const window = eventTarget({ AlbumHavenDevicePreferences: {
    read: (field, fallback) => (field === 'trackTableScalePercent' ? savedPercent : fallback),
    write: (field, value) => { saved.push([field, value]); savedPercent = value; return true; },
  } });
  const pending = [];
  const context = vm.createContext({ window, document, Date, Math, Number, String,
    usesMobilePageLayout: () => mobile,
    requestAnimationFrame: fn => { pending.push(fn); return pending.length; },
    cancelAnimationFrame() { pending.length = 0; } });
  vm.runInContext(source, context);
  context.initAlbumTrackTableScale();
  const flush = () => { while (pending.length) { counts.frames += 1; pending.shift()(); } };
  const touches = (span, y = 220) => [{ clientX: 195 - span / 2, clientY: y }, { clientX: 195 + span / 2, clientY: y }];
  return { counts, saved, style, outlet, target, flush, touches, context };
}

test('a phone opens its track tables at the size it saved', () => {
  assert.equal(harness({ savedPercent: 140 }).style.value, '1.4');
  assert.equal(harness({ savedPercent: 999 }).style.value, '1.6');
  assert.equal(harness({ savedPercent: 50 }).style.value, '1');
});

test('pinching out grows the table continuously up to 1.6x and saves the size it ends at', () => {
  const h = harness();
  assert.equal(h.outlet.emit('touchstart', h.touches(100), h.target).prevented, true);
  h.outlet.emit('touchmove', h.touches(125), h.target);
  h.flush();
  assert.equal(h.style.value, '1.25');
  h.outlet.emit('touchmove', h.touches(400), h.target);
  h.flush();
  assert.equal(h.style.value, '1.6');
  h.outlet.emit('touchmove', h.touches(130), h.target);
  h.flush();
  h.outlet.emit('touchend', [], h.target);
  assert.equal(h.style.value, '1.3');
  assert.deepEqual(h.saved, [['trackTableScalePercent', 130]]);
});

test('pinching in never goes below today\'s size', () => {
  const h = harness({ savedPercent: 120 });
  h.outlet.emit('touchstart', h.touches(200), h.target);
  h.outlet.emit('touchmove', h.touches(50), h.target);
  h.flush();
  h.outlet.emit('touchend', [], h.target);
  assert.equal(h.style.value, '1');
  assert.deepEqual(h.saved, [['trackTableScalePercent', 100]]);
});

test('the row under the fingers stays under them while the table grows', () => {
  const h = harness();
  h.outlet.emit('touchstart', h.touches(100, 220), h.target);
  h.outlet.emit('touchmove', h.touches(150, 220), h.target);
  h.flush();
  const box = { top: 200 * 1.5 - h.outlet.scrollTop, height: 40 * 1.5 };
  // The finger started half way down the row, and stays half way down it.
  assert.equal(box.top + box.height / 2, 220);
});

test('a pinch frame writes one style and reads one row, however many moves arrive', () => {
  const h = harness();
  h.outlet.emit('touchstart', h.touches(100), h.target);
  const before = { ...h.counts };
  for (let span = 101; span <= 160; span += 1) h.outlet.emit('touchmove', h.touches(span), h.target);
  h.flush();
  assert.equal(h.counts.frames, 1);
  assert.equal(h.counts.styleWrites - before.styleWrites, 1);
  assert.equal(h.counts.rowReads - before.rowReads, 1);
});

test('a cancelled pinch returns to the saved size and saves nothing', () => {
  const h = harness({ savedPercent: 110 });
  h.outlet.emit('touchstart', h.touches(100), h.target);
  h.outlet.emit('touchmove', h.touches(140), h.target);
  h.flush();
  h.outlet.emit('touchcancel', [], h.target);
  assert.equal(h.style.value, '1.1');
  assert.deepEqual(h.saved, []);
});

test('the tap that ends a pinch does not play a row; one finger and wide layouts are left alone', () => {
  const h = harness();
  h.outlet.emit('touchstart', h.touches(100), h.target);
  h.outlet.emit('touchmove', h.touches(140), h.target);
  h.outlet.emit('touchend', [h.touches(140)[0]], h.target);
  assert.equal(h.outlet.emit('click').stopped, true);
  assert.equal(h.outlet.emit('touchstart', [h.touches(100)[0]], h.target).prevented, false);
  const wide = harness({ mobile: false });
  assert.equal(wide.outlet.emit('touchstart', wide.touches(100), wide.target).prevented, false);
  const outside = harness();
  assert.equal(outside.outlet.emit('touchstart', outside.touches(100), { closest: () => null }).prevented, false);
});

test('BI a track-table pinch writes one size per frame and saves one preference, whatever the table length', async () => {
  const { countedCollection, createInteractionCounter, measureScalePair } = require('../helpers/bounded-interaction-counter');
  const { createStore } = require('../../../music_app/static/js/client-device-preferences.js');
  const pinch = async (rowCount) => {
    const counter = createInteractionCounter();
    const listeners = new Map();
    const target = name => ({ addEventListener(type, listener) { listeners.set(`${name}:${type}`, listener); } });
    const rows = countedCollection(Array.from({ length: rowCount }, (_, index) => ({ index })), counter);
    const outlet = { ...target('outlet'), dataset: {}, scrollTop: 0, rows };
    let size = '1';
    const row = { getBoundingClientRect() { counter.count('domQueries'); return { top: 200 * Number(size) - outlet.scrollTop, height: 40 * Number(size) }; } };
    const touched = { closest() { counter.count('domQueries'); return row; } };
    const style = { setProperty(_name, value) { counter.count('renderCommits'); size = value; } };
    const document = { ...target('document'), hidden: false, documentElement: { style }, getElementById: () => outlet };
    const env = { ...target('window'), innerWidth: 390, navigator: { userAgent: 'Android' },
      setTimeout: () => { counter.count('timers'); return 1; }, clearTimeout() {},
      fetch: async () => { counter.count('requests'); return { ok: true }; } };
    env.AlbumHavenDevicePreferences = createStore({ window: env, bootstrap: { account_id: 7, profiles: { mobile: {} } } });
    const frames = [];
    const context = vm.createContext({ window: env, document, Date, Math, Number, String, usesMobilePageLayout: () => true,
      requestAnimationFrame: (callback) => { counter.count('animationFrames'); frames.push(callback); return frames.length; },
      cancelAnimationFrame() { frames.length = 0; } });
    vm.runInContext(source, context);
    context.initAlbumTrackTableScale();
    const touches = span => [{ clientX: 195 - span / 2, clientY: 220 }, { clientX: 195 + span / 2, clientY: 220 }];
    const emit = (type, list) => listeners.get(`outlet:${type}`)({ touches: list, target: touched, cancelable: true, preventDefault() {} });
    return counter.measure(() => {
      emit('touchstart', touches(100));
      for (let span = 101; span <= 160; span += 1) emit('touchmove', touches(span));
      while (frames.length) frames.shift()();
      emit('touchend', []);
    });
  };
  await measureScalePair({
    id: 'js:runtime/album-track-table-scale.js#initAlbumTrackTableScale',
    small: 20,
    large: 5000,
    run: pinch,
    budgets: { itemsVisited: 0, domQueries: 3, renderCommits: 2, animationFrames: 1, timers: 1, requests: 0 },
    growth: { metric: 'domQueries', largeMinusSmallMax: 0 },
  });
});
