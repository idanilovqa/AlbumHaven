function getBrowserDialogTarget() {
  try {
    return window || null;
  } catch (_error) {
    return null;
  }
}

let activeAppFormDialog = null;
function showAppFormDialog(options = {}) {
  if (activeAppFormDialog) {
    if (options.anchor && activeAppFormDialog.anchor === options.anchor) activeAppFormDialog.close?.();
    return activeAppFormDialog?.promise || Promise.resolve(null);
  }
  const get = name => document.getElementById(`app-form-${name}`);
  const modal = get('modal'), title = get('title'), content = get('content'), error = get('error'), cancel = get('cancel'), submit = get('submit');
  // A second action beside the submit (alternateLabel, its result from onAlternate): a host without the button has none.
  const alternate = options.alternateLabel ? get('alternate') : null;
  if (!modal || !title || !content || !error || !cancel || !submit) return Promise.resolve(null);
  const previousFocus = document.activeElement;
  const anchor = options.anchor;
  const anchoredPanel = anchor ? modal.querySelector('.confirm-modal-dialog') : null;
  const listeners = [];
  // The actions' size: medium, or small beside a surface whose own buttons are small (the Edits Queue's Split).
  const sizeActions = small => [cancel, submit, get('alternate')].forEach(button => {
    button?.classList?.toggle?.('ui-button--small', small); button?.classList?.toggle?.('ui-button--medium', !small);
  });
  const listen = (node, name, handler) => { node.addEventListener(name, handler); listeners.push([node, name, handler]); };
  let resolve; const promise = new Promise(done => { resolve = done; });
  const owner = { promise, anchor }; activeAppFormDialog = owner;
  let submitEnabled = options.submitEnabled !== false, submitting = false;
  const syncSubmit = () => { if (activeAppFormDialog === owner) submit.disabled = submitting || !submitEnabled; };
  const controls = { setSubmitEnabled(value) {
    if (activeAppFormDialog !== owner) return;
    submitEnabled = Boolean(value); syncSubmit();
  }, setSubmitLabel(label) {
    // One action whose meaning follows a choice in the content (row 11: Save anyway / Save).
    if (activeAppFormDialog === owner) submit.textContent = String(label || '');
  } };
  const finish = value => {
    if (activeAppFormDialog !== owner) return;
    listeners.forEach(([node, name, handler]) => node.removeEventListener(name, handler));
    options.onClose?.(content);
    if (anchoredPanel) { clearTriggerAnchor(anchoredPanel); anchoredPanel.removeAttribute('style'); anchoredPanel.setAttribute('aria-modal', 'true'); modal.classList.remove('app-form-anchored'); }
    modal.classList?.remove('app-form-reading', 'app-form-wide', 'app-form-sheet'); submit.hidden = false;
    submit.classList?.remove('ui-button--tonal'); submit.classList?.add('ui-button--primary'); sizeActions(false);
    const alternateButton = get('alternate'); if (alternateButton) { alternateButton.hidden = true; alternateButton.textContent = ''; }
    modal.hidden = true; content.innerHTML = ''; activeAppFormDialog = null;
    resolve(value); previousFocus?.focus?.({ preventScroll: true });
  };
  // A phone sheet (options.phoneSheet) slides back down through the shared bottom-sheet exit before it settles.
  const sheet = options.phoneSheet === true && !anchor && Number(window.innerWidth || 0) > 0 && Number(window.innerWidth) <= 900;
  const close = value => {
    if (sheet && typeof runBottomSheetExit === 'function' && runBottomSheetExit(modal, () => finish(value))) return;
    finish(value);
  };
  owner.close = () => finish(null);
  const apply = async (event, handler = options.onSubmit) => {
    event?.preventDefault?.();
    if (submit.disabled || options.mode === 'reading') return;
    submitting = true; syncSubmit(); error.textContent = '';
    try { const result = await handler?.(content); if (activeAppFormDialog === owner) close(result ?? true); }
    catch (failure) { if (activeAppFormDialog === owner) error.textContent = failure.message || 'Unable to apply changes.'; }
    finally { submitting = false; syncSubmit(); }
  };
  title.textContent = options.title || 'Settings'; content.innerHTML = options.contentHtml || ''; error.textContent = '';
  const description = get('description');
  if (description) { description.textContent = options.description || ''; description.hidden = !options.description; }
  submit.textContent = options.submitLabel || 'Apply'; syncSubmit();
  // The submit's weight: primary (default), or tonal for a choice that undoes one (Unapprove beside Cancel).
  const submitVariant = options.submitVariant === 'tonal' ? 'tonal' : 'primary';
  submit.classList?.toggle('ui-button--primary', submitVariant === 'primary');
  submit.classList?.toggle('ui-button--tonal', submitVariant === 'tonal');
  sizeActions(options.buttonSize === 'small');
  cancel.textContent = options.cancelLabel || 'Cancel';
  // A reading form closes from the title row's X alone (owner, 11-08: every dialog has our X).
  submit.hidden = options.mode === 'reading'; cancel.hidden = options.mode === 'reading';
  if (alternate) { alternate.textContent = options.alternateLabel; alternate.hidden = false; }
  if (options.mode === 'reading') modal.classList?.add('app-form-reading');
  // width 'wide': a form with its actions at the reading form's width.
  if (options.width === 'wide') modal.classList?.add('app-form-wide');
  if (typeof cancelBottomSheetExit === 'function') cancelBottomSheetExit(modal);
  modal.classList?.toggle?.('app-form-sheet', sheet);
  modal.hidden = false; modal.style.zIndex = '125';
  modal.querySelector?.('.confirm-modal-dialog')?.removeAttribute('hidden');
  if (anchoredPanel) {
    const boundaryElement = anchor.closest?.('.utility-modal-dialog');
    const place = () => {
      const rect = anchor.getBoundingClientRect();
      const searchField = boundaryElement && anchor.closest?.('.search-field-control');
      const searchRect = searchField?.getBoundingClientRect();
      const joinedTop = searchRect ? searchRect.bottom - 1 : rect.bottom + 4;
      const boundary = boundaryElement?.getBoundingClientRect();
      const left = Math.max(8, Math.min(window.innerWidth - 16, Number(boundary?.left || 0) + 8));
      // A panel joined to a search field reaches at least its trigger's right edge, so it continues the trigger's
      // ring instead of ending inside it (a phone's dialog inset is narrower than the field's).
      const right = Math.max(left + 1, Math.min(window.innerWidth - 8,
        Math.max(Number(boundary?.right || window.innerWidth) - 8, searchField ? rect.right : 0)));
      const pageBottom = boundaryElement?.closest?.('.is-mobile-page')
        ? document.querySelector('.global-player')?.getBoundingClientRect().top || window.innerHeight
        : boundary?.bottom || window.innerHeight;
      const bottom = Math.max(9, Math.min(window.innerHeight - 8, Number(pageBottom) - 8));
      const width = Math.min(440, right - left);
      const top = Math.max(8, Math.min(joinedTop, Math.max(8, bottom - 240)));
      const panelLeft = searchRect
        ? Math.max(left, Math.min(searchRect.left, right - width))
        : Math.max(left, Math.min(rect.right - width, right - width));
      anchoredPanel.style.position = 'fixed'; anchoredPanel.style.left = `${panelLeft}px`; anchoredPanel.style.top = `${top}px`;
      anchoredPanel.style.width = `${width}px`; anchoredPanel.style.maxHeight = `${bottom - top}px`;
    };
    modal.classList.add('app-form-anchored'); anchoredPanel.setAttribute('aria-modal', 'false');
    if (typeof activateTriggerSurface === 'function') activateTriggerSurface(anchoredPanel, () => finish(null));
    syncTriggerAnchor(anchoredPanel, anchor, { place });
    listen(document, 'pointerdown', event => {
      if (!anchoredPanel.contains(event.target) && !anchor.contains(event.target)) finish(null);
    });
  }
  if (typeof bindOverlayPointerOrigin === 'function') bindOverlayPointerOrigin(modal);
  listen(cancel, 'click', () => close(null)); listen(submit, 'click', apply);
  if (alternate) listen(alternate, 'click', event => apply(event, options.onAlternate));
  const closeButton = get('close');
  if (closeButton) listen(closeButton, 'click', () => close(null));
  listen(modal, 'keydown', event => {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(null); }
    // The account and administration pages have this form without the library's listener for Tab.
    if (event.key === 'Tab') keepTabInWindow(event, modal);
  });
  listen(modal, 'click', event => { if (typeof overlayClickStartedOnOverlay === 'function' && overlayClickStartedOnOverlay(modal, event)) close(null); });
  options.onMount?.(content, controls);
  (content.querySelectorAll('input, button, textarea, [tabindex="0"]')[0] || cancel).focus();
  return promise;
}

function showBrowserAlert(message) {
  const target = getBrowserDialogTarget();
  if (typeof target?.alert !== 'function') return false;
  target.alert(String(message || ''));
  return true;
}

function showBrowserPrompt(message, defaultValue = '') {
  const target = getBrowserDialogTarget();
  if (typeof target?.prompt !== 'function') return null;
  return target.prompt(String(message || ''), String(defaultValue || ''));
}

function showBrowserConfirm(message) {
  const target = getBrowserDialogTarget();
  if (typeof target?.confirm !== 'function') return false;
  return Boolean(target.confirm(String(message || '')));
}

// The focus of every big window (BACKGROUND_OVERLAY_IDS, shell-navigation-drawer.js), whose watch calls these two.
// A window that has just opened takes the focus, on the part that scrolls, unless it has put it into one of its own
// controls. On closing it goes back to where it was, without scrolling, or to the window below.
const windowOpeners = new Map();

function focusWindow(overlay) {
  return [overlay?.querySelector?.('[data-window-focus]'), overlay?.querySelector?.('[role="dialog"]')].some((part) => {
    if (!part) return false;
    if (!part.hasAttribute('tabindex')) part.tabIndex = -1;
    part.focus({ preventScroll: true });
    return document.activeElement === part;
  });
}

function takeWindowFocus(overlay) {
  const active = document.activeElement;
  if (overlay.contains(active)) return;
  windowOpeners.set(overlay, active);
  focusWindow(overlay);
}

function giveBackWindowFocus(overlay) {
  const opener = windowOpeners.get(overlay);
  windowOpeners.delete(overlay);
  const active = document.activeElement;
  if (active && active !== document.body && !overlay.contains(active)) return;
  if (opener?.isConnected && opener !== document.body && !opener.closest('[hidden], [inert]') && opener.getClientRects().length) {
    opener.focus({ preventScroll: true });
    if (document.activeElement === opener) return;
  }
  if (isBackgroundOverlayOpen()) focusWindow(getTopmostOpenModal());
}

// A redraw can take away the control that held the focus, and the browser then leaves it nowhere without an event.
// The next key finds the topmost window holding it again. A phone's pages keep their own focus.
function keepFocusInWindow() {
  const active = document.activeElement;
  if ((active && active !== document.body) || typeof isBackgroundOverlayOpen !== 'function' || !isBackgroundOverlayOpen()) return;
  if (typeof usesMobilePageLayout === 'function' && usesMobilePageLayout()) return;
  focusWindow(getTopmostOpenModal());
}

function edgeTabStop(area, last) {
  const nodes = [...area.querySelectorAll('button, [href], input, select, textarea, summary, audio[controls], [contenteditable], [tabindex]')];
  const isStop = (node) => node.tabIndex >= 0 && !node.disabled && !node.closest('[hidden], [inert]')
    && node.getClientRects().length > 0 && getComputedStyle(node).visibility === 'visible'
    && !(node.type === 'radio' && !node.checked && nodes.some(other => other.type === 'radio' && other.name === node.name && other.checked));
  return last ? nodes.findLast(isStop) : nodes.find(isStop);
}

// Tab goes round between the topmost window and what is drawn above it: the player, and the messages, whose buttons
// have no other way by keyboard. An anchored form leaves the player out. Between two controls of one of them the browser
// moves the focus itself. A menu opened from a window keeps its own keys.
function keepTabInWindow(event, overlay = isBackgroundOverlayOpen() ? getTopmostOpenModal() : null) {
  if (event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey || !overlay) return;
  const layer = node => Number(getComputedStyle(node).zIndex);
  const above = [overlay.classList.contains('app-form-anchored') ? '' : '.global-player', '#toast-layer', '#repair-alert']
    .map(selector => selector && document.querySelector(selector)).filter(part => part && layer(part) > layer(overlay));
  const back = Boolean(event.shiftKey);
  const areas = back ? [overlay, ...above].reverse() : [overlay, ...above];
  const active = document.activeElement;
  const at = areas.findIndex(area => area.contains(active));
  if (at < 0 && active && active !== document.body
    && (!active.closest('#app-shell, .global-player, [aria-modal="true"]') || active.closest('[role="menu"], [role="listbox"]'))) return;
  if (at >= 0) {
    const edge = edgeTabStop(areas[at], !back);
    if (edge && edge !== active && active.compareDocumentPosition(edge) & (back ? 2 : 4)) return;
  }
  event.preventDefault();
  [...areas.slice(at + 1), ...areas.slice(0, at + 1)].map(area => edgeTabStop(area, back)).find(Boolean)?.focus();
}

// Marks the page as having a window open. Returns what takes the mark back, unless a window under this one had set it.
function markWindowOpen() {
  const classes = document.body?.classList;
  const marked = classes?.contains?.('modal-open');
  classes?.add?.('modal-open');
  return () => { if (!marked) classes?.remove?.('modal-open'); };
}

let activeAppConfirmDialog = null;

function showAppConfirmDialog(options = {}) {
  if (activeAppConfirmDialog) return activeAppConfirmDialog.promise;
  if (typeof document === 'undefined') return Promise.resolve(false);
  const modal = document.getElementById('app-confirm-modal');
  const title = document.getElementById('app-confirm-title');
  const text = document.getElementById('app-confirm-text');
  const cancelButton = document.getElementById('app-confirm-cancel');
  const acceptButton = document.getElementById('app-confirm-accept');
  if (!modal || !title || !text || !cancelButton || !acceptButton) return Promise.resolve(false);

  const previousFocus = document.activeElement;
  const listeners = [];
  const listen = (element, name, handler) => {
    element?.addEventListener?.(name, handler);
    listeners.push([element, name, handler]);
  };
  let resolveDialog;
  const promise = new Promise(resolve => { resolveDialog = resolve; });
  activeAppConfirmDialog = { promise };
  let releaseWindowMark = () => {};
  const finish = accepted => {
    if (activeAppConfirmDialog?.promise !== promise) return;
    listeners.forEach(([element, name, handler]) => element?.removeEventListener?.(name, handler));
    modal.hidden = true;
    activeAppConfirmDialog = null;
    releaseWindowMark();
    resolveDialog(Boolean(accepted));
    previousFocus?.focus?.();
  };
  const handleKeydown = event => {
    if (event?.key === 'Escape') {
      event.preventDefault?.();
      event.stopPropagation?.();
      finish(false);
    }
  };
  const handleBackdropClick = event => {
    if (typeof overlayClickStartedOnOverlay === 'function' && overlayClickStartedOnOverlay(modal, event)) finish(false);
  };
  if (typeof bindOverlayPointerOrigin === 'function') bindOverlayPointerOrigin(modal);
  listen(cancelButton, 'click', () => finish(false));
  listen(acceptButton, 'click', () => finish(true));
  listen(modal, 'keydown', handleKeydown);
  listen(modal, 'click', handleBackdropClick);
  title.textContent = String(options.title || 'Confirm action');
  text.textContent = String(options.message || 'Continue?');
  cancelButton.textContent = String(options.cancelLabel || 'Cancel');
  acceptButton.textContent = String(options.acceptLabel || 'Continue');
  // A destructive confirmation uses the shared red button variant instead of the green primary.
  acceptButton.classList?.toggle?.('ui-button--primary', !options.danger);
  acceptButton.classList?.toggle?.('ui-button--destructive', Boolean(options.danger));
  modal.style.zIndex = '140';
  modal.hidden = false;
  releaseWindowMark = markWindowOpen();
  cancelButton.focus?.();
  return promise;
}

let activeLoopNameDialog = null;

function showLoopNameDialog(options = {}) {
  if (activeLoopNameDialog) return activeLoopNameDialog.promise;
  if (typeof document === 'undefined') return Promise.resolve(null);

  const modal = document.getElementById('loop-name-modal');
  const form = document.getElementById('loop-name-form');
  const title = document.getElementById('loop-name-title');
  const description = document.getElementById('loop-name-description');
  const input = document.getElementById('loop-name-input');
  const error = document.getElementById('loop-name-error');
  const cancelButton = document.getElementById('loop-name-cancel');
  const submitButton = document.getElementById('loop-name-submit');
  if (!modal || !input || !error || !cancelButton || !submitButton) {
    return Promise.resolve(null);
  }

  const previousFocus = document.activeElement;
  const listeners = [];
  const listen = (element, name, handler) => {
    element?.addEventListener?.(name, handler);
    listeners.push([element, name, handler]);
  };
  const setError = (message = '') => {
    error.textContent = message;
    error.hidden = !message;
    if (message) input.setAttribute?.('aria-invalid', 'true');
    else input.removeAttribute?.('aria-invalid');
  };

  let resolveDialog;
  const promise = new Promise((resolve) => {
    resolveDialog = resolve;
  });
  activeLoopNameDialog = { promise };

  const finish = (value) => {
    if (activeLoopNameDialog?.promise !== promise) return;
    listeners.forEach(([element, name, handler]) => {
      element?.removeEventListener?.(name, handler);
    });
    modal.hidden = true;
    activeLoopNameDialog = null;
    resolveDialog(value);
    previousFocus?.focus?.();
  };
  const submit = (event) => {
    event?.preventDefault?.();
    const name = String(input.value || '').trim();
    if (!name) {
      setError('A loop name is required.');
      input.focus?.();
      return;
    }
    finish(name);
  };
  const handleKeydown = (event) => {
    if (event?.key === 'Escape') {
      event.preventDefault?.();
      finish(null);
      return;
    }
    if (event?.key === 'Enter' && !form) submit(event);
  };

  listen(form, 'submit', submit);
  listen(submitButton, 'click', submit);
  listen(cancelButton, 'click', () => finish(null));
  listen(input, 'input', () => setError(''));
  listen(modal, 'keydown', handleKeydown);

  if (title) title.textContent = String(options.title || 'Save loop');
  if (description) description.textContent = String(options.description || 'Enter a name for this loop.');
  submitButton.textContent = String(options.submitLabel || 'Save loop');
  input.value = String(options.defaultValue || '');
  input.setAttribute?.('placeholder', String(options.placeholder || ''));
  setError('');
  modal.hidden = false;
  input.focus?.();
  input.select?.();

  return promise;
}

let activeLoopDeleteConfirmDialog = null;

function showLoopDeleteConfirmDialog(loopName = '') {
  if (activeLoopDeleteConfirmDialog) return activeLoopDeleteConfirmDialog.promise;
  if (typeof document === 'undefined') return Promise.resolve(false);

  const modal = document.getElementById('loop-delete-confirm-modal');
  const text = document.getElementById('loop-delete-confirm-text');
  const cancelButton = document.getElementById('loop-delete-confirm-cancel');
  const acceptButton = document.getElementById('loop-delete-confirm-accept');
  if (!modal || !text || !cancelButton || !acceptButton) return Promise.resolve(false);

  const previousFocus = document.activeElement;
  const listeners = [];
  const listen = (element, name, handler) => {
    element?.addEventListener?.(name, handler);
    listeners.push([element, name, handler]);
  };
  let resolveDialog;
  const promise = new Promise((resolve) => {
    resolveDialog = resolve;
  });
  activeLoopDeleteConfirmDialog = { promise };
  let releaseWindowMark = () => {};

  const finish = (accepted) => {
    if (activeLoopDeleteConfirmDialog?.promise !== promise) return;
    listeners.forEach(([element, name, handler]) => {
      element?.removeEventListener?.(name, handler);
    });
    modal.hidden = true;
    activeLoopDeleteConfirmDialog = null;
    releaseWindowMark();
    resolveDialog(Boolean(accepted));
    previousFocus?.focus?.();
  };
  const handleKeydown = (event) => {
    if (event?.key === 'Escape') {
      event.preventDefault?.();
      event.stopPropagation?.();
      finish(false);
    }
  };
  const handleBackdropClick = (event) => {
    if (overlayClickStartedOnOverlay(modal, event)) finish(false);
  };

  bindOverlayPointerOrigin(modal);
  listen(cancelButton, 'click', () => finish(false));
  listen(acceptButton, 'click', () => finish(true));
  listen(modal, 'keydown', handleKeydown);
  listen(modal, 'click', handleBackdropClick);

  const name = String(loopName || 'this loop');
  text.textContent = `Remove "${name}"? This will delete the saved loop file.`;
  modal.style.zIndex = '125';
  modal.hidden = false;
  releaseWindowMark = markWindowOpen();
  cancelButton.focus?.();
  return promise;
}
