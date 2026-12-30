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
  'browser-dialog-helpers.js',
);
const helperSource = fs.readFileSync(helperPath, 'utf8');
const utilitiesCss = fs.readFileSync(path.join(
  __dirname, '..', '..', '..', 'music_app', 'static', 'css', 'runtime', 'utilities.css',
), 'utf8');
const confirmModalsMarkup = fs.readFileSync(path.join(
  __dirname, '..', '..', '..', 'music_app', 'templates', 'partials', 'confirm-modals.html',
), 'utf8');

function cssRuleBody(selector) {
  const escapedSelector = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return utilitiesCss.match(new RegExp(`${escapedSelector}\\s*\\{([^}]*)\\}`))?.[1] || '';
}

function cssZIndex(selector) {
  return Number(cssRuleBody(selector).match(/z-index:\s*(\d+)/)?.[1] || 0);
}

function loadHelper(windowOverrides = {}, contextOverrides = {}) {
  const context = {
    window: {},
    ...contextOverrides,
  };
  Object.defineProperties(
    context.window,
    Object.getOwnPropertyDescriptors(windowOverrides),
  );
  vm.createContext(context);
  vm.runInContext(helperSource, context, { filename: helperPath });
  return context;
}

class FakeElement {
  constructor(options = {}) {
    this.hidden = Boolean(options.hidden);
    this.value = options.value || '';
    this.textContent = options.textContent || '';
    this.style = {};
    this.dataset = {};
    this.listeners = new Map();
    this.focusCalls = 0;
    this.selectCalls = 0;
  }

  addEventListener(name, handler) {
    const handlers = this.listeners.get(name) || [];
    handlers.push(handler);
    this.listeners.set(name, handlers);
  }

  removeEventListener(name, handler) {
    const handlers = this.listeners.get(name) || [];
    this.listeners.set(name, handlers.filter((candidate) => candidate !== handler));
  }

  dispatch(name, event = {}) {
    const handlers = this.listeners.get(name) || [];
    handlers.forEach((handler) => handler({
      preventDefault() {},
      ...event,
    }));
  }

  focus() {
    this.focusCalls += 1;
  }

  select() {
    this.selectCalls += 1;
  }
}

function createLoopNameDialog() {
  const trigger = new FakeElement();
  const modal = new FakeElement({ hidden: true });
  const input = new FakeElement();
  const error = new FakeElement();
  const cancel = new FakeElement();
  const submit = new FakeElement();
  const elements = new Map([
    ['loop-name-modal', modal],
    ['loop-name-input', input],
    ['loop-name-error', error],
    ['loop-name-cancel', cancel],
    ['loop-name-submit', submit],
  ]);
  const document = {
    activeElement: trigger,
    getElementById(id) {
      return elements.get(id) || null;
    },
  };
  const context = loadHelper({}, {
    document,
    HTMLElement: FakeElement,
    HTMLInputElement: FakeElement,
    HTMLButtonElement: FakeElement,
  });
  return { context, document, trigger, modal, input, error, cancel, submit };
}

function createLoopDeleteConfirmDialog() {
  const trigger = new FakeElement();
  const modal = new FakeElement({ hidden: true });
  const text = new FakeElement();
  const cancel = new FakeElement();
  const accept = new FakeElement();
  const elements = new Map([
    ['loop-delete-confirm-modal', modal],
    ['loop-delete-confirm-text', text],
    ['loop-delete-confirm-cancel', cancel],
    ['loop-delete-confirm-accept', accept],
  ]);
  const document = {
    activeElement: trigger,
    getElementById(id) {
      return elements.get(id) || null;
    },
  };
  const context = loadHelper({}, {
    document,
    bindOverlayPointerOrigin(overlay) {
      overlay.dataset.pointerDownStartedOnOverlay = '0';
      overlay.addEventListener('pointerdown', (event) => {
        overlay.dataset.pointerDownStartedOnOverlay = event.target === overlay ? '1' : '0';
      });
    },
    overlayClickStartedOnOverlay(overlay, event) {
      return event.target === overlay && overlay.dataset.pointerDownStartedOnOverlay === '1';
    },
  });
  return { context, document, trigger, modal, text, cancel, accept };
}

{
  const calls = [];
  const context = loadHelper({
    alert(message) {
      calls.push(['alert', message]);
    },
    prompt(message, defaultValue) {
      calls.push(['prompt', message, defaultValue]);
      return 'Loop Name';
    },
    confirm(message) {
      calls.push(['confirm', message]);
      return 1;
    },
  });

  assert.equal(context.showBrowserAlert('Heads up'), true);
  assert.equal(context.showBrowserPrompt('Name it', 'Demo'), 'Loop Name');
  assert.equal(context.showBrowserConfirm('Delete it?'), true);
  assert.deepEqual(calls, [
    ['alert', 'Heads up'],
    ['prompt', 'Name it', 'Demo'],
    ['confirm', 'Delete it?'],
  ]);
}

{
  const context = loadHelper({});
  assert.equal(context.showBrowserAlert('No-op'), false);
  assert.equal(context.showBrowserPrompt('Missing prompt', 'Fallback'), null);
  assert.equal(context.showBrowserConfirm('Missing confirm'), false);
}

async function verifyLoopNameDialogContract() {
  {
    const utilityZ = cssZIndex('.utility-modal');
    const genericConfirmZ = cssZIndex('.confirm-modal');
    const loopNameRule = cssRuleBody('#loop-name-modal');
    assert.ok(genericConfirmZ < utilityZ, 'unrelated confirm modals retain their existing layer');
    assert.ok(cssZIndex('#loop-name-modal') > utilityZ, 'loop naming must paint above Utility');
    assert.doesNotMatch(loopNameRule, /pointer-events:\s*none/);
    assert.match(confirmModalsMarkup, /id="loop-name-modal"[^]*id="loop-name-form"[^]*role="dialog"[^]*aria-modal="true"/);
    assert.match(confirmModalsMarkup, /id="loop-name-cancel"/);
  }

  {
    const { context, modal, input, cancel, submit } = createLoopNameDialog();
    const firstResult = context.showLoopNameDialog();
    const secondResult = context.showLoopNameDialog();
    let firstSettles = 0;
    let secondSettles = 0;
    firstResult.then(() => { firstSettles += 1; });
    secondResult.then(() => { secondSettles += 1; });

    assert.strictEqual(secondResult, firstResult);
    assert.equal(modal.hidden, false);
    assert.equal(input.focusCalls, 1);
    assert.equal(input.selectCalls, 1);
    assert.equal(submit.listeners.get('click')?.length, 1);
    assert.equal(cancel.listeners.get('click')?.length, 1);

    input.value = '  Shared Loop  ';
    submit.dispatch('click');

    assert.equal(await firstResult, 'Shared Loop');
    assert.equal(await secondResult, 'Shared Loop');
    await Promise.resolve();
    assert.equal(firstSettles, 1);
    assert.equal(secondSettles, 1);
    assert.equal(submit.listeners.get('click')?.length, 0);
    assert.equal(cancel.listeners.get('click')?.length, 0);

    cancel.dispatch('click');
    assert.equal(firstSettles, 1);
    assert.equal(secondSettles, 1);
  }

  {
    const { context, modal, input, error, submit } = createLoopNameDialog();
    let settled = false;
    const result = context.showLoopNameDialog().then((value) => {
      settled = true;
      return value;
    });

    assert.equal(modal.hidden, false);
    assert.equal(input.focusCalls, 1);
    assert.equal(input.selectCalls, 1);

    input.value = '   ';
    submit.dispatch('click');
    await Promise.resolve();

    assert.equal(settled, false);
    assert.equal(modal.hidden, false);
    assert.match(error.textContent, /name.*required|required.*name/i);

    input.value = '  Warmup Loop  ';
    submit.dispatch('click');

    assert.equal(await result, 'Warmup Loop');
    assert.equal(modal.hidden, true);
  }

  {
    const { context, trigger, modal, input } = createLoopNameDialog();
    const result = context.showLoopNameDialog();

    input.value = '  Entered Loop  ';
    modal.dispatch('keydown', { key: 'Enter', target: input });

    assert.equal(await result, 'Entered Loop');
    assert.equal(modal.hidden, true);
    assert.equal(trigger.focusCalls, 1);
  }

  {
    const { context, trigger, modal, cancel } = createLoopNameDialog();
    const result = context.showLoopNameDialog();

    cancel.dispatch('click');

    assert.equal(await result, null);
    assert.equal(modal.hidden, true);
    assert.equal(trigger.focusCalls, 1);
  }

  {
    const { context, trigger, modal, input } = createLoopNameDialog();
    const result = context.showLoopNameDialog();

    modal.dispatch('keydown', { key: 'Escape', target: input });

    assert.equal(await result, null);
    assert.equal(modal.hidden, true);
    assert.equal(trigger.focusCalls, 1);
  }
}

verifyLoopNameDialogContract().catch((error) => {
  process.nextTick(() => {
    throw error;
  });
});

async function verifyLoopDeleteConfirmDialogContract() {
  assert.match(
    confirmModalsMarkup,
    /id="loop-delete-confirm-modal"[^]*role="dialog"[^]*aria-modal="true"[^]*>No<[^]*>Yes</,
  );
  assert.ok(cssZIndex('#loop-delete-confirm-modal') > cssZIndex('.utility-modal'));

  {
    const { context, modal, text, cancel, accept } = createLoopDeleteConfirmDialog();
    const firstResult = context.showLoopDeleteConfirmDialog('Warmup Loop');
    const secondResult = context.showLoopDeleteConfirmDialog('Ignored Loop');

    assert.strictEqual(secondResult, firstResult);
    assert.equal(modal.hidden, false);
    assert.ok(
      Number(modal.style.zIndex) > cssZIndex('.utility-modal'),
      'opening the delete confirmation must enforce a foreground layer independent of cached CSS',
    );
    assert.equal(text.textContent, 'Remove "Warmup Loop"? This will delete the saved loop file.');
    assert.equal(cancel.focusCalls, 1);

    cancel.dispatch('click');
    assert.equal(await firstResult, false);
    assert.equal(await secondResult, false);
    assert.equal(modal.hidden, true);
    assert.equal(cancel.listeners.get('click')?.length, 0);
    assert.equal(accept.listeners.get('click')?.length, 0);
  }

  {
    const { context, trigger, modal, accept } = createLoopDeleteConfirmDialog();
    const result = context.showLoopDeleteConfirmDialog('Transition Loop');
    accept.dispatch('click');

    assert.equal(await result, true);
    assert.equal(modal.hidden, true);
    assert.equal(trigger.focusCalls, 1);
  }

  {
    const { context, trigger, modal } = createLoopDeleteConfirmDialog();
    const result = context.showLoopDeleteConfirmDialog('Escape Loop');
    let prevented = 0;
    let stopped = 0;
    modal.dispatch('keydown', {
      key: 'Escape',
      preventDefault() { prevented += 1; },
      stopPropagation() { stopped += 1; },
    });

    assert.equal(await result, false);
    assert.equal(prevented, 1);
    assert.equal(stopped, 1);
    assert.equal(trigger.focusCalls, 1);
  }

  {
    const { context, modal, text, cancel } = createLoopDeleteConfirmDialog();
    const result = context.showLoopDeleteConfirmDialog('Selection Loop');

    modal.dispatch('pointerdown', { target: text });
    modal.dispatch('click', { target: modal });

    assert.equal(modal.hidden, false, 'releasing a dialog-originated selection over the backdrop must not dismiss');
    cancel.dispatch('click');
    assert.equal(await result, false);
  }

  {
    const { context, modal } = createLoopDeleteConfirmDialog();
    const result = context.showLoopDeleteConfirmDialog('Backdrop Loop');

    modal.dispatch('pointerdown', { target: modal });
    modal.dispatch('click', { target: modal });

    assert.equal(await result, false);
    assert.equal(modal.hidden, true, 'a gesture that starts and ends on the backdrop must still dismiss');
  }
}

verifyLoopDeleteConfirmDialogContract().catch((error) => {
  process.nextTick(() => {
    throw error;
  });
});

require('node:test')('a confirmation takes the page\'s open-window mark with it, unless a window under it had set it', () => {
  const element = () => {
    const listeners = {};
    return { hidden: true, style: {}, textContent: '', addEventListener(name, handler) { listeners[name] = handler; }, removeEventListener() {},
      focus() {}, click() { listeners.click({ target: this }); } };
  };
  for (const [name, show] of [['app-confirm', 'showAppConfirmDialog'], ['loop-delete-confirm', 'showLoopDeleteConfirmDialog']]) {
    for (const button of ['cancel', 'accept']) {
      for (const windowUnder of [false, true]) {
        const els = Object.fromEntries(['modal', 'title', 'text', 'cancel', 'accept'].map((part) => [`${name}-${part}`, element()]));
        const marks = new Set(windowUnder ? ['modal-open'] : []);
        const body = { classList: { add: (mark) => marks.add(mark), remove: (mark) => marks.delete(mark), contains: (mark) => marks.has(mark) } };
        const context = loadHelper({}, { bindOverlayPointerOrigin() {}, document: { getElementById: (id) => els[id] || null, body, activeElement: null } });
        context[show]({ title: 'Remove it?' });
        assert.equal(marks.has('modal-open'), true, `${name}: open`);
        els[`${name}-${button}`].click();
        assert.equal(els[`${name}-modal`].hidden, true);
        assert.equal(marks.has('modal-open'), windowUnder, `${name}, ${button}, a window under it: ${windowUnder}`);
      }
    }
  }
});

// A small page: every part is a node of one tree in document order, with only what the focus code reads.
function focusPage({ library = true } = {}) {
  const document = { activeElement: null };
  const order = [];
  const node = (id, parent, { tabIndex = -1, classes = [], attributes = [], ...rest } = {}) => {
    const made = {
      id, parent, tabIndex, hidden: false, isConnected: true, drawn: true, ...rest,
      classList: { contains: name => classes.includes(name), add() {}, remove() {}, toggle() {} },
      style: {}, listeners: {}, addEventListener(name, handler) { made.listeners[name] = handler; }, removeEventListener() {},
      contains(other) { for (let at = other; at; at = at.parent) if (at === made) return true; return false; },
      closest(selector) {
        for (let at = made; at; at = at.parent) {
          if (selector.includes('[hidden]') ? at.hidden : selector.includes('#app-shell') ? at.id === 'app-shell' || at.id === 'player' || at.modal : at.menu) return at;
        }
        return null;
      },
      compareDocumentPosition: other => (order.indexOf(other) > order.indexOf(made) ? 4 : 2),
      getClientRects: () => (made.drawn && !made.closest('[hidden]') ? [{}] : []),
      querySelector: selector => order.find(other => other !== made && made.contains(other) && other.marks?.includes(selector)) || null,
      querySelectorAll: () => order.filter(other => other !== made && made.contains(other)),
      hasAttribute: () => made.tabIndex >= 0 || attributes.includes('tabindex') || made.givenTabIndex,
      focus(options) { if (made.hasAttribute('tabindex') && made.getClientRects().length) { document.activeElement = made; made.focusedWith = options; } },
    };
    let own = made.tabIndex;
    Object.defineProperty(made, 'tabIndex', { get: () => own, set(value) { own = value; made.givenTabIndex = true; } });
    order.push(made);
    return made;
  };
  document.body = node('body', null);
  const shell = node('app-shell', document.body);
  const card = node('card', shell, { tabIndex: 0 });
  const player = node('player', document.body, { zIndex: 4500 });
  const play = node('play', player, { tabIndex: 0 });
  const volume = node('volume', player, { tabIndex: 0 });
  const messages = node('toast-layer', document.body, { zIndex: 5000 });
  const alert = node('repair-alert', document.body, { zIndex: 140 });
  document.querySelector = selector => (library ? { '.global-player': player, '#toast-layer': messages, '#repair-alert': alert }[selector] : null);
  document.getElementById = id => order.find(({ id: own }) => own === id) || null;
  const open = [];
  // A plain window is a confirmation as the templates have it: its dialog cannot take the focus by itself.
  const windowOf = (id, { classes, zIndex = 100, plain = false } = {}) => {
    const attributes = plain ? [] : ['tabindex'];
    const overlay = node(id, document.body, { classes, zIndex });
    const dialog = node(`${id}-dialog`, overlay, { marks: ['[role="dialog"]'], modal: true, attributes });
    const first = node(`${id}-first`, dialog, { tabIndex: 0 });
    const scroller = node(`${id}-scroller`, dialog, { marks: plain ? [] : ['[data-window-focus]'], attributes });
    const last = node(`${id}-last`, scroller, { tabIndex: 0 });
    return { overlay, dialog, first, scroller, last };
  };
  const context = loadHelper({}, {
    document, getComputedStyle: ({ zIndex }) => ({ visibility: 'visible', zIndex }),
    ...(library ? { isBackgroundOverlayOpen: () => open.length > 0, getTopmostOpenModal: () => open.at(-1) || null } : {}),
  });
  const show = ({ overlay }) => { open.push(overlay); context.takeWindowFocus(overlay); };
  const close = ({ overlay }) => { overlay.hidden = true; open.splice(open.indexOf(overlay), 1); context.giveBackWindowFocus(overlay); };
  // Whether the page moved the focus; without that the browser does.
  const tab = (shiftKey = false) => {
    let taken = false;
    context.keepTabInWindow({ key: 'Tab', shiftKey, preventDefault() { taken = true; } });
    return taken ? document.activeElement.id : 'the browser';
  };
  return { context, document, node, card, play, volume, messages, alert, windowOf, show, close, tab };
}

require('node:test')('Tab goes round between the topmost window and the player, never through what a window hides', () => {
  const page = focusPage();
  const album = page.windowOf('album');
  page.card.focus();
  assert.equal(page.tab(), 'the browser', 'no window is open');
  page.show(album);
  assert.equal(page.document.activeElement, album.scroller, 'the window has the focus on the part that scrolls');
  assert.deepEqual({ ...album.scroller.focusedWith }, { preventScroll: true });
  assert.equal(page.tab(), 'the browser', 'to the control in the scroller');
  album.last.focus();
  assert.equal(page.tab(), 'play');
  page.volume.focus();
  assert.equal(page.tab(), 'album-first');
  assert.equal(page.tab(true), 'volume');
  page.play.focus();
  assert.equal(page.tab(true), 'album-last');
  page.card.focus();
  assert.equal(page.tab(), 'album-first', 'a focus behind the window comes into it');
  page.document.activeElement = page.document.body;
  assert.equal(page.tab(true), 'volume');
  album.dialog.focus();
  assert.equal(page.tab(true), 'volume', 'backwards from the window itself');
  const menuItem = page.node('menu-item', page.node('menu', page.document.body, { menu: true }), { tabIndex: 0 });
  menuItem.focus();
  assert.equal(page.tab(), 'the browser', 'a menu opened from the window keeps its keys');
});

require('node:test')('only the topmost window is in the round, without the player under a full-size cover or in an anchored form', () => {
  const page = focusPage();
  const album = page.windowOf('album');
  page.show(album);
  const confirmation = page.windowOf('confirmation', { plain: true });
  page.show(confirmation);
  assert.equal(page.document.activeElement, confirmation.dialog, 'a confirmation takes the focus as well');
  album.last.focus();
  assert.equal(page.tab(), 'confirmation-first', 'a focus left in the window below comes up');
  confirmation.last.focus();
  assert.equal(page.tab(), 'play');
  page.volume.focus();
  assert.equal(page.tab(), 'confirmation-first');
  page.close(confirmation);
  for (const alone of [page.windowOf('image-lightbox', { zIndex: 4600 }), page.windowOf('app-form-modal', { classes: ['app-form-anchored'] })]) {
    page.show(alone);
    alone.last.focus();
    assert.equal(page.tab(), `${alone.overlay.id}-first`);
    assert.equal(page.tab(true), `${alone.overlay.id}-last`);
    page.close(alone);
  }
});

require('node:test')('a button in a message above the window is in the round, and one the window covers is not', () => {
  const page = focusPage();
  const album = page.windowOf('album');
  page.show(album);
  page.volume.focus();
  assert.equal(page.tab(), 'album-first', 'no message has a button');
  const undo = page.node('undo', page.messages, { tabIndex: 0 });
  page.node('dismiss', page.alert, { tabIndex: 0 });
  page.volume.focus();
  assert.deepEqual([page.tab(), page.tab(), page.tab()], ['undo', 'dismiss', 'album-first']);
  assert.deepEqual([page.tab(true), page.tab(true), page.tab(true)], ['dismiss', 'undo', 'volume']);
  const cover = page.windowOf('image-lightbox', { zIndex: 4600 });
  page.show(cover);
  cover.last.focus();
  assert.deepEqual([page.tab(), page.tab()], ['undo', 'image-lightbox-first'], 'the cover hides the player and the lower message');
  page.close(cover);
  undo.focus();
  page.close(album);
  assert.equal(page.document.activeElement, undo, 'a message that has the focus keeps it');
});

require('node:test')('a form keeps Tab on the account and administration pages, which load neither the watch nor the listener of the library', () => {
  const page = focusPage({ library: false });
  const modal = page.node('app-form-modal', page.document.body, { zIndex: 125 });
  modal.hidden = true;
  page.node('app-form-title', modal);
  const field = page.node('field', page.node('app-form-content', modal), { tabIndex: 0 });
  page.node('app-form-error', modal);
  page.node('app-form-cancel', modal, { tabIndex: 0 });
  const submit = page.node('app-form-submit', modal, { tabIndex: 0 });
  page.context.showAppFormDialog({ title: 'Change it' });
  assert.equal(page.document.activeElement, field);
  const press = (shiftKey) => {
    let taken = false;
    modal.listeners.keydown({ key: 'Tab', shiftKey, preventDefault() { taken = true; } });
    return taken && page.document.activeElement.id;
  };
  submit.focus();
  assert.equal(press(false), 'field');
  assert.equal(press(true), 'app-form-submit');
  assert.equal(press(true), false, 'between two of its controls the browser moves the focus');
});

require('node:test')('closing a window gives the focus back without scrolling, or to the window below, and never to a card that is gone', () => {
  const page = focusPage();
  const album = page.windowOf('album');
  page.card.focus();
  page.show(album);
  album.first.focus();
  const editor = page.windowOf('editor');
  page.show(editor);
  page.close(editor);
  assert.equal(page.document.activeElement, album.first);
  const second = page.windowOf('second');
  page.show(second);
  album.first.isConnected = false;
  page.close(second);
  assert.equal(page.document.activeElement, album.scroller, 'what opened it is gone: the window below');
  page.close(album);
  assert.equal(page.document.activeElement, page.card);
  assert.deepEqual({ ...page.card.focusedWith }, { preventScroll: true });

  for (const gone of [{ isConnected: false }, { drawn: false }]) {
    const other = focusPage();
    const window = other.windowOf('album');
    other.card.focus();
    other.show(window);
    Object.assign(other.card, gone);
    delete other.card.focusedWith;
    other.close(window);
    assert.equal(other.card.focusedWith, undefined);
    assert.notEqual(other.document.activeElement, other.card);
  }
});

require('node:test')('a window that puts the focus into its own field keeps it there', () => {
  const page = focusPage();
  const editor = page.windowOf('editor');
  editor.last.focus();
  page.show(editor);
  assert.equal(page.document.activeElement, editor.last);
});

require('node:test')('a destructive confirmation shows a red accept button', async () => {
  // Owner 2026-11-16: "Delete copy button in delete copy modal should be red".
  const element = () => {
    const classes = new Set();
    return {
      hidden: true, style: {}, textContent: '',
      classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)), contains: (name) => classes.has(name), add: (name) => classes.add(name) },
      addEventListener() {}, removeEventListener() {}, focus() {},
    };
  };
  const els = { 'app-confirm-modal': element(), 'app-confirm-title': element(), 'app-confirm-text': element(),
    'app-confirm-cancel': element(), 'app-confirm-accept': element() };
  els['app-confirm-accept'].classList.add('ui-button--primary');
  const context = loadHelper({}, { document: { getElementById: (id) => els[id] || null, body: element(), activeElement: null } });
  const accept = els['app-confirm-accept'];

  context.showAppConfirmDialog({ title: 'Delete duplicate copy?', acceptLabel: 'Delete copy', danger: true });
  assert.equal(accept.classList.contains('ui-button--destructive'), true);
  assert.equal(accept.classList.contains('ui-button--primary'), false);
  const css = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  assert.match(css, /\.ui-button--destructive \{[^}]*background: var\(--appearance-error, #ef5350\);/);
});
