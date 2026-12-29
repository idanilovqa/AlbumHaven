const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
function classList() {
  const names = new Set();
  return { add: name => names.add(name), remove: name => names.delete(name), contains: name => names.has(name) };
}
const context = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/trigger-anchor.js'), 'utf8'), context);
test('connector follows the actual trigger position within a clamped popup', () => {
  const geometry = context.getTriggerAnchorGeometry({ left: 250, right: 284, top: 10, bottom: 44, width: 34 }, { left: 30, right: 300, top: 54, bottom: 200 });
  // The trigger's interior in the panel's joining-line box, which starts 1px outside its padding box.
  assert.equal(geometry.left, 223);
  assert.equal(geometry.width, 30);
  assert.equal(geometry.right, 19);
  assert.equal(geometry.gap, 10);
  assert.equal(geometry.reach, 10);
  assert.equal(geometry.edge, 'top');
});
test('the trigger ring and the panel side line meet on the same rows and columns', () => {
  // A bordered trigger over a panel whose joining line sits 1px above its top edge.
  const geometry = context.getTriggerAnchorGeometry({ left: 557, right: 591, top: 210, bottom: 244, width: 34 },
    { left: 557, right: 849, top: 248, bottom: 496 },
    { anchor: { top: 1, right: 1, bottom: 1, left: 1 }, surface: { right: 1, bottom: 1, left: 1 }, line: { top: -1 } });
  // The ring runs from the trigger's padding box (243) to the line's top row (247).
  assert.equal(geometry.reach, 4);
  // The panel's side line (padding-box coordinates) is the ring's outer column.
  assert.equal(geometry['side-left'], -1);
  assert.equal(geometry.side, 'left');
  assert.equal(geometry.left, 2);
  assert.equal(geometry.right, 849 - 589);
  const above = context.getTriggerAnchorGeometry({ left: 100, right: 134, top: 300, bottom: 334, width: 34 },
    { left: 20, right: 200, top: 100, bottom: 292 }, { anchor: { top: 1 } });
  assert.equal(above.reach, 9);
});
// Each edge the ring and the joining line paint, in CSS px, from the geometry the stylesheet applies.
function paintedEdges(anchor, surface, frame, g) {
  const border = (owner, side) => frame[owner]?.[side] || 0;
  const line = { left: -1, right: -1, top: 0, bottom: 0, ...frame.line };
  const ringLeft = anchor.left + border('anchor', 'left') + g['inset-left'];
  const ringRight = anchor.right - border('anchor', 'right') - g['inset-right'];
  const ringTop = anchor.top + border('anchor', 'top') + g['inset-top'];
  const lineLeft = surface.left + border('surface', 'left') + line.left + g['line-shift-left'];
  const lineRight = surface.right - border('surface', 'right') - line.right - g['line-shift-right'];
  const lineTop = surface.top + border('surface', 'top') + line.top + g['line-shift-y'];
  return {
    ringLeft, ringRight, ringTop, ringInnerLeft: ringLeft + g.line, ringInnerRight: ringRight - g.line,
    ringFar: anchor.bottom - border('anchor', 'bottom') + g.reach + g.line,
    lineLeft, lineRight, lineTop, lineFar: lineTop + g.line,
    openLeft: lineLeft + g.left, openRight: lineLeft + g.left + g.width, rightSegment: lineRight - g.right,
    sideLeft: surface.left + border('surface', 'left') + g['side-left'],
    sideRight: surface.right - border('surface', 'right') - g['side-right'],
  };
}
const onDevicePixel = (value, scale) => Math.abs(value * scale - Math.round(value * scale)) < 1e-6;

test('the joined outline lands every edge on a whole device pixel at fractional ratios and widths', () => {
  const cases = [
    // Album Types at DPR 1.25: the trigger's left edge falls between device pixels.
    { scale: 1.25, anchor: { left: 1374, right: 1408, top: 72, bottom: 106, width: 34 },
      surface: { left: 1158, right: 1408, top: 105, bottom: 532 }, frame: { line: { top: -1 } } },
    // A Settings choice button 168.25px wide at DPR 2, with 1px borders and a gap below it.
    { scale: 2, anchor: { left: 509, right: 677.25, top: 300, bottom: 334, width: 168.25 },
      surface: { left: 509, right: 789, top: 338, bottom: 457 },
      frame: { anchor: { top: 1, right: 1, bottom: 1, left: 1 }, surface: { right: 1, bottom: 1, left: 1 } } },
    // A calendar button 0.4px right of its panel's left edge at DPR 1.25, the panel's border 0.8px.
    { scale: 1.25, anchor: { left: 557.4, right: 591.4, top: 210.8, bottom: 244.8, width: 34 },
      surface: { left: 557, right: 849, top: 248, bottom: 495.2 },
      frame: { anchor: { top: 0.8, right: 0.8, bottom: 0.8, left: 0.8 }, surface: { right: 0.8, bottom: 0.8, left: 0.8 } } },
    // A phone dropdown at DPR 3 on a fractional panel top.
    { scale: 3, anchor: { left: 218.2, right: 378, top: 58.1, bottom: 94.1, width: 159.8 },
      surface: { left: 128.4, right: 378, top: 93.3, bottom: 310 }, frame: {} },
  ];
  for (const { scale, anchor, surface, frame } of cases) {
    const g = context.getTriggerAnchorGeometry(anchor, surface, { ...frame, scale });
    assert.equal(g.line * scale, Math.max(1, Math.round(2 * scale)), `line is 2px rounded to device pixels at ${scale}`);
    const edges = paintedEdges(anchor, surface, frame, g);
    for (const [name, value] of Object.entries(edges)) assert.ok(onDevicePixel(value, scale), `${name} ${value} at DPR ${scale}`);
    // The line opens exactly across the ring's interior and ends on the ring's far edge.
    assert.ok(Math.abs(edges.openLeft - edges.ringInnerLeft) < 1e-9);
    assert.ok(Math.abs(edges.openRight - edges.ringInnerRight) < 1e-9);
    assert.ok(Math.abs(edges.rightSegment - edges.ringInnerRight) < 1e-9);
    assert.ok(Math.abs(edges.ringFar - edges.lineFar) < 1e-9);
    // A shared side's panel line and joining line both start on the ring's outer column.
    if (g.side === 'left') {
      assert.ok(Math.abs(edges.sideLeft - edges.ringLeft) < 1e-9);
      assert.ok(Math.abs(edges.lineLeft - edges.ringLeft) < 1e-9);
    }
    if (g.side === 'right') {
      assert.ok(Math.abs(edges.sideRight - edges.ringRight) < 1e-9);
      assert.ok(Math.abs(edges.lineRight - edges.ringRight) < 1e-9);
    }
  }
});

test('at a whole ratio on whole pixels the outline keeps its 2px ring on the border box', () => {
  const g = context.getTriggerAnchorGeometry({ left: 557, right: 591, top: 210, bottom: 244, width: 34 },
    { left: 557, right: 849, top: 248, bottom: 496 },
    { anchor: { top: 1, right: 1, bottom: 1, left: 1 }, surface: { right: 1, bottom: 1, left: 1 }, line: { top: -1 }, scale: 1 });
  assert.equal(g.line, 2);
  assert.deepEqual([g['inset-left'], g['inset-right'], g['inset-top'], g['inset-bottom']], [-1, -1, -1, -1]);
  assert.deepEqual([g['line-shift-left'], g['line-shift-right'], g['line-shift-y']], [0, 0, 0]);
});

test('upward dropdown joins its bottom edge to the trigger', () => {
  const geometry = context.getTriggerAnchorGeometry({ left: 100, right: 134, top: 300, bottom: 334, width: 34 }, { left: 20, right: 200, top: 100, bottom: 292 });
  assert.equal(geometry.edge, 'bottom');
  assert.equal(geometry.gap, 8);
});

test('anchored surfaces retain the trigger content context after being portaled', () => {
  const classes = classList();
  const surface = {
    hidden: false,
    dataset: {},
    classList: classes,
    style: { setProperty() {} },
    getBoundingClientRect: () => ({ left: 0, right: 200, top: 50, bottom: 250 }),
  };
  const anchor = {
    dataset: {},
    classList: classes,
    style: { setProperty() {} },
    closest: () => ({}),
    getBoundingClientRect: () => ({ left: 100, right: 134, top: 10, bottom: 44, width: 34 }),
  };

  context.syncTriggerAnchor(surface, anchor);
  assert.equal(surface.dataset.triggerAnchorContext, 'content');
  assert.equal(anchor.dataset.triggerAnchorContext, 'content');

  anchor.closest = () => ({ dataset: { triggerAnchorContext: 'content' } });
  context.syncTriggerAnchor(surface, anchor);
  assert.equal(surface.dataset.triggerAnchorContext, 'content', 'nested portaled menu inherits content palette');
  surface.matches = selector => selector === '.mobile-settings-drawer';
  context.syncTriggerAnchor(surface, anchor);
  assert.equal(surface.dataset.triggerAnchorContext, 'chrome', 'navigation drawer retains app-bar palette');
  surface.matches = () => false;
  anchor.closest = () => null;
  context.syncTriggerAnchor(surface, anchor);
  assert.equal(surface.dataset.triggerAnchorContext, 'chrome');
  assert.equal(anchor.dataset.triggerAnchorContext, 'chrome');
  anchor.matches = selector => selector === '.search-field-button';
  context.syncTriggerAnchor(surface, anchor);
  assert.equal(surface.dataset.triggerAnchorSearch, 'true');
  context.clearTriggerAnchor(surface);
  assert.equal(surface.dataset.triggerAnchorSearch, undefined);
  anchor.matches = () => false;
  context.syncTriggerAnchor(surface, anchor);
  assert.equal(surface.dataset.triggerAnchorSearch, undefined);
});

test('closing and reanchoring restore the previous trigger', () => {
  const element = (rect) => {
    const classes = new Set();
    return { hidden: false, dataset: {}, style: { setProperty() {} }, classList: { add: (name) => classes.add(name), remove: (name) => classes.delete(name), contains: (name) => classes.has(name) }, getBoundingClientRect: () => rect };
  };
  const surface = element({ left: 0, right: 200, top: 50, bottom: 250 });
  const first = element({ left: 100, right: 134, top: 10, bottom: 44, width: 34 });
  const second = element({ left: 140, right: 174, top: 10, bottom: 44, width: 34 });
  second.closest = () => ({});
  context.syncTriggerAnchor(surface, first);
  assert.equal(first.classList.contains('trigger-anchor-open'), true);
  context.syncTriggerAnchor(surface, second);
  assert.equal(first.classList.contains('trigger-anchor-open'), false);
  assert.equal(second.classList.contains('trigger-anchor-open'), true);
  assert.equal(first.dataset.triggerAnchorContext, undefined);
  assert.equal(surface.dataset.triggerAnchorContext, 'content');
  assert.equal(second.dataset.triggerAnchorContext, 'content');
  context.activateTriggerSurface({}, () => {});
  assert.equal(surface.hidden, true, 'the reanchored popup remains registered for dismissal');
  assert.equal(second.classList.contains('trigger-anchor-open'), false);
  surface.hidden = false;
  context.syncTriggerAnchor(surface, second);
  context.clearTriggerAnchor(surface);
  assert.equal(second.classList.contains('trigger-anchor-open'), false);
});

test('connector tracks sibling-driven trigger movement during expansion and stops observing on close', () => {
  let onResize;
  let disconnected = false;
  const observed = [];
  const local = vm.createContext({ ResizeObserver: class {
    constructor(callback) { onResize = callback; }
    observe(node) { observed.push(node); }
    disconnect() { disconnected = true; }
  } });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/trigger-anchor.js'), 'utf8'), local);
  const props = new Map();
  let left = 250;
  const classes = classList;
  const anchor = { parentElement: {}, dataset: {}, classList: classes(), style: { setProperty() {} }, getBoundingClientRect: () => ({ left, right: left + 34, top: 10, bottom: 44, width: 34 }) };
  const surface = { hidden: false, dataset: {}, classList: classes(), style: { setProperty: (key, value) => props.set(key, value) }, getBoundingClientRect: () => ({ left: 0, right: 400, top: 54, bottom: 250 }) };
  local.syncTriggerAnchor(surface, anchor);
  assert.ok(observed.includes(anchor.parentElement), 'observe the action group whose width moves its trigger');
  for (const x of [242, 234, 218, 250]) {
    left = x;
    onResize();
    assert.equal(props.get('--trigger-anchor-left'), `${x + 3}px`);
    assert.equal(props.get('--trigger-anchor-right'), `${400 - x - 34 + 3}px`);
  }
  local.clearTriggerAnchor(surface);
  assert.equal(disconnected, true);
});

test('vertical continuation follows either popup edge and avoids a detached middle accent', () => {
  const surface = { left: 0, right: 300, top: 50, bottom: 250 };
  const anchor = left => ({ left, right: left + 34, width: 34, top: 10, bottom: 44 });
  assert.equal(context.getTriggerAnchorGeometry(anchor(0), surface).side, 'left');
  assert.equal(context.getTriggerAnchorGeometry(anchor(266), surface).side, 'right');
  assert.equal(context.getTriggerAnchorGeometry(anchor(120), surface).side, 'none');
});

test('shared popup ownership closes the previous surface before opening another', () => {
  const events = [];
  const first = {};
  const second = {};
  context.activateTriggerSurface(first, () => events.push('first closed'));
  context.activateTriggerSurface(second, () => events.push('second closed'));
  assert.deepEqual(events, ['first closed']);
  context.activateTriggerSurface(second, () => events.push('replacement'));
  assert.deepEqual(events, ['first closed'], 'repositioning the same popup must not dismiss it');
});

test('nested menu preserves its parent and closing it restores the parent ownership',()=>{
  const events=[];const child={},sibling={},unrelated={};
  const parent={contains:node=>node===child||node===sibling};
  context.activateTriggerSurface(parent,()=>events.push('parent'));
  context.activateTriggerSurface(child,()=>events.push('child'));
  assert.deepEqual(events,[]);
  context.activateTriggerSurface(parent,()=>events.push('parent refreshed'));
  assert.deepEqual(events,[],'parent resize cannot close the open nested menu');
  context.clearTriggerAnchor(child);
  context.activateTriggerSurface(sibling,()=>events.push('sibling'));
  assert.deepEqual(events,[],'closing a child retains parent ownership');
  context.activateTriggerSurface(unrelated,()=>events.push('unrelated'));
  assert.deepEqual(events,['sibling','parent']);
});

test('a plain click never marks the selection origin; a drag does (INT-034)', () => {
  // The marker classes restyle the whole document: on a long Loose Tracks list
  // each click paid two ~100 ms style passes before a section toggled.
  const listeners = {};
  const root = { classList: classList() };
  const table = { classList: classList() };
  const sandbox = vm.createContext({
    globalThis: {},
    document: {
      documentElement: root,
      addEventListener: (type, handler) => { (listeners[type] ||= []).push(handler); },
      getSelection: () => null,
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../../../music_app/static/js/runtime/trigger-anchor.js'), 'utf8'), sandbox);
  sandbox.installPanelSelectionBoundary();
  const fire = (type, event = {}) => (listeners[type] || []).forEach(handler => handler(event));
  const target = { closest: selector => (selector.includes('.album-track-table') ? table : null) };
  fire('pointerdown', { button: 0, pointerType: 'mouse', target });
  assert.equal(root.classList.contains('panel-text-selection-active'), false);
  assert.equal(table.classList.contains('panel-selection-origin'), false);
  fire('pointerup');
  fire('pointerdown', { button: 0, pointerType: 'mouse', target });
  fire('pointermove', { buttons: 1 });
  assert.equal(root.classList.contains('panel-text-selection-active'), true);
  assert.equal(table.classList.contains('panel-selection-origin'), true);
  fire('pointerup');
  assert.equal(root.classList.contains('panel-text-selection-active'), false);
  assert.equal(table.classList.contains('panel-selection-origin'), false);
});

test('text selection extending beyond its originating panel is clamped to the panel boundary', () => {
  const inside = {};
  const outside = {};
  const start = {};
  const end = {};
  const updates = [];
  const surface = { contains: node => node === inside, ownerDocument: { createRange: () => ({ selectNodeContents() {}, comparePoint: () => 1, startContainer: start, startOffset: 0, endContainer: end, endOffset: 4 }) } };
  const selection = { anchorNode: inside, anchorOffset: 2, focusNode: outside, focusOffset: 1, setBaseAndExtent: (...args) => updates.push(args) };
  context.confinePanelTextSelection(selection, surface);
  assert.deepEqual(updates, [[inside, 2, end, 4]]);
  selection.focusNode = inside;
  context.confinePanelTextSelection(selection, surface);
  assert.equal(updates.length, 1, 'ordinary selection inside the panel remains native');
});

// A panel with a header and a text that scrolls from 0 to 200.
function openPanelForWheel({ scrollTop = 0, overflowY = 'auto' } = {}) {
  const heard = {};
  const surface = { nodeType: 1, parentElement: { nodeType: 1, scrollHeight: 9000, clientHeight: 600, scrollTop: 400 },
    scrollHeight: 300, clientHeight: 300, scrollTop: 0, contains: () => false,
    addEventListener: (name, listener, options) => { heard[name] = { listener, options }; } };
  const text = { nodeType: 1, parentElement: surface, scrollHeight: 500, clientHeight: 300, scrollTop, overflowY };
  const header = { nodeType: 1, parentElement: surface, scrollHeight: 40, clientHeight: 40, scrollTop: 0 };
  const line = { nodeType: 1, parentElement: text, scrollHeight: 20, clientHeight: 20, scrollTop: 0 };
  context.getComputedStyle = element => ({ overflowY: element.overflowY || 'visible', overflowX: 'visible' });
  context.activateTriggerSurface(surface, () => {});
  context.clearTriggerAnchor(surface);
  const wheel = (target, deltaY, more = {}) => {
    const event = { target, currentTarget: surface, deltaY, deltaX: 0, stopped: false, preventDefault() { this.stopped = true; }, ...more };
    heard.wheel.listener(event);
    return event.stopped;
  };
  return { heard, wheel, text, header, line, surface };
}

test('the wheel over an open panel scrolls the panel\'s text and stops at its ends instead of moving the page behind', () => {
  const top = openPanelForWheel({ scrollTop: 0 });
  assert.equal(top.heard.wheel.options.passive, false);
  assert.equal(top.wheel(top.line, 60), false, 'down from the start: the text scrolls');
  assert.equal(top.wheel(top.line, -60), true, 'up at the start: nothing behind moves');
  const middle = openPanelForWheel({ scrollTop: 100 });
  assert.equal(middle.wheel(middle.line, 60), false);
  assert.equal(middle.wheel(middle.line, -60), false);
  const end = openPanelForWheel({ scrollTop: 200 });
  assert.equal(end.wheel(end.line, 60), true, 'down at the end: nothing behind moves');
  assert.equal(end.wheel(end.line, -60), false);
  assert.equal(end.wheel(end.header, 60), true, 'over a part that does not scroll');
  assert.equal(end.wheel(end.surface, -60), true, 'over the panel\'s own edge');
});

test('the wheel over an open panel is left alone for a pinch, and a cut-off text is not a scrolling one', () => {
  const end = openPanelForWheel({ scrollTop: 200 });
  assert.equal(end.wheel(end.line, 60, { ctrlKey: true }), false);
  const cut = openPanelForWheel({ scrollTop: 0, overflowY: 'hidden' });
  assert.equal(cut.wheel(cut.line, 60), true);
});
