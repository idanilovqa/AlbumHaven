const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const helperPath = path.join(
  __dirname,
  '..',
  '..',
  '..',
  'music_app',
  'static',
  'js',
  'runtime',
  'bootstrap-refocus-helpers.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');

class FakeElement {
  constructor(tagName = 'div', options = {}) {
    this.tagName = String(tagName || 'div').toUpperCase();
    this.id = options.id || '';
    this.dataset = options.dataset || {};
    this.parentElement = null;
    this.children = [];
    this._classes = new Set(options.classes || []);
    this.className = Array.from(this._classes).join(' ');
  }

  appendChild(child) {
    child.parentElement = this;
    this.children.push(child);
    return child;
  }

  closest(selector) {
    let current = this;
    while (current) {
      if (matchesSelectorList(current, selector)) {
        return current;
      }
      current = current.parentElement;
    }
    return null;
  }
}

function matchesSelectorList(element, selectorList) {
  return String(selectorList || '')
    .split(',')
    .map((selector) => selector.trim())
    .filter(Boolean)
    .some((selector) => matchesSimpleSelector(element, selector));
}

function matchesSimpleSelector(element, selector) {
  if (!selector) return false;
  if (selector.startsWith('.')) {
    return element._classes.has(selector.slice(1));
  }
  if (selector.startsWith('#')) {
    return element.id === selector.slice(1);
  }
  if (selector.startsWith('[data-') && selector.endsWith(']')) {
    const dataKey = selector.slice(6, -1).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
    return Object.prototype.hasOwnProperty.call(element.dataset, dataKey);
  }
  return element.tagName.toLowerCase() === selector.toLowerCase();
}

function loadHelpers() {
  let now = 1000;
  const document = {
    visibilityState: 'visible',
  };
  const context = {
    Element: FakeElement,
    document,
    Date: {
      now() {
        return now;
      },
    },
    state: {
      ui: {
        pendingAppRefocusSuppression: false,
        suppressNextViewportClick: false,
        suppressClickSequenceUntil: 0,
        refocusHoverIntentCount: 0,
        refocusLastHoverIntentKey: '',
      },
    },
  };
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return {
    context,
    document,
    setNow(value) {
      now = value;
    },
  };
}

function createEvent(target) {
  return {
    target,
    prevented: false,
    stopped: false,
    immediateStopped: false,
    preventDefault() {
      this.prevented = true;
    },
    stopPropagation() {
      this.stopped = true;
    },
    stopImmediatePropagation() {
      this.immediateStopped = true;
    },
  };
}

{
  const { context } = loadHelpers();
  const albumCard = new FakeElement('button', {
    classes: ['album-card'],
    dataset: { albumKey: 'broadcast-tender-buttons' },
  });
  context.armViewportRefocusSuppression();
  const event = createEvent(albumCard);
  assert.equal(context.suppressRefocusViewportInteraction(event), true);
  assert.equal(event.prevented, true);
  assert.equal(event.stopped, true);
  assert.equal(event.immediateStopped, true);
  assert.equal(context.state.ui.suppressNextViewportClick, false);
  assert.equal(context.state.ui.suppressClickSequenceUntil, 1400);
}

{
  const { context } = loadHelpers();
  const modal = new FakeElement('div', { id: 'track-modal' });
  const modalButton = new FakeElement('button');
  modal.appendChild(modalButton);
  context.armViewportRefocusSuppression();
  const pointerEvent = createEvent(modalButton);
  assert.equal(context.suppressRefocusViewportInteraction(pointerEvent), false);
  assert.equal(pointerEvent.prevented, false);
  const clickEvent = createEvent(modalButton);
  assert.equal(context.suppressRefocusViewportClick(clickEvent), false);
  assert.equal(clickEvent.prevented, false);
  assert.equal(context.state.ui.suppressClickSequenceUntil, 0);
  const secondPointerEvent = createEvent(modalButton);
  assert.equal(context.suppressRefocusViewportInteraction(secondPointerEvent), false);
  assert.equal(secondPointerEvent.prevented, false);
}

{
  const { context } = loadHelpers();
  const modal = new FakeElement('div', { id: 'loop-delete-confirm-modal' });
  const cancelButton = new FakeElement('button', { id: 'loop-delete-confirm-cancel' });
  modal.appendChild(cancelButton);
  assert.equal(
    context.isViewportRefocusExemptTarget(cancelButton),
    true,
    'controls inside the foreground loop-delete dialog are classified as refocus-exempt',
  );
  assert.equal(context.isViewportRefocusExemptTarget(new FakeElement('button')), false);
}

{
  const { context } = loadHelpers();
  const modal = new FakeElement('div', { id: 'cover-lookup-modal' });
  const coverCard = new FakeElement('button', {
    dataset: { selectLocalCover: 'C:/music/Artist/Album/alternate.jpg' },
  });
  const modalHeader = new FakeElement('h2');
  const ordinaryModalButton = new FakeElement('button', { id: 'cover-lookup-find-better-button' });
  modal.appendChild(coverCard);
  modal.appendChild(modalHeader);
  modal.appendChild(ordinaryModalButton);

  context.armViewportRefocusSuppression();
  const coverPointerEvent = createEvent(coverCard);
  assert.equal(context.suppressRefocusViewportInteraction(coverPointerEvent), true);
  assert.equal(coverPointerEvent.prevented, true);

  context.armViewportRefocusSuppression();
  const ordinaryPointerEvent = createEvent(ordinaryModalButton);
  assert.equal(context.suppressRefocusViewportInteraction(ordinaryPointerEvent), false);
  assert.equal(ordinaryPointerEvent.prevented, false);
  const ordinaryClickEvent = createEvent(ordinaryModalButton);
  assert.equal(context.suppressRefocusViewportClick(ordinaryClickEvent), false);
  assert.equal(ordinaryClickEvent.prevented, false);

  context.armViewportRefocusSuppression();
  const headerPointerEvent = createEvent(modalHeader);
  assert.equal(context.suppressRefocusViewportInteraction(headerPointerEvent), false);
  assert.equal(headerPointerEvent.prevented, false);
  const headerClickEvent = createEvent(modalHeader);
  assert.equal(context.suppressRefocusViewportClick(headerClickEvent), false);
  assert.equal(headerClickEvent.prevented, false);
  assert.equal(context.state.ui.suppressNextViewportClick, false);
  const nextCoverPointerEvent = createEvent(coverCard);
  assert.equal(context.suppressRefocusViewportInteraction(nextCoverPointerEvent), false);
  assert.equal(nextCoverPointerEvent.prevented, false);
}

{
  const { context } = loadHelpers();
  const firstCard = new FakeElement('button', {
    classes: ['album-card'],
    dataset: { albumKey: 'broadcast-tender-buttons' },
  });
  const secondCard = new FakeElement('button', {
    classes: ['album-card'],
    dataset: { albumKey: 'stereolab-dots-and-loops' },
  });
  context.armViewportRefocusSuppression();
  assert.equal(context.noteViewportRefocusHoverIntent(createEvent(firstCard)), false);
  assert.equal(context.state.ui.suppressNextViewportClick, true);
  assert.equal(context.noteViewportRefocusHoverIntent(createEvent(secondCard)), true);
  assert.equal(context.state.ui.suppressNextViewportClick, false);
  const clickEvent = createEvent(secondCard);
  assert.equal(context.suppressRefocusViewportInteraction(clickEvent), false);
  assert.equal(clickEvent.prevented, false);
}

{
  const { context } = loadHelpers();
  const scrollTarget = new FakeElement('div', { id: 'albums-scroll' });
  context.armViewportRefocusSuppression();
  assert.equal(context.noteViewportRefocusWheelIntent(createEvent(scrollTarget)), true);
  assert.equal(context.state.ui.suppressNextViewportClick, false);
}

{
  const { context, document } = loadHelpers();
  context.armViewportRefocusSuppression();
  context.state.ui.pendingAppRefocusSuppression = true;
  document.visibilityState = 'visible';
  context.handleViewportRefocusVisibilityChange();
  assert.equal(context.state.ui.suppressNextViewportClick, false);
  assert.equal(context.state.ui.pendingAppRefocusSuppression, false);
}

require('node:test')('Settings disclosure and its icon remain usable on the first click after app refocus', () => {
  const { context } = loadHelpers();
  const component = new FakeElement('div', { classes: ['account-menu-component'] });
  const trigger = component.appendChild(new FakeElement('button', { id: 'settings-button', dataset: { accountMenuTrigger: '' } }));
  const icon = trigger.appendChild(new FakeElement('span', { classes: ['ui-button-content'] }));
  for (const target of [trigger, icon]) {
    context.armViewportRefocusSuppression();
    const pointer = createEvent(target);
    assert.equal(context.suppressRefocusViewportInteraction(pointer), false);
    assert.equal(pointer.prevented, false);
    const click = createEvent(target);
    assert.equal(context.suppressRefocusViewportClick(click), false);
    assert.equal(click.prevented, false);
    assert.equal(context.state.ui.suppressNextViewportClick, false);
    assert.equal(context.state.ui.suppressClickSequenceUntil, 0);
  }
});

require('node:test')('library-hosted Settings act on the first tap after app refocus, like standalone Settings', () => {
  const { context } = loadHelpers();
  const host = new FakeElement('main', { classes: ['settings-host', 'settings-shell'], dataset: { settingsHost: '' } });
  const toggle = host.appendChild(new FakeElement('button', { classes: ['mobile-bar-action'], dataset: { settingsNavToggle: '1' } }));
  const icon = toggle.appendChild(new FakeElement('svg'));
  const navLink = host.appendChild(new FakeElement('a', { classes: ['settings-nav-item', 'navigation-tree-item'] }));
  for (const target of [toggle, icon, navLink]) {
    context.armViewportRefocusSuppression();
    const pointer = createEvent(target);
    assert.equal(context.suppressRefocusViewportInteraction(pointer), false);
    assert.equal(pointer.prevented, false);
    const click = createEvent(target);
    assert.equal(context.suppressRefocusViewportClick(click), false);
    assert.equal(click.prevented, false);
    assert.equal(context.state.ui.suppressNextViewportClick, false);
  }
});
