/* FloatingWindow: one small titled window over the page, and the ChoiceSelect used inside it.
   Desktop: dragged by its title bar, kept on screen and above the player. Phone width: a bottom sheet.
   One window is open at a time; Escape or its close button closes it and focus returns to what opened it. */
const floatingWindowState = { current: null };
const FLOATING_WINDOW_EDGE = 8;
// The app's big windows: one that opens over a floating window closes it (owner, 2027-01-01).
const FLOATING_WINDOW_COVERS = '#track-modal, #utility-modal, #tag-editor-modal, #cover-lookup-modal, #non-album-modal, #image-lightbox';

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
  current.covers?.disconnect();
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
  // trailingHtml sits right after the title text; the close button ends the bar.
  element.innerHTML = `<header class="floating-window__bar"><span class="floating-window__title" data-hover-label>${escapeHtml(title || '')}</span>`
    + `<span class="floating-window__after-title">${trailingHtml}</span><span class="floating-window__end">${ButtonComponent.renderActionButton({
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
  // Only those closed now: the one the floating window was opened from stays open under it.
  const closed = [...document.querySelectorAll(FLOATING_WINDOW_COVERS)].filter(cover => cover.hidden);
  if (closed.length && typeof MutationObserver === 'function') {
    current.covers = new MutationObserver((changes) => {
      if (changes.some(({ target }) => !target.hidden)) closeFloatingWindow({ restoreFocus: false });
    });
    closed.forEach(cover => current.covers.observe(cover, { attributes: true, attributeFilter: ['hidden'] }));
  }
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
  return {
    element, body: element.querySelector('.floating-window__body'), close: closeFloatingWindow,
    setTitleTrailing: (html) => { element.querySelector('.floating-window__after-title').innerHTML = html; },
  };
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

/* ChoiceSelect: the shared dropdown control with the shared anchored menu as its list of choices. Choosing one
   fires a bubbling `choice-select-change` event on the field, with detail { name, value }. */
const choiceSelectState = { open: null };

function buildChoiceSelectHtml({ name, label, options = [], value = '', className = '' } = {}) {
  // `label` is the closed field's text; `text` is the list row's, when the field's would repeat on every row.
  const choices = options.map((option) => ({ value: String(option.value), label: String(option.label), text: String(option.text ?? option.label) }));
  const chosen = choices.find((option) => option.value === String(value)) || choices[0] || { value: '', label: '' };
  return `<div class="ui-dropdown-control ui-dropdown-control--small choice-select${className ? ` ${escapeHtml(className)}` : ''}">`
    + `<input type="text" readonly role="combobox" aria-haspopup="listbox" aria-expanded="false" autocomplete="off" aria-label="${escapeHtml(label)}"`
    + ` data-choice-select="${escapeHtml(name)}" data-choice-value="${escapeHtml(chosen.value)}" data-choice-options="${escapeHtml(JSON.stringify(choices))}"`
    + ` value="${escapeHtml(chosen.label)}"></div>`;
}

function closeChoiceSelectMenu(returnFocus = false) {
  const open = choiceSelectState.open;
  if (!open) return false;
  choiceSelectState.open = null;
  clearTriggerAnchor(open.menu);
  open.menu.remove();
  open.field.setAttribute('aria-expanded', 'false');
  document.removeEventListener('pointerdown', open.onOutside, true);
  window.removeEventListener('resize', open.position);
  if (returnFocus) open.field.focus({ preventScroll: true });
  return true;
}

function chooseChoiceSelectOption(field, value, label) {
  const changed = field.getAttribute('data-choice-value') !== value;
  field.setAttribute('data-choice-value', value);
  field.value = label;
  closeChoiceSelectMenu(true);
  if (changed) field.dispatchEvent(new CustomEvent('choice-select-change', { bubbles: true, detail: { name: field.getAttribute('data-choice-select'), value } }));
}

function openChoiceSelectMenu(field) {
  closeChoiceSelectMenu();
  const choices = JSON.parse(field.getAttribute('data-choice-options') || '[]');
  const selected = field.getAttribute('data-choice-value') || '';
  const menu = document.createElement('div');
  menu.className = 'gallery-anchored-menu choice-select-menu';
  menu.setAttribute('role', 'listbox');
  menu.setAttribute('aria-label', field.getAttribute('aria-label') || '');
  // The list scrolls inside the menu, so the menu's anchored side line is not clipped by its own scrollbox.
  menu.innerHTML = `<div class="trigger-anchor-scroll">${choices.map((choice, index) => ButtonComponent.renderButton({
    label: choice.text ?? choice.label, className: 'gallery-menu-action',
    attributes: { role: 'option', 'aria-selected': String(choice.value === selected), 'data-choice-index': String(index) },
  })).join('')}</div>`;
  document.body.append(menu);
  // The chosen row carries the app's check mark; every row keeps the slot so the texts line up.
  // What the rows need with their check slot (14px and its 6px gap): the list is as wide as its field unless a choice would be cut.
  const natural = measureUtilityChoiceListWidth(menu, '[data-choice-index]') + 20;
  const check = '<svg viewBox="0 0 16 16"><path d="M3.5 8.5 6.5 11.5 12.5 4.5"/></svg>';
  menu.querySelectorAll('[data-choice-index]').forEach((row) => row.insertAdjacentHTML('afterbegin',
    `<span class="utility-problem-filter-check" aria-hidden="true">${row.getAttribute('aria-selected') === 'true' ? check : ''}</span>`));
  const position = () => {
    if (!field.isConnected) { closeChoiceSelectMenu(); return; }
    const box = field.getBoundingClientRect();
    // As wide as its field; wider only when a choice would be cut.
    const width = Math.min(Math.max(box.width, natural), window.innerWidth - 16);
    menu.style.width = `${width}px`;
    menu.style.left = `${Math.max(8, Math.min(box.left, window.innerWidth - width - 8))}px`;
    const vertical = resolveUtilityChoiceDropdownVerticalPlacement(box, menu.scrollHeight, floatingWindowFloor());
    menu.style.top = `${vertical.top}px`;
    menu.style.maxHeight = `${Math.min(vertical.maxHeight, 320)}px`;
    syncTriggerAnchor(menu, field);
  };
  const onOutside = (event) => { if (!menu.contains(event.target) && event.target !== field) closeChoiceSelectMenu(); };
  choiceSelectState.open = { field, menu, position, onOutside };
  field.setAttribute('aria-expanded', 'true');
  position();
  document.addEventListener('pointerdown', onOutside, true);
  window.addEventListener('resize', position);
  menu.addEventListener('click', (event) => {
    const choice = choices[Number(event.target.closest('[data-choice-index]')?.getAttribute('data-choice-index'))];
    if (choice) chooseChoiceSelectOption(field, choice.value, choice.label);
  });
  menu.addEventListener('keydown', (event) => {
    const buttons = [...menu.querySelectorAll('button')];
    const index = buttons.indexOf(document.activeElement);
    if (event.key === 'Escape' || event.key === 'Tab') {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); }
      closeChoiceSelectMenu(true);
    } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      buttons[event.key === 'Home' ? 0 : event.key === 'End' ? buttons.length - 1
        : Math.max(0, Math.min(buttons.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1)))]?.focus({ preventScroll: true });
    }
  });
  (menu.querySelector('[aria-selected="true"]') || menu.querySelector('button'))?.focus({ preventScroll: true });
}

// Returns true when the click belonged to a ChoiceSelect field.
function handleChoiceSelectClick(event) {
  const field = event.target.closest?.('[data-choice-select]');
  if (!field) return false;
  if (field.getAttribute('aria-expanded') === 'true') closeChoiceSelectMenu();
  else openChoiceSelectMenu(field);
  return true;
}

// Returns true when the key opened a ChoiceSelect.
function handleChoiceSelectKeyDown(event) {
  const field = event.target.closest?.('[data-choice-select]');
  if (!field || !['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(event.key)) return false;
  event.preventDefault();
  openChoiceSelectMenu(field);
  return true;
}
