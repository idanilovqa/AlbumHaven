const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const SPECS = path.join(__dirname, '..', 'e2e', 'syntheticLargeLibrary');

// A page whose frames, clock and observers this test moves by hand.
function pageFixture() {
  let now = 0;
  let frames = [];
  let layoutReads = 0;
  const observers = [];
  const listeners = {};
  const dialog = { hidden: false };
  const title = { childNodes: ['title'] };
  const control = { getBoundingClientRect() { layoutReads += 1; return { left: 0, top: 0, width: 10, height: 10 }; }, contains: () => true };
  const browser = vm.createContext({
    window: { addEventListener(type, listener) { listeners[type] = listener; }, removeEventListener() {} },
    performance: { now: () => now, timeOrigin: 0, getEntriesByType: () => [] },
    document: { querySelector: (selector) => ({ '#dialog': dialog, '#title': title, '#close': control })[selector] || null, elementFromPoint: () => control },
    requestAnimationFrame: (callback) => frames.push(callback),
    cancelAnimationFrame: () => { frames = []; },
    MutationObserver: class {
      constructor(callback) { this.callback = callback; observers.push(this); }
      observe(node) { this.node = node; }
      disconnect() { this.node = null; }
    },
  });
  const changed = (node) => observers.filter((observer) => observer.node === node).forEach((observer) => observer.callback());
  return {
    page: {
      on() {}, off() {},
      evaluateHandle: async (callback, argument) => {
        const value = vm.runInContext(`(${callback})`, browser)(argument);
        return { evaluate: async (read, readArgument) => vm.runInContext(`(${read})`, browser)(value, readArgument), dispose: async () => {} };
      },
    },
    layoutReads: () => layoutReads,
    frame(at, calledAt = at) { now = calledAt; const due = frames; frames = []; due.forEach((callback) => callback(at)); },
    press(sentAt, at) { now = at; listeners.mousedown({ type: 'mousedown', timeStamp: sentAt }); },
    hide(at) { now = at; dialog.hidden = true; changed(dialog); },
    cleanUp(at) { now = at; title.childNodes = []; changed(title); },
    retitle(at) { now = at; title.childNodes = ['another']; changed(title); },
  };
}

test('a close breakdown says when the dialog was hidden, when the clean-up ended, and the longest gap between frames', async () => {
  const { observeInteractionBreakdown } = await import('../e2e/helpers/performanceHelpers.js');
  const f = pageFixture();
  const breakdown = await observeInteractionBreakdown(f.page, { hiddenSelector: '#dialog', cleanupSelector: '#title' });
  f.frame(16);
  f.retitle(20);
  f.hide(41);
  f.frame(44);
  f.frame(60, 62);
  f.cleanUp(109);
  f.frame(127);
  const timeline = JSON.parse(JSON.stringify(await breakdown.stop()));
  assert.deepEqual(timeline.hiddenChanges, [{ atMs: 41, hidden: true }]);
  assert.deepEqual(timeline.cleanupEndsMs, [109], 'a title written while the dialog shows is no clean-up');
  assert.deepEqual(timeline.framesAfterHide, [
    { frameMs: 44, calledMs: 44 }, { frameMs: 60, calledMs: 62 }, { frameMs: 127, calledMs: 127 },
  ]);
  assert.equal(timeline.controlLongestFrameGapMs, 67);
  assert.equal(f.layoutReads(), 0, 'without a control to watch, no layout is read while the close is timed');
});

test('a breakdown says how long after the clock began the press was sent, once it is told when that was', async (t) => {
  const { observeInteractionBreakdown } = await import('../e2e/helpers/performanceHelpers.js');
  t.mock.method(Date, 'now', () => 30);
  for (const [noted, pressed, expected] of [[true, true, 882], [false, true, undefined], [true, false, undefined]]) {
    const f = pageFixture();
    const breakdown = await observeInteractionBreakdown(f.page);
    if (noted) breakdown.noteClockStart();
    if (pressed) f.press(912, 915);
    assert.equal((await breakdown.stop()).pressAfterClockStartMs, expected);
  }
});

test('a clean-up that has not ended yet is given the frames asked for, and no more', async () => {
  const { observeInteractionBreakdown } = await import('../e2e/helpers/performanceHelpers.js');
  for (const cleans of [true, false]) {
    const f = pageFixture();
    const breakdown = await observeInteractionBreakdown(f.page, { hiddenSelector: '#dialog', cleanupSelector: '#title' });
    f.hide(10);
    const read = breakdown.stop({ cleanupFrames: 3 });
    let ended = false;
    read.then(() => { ended = true; });
    const turn = () => new Promise((resolve) => { setImmediate(resolve); });
    await turn();
    f.frame(16);
    await turn();
    assert.equal(ended, false);
    if (cleans) f.cleanUp(20);
    f.frame(32);
    await turn();
    assert.equal(ended, cleans);
    f.frame(48);
    assert.deepEqual(JSON.parse(JSON.stringify((await read).cleanupEndsMs)), cleans ? [20] : []);
  }
});

test('a watched control is still read on every frame', async () => {
  const { observeInteractionBreakdown } = await import('../e2e/helpers/performanceHelpers.js');
  const f = pageFixture();
  const breakdown = await observeInteractionBreakdown(f.page, { hiddenSelector: '#dialog', controlSelector: '#close' });
  f.frame(16);
  f.frame(32);
  const timeline = JSON.parse(JSON.stringify(await breakdown.stop()));
  assert.equal(f.layoutReads(), 2);
  assert.deepEqual(timeline.controlFrames, [{ atMs: 16, replaced: false, box: [0, 0, 10, 10], receivesEvents: true }]);
  assert.equal(timeline.controlFramesSeen, 2);
  assert.deepEqual(timeline.framesAfterHide, []);
});

test('a timed close is not watched without a target to compare it with', async () => {
  const { TrackModalActions } = await import('../e2e/actions/trackModalActions.js');
  const actions = Object.assign(Object.create(TrackModalActions.prototype), { trackModal: {} });
  await assert.rejects(actions.watchTimedClose({ targetMs: undefined }), /needs the target of the close in ms/u);
});

// The record is started before the clock and read after it: neither is inside the timed close.
for (const [file, watch, clock, read] of [
  ['artistFamilyResponsiveness.spec.js', 'const cosmicAlbumClose = await trackModalActions.watchTimedClose(', 'const cosmicAlbumDetailsCloseMs = ', "await cosmicAlbumClose.finish('cosmicAlbumDetailsCloseMs', "],
  ['allArtistsResponsiveness.spec.js', 'const albumClose = await trackModalActions.watchTimedClose(', 'const closeMs = ', "await albumClose.finish('albumDetailsCloseMs', "],
  ['selectedArtist.spec.js', 'const albumCloseWatch = await trackModalActions.watchTimedClose(', 'const albumDetailsClose = ', "await albumCloseWatch.finish('albumDetailsCloseMs', "],
]) {
  test(`${file} watches its timed close from outside the clock`, () => {
    const spec = fs.readFileSync(path.join(SPECS, file), 'utf8').replace(/\r\n/gu, '\n');
    const places = [watch, clock, read].map((text) => spec.indexOf(text));
    assert.ok(places.every((place) => place >= 0), JSON.stringify(places));
    assert.deepEqual([...places].sort((a, b) => a - b), places);
    assert.match(spec.slice(places[1], places[2]), /trackModalActions\.waitForClosed\([^)]*\)[\s\S]*\);\n/u);
  });
}
