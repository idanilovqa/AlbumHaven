/* FloatingWindow: one small titled window over the page, dragged by its title bar, kept on screen and above the player.
   It is for wide pages: at phone width it closes, and its owner shows the content in the page.
   One window is open at a time; Escape or its close button closes it and focus returns to what opened it. */
const floatingWindowState = { current: null };
const FLOATING_WINDOW_EDGE = 8;

function floatingWindowFits() {
  return Number(window.innerWidth) > 900;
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
  current.element.remove();
  window.removeEventListener('resize', current.onResize);
  window.removeEventListener('keydown', current.onKeyDown, true);
  document.removeEventListener('click', current.onOutsideClick);
  if (options.restoreFocus !== false && current.returnFocus?.isConnected) current.returnFocus.focus({ preventScroll: true });
  current.onClose?.();
}

// Opens a window under `anchor`, the button it was asked for with. `owner` is what it belongs to: once that leaves the
// page, the window closes.
function openFloatingWindow({ title, bodyHtml = '', anchor, owner = anchor, onClose = null }) {
  closeFloatingWindow({ restoreFocus: false });
  const element = document.createElement('section');
  element.className = 'floating-window';
  element.setAttribute('role', 'dialog');
  element.setAttribute('aria-label', String(title || ''));
  element.tabIndex = -1;
  element.innerHTML = `<header class="floating-window__bar"><span class="floating-window__title" data-hover-label>${escapeHtml(title || '')}</span>`
    + `<span class="floating-window__end">${ButtonComponent.renderActionButton({
      presentation: 'bare', ariaLabel: 'Close', title: 'Close', icon: 'close', attributes: { 'data-close-floating-window': '1' },
    })}</span></header><div class="floating-window__body">${bodyHtml}</div>`;
  // Inside the modal dialog it belongs to: what lies outside one is not there for a screen reader.
  (owner.closest('[aria-modal="true"]') || document.body).append(element);
  const current = { element, onClose, returnFocus: anchor, onResize: null, onKeyDown: null, onOutsideClick: null };
  // The window is the topmost surface: Escape closes it first, wherever focus is, and never the page beneath it.
  // A confirmation dialog over the window keeps its own Escape.
  current.onKeyDown = (event) => {
    if (event.key !== 'Escape' || event.target.closest?.('.confirm-modal')) return;
    event.preventDefault();
    event.stopPropagation();
    closeFloatingWindow();
  };
  // On the window object, so it runs before every page and dialog key handler.
  window.addEventListener('keydown', current.onKeyDown, true);
  // A click that removed or hid what the window was opened from (its dialog closed, its page left) closes it too.
  current.onOutsideClick = (event) => {
    if (element.contains(event.target)) return;
    requestAnimationFrame(() => {
      if (floatingWindowState.current === current && !(owner.isConnected && owner.getClientRects().length)) closeFloatingWindow({ restoreFocus: false });
    });
  };
  document.addEventListener('click', current.onOutsideClick);
  const onResize = () => {
    if (!floatingWindowFits()) closeFloatingWindow();
    else keepFloatingWindowOnScreen();
  };
  current.onResize = onResize;
  window.addEventListener('resize', onResize);
  floatingWindowState.current = current;
  const beside = anchor.getBoundingClientRect();
  placeFloatingWindow(element, beside.right - element.getBoundingClientRect().width, beside.bottom + 8);
  bindFloatingWindowDrag(element);
  element.addEventListener('click', (event) => {
    if (event.target.closest('[data-close-floating-window]')) closeFloatingWindow();
  });
  element.focus({ preventScroll: true });
}

// Shows other content in the open window where it stands, dragged or not; it only moves to stay on screen.
// Focus returns to `anchor` once it closes. Its owner and its `onClose` stay.
function updateFloatingWindow({ title, bodyHtml = '', anchor = null } = {}) {
  const current = floatingWindowState.current;
  if (!current) return;
  current.element.setAttribute('aria-label', String(title || ''));
  current.element.querySelector('.floating-window__title').textContent = String(title || '');
  current.element.querySelector('.floating-window__body').innerHTML = bodyHtml;
  if (anchor) current.returnFocus = anchor;
  keepFloatingWindowOnScreen();
}

// After its content grew or shrank.
function keepFloatingWindowOnScreen() {
  const element = floatingWindowState.current?.element;
  if (!element) return;
  const box = element.getBoundingClientRect();
  placeFloatingWindow(element, box.left, box.top);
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
