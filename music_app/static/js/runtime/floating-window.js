/* FloatingWindow: one small titled window over the page, and the ChoiceSelect used inside it.
   Desktop: dragged by its title bar, kept on screen and above the player. Phone width: a bottom sheet.
   One window is open at a time; Escape or its close button closes it and focus returns to what opened it. */
const floatingWindowState = { current: null };
const FLOATING_WINDOW_EDGE = 8;

function floatingWindowUsesSheet() {
  return Number(window.innerWidth) <= 900;
}

// The lowest point a window may reach: the top of the player, so it never sits under it.
function floatingWindowFloor() {
  const player = document.querySelector('.global-player');
  const top = player && !player.hidden ? player.getBoundingClientRect().top : window.innerHeight;
  return Math.min(window.innerHeight, top > 0 ? top : window.innerHeight) - FLOATING_WINDOW_EDGE;
}

function placeFloatingWindow(element, left, top) {
  const box = element.getBoundingClientRect();
  const maxLeft = Math.max(FLOATING_WINDOW_EDGE, window.innerWidth - box.width - FLOATING_WINDOW_EDGE);
  const maxTop = Math.max(FLOATING_WINDOW_EDGE, floatingWindowFloor() - box.height);
  element.style.left = `${Math.round(Math.min(Math.max(FLOATING_WINDOW_EDGE, left), maxLeft))}px`;
  element.style.top = `${Math.round(Math.min(Math.max(FLOATING_WINDOW_EDGE, top), maxTop))}px`;
}

function closeFloatingWindow(options = {}) {
  const current = floatingWindowState.current;
  if (!current) return;
  floatingWindowState.current = null;
  closeChoiceSelectMenu();
  current.element.remove();
  current.backdrop?.remove();
  window.removeEventListener('resize', current.onResize);
  window.removeEventListener('keydown', current.onKeyDown, true);
  document.removeEventListener('click', current.onOutsideClick);
  if (options.restoreFocus !== false && current.returnFocus?.isConnected) current.returnFocus.focus({ preventScroll: true });
  current.onClose?.();
}

// Opens a window. `anchor` is the element it opens beside. Returns { element, body, close }.
function openFloatingWindow({ title, bodyHtml = '', trailingHtml = '', anchor = null, onClose = null } = {}) {
  closeFloatingWindow({ restoreFocus: false });
  const sheet = floatingWindowUsesSheet();
  const element = document.createElement('section');
  element.className = `floating-window${sheet ? ' floating-window--sheet' : ''}`;
  element.setAttribute('role', 'dialog');
  element.setAttribute('aria-label', String(title || ''));
  element.tabIndex = -1;
  element.innerHTML = `<header class="floating-window__bar"><span class="floating-window__title">${escapeHtml(title || '')}</span>`
    + `<span class="floating-window__end">${trailingHtml}${ButtonComponent.renderActionButton({
      presentation: 'bare', ariaLabel: 'Close', title: 'Close', icon: 'close', attributes: { 'data-close-floating-window': '1' },
    })}</span></header><div class="floating-window__body">${bodyHtml}</div>`;
  let backdrop = null;
  if (sheet) {
    backdrop = document.createElement('div');
    backdrop.className = 'floating-window-backdrop';
    backdrop.addEventListener('click', () => closeFloatingWindow());
    document.body.append(backdrop);
    element.style.bottom = `${Math.max(0, window.innerHeight - floatingWindowFloor() - FLOATING_WINDOW_EDGE)}px`;
  }
  document.body.append(element);
  const current = { element, backdrop, onClose, returnFocus: anchor || document.activeElement, onResize: null, onKeyDown: null, onOutsideClick: null };
  // The window is the topmost surface: Escape closes it first, wherever focus is, and never the page beneath it.
  // A confirmation dialog over the window keeps its own Escape.
  current.onKeyDown = (event) => {
    if (event.key !== 'Escape' || event.target.closest?.('.confirm-modal')) return;
    event.preventDefault();
    event.stopPropagation();
    if (!closeChoiceSelectMenu(true)) closeFloatingWindow();
  };
  // On the window object, so it runs before every page and dialog key handler.
  window.addEventListener('keydown', current.onKeyDown, true);
  // A click that removed or hid what the window was opened from (its dialog closed, its page left) closes it too.
  current.onOutsideClick = (event) => {
    if (element.contains(event.target)) return;
    requestAnimationFrame(() => {
      if (floatingWindowState.current === current && anchor && !(anchor.isConnected && anchor.getClientRects().length)) closeFloatingWindow({ restoreFocus: false });
    });
  };
  document.addEventListener('click', current.onOutsideClick);
  current.onResize = () => {
    if (floatingWindowUsesSheet() !== sheet) closeFloatingWindow();
    else if (!sheet) { const box = element.getBoundingClientRect(); placeFloatingWindow(element, box.left, box.top); }
  };
  window.addEventListener('resize', current.onResize);
  floatingWindowState.current = current;
  if (!sheet) {
    const beside = anchor?.getBoundingClientRect?.();
    const width = element.getBoundingClientRect().width;
    // Under a small anchor (a button), ending at its right edge; beside a large one (a card), on the side with room;
    // with no anchor, top right of the page.
    const under = beside && beside.height <= 80;
    const left = !beside ? window.innerWidth - width - 32
      : under ? beside.right - width
        : beside.right + 12 + width <= window.innerWidth ? beside.right + 12 : beside.left - width - 12;
    placeFloatingWindow(element, left, !beside ? 96 : under ? beside.bottom + 8 : beside.top);
    bindFloatingWindowDrag(element);
  }
  element.addEventListener('click', (event) => {
    if (event.target.closest('[data-close-floating-window]')) closeFloatingWindow();
    else handleChoiceSelectClick(event);
  });
  element.addEventListener('keydown', handleChoiceSelectKeyDown);
  (element.querySelector('[autofocus]') || element).focus({ preventScroll: true });
  return { element, body: element.querySelector('.floating-window__body'), close: closeFloatingWindow };
}

function bindFloatingWindowDrag(element) {
  const bar = element.querySelector('.floating-window__bar');
  bar.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || event.target.closest('button, a, input')) return;
    const box = element.getBoundingClientRect();
    const offsetX = event.clientX - box.left;
    const offsetY = event.clientY - box.top;
    const move = (moved) => placeFloatingWindow(element, moved.clientX - offsetX, moved.clientY - offsetY);
    const stop = () => {
      bar.removeEventListener('pointermove', move);
      bar.removeEventListener('pointerup', stop);
      bar.removeEventListener('pointercancel', stop);
    };
    bar.setPointerCapture(event.pointerId);
    bar.addEventListener('pointermove', move);
    bar.addEventListener('pointerup', stop);
    bar.addEventListener('pointercancel', stop);
    event.preventDefault();
  });
}

/* ChoiceSelect: the shared dropdown control with a list of choices. Choosing one fires a bubbling
   `choice-select-change` event on the field, with detail { name, value }. */
function buildChoiceSelectHtml({ name, label, options = [], value = '', className = '' } = {}) {
  const chosen = options.find((option) => String(option.value) === String(value)) || options[0] || { value: '', label: '' };
  const choices = options.map((option) => `<button type="button" class="choice-select__option" role="option" data-choice-value="${escapeHtml(option.value)}"`
    + ` aria-selected="${String(option.value) === String(chosen.value)}">${escapeHtml(option.label)}</button>`).join('');
  return `<div class="ui-dropdown-control ui-dropdown-control--small choice-select${className ? ` ${escapeHtml(className)}` : ''}">`
    + `<input type="text" readonly role="combobox" aria-haspopup="listbox" aria-expanded="false" autocomplete="off" aria-label="${escapeHtml(label)}"`
    + ` data-choice-select="${escapeHtml(name)}" data-choice-value="${escapeHtml(chosen.value)}" value="${escapeHtml(chosen.label)}">`
    + `<div class="choice-select__menu" role="listbox" aria-label="${escapeHtml(label)}" hidden>${choices}</div></div>`;
}

function closeChoiceSelectMenu(returnFocus = false) {
  const menu = document.querySelector('.choice-select__menu:not([hidden])');
  if (!menu) return false;
  menu.hidden = true;
  const field = menu.parentElement.querySelector('[data-choice-select]');
  field.setAttribute('aria-expanded', 'false');
  if (returnFocus) field.focus({ preventScroll: true });
  return true;
}

function openChoiceSelectMenu(field) {
  closeChoiceSelectMenu();
  const menu = field.parentElement.querySelector('.choice-select__menu');
  const box = field.getBoundingClientRect();
  menu.hidden = false;
  field.setAttribute('aria-expanded', 'true');
  // Fixed to the viewport, so a scrolling or clipped parent cannot cut it; above the field when there is no room below.
  const height = Math.min(menu.scrollHeight, 260);
  const below = box.bottom + 4 + height <= window.innerHeight - FLOATING_WINDOW_EDGE;
  menu.style.left = `${Math.round(box.left)}px`;
  menu.style.width = `${Math.round(box.width)}px`;
  menu.style.top = `${Math.round(below ? box.bottom + 4 : Math.max(FLOATING_WINDOW_EDGE, box.top - 4 - height))}px`;
  (menu.querySelector('[aria-selected="true"]') || menu.querySelector('[role="option"]'))?.focus({ preventScroll: true });
}

function chooseChoiceSelectOption(option) {
  const menu = option.closest('.choice-select__menu');
  const field = menu.parentElement.querySelector('[data-choice-select]');
  menu.querySelectorAll('[role="option"]').forEach((other) => other.setAttribute('aria-selected', String(other === option)));
  const value = option.getAttribute('data-choice-value') || '';
  const changed = field.getAttribute('data-choice-value') !== value;
  field.setAttribute('data-choice-value', value);
  field.value = option.textContent;
  closeChoiceSelectMenu(true);
  if (changed) field.dispatchEvent(new CustomEvent('choice-select-change', { bubbles: true, detail: { name: field.getAttribute('data-choice-select'), value } }));
}

// Returns true when the click belonged to a ChoiceSelect.
function handleChoiceSelectClick(event) {
  const option = event.target.closest?.('.choice-select__option');
  if (option) { chooseChoiceSelectOption(option); return true; }
  const field = event.target.closest?.('[data-choice-select]');
  if (field) {
    if (field.getAttribute('aria-expanded') === 'true') closeChoiceSelectMenu();
    else openChoiceSelectMenu(field);
    return true;
  }
  closeChoiceSelectMenu();
  return false;
}

// Returns true when the key belonged to a ChoiceSelect.
function handleChoiceSelectKeyDown(event) {
  const field = event.target.closest?.('[data-choice-select]');
  if (field && ['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(event.key)) {
    event.preventDefault();
    openChoiceSelectMenu(field);
    return true;
  }
  const option = event.target.closest?.('.choice-select__option');
  if (!option) return false;
  if (event.key === 'Tab') {
    closeChoiceSelectMenu(true);
    return true;
  }
  const options = [...option.parentElement.querySelectorAll('[role="option"]')];
  const next = { ArrowDown: options[options.indexOf(option) + 1], ArrowUp: options[options.indexOf(option) - 1], Home: options[0], End: options.at(-1) }[event.key];
  if (!next && !['ArrowDown', 'ArrowUp'].includes(event.key)) return false;
  event.preventDefault();
  next?.focus({ preventScroll: true });
  return true;
}
