const test = require('node:test');
const assert = require('node:assert/strict');
const { create, bind, createActivationGuard, guardWindowActivation } = require('../../../music_app/static/js/surface-dismissal.js');

function harness() {
  const inside = {}, anchor = {}, background = {};
  let closes = 0;
  let active = { surface: { contains: target => target === inside },
    anchor: { contains: target => target === anchor }, isBackdrop: target => target === background, dismiss() { closes++; active = null; } };
  let resolves = 0;
  const handlers = create(() => { resolves += 1; return active; });
  function send(type, target = background, extra = {}) {
    const event = { target, pointerId: 1, isPrimary: true, button: 0, clientX: 12, clientY: 12,
      detail: 1, prevented: false, stopped: false,
      preventDefault() { this.prevented = true; },
      stopImmediatePropagation() { this.stopped = true; }, ...extra };
    handlers[type](event);
    return event;
  }
  return { handlers, send, inside, anchor, background, closes: () => closes, resolves: () => resolves,
    setActive: value => { active = value && { isBackdrop: target => target === background, ...value }; } };
}

for (const pointerType of ['touch', 'mouse', 'pen']) {
  test(`${pointerType}: dismiss once and consume down, up and retargeted click; the next tap works`, () => {
    const h = harness();
    for (const type of ['pointerdown', 'pointerup', 'click']) {
      const event = h.send(type, undefined, { pointerType });
      assert.equal(event.prevented, true, type);
      assert.equal(event.stopped, true, type);
    }
    assert.equal(h.closes(), 1);
    for (const type of ['pointerdown', 'pointerup', 'click']) assert.equal(h.send(type).stopped, false);
  });
}

test('inside actions and the opener retain normal activation', () => {
  const h = harness();
  for (const target of [h.inside, h.anchor]) {
    for (const type of ['pointerdown', 'pointerup', 'click']) assert.equal(h.send(type, target).stopped, false);
  }
  assert.equal(h.closes(), 0);
});

test('a click inside the surface resolves the foreground surface once per gesture (INT-034)', () => {
  // Resolving forces a full style pass; a Loose Tracks section toggle paid two.
  const inside = {};
  let resolves = 0;
  const surface = { surface: { contains: target => target === inside }, isBackdrop: () => false, dismiss() {} };
  const handlers = create(() => { resolves += 1; return surface; });
  const event = { target: inside, pointerId: 1, isPrimary: true, button: 0, clientX: 1, clientY: 1, detail: 1,
    preventDefault() {}, stopImmediatePropagation() {} };
  for (const type of ['pointerdown', 'pointerup', 'click']) handlers[type](event);
  assert.equal(resolves, 1);
  handlers.click({ ...event, detail: 0 });
  assert.equal(resolves, 2, 'a keyboard click without a pointer gesture still resolves');
});

// sandbox5 r28 (2026-11-21): resolving the open surface walks every surface's stacking and forces a
// layout, about 150 ms of a song press at 4x CPU. A press inside the surface resolves it once, at its
// start, never again on its click, and still activates normally and dismisses nothing.
test('a press inside the open surface resolves the surface once and its click activates without dismissing', () => {
  const h = harness();
  for (const target of [h.inside, h.anchor]) {
    const before = h.resolves();
    for (const type of ['pointerdown', 'pointerup', 'click']) assert.equal(h.send(type, target).stopped, false, type);
    assert.equal(h.resolves() - before, 1, 'one resolve per press, at pointerdown');
  }
  assert.equal(h.closes(), 0);
  // Outside, a tap still dismisses.
  h.send('pointerdown'); h.send('pointerup'); h.send('click');
  assert.equal(h.closes(), 1);
});

test('a press inside a surface that opened a menu at pointerdown still treats the menu as foreground', () => {
  const h = harness();
  const menuItem = {};
  let menuCloses = 0;
  h.send('pointerdown', h.inside);
  // The press opened a menu; its click lands on the menu's own item.
  h.setActive({ surface: { contains: target => target === menuItem }, dismiss() { menuCloses += 1; } });
  assert.equal(h.send('click', h.inside).stopped, false);
  assert.equal(menuCloses, 0, 'the click that opened it never dismisses it');
  h.send('pointerdown', h.background); h.send('pointerup', h.background); h.send('click', h.background);
  assert.equal(menuCloses, 1, 'an outside tap then dismisses the menu');
});

test('dragging from inside to outside never dismisses or activates background', () => {
  const h = harness();
  h.send('pointerdown', h.inside);
  h.send('pointerup', h.background);
  assert.equal(h.send('click', h.background).stopped, true);
  assert.equal(h.closes(), 0);
});

test('outside scroll/cancel is not a tap and cannot activate background', () => {
  const h = harness();
  h.send('pointerdown');
  h.send('pointerup', undefined, { clientY: 80 });
  assert.equal(h.send('click').stopped, true);
  assert.equal(h.closes(), 0);
  h.send('pointerdown'); h.send('pointercancel');
  assert.equal(h.closes(), 0);
});

test('only the foreground child is dismissed by one gesture', () => {
  const h = harness();
  let parentCloses = 0;
  const parent = { surface: { contains: () => false }, isBackdrop: target => target === h.background, dismiss() { parentCloses++; } };
  h.setActive({ surface: { contains: () => false }, dismiss() { h.setActive(parent); } });
  h.send('pointerdown'); h.send('pointerup'); h.send('click');
  assert.equal(parentCloses, 0);
  h.send('pointerdown'); h.send('pointerup'); h.send('click');
  assert.equal(parentCloses, 1);
});

test('promise-backed cancellation is not swallowed by the native-click guard', () => {
  const h = harness();
  let cancelHandled = false;
  h.setActive({ surface: { contains: node => node === h.inside }, dismiss() {
    cancelHandled = !h.send('click', h.inside, { detail: 0 }).stopped;
    h.setActive(null);
  } });
  h.send('pointerdown'); h.send('pointerup');
  assert.equal(cancelHandled, true);
  assert.equal(h.send('click').stopped, true);
});

test('a keyboard activation after a touch without synthesized click is not lost', () => {
  const h = harness();
  h.send('pointerdown'); h.send('pointerup'); h.send('keydown');
  assert.equal(h.send('click', h.background, { detail: 0 }).stopped, false);
});

test('keyboard and assistive outside activation dismiss only, without pointer events', () => {
  const h = harness();
  assert.equal(h.send('click', h.background, { detail: 0 }).stopped, true);
  assert.equal(h.closes(), 1);
});

test('non-primary pointers do not replace the captured primary gesture', () => {
  const h = harness(); h.send('pointerdown');
  h.send('pointerdown', h.inside, { isPrimary: false, pointerId: 2 });
  h.send('pointerup', h.inside, { isPrimary: false, pointerId: 2 });
  h.send('pointerup'); assert.equal(h.closes(), 1);
});

test('binding uses capture and releases every listener on disposal', () => {
  const listeners = new Map();
  const window = { addEventListener(type, fn, options) {
    assert.equal(options.capture, true); assert.equal(options.passive, false); listeners.set(type, fn);
  }, removeEventListener(type, fn, capture) {
    assert.equal(capture, true); assert.equal(listeners.get(type), fn); listeners.delete(type);
  } };
  const dispose = bind(window, () => null);
  assert.equal(listeners.size, 6); dispose(); assert.equal(listeners.size, 0);
});


function boundHarness() {
  const listeners = new Map();
  const window = {
    addEventListener(type, handler) { listeners.set(type, handler); },
    removeEventListener(type) { listeners.delete(type); },
  };
  const focusedItem = {}, background = {};
  let active = null, closes = 0;
  const dispose = bind(window, () => active);
  const send = (type, target = background, extra = {}) => {
    const event = { target, currentTarget: window, pointerId: 1, isPrimary: true, button: 0,
      clientX: 12, clientY: 12, detail: 1, prevented: false, stopped: false,
      preventDefault() { this.prevented = true; },
      stopImmediatePropagation() { this.stopped = true; }, ...extra };
    listeners.get(type)(event);
    return event;
  };
  const openSurface = () => { active = { surface: { contains: target => target === focusedItem }, isBackdrop: target => target === background, dismiss() {
    closes += 1;
    active = null;
    // Returning focus to the opener blurs the previously focused panel item.
    // Capture listeners on window observe that blur even though window stays focused.
    send('blur', focusedItem);
  } }; };
  openSurface();
  return { send, window, background, dispose, closes: () => closes,
    closeSurface: () => { active = null; }, openSurface };
}

for (const pointerType of ['touch', 'mouse', 'pen']) {
  test(`${pointerType}: returning focus during dismissal cannot release the pending background click`, () => {
    const h = boundHarness();
    try {
      for (const type of ['pointerdown', 'pointerup', 'click']) {
        const event = h.send(type, h.background, { pointerType });
        assert.equal(event.prevented, true, type);
        assert.equal(event.stopped, true, type);
      }
      assert.equal(h.closes(), 1);
      for (const type of ['pointerdown', 'pointerup', 'click']) {
        assert.equal(h.send(type, h.background, { pointerType }).stopped, false, type);
      }
    } finally { h.dispose(); }
  });
}

// Owner 2026-12-09: after minimizing another app the browser is back in view, and the first
// backdrop click dismisses at once, whether the window was hidden meanwhile or not.
test('the first backdrop click after the window regains focus dismisses and reaches nothing underneath', () => {
  const h = boundHarness();
  try {
    h.send('blur', h.window);
    for (const type of ['pointerdown', 'pointerup', 'click']) {
      const event = h.send(type);
      assert.equal(event.prevented, true, type);
      assert.equal(event.stopped, true, `${type} must not reach the background`);
    }
    assert.equal(h.closes(), 1, 'the first click after returning to the window closes the modal');
  } finally { h.dispose(); }
});

test('window refocus without an active surface does not reserve a later modal backdrop click', () => {
  const h = boundHarness();
  try {
    h.closeSurface();
    h.send('blur', h.window);
    h.send('pointerdown');
    h.openSurface();

    for (const type of ['pointerdown', 'pointerup', 'click']) h.send(type);
    assert.equal(h.closes(), 1, 'the later modal must dismiss on its first deliberate backdrop click');
  } finally { h.dispose(); }
});

for (const pointerType of ['mouse', 'touch', 'pen']) {
  test(`${pointerType}: uncovered controls remain actionable outside an open surface`, () => {
    const h = harness();
    const player = {};
    for (const type of ['pointerdown', 'pointerup', 'click']) {
      assert.equal(h.send(type, player, { pointerType }).stopped, false);
    }
    assert.equal(h.closes(), 0);
    assert.equal(h.send('click', player, { detail: 0 }).stopped, false);
  });
}

test('a modal root is a backdrop but its nested controls are not', () => {
  const h = harness();
  const modal = {}, nested = {};
  h.setActive({ surface: modal, contains: target => target === nested,
    isBackdrop: target => target === modal, dismiss: () => h.setActive(null) });
  for (const type of ['pointerdown', 'pointerup', 'click']) assert.equal(h.send(type, nested).stopped, false);
  for (const type of ['pointerdown', 'pointerup', 'click']) assert.equal(h.send(type, modal).stopped, true);
});

test('nonblocking surfaces without a backdrop do not reserve outside activations', () => {
  const h = harness();
  h.setActive({ surface: { contains: () => false }, isBackdrop: undefined,
    dismiss() { throw new Error('Ordinary outside handlers own dismissal'); } });
  for (const type of ['pointerdown', 'pointerup', 'click']) assert.equal(h.send(type).stopped, false);
});

function activationHarness() {
  let focused = true, hidden = false;
  const guard = createActivationGuard({ hasFocus: () => focused, isHidden: () => hidden });
  function send(type, extra = {}) {
    const event = { isPrimary: true, button: 0, detail: 1, timeStamp: 0, prevented: false, stopped: false,
      preventDefault() { this.prevented = true; }, stopImmediatePropagation() { this.stopped = true; }, ...extra };
    guard[type](event);
    return event;
  }
  const press = (timeStamp, extra = {}) => ['pointerdown', 'pointerup', 'click']
    .map(type => send(type, { timeStamp, ...extra }));
  return { send, press,
    leaveForApp() { focused = false; send('blur'); },
    leaveForTab() { hidden = true; focused = false; send('blur'); send('visibilitychange'); },
    comeBack(timeStamp) { hidden = false; focused = true; send('visibilitychange'); send('focus', { timeStamp }); } };
}

test('the press that brings the window back from another app reaches nothing on the page', () => {
  const h = activationHarness();
  h.leaveForApp();
  h.comeBack(1000);
  // Chromium stamps the activating press before the window focus event.
  for (const event of h.press(999)) assert.deepEqual([event.prevented, event.stopped], [true, true], event.type);
  for (const event of h.press(1500)) assert.equal(event.stopped, false, `the next ${event.type} acts`);
});

test('a press arriving before the window focus event is the activating press', () => {
  const h = activationHarness();
  h.leaveForApp();
  for (const event of h.press(999)) assert.equal(event.stopped, true, event.type);
  h.comeBack(1000);
  assert.equal(h.press(1500)[0].stopped, false);
});

test('once the window is back in front without a click, the very next click or key acts', () => {
  const h = activationHarness();
  h.leaveForApp();
  h.comeBack(1000);
  for (const event of h.press(1034)) assert.equal(event.stopped, false, event.type);
  h.leaveForApp();
  h.comeBack(2000);
  h.send('keydown');
  for (const event of h.press(2005)) assert.equal(event.stopped, false, `after a key, ${event.type}`);
});

test('returning from another browser tab never swallows a click (4c8557c2a)', () => {
  const h = activationHarness();
  h.leaveForTab();
  h.comeBack(1000);
  for (const event of h.press(999)) assert.equal(event.stopped, false, event.type);
});

test('focus moving into a frame of the page arms nothing', () => {
  const h = activationHarness();
  h.send('blur');
  h.send('focus', { timeStamp: 1000 });
  for (const event of h.press(999)) assert.equal(event.stopped, false, event.type);
});

test('a right-click that activates the window opens no menu, and a keyboard click is never eaten', () => {
  const h = activationHarness();
  h.leaveForApp();
  h.comeBack(1000);
  assert.equal(h.send('pointerdown', { button: 2, timeStamp: 999 }).stopped, true);
  assert.equal(h.send('contextmenu').stopped, true);
  assert.equal(h.send('click', { detail: 0 }).stopped, false);
  h.send('keydown');
  assert.equal(h.send('contextmenu').stopped, false);
});

test('the activation guard installs once per window and listens in capture', () => {
  const listeners = [];
  const window = { document: { hasFocus: () => true, visibilityState: 'visible' },
    addEventListener(type, fn, options) { assert.equal(options.capture, true); listeners.push(type); } };
  guardWindowActivation(window);
  guardWindowActivation(window);
  assert.deepEqual(listeners.sort(), ['auxclick', 'blur', 'click', 'contextmenu', 'focus', 'keydown',
    'pointerdown', 'pointerup', 'visibilitychange']);
});
