function getBrowserDialogTarget() {
  try {
    return window || null;
  } catch (_error) {
    return null;
  }
}

let activeAppFormDialog = null;
// A destructive answer uses the shared red button variant instead of the green primary.
function setDialogAcceptDanger(button, danger) {
  button.classList?.toggle?.('ui-button--primary', !danger);
  button.classList?.toggle?.('ui-button--destructive', Boolean(danger));
}

// A form's scroll bars show only while it is scrolled (owner 2026-12-29); css/dialog-component.css hides them otherwise.
const APP_FORM_SCROLL_BAR_MS = 900;
const appFormScrollTimers = new WeakMap();
function showAppFormScrollBar({ target }) {
  if (!target?.setAttribute) return;
  clearTimeout(appFormScrollTimers.get(target));
  target.setAttribute('data-scrolling', '');
  appFormScrollTimers.set(target, setTimeout(() => target.removeAttribute('data-scrolling'), APP_FORM_SCROLL_BAR_MS));
}

function showAppFormDialog(options = {}) {
  if (activeAppFormDialog) {
    if (options.anchor && activeAppFormDialog.anchor === options.anchor) activeAppFormDialog.close?.();
    return activeAppFormDialog?.promise || Promise.resolve(null);
  }
  const get = name => document.getElementById(`app-form-${name}`);
  const modal = get('modal'), title = get('title'), content = get('content'), error = get('error'), cancel = get('cancel'), submit = get('submit');
  if (!modal || !title || !content || !error || !cancel || !submit) return Promise.resolve(null);
  const previousFocus = document.activeElement;
  const anchor = options.anchor;
  const anchoredPanel = anchor ? modal.querySelector('.confirm-modal-dialog') : null;
  const listeners = [];
  let positionObserver = null;
  const listen = (node, name, handler) => { node.addEventListener(name, handler); listeners.push([node, name, handler]); };
  let resolve; const promise = new Promise(done => { resolve = done; });
  const owner = { promise, anchor }; activeAppFormDialog = owner;
  let submitEnabled = options.submitEnabled !== false, submitting = false;
  const syncSubmit = () => { if (activeAppFormDialog === owner) submit.disabled = submitting || !submitEnabled; };
  const headerSlots = () => title.parentElement?.querySelectorAll?.('[data-app-form-header-slot]') || [];
  const controls = { setSubmitEnabled(value) {
    if (activeAppFormDialog !== owner) return;
    submitEnabled = Boolean(value); syncSubmit();
  },
  // A dialog that shows another view in place (a guide opening one of its files) names that view in its own title
  // row and puts the view's actions there: `leadingHtml` before the title, `trailingHtml` between it and the X.
  // The dialog never grows a second header. Without arguments the title row is as the dialog opened.
  setHeader(header = {}) {
    if (activeAppFormDialog !== owner) return;
    headerSlots().forEach(node => node.remove());
    title.textContent = header.title || options.title || 'Settings';
    if (header.leadingHtml) title.insertAdjacentHTML('beforebegin', `<span data-app-form-header-slot="leading">${header.leadingHtml}</span>`);
    if (header.trailingHtml) title.insertAdjacentHTML('afterend', `<span data-app-form-header-slot="trailing">${header.trailingHtml}</span>`);
  } };
  const finish = value => {
    if (activeAppFormDialog !== owner) return;
    listeners.forEach(([node, name, handler]) => node.removeEventListener(name, handler));
    positionObserver?.disconnect();
    options.onClose?.(content);
    headerSlots().forEach(node => node.remove());
    if (anchoredPanel) { clearTriggerAnchor(anchoredPanel); anchoredPanel.removeAttribute('style'); anchoredPanel.setAttribute('aria-modal', 'true'); modal.classList.remove('app-form-anchored'); }
    modal.classList?.remove('app-form-reading'); submit.hidden = false;
    modal.hidden = true; content.innerHTML = ''; activeAppFormDialog = null;
    resolve(value); previousFocus?.focus?.({ preventScroll: true });
  };
  owner.close = () => finish(null);
  const apply = async event => {
    event?.preventDefault?.();
    if (submit.disabled || options.mode === 'reading') return;
    submitting = true; syncSubmit(); error.textContent = '';
    try { const result = await options.onSubmit?.(content); if (activeAppFormDialog === owner) finish(result ?? true); }
    catch (failure) { if (activeAppFormDialog === owner) error.textContent = failure.message || 'Unable to apply changes.'; }
    finally { submitting = false; syncSubmit(); }
  };
  title.textContent = options.title || 'Settings'; content.innerHTML = options.contentHtml || ''; error.textContent = '';
  const description = get('description');
  if (description) { description.textContent = options.description || ''; description.hidden = !options.description; }
  submit.textContent = options.submitLabel || 'Apply'; syncSubmit(); setDialogAcceptDanger(submit, options.danger); cancel.textContent = options.cancelLabel || 'Cancel';
  // A reading form closes from the title row's X alone (owner, 11-08: every dialog has our X).
  submit.hidden = options.mode === 'reading'; cancel.hidden = options.mode === 'reading';
  if (options.mode === 'reading') modal.classList?.add('app-form-reading');
  // Caught on the way down: a list inside the form scrolls too, and its scroll does not bubble. Every form shares
  // this one listener.
  content.addEventListener?.('scroll', showAppFormScrollBar, true);
  if (modal.dataset) modal.dataset.closesByButtonOnly = options.closesByButtonOnly ? '1' : '';
  modal.hidden = false; modal.style.zIndex = '125';
  modal.querySelector?.('.confirm-modal-dialog')?.removeAttribute('hidden');
  if (anchoredPanel) {
    const boundaryElement = anchor.closest?.('.utility-modal-dialog');
    const position = () => {
      if (activeAppFormDialog !== owner || modal.hidden) return;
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
      syncTriggerAnchor(anchoredPanel, anchor);
    };
    modal.classList.add('app-form-anchored'); anchoredPanel.setAttribute('aria-modal', 'false');
    if (typeof activateTriggerSurface === 'function') activateTriggerSurface(anchoredPanel, () => finish(null));
    position();
    listen(document, 'pointerdown', event => {
      if (!anchoredPanel.contains(event.target) && !anchor.contains(event.target)) finish(null);
    });
    if (typeof window.addEventListener === 'function') listen(window, 'resize', position);
    if (window.visualViewport?.addEventListener) listen(window.visualViewport, 'resize', position);
    if (typeof ResizeObserver === 'function') {
      positionObserver = new ResizeObserver(position);
      positionObserver.observe(anchor);
      if (boundaryElement) positionObserver.observe(boundaryElement);
    }
  }
  if (typeof bindOverlayPointerOrigin === 'function') bindOverlayPointerOrigin(modal);
  listen(cancel, 'click', () => finish(null)); listen(submit, 'click', apply);
  const closeButton = get('close');
  if (closeButton) listen(closeButton, 'click', () => finish(null));
  listen(modal, 'keydown', event => {
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); if (!options.closesByButtonOnly) finish(null); return; }
    if (event.key !== 'Tab') return;
    const headerButtons = [...headerSlots()].flatMap(slot => [...slot.querySelectorAll('button')]);
    const leading = headerButtons.filter(button => button.closest('[data-app-form-header-slot="leading"]'));
    const controls = [...leading, ...headerButtons.filter(button => !leading.includes(button)), get('close'), ...content.querySelectorAll('input, button, textarea, [tabindex="0"]'), cancel, submit].filter(node => node && !node.disabled && !node.hidden);
    const first = controls[0], last = controls[controls.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  });
  // A form that holds work already done (`closesByButtonOnly`) is not lost to a stray click or Escape.
  if (!options.closesByButtonOnly) listen(modal, 'click', event => { if (typeof overlayClickStartedOnOverlay === 'function' && overlayClickStartedOnOverlay(modal, event)) finish(null); });
  options.onMount?.(content, controls);
  const first = content.querySelectorAll('input, button, textarea, [tabindex="0"]')[0] || cancel;
  first.focus();
  // A filled field is typed on from its end; focus alone puts the cursor before its first letter.
  if (first.value && (first.type === 'text' || first.type === 'textarea')) first.setSelectionRange(first.value.length, first.value.length);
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
  const finish = accepted => {
    if (activeAppConfirmDialog?.promise !== promise) return;
    listeners.forEach(([element, name, handler]) => element?.removeEventListener?.(name, handler));
    modal.hidden = true;
    activeAppConfirmDialog = null;
    resolveDialog(Boolean(accepted));
    previousFocus?.focus?.();
  };
  const handleKeydown = event => {
    if (event?.key === 'Escape') {
      event.preventDefault?.();
      event.stopPropagation?.();
      finish(false);
      return;
    }
    if (event?.key !== 'Tab') return;
    if (event.shiftKey && document.activeElement === cancelButton) {
      event.preventDefault?.(); acceptButton.focus?.();
    } else if (!event.shiftKey && document.activeElement === acceptButton) {
      event.preventDefault?.(); cancelButton.focus?.();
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
  setDialogAcceptDanger(acceptButton, options.danger);
  modal.style.zIndex = '140';
  modal.hidden = false;
  document.body?.classList?.add?.('modal-open');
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
    if (event?.key === 'Tab') {
      const focusable = [input, cancelButton, submitButton].filter((element) => element && !element.hidden && !element.disabled);
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault?.();
        last.focus?.();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault?.();
        first.focus?.();
      }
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

  const finish = (accepted) => {
    if (activeLoopDeleteConfirmDialog?.promise !== promise) return;
    listeners.forEach(([element, name, handler]) => {
      element?.removeEventListener?.(name, handler);
    });
    modal.hidden = true;
    activeLoopDeleteConfirmDialog = null;
    resolveDialog(Boolean(accepted));
    previousFocus?.focus?.();
  };
  const handleKeydown = (event) => {
    if (event?.key === 'Escape') {
      event.preventDefault?.();
      event.stopPropagation?.();
      finish(false);
      return;
    }
    if (event?.key !== 'Tab') return;
    if (event.shiftKey && document.activeElement === cancelButton) {
      event.preventDefault?.();
      acceptButton.focus?.();
    } else if (!event.shiftKey && document.activeElement === acceptButton) {
      event.preventDefault?.();
      cancelButton.focus?.();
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
  document.body?.classList?.add?.('modal-open');
  cancelButton.focus?.();
  return promise;
}
