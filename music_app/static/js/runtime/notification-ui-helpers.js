function isNotificationErrorVariant(variant) {
  return variant === 'error';
}

function shouldAutoHideNotification(duration) {
  return typeof duration === 'number' && Number.isFinite(duration) && duration > 0;
}

const activeErrorToasts = new Map();
const floatingNotifications = new Map();
let floatingNotificationCleanup = null;
let floatingNotificationFrame = null;
const NOTIFICATION_COLLISION_SURFACE_SELECTOR = '.app-bar, .global-player, [role="dialog"], [aria-modal="true"]';
const NOTIFICATION_MODAL_CONTROL_SELECTOR = 'button, a[href], input:not([type="hidden"]), select, textarea, summary, [contenteditable="true"], [tabindex]:not([tabindex="-1"]), [data-loop-range-surface], [role="button"], [role="link"], [role="tab"], [role="menuitem"], [role="checkbox"], [role="radio"], [role="switch"], [role="slider"]';

function isNotificationModalSurface(node) {
  const ariaModal = node?.getAttribute?.('aria-modal');
  return node?.getAttribute?.('role') === 'dialog'
    || (ariaModal != null && ariaModal !== 'false');
}

function notificationSurfaceIsHidden(node) {
  return Boolean(node?.hidden || node?.closest?.('[hidden], [inert], [aria-hidden="true"]'));
}

// Every open modal's controls a notification must not cover (stacked modals included). Each control
// a modal renders joins its set at once; an IntersectionObserver then keeps only those on screen as
// the modal scrolls, so a placement frame reads them instead of every control of a long modal list.
const modalControlWatches = new Map();

function releaseModalControls(keep = null) {
  for (const [modal, watch] of modalControlWatches) {
    if (keep?.has(modal)) continue;
    watch.disconnect();
    modalControlWatches.delete(modal);
  }
}

function watchModalControls(modal) {
  const existing = modalControlWatches.get(modal);
  if (existing) return existing.controls;
  const controls = new Set();
  const onScreen = new IntersectionObserver((entries) => {
    entries.forEach(({ target, isIntersecting }) => {
      if (isIntersecting && target.isConnected) controls.add(target);
      else controls.delete(target);
    });
    scheduleFloatingNotificationPlacement();
  });
  const isControl = node => Boolean(node.matches?.(NOTIFICATION_MODAL_CONTROL_SELECTOR));
  const controlsIn = node => [...(isControl(node) ? [node] : []), ...(node.querySelectorAll?.(NOTIFICATION_MODAL_CONTROL_SELECTOR) || [])];
  // Observing again brings a fresh report, so a control watched twice still leaves once off screen.
  const watch = (control) => { controls.add(control); onScreen.unobserve(control); onScreen.observe(control); };
  const unwatch = (control) => { controls.delete(control); onScreen.unobserve(control); };
  // Rendered, removed, and newly focusable controls change the set by their own nodes only.
  const rendering = new MutationObserver(records => records.forEach((record) => {
    record.addedNodes?.forEach(node => controlsIn(node).forEach(watch));
    record.removedNodes?.forEach(node => controlsIn(node).forEach(unwatch));
    if (record.type === 'attributes') (isControl(record.target) ? watch : unwatch)(record.target);
  }));
  Array.from(modal.querySelectorAll?.(NOTIFICATION_MODAL_CONTROL_SELECTOR) || []).forEach(watch);
  rendering.observe(modal, {
    childList: true, subtree: true,
    attributes: true, attributeFilter: ['tabindex', 'role', 'href', 'type', 'contenteditable', 'data-loop-range-surface'],
  });
  modalControlWatches.set(modal, { controls, disconnect() { onScreen.disconnect(); rendering.disconnect(); } });
  return controls;
}

function getNotificationCollisionNodes() {
  const surfaces = Array.from(document.querySelectorAll?.(NOTIFICATION_COLLISION_SURFACE_SELECTOR) || []);
  const fixed = surfaces.filter(node => !isNotificationModalSurface(node) && !notificationSurfaceIsHidden(node));
  const modals = surfaces.filter(node => isNotificationModalSurface(node) && !notificationSurfaceIsHidden(node));
  releaseModalControls(new Set(modals));
  for (const modal of modals) {
    fixed.push(...Array.from(watchModalControls(modal))
      .filter(node => !notificationSurfaceIsHidden(node) && !node.matches?.(':disabled')));
  }
  return fixed;
}

function getNotificationObservationTargets() {
  const targets = new Set();
  for (const surface of Array.from(document.querySelectorAll?.(NOTIFICATION_COLLISION_SURFACE_SELECTOR) || [])) {
    targets.add(surface);
    if (isNotificationModalSurface(surface) && surface.parentElement
        && surface.parentElement !== document.body && surface.parentElement !== document.documentElement) {
      targets.add(surface.parentElement);
    }
  }
  return targets;
}

function findClearNotificationPosition(size, preferred, viewport, obstacles, gap = 8) {
  const left = viewport.left + gap, top = viewport.top + gap;
  const right = viewport.right - gap, bottom = viewport.bottom - gap;
  const minimumWidth = size.minWidth ?? size.width;
  if (minimumWidth > right - left || size.height > bottom - top) return null;
  const clamp = (value, min, max) => Math.max(min, Math.min(value, max));
  const ys = new Set([clamp(preferred.top, top, bottom - size.height), top, bottom - size.height]);
  obstacles.forEach(rect => {
    ys.add(clamp(rect.top - gap - size.height, top, bottom - size.height));
    ys.add(clamp(rect.bottom + gap, top, bottom - size.height));
  });
  let best = null, bestWidth = 0, distance = Infinity;
  for (const y of ys) {
    const intervals = obstacles.filter(rect => y < rect.bottom + gap && y + size.height > rect.top - gap)
      .map(rect => [Math.max(left, rect.left - gap), Math.min(right, rect.right + gap)])
      .filter(([start, end]) => end > start).sort((a, b) => a[0] - b[0]);
    let start = left;
    const consider = end => {
      const width = Math.min(size.width, end - start);
      if (width < minimumWidth) return;
      const x = clamp(preferred.left, start, end - width);
      const nextDistance = (x - preferred.left) ** 2 + (y - preferred.top) ** 2;
      if (width > bestWidth || (width === bestWidth && nextDistance < distance)) {
        bestWidth = width;
        distance = nextDistance;
        best = { left: x, top: y };
        if (size.minWidth !== undefined) best.width = width;
      }
    };
    for (const [blockedStart, blockedEnd] of intervals) {
      consider(blockedStart);
      start = Math.max(start, blockedEnd);
    }
    consider(right);
  }
  return best;
}

function scheduleFloatingNotificationPlacement() {
  if (!floatingNotifications.size || floatingNotificationFrame !== null) return;
  floatingNotificationFrame = requestAnimationFrame(() => {
    floatingNotificationFrame = null;
    placeFloatingNotifications();
  });
}

function placeFloatingNotifications() {
  const visual = window.visualViewport;
  const viewport = { left: visual?.offsetLeft || 0, top: visual?.offsetTop || 0 };
  viewport.right = viewport.left + (visual?.width || window.innerWidth);
  viewport.bottom = viewport.top + (visual?.height || window.innerHeight);
  const obstacles = getNotificationCollisionNodes().flatMap(node => {
    const rect = node.getBoundingClientRect?.();
    if (!rect || !rect.width || !rect.height) return [];
    const left = Math.max(viewport.left, rect.left), right = Math.min(viewport.right, rect.right);
    const top = Math.max(viewport.top, rect.top), bottom = Math.min(viewport.bottom, rect.bottom);
    return right > left && bottom > top ? [{ left, right, top, bottom }] : [];
  });
  const waitingBySlot = new Map();
  for (const [node, entry] of floatingNotifications) {
    if (!node.isConnected || node.hidden) { unregisterFloatingNotification(node); continue; }
    const availableWidth = `${Math.max(0, viewport.right - viewport.left - 16)}px`;
    if (node.style.getPropertyValue('--notification-available-width') !== availableWidth) {
      node.style.setProperty('--notification-available-width', availableWidth);
    }
    let size = { width: node.offsetWidth, height: node.offsetHeight };
    const centered = entry.lane === 'top-center';
    const bottom = entry.lane === 'bottom-right';
    const playerHeight = entry.abovePlayer ? parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--player-height')) || 0 : 0;
    const preferred = {
      left: centered ? viewport.left + (viewport.right - viewport.left - size.width) / 2 : viewport.right - size.width - 16,
      top: bottom ? viewport.bottom - size.height - playerHeight - 12 : viewport.top + 14,
    };
    let position = findClearNotificationPosition(size, preferred, viewport, obstacles);
    if (!position) {
      const alert = node.querySelector?.('.on-page-alert');
      const actions = Array.from(node.querySelectorAll?.('.on-page-alert__actions .ui-button') || []);
      if (alert && actions.length) {
        const style = getComputedStyle(alert);
        const minimumWidth = Math.max(...actions.map(action => action.offsetWidth))
          + ['paddingLeft', 'paddingRight', 'borderLeftWidth', 'borderRightWidth']
            .reduce((total, property) => total + (parseFloat(style[property]) || 0), 0);
        const reflow = findClearNotificationPosition({ ...size, minWidth: minimumWidth }, preferred, viewport, obstacles);
        if (reflow && reflow.width < size.width) {
          // One bounded reflow uses the existing responsive alert; check its actual wrapped height.
          node.style.setProperty('--notification-available-width', `${reflow.width}px`);
          size = { width: node.offsetWidth, height: node.offsetHeight };
          position = findClearNotificationPosition(size, preferred, viewport, obstacles);
        }
      }
    }
    if (!position) {
      node.setAttribute('data-notification-deferred', '');
      // A discardable notification that has never been shown waits alone in
      // its lane and severity: only a newer one of the same severity replaces
      // it, so blocked lanes cannot pile up and errors outlive lesser toasts.
      if (entry.discard && !entry.presented) {
        const slot = `${entry.lane}:${entry.severity}`;
        waitingBySlot.get(slot)?.discard();
        waitingBySlot.set(slot, entry);
      }
      continue;
    }
    for (const [key, value] of Object.entries(position)) {
      const property = `--notification-${key}`, pixels = `${value}px`;
      if (node.style.getPropertyValue(property) !== pixels) node.style.setProperty(property, pixels);
    }
    node.removeAttribute('data-notification-deferred');
    obstacles.push({ ...position, right: position.left + size.width, bottom: position.top + size.height });
    if (!entry.presented) { entry.presented = true; entry.onPlaced?.(); }
  }
}

function registerFloatingNotification(node, options = {}) {
  if (options.fixedViewport) { options.onPlaced?.(); return; }
  // Keep notification delivery available when the host has no geometry APIs.
  if (!node?.getBoundingClientRect || !document.querySelectorAll) { options.onPlaced?.(); return; }
  const lane = options.lane || 'top-right';
  floatingNotifications.set(node, { ...options, lane });
  node.classList.add('floating-notification-positioned');
  node.setAttribute('data-notification-lane', lane);
  node.setAttribute('data-notification-deferred', '');
  if (!floatingNotificationCleanup) {
    const mutation = new MutationObserver(scheduleFloatingNotificationPlacement);
    const resize = new ResizeObserver(scheduleFloatingNotificationPlacement);
    for (const target of getNotificationObservationTargets()) {
      mutation.observe(target, { attributes: true, attributeFilter: ['class', 'style', 'hidden', 'aria-hidden', 'aria-modal'] });
      resize.observe(target);
    }
    floatingNotifications.forEach((_entry, root) => resize.observe(root));
    const targets = [[window, 'resize'], [document, 'scroll'], [document, 'load'], [document.fonts, 'loadingdone'], [window.visualViewport, 'resize'], [window.visualViewport, 'scroll'], [document, 'transitionend'], [document, 'animationend']].filter(([target]) => target);
    targets.forEach(([target, event]) => target.addEventListener(event, scheduleFloatingNotificationPlacement, true));
    floatingNotificationCleanup = { resize, dispose() {
      mutation.disconnect(); resize.disconnect();
      targets.forEach(([target, event]) => target.removeEventListener(event, scheduleFloatingNotificationPlacement, true));
      if (floatingNotificationFrame !== null) cancelAnimationFrame(floatingNotificationFrame);
      floatingNotificationFrame = null;
      releaseModalControls();
    } };
  } else floatingNotificationCleanup.resize.observe(node);
  scheduleFloatingNotificationPlacement();
}

function unregisterFloatingNotification(node) {
  if (!floatingNotifications.has(node)) return;
  floatingNotificationCleanup?.resize.unobserve(node);
  floatingNotifications.delete(node);
  node?.classList?.remove('floating-notification-positioned');
  node?.removeAttribute?.('data-notification-lane');
  node?.removeAttribute?.('data-notification-deferred');
  if (!floatingNotifications.size) { floatingNotificationCleanup?.dispose(); floatingNotificationCleanup = null; }
  else scheduleFloatingNotificationPlacement();
}

let libraryWatcherWarning = null;
let libraryWatcherHealth = null;
let libraryWatcherDismissalInFlight = null;

function cacheLibraryWatcherHealth(data) {
  if (!Object.prototype.hasOwnProperty.call(data, 'watcher_health')) return;
  const health = data.watcher_health || {};
  if (health.state === 'healthy') state.ui.dismissedLibraryWarningToken = '';
  // Only /status carries the event token and per-account acknowledgement.
  if (health.warning_token || health.state === 'healthy') libraryWatcherHealth = health;
}

async function dismissLibraryWatcherWarning(button) {
  const token = button?.getAttribute?.('data-warning-token')
    || libraryWatcherWarning?.dataset?.warningToken || '';
  if (!token) return false;
  while (libraryWatcherDismissalInFlight) {
    if (libraryWatcherDismissalInFlight.token === token) return libraryWatcherDismissalInFlight.promise;
    await libraryWatcherDismissalInFlight.promise;
  }
  if (libraryWatcherHealth?.warning_token !== token
    || libraryWatcherWarning?.dataset?.warningToken !== token) return false;
  const operation = { token, promise: null };
  libraryWatcherDismissalInFlight = operation;
  if (button) button.disabled = true;
  operation.promise = (async () => {
    try {
      const response = await fetch('/account/library-warning/dismiss', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token }),
      });
      if (!response.ok) {
        if (response.status === 409) return false;
        throw new Error('Unable to dismiss the warning. Please try again.');
      }
      state.ui.dismissedLibraryWarningToken = token;
      if (libraryWatcherHealth?.warning_token === token) {
        libraryWatcherHealth = { ...libraryWatcherHealth, dismissed: true };
      }
      syncLibraryWatcherWarning({});
      return true;
    } catch (error) {
      showRepairAlert(error.message || 'Unable to dismiss the warning. Please try again.', 'error', null);
      return false;
    } finally {
      if (button) button.disabled = false;
      if (libraryWatcherDismissalInFlight === operation) libraryWatcherDismissalInFlight = null;
    }
  })();
  return operation.promise;
}

function syncScanLibraryWatcherHealth(data = {}, scanPageVisible = Boolean(typeof state !== 'undefined' && state.ui?.scanPageReturnContext)) {
  cacheLibraryWatcherHealth(data);
  if (typeof renderLibraryWarning === 'function') {
    renderLibraryWarning({ watcher_health: libraryWatcherHealth || {} }, { scanPageVisible });
  }
}

function syncLibraryWatcherWarning(data = {}) {
  cacheLibraryWatcherHealth(data);
  syncScanLibraryWatcherHealth();
  const health = libraryWatcherHealth || {};
  const model = libraryWarningPresentation(health, state.ui.dismissedLibraryWarningToken);
  if (!model.warning || model.dismissed || !model.token) {
    unregisterFloatingNotification(libraryWatcherWarning);
    libraryWatcherWarning?.remove();
    libraryWatcherWarning = null;
    return;
  }
  if (libraryWatcherWarning?.parentElement && libraryWatcherWarning.dataset.warningToken === model.token) return;
  unregisterFloatingNotification(libraryWatcherWarning);
  libraryWatcherWarning?.remove();
  libraryWatcherWarning = null;
  const layer = document.getElementById('toast-layer');
  if (!layer) return;
  libraryWatcherWarning = document.createElement('div');
  libraryWatcherWarning.className = 'system-warning-notification';
  libraryWatcherWarning.dataset.warningToken = model.token;
  libraryWatcherWarning.innerHTML = buildOnPageAlertHtml({
    severity: 'warning',
    title: 'Library watcher needs attention',
    message: 'Some library changes may have been missed. Check Library Status for recovery options.',
    actionsHtml: window.ButtonComponent.renderButton({ label: 'Dismiss', className: 'on-page-alert__dismiss', attributes: { 'data-watcher-dismiss': '1', 'data-warning-token': model.token } })
      + window.ButtonComponent.renderButton({ label: 'Go to Library page', variant: 'primary', attributes: { 'data-watcher-library': '1', 'data-warning-token': model.token } }),
  });
  libraryWatcherWarning.addEventListener('click', async event => {
    const dismiss = event.target.closest('[data-watcher-dismiss]');
    const openLibrary = event.target.closest('[data-watcher-library]');
    const button = dismiss || openLibrary;
    if (!button || button.disabled) return;
    if (await dismissLibraryWatcherWarning(button) && openLibrary) {
      closeUtilityModal();
      openScanPage();
      syncScanLibraryWatcherHealth();
    }
  });
  layer.appendChild(libraryWatcherWarning);
  registerFloatingNotification(libraryWatcherWarning, { lane: 'bottom-right' });
}

// What an admin of the server is told about its AI keys, in the notification panel while it holds and once as a pop-up.
let aiNotices = [];
// Each notice shown as a pop-up on this page, and how to take it away while it stands.
const shownAiNotices = new Map();

function buildAiNoticeHtml(notice, actionsHtml = '') {
  return buildOnPageAlertHtml({
    severity: 'info', role: 'status', title: notice.title, message: showLocalTimes(notice.message), actionsHtml,
  });
}

function getAiNoticeCardsHtml() {
  return aiNotices.map(notice => buildAiNoticeHtml(notice)).join('');
}

function getAiNoticeCount() {
  return aiNotices.length;
}

// The same trouble raised again is a new one: its time differs.
function aiNoticeEvent(notice) {
  return `${notice.key} ${notice.raised_at}`;
}

function syncAiNotices(data = {}) {
  if (!Array.isArray(data.ai_notices)) return;
  const changed = JSON.stringify(aiNotices) !== JSON.stringify(data.ai_notices);
  aiNotices = data.ai_notices;
  if (changed && typeof renderCoverLookupDrawer === 'function') renderCoverLookupDrawer();
  const open = new Set(aiNotices.map(aiNoticeEvent));
  shownAiNotices.forEach((discard, event) => { if (!open.has(event)) discard(); });
  aiNotices.filter(notice => !notice.seen).forEach(showAiNotice);
}

function showAiNotice(notice) {
  const event = aiNoticeEvent(notice);
  const layer = document.getElementById('toast-layer');
  if (!layer || shownAiNotices.has(event)) return;
  const popUp = document.createElement('div');
  popUp.className = 'system-warning-notification';
  popUp.innerHTML = buildAiNoticeHtml(notice, window.ButtonComponent.renderButton({
    label: 'Dismiss', className: 'on-page-alert__dismiss', attributes: { 'data-ai-notice-dismiss': '1' },
  }));
  const discard = () => {
    unregisterFloatingNotification(popUp);
    popUp.remove();
  };
  shownAiNotices.set(event, discard);
  popUp.addEventListener('click', clicked => { if (clicked.target.closest('[data-ai-notice-dismiss]')) discard(); });
  layer.appendChild(popUp);
  registerFloatingNotification(popUp, {
    lane: 'bottom-right', onPlaced() { void markAiNoticeSeen(notice.key); },
  });
}

async function markAiNoticeSeen(key) {
  try {
    await fetch('/admin/server/ai-notices/seen', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ key }),
    });
  } catch {
    // Shown once more on a later page then.
  }
}

function floatingNotificationSeverity(variant) {
  return variant === 'success' ? 'info' : normalizeAlertSeverity(variant);
}

function buildFloatingNotificationAlertHtml(
  message,
  variant,
  actionsHtml = '',
  messageId = '',
  compact = false,
  title = '',
) {
  const severity = floatingNotificationSeverity(variant);
  return buildOnPageAlertHtml({
    severity,
    title: compact
      ? ''
      : String(title || '').trim()
        || (severity === 'error' ? 'Error' : severity === 'warning' ? 'Warning' : 'Update'),
    message, actionsHtml, messageId, role: severity === 'info' ? 'status' : 'alert',
    className: compact ? 'on-page-alert--compact' : '',
  });
}

function showToast(message, variant = 'success', duration = 3600, options = {}) {
  const layer = document.getElementById('toast-layer');
  if (!layer) return;
  const errorKey = isNotificationErrorVariant(variant)
    ? String(options.errorKey || message || '')
    : '';
  if (errorKey && activeErrorToasts.get(errorKey)?.parentElement) {
    return;
  }
  const toast = document.createElement('div');
  toast.className = [
    'toast',
    isNotificationErrorVariant(variant) ? 'is-error' : '',
    options.placement === 'top-center' ? 'is-top-center' : '',
    options.fixedViewport ? 'is-viewport-fixed' : '',
  ].filter(Boolean).join(' ');
  toast.innerHTML = buildFloatingNotificationAlertHtml(message, variant, '', '', true);
  layer.appendChild(toast);
  if (errorKey) activeErrorToasts.set(errorKey, toast);
  const discard = () => {
    unregisterFloatingNotification(toast);
    toast.remove();
    if (errorKey && activeErrorToasts.get(errorKey) === toast) activeErrorToasts.delete(errorKey);
  };
  registerFloatingNotification(toast, { lane: options.placement === 'top-center' ? 'top-center' : 'top-right', fixedViewport: options.fixedViewport, discard, severity: floatingNotificationSeverity(variant), onPlaced() {
    scheduleBrowserAnimationFrame(() => toast.classList.add('is-visible'));
    scheduleBrowserTimeout(() => {
      toast.classList.remove('is-visible');
      scheduleBrowserTimeout(discard, 260);
    }, duration);
  } });
}

function showRepairAlert(message, variant = 'success', duration = 2000, options = {}) {
  const alert = document.getElementById('repair-alert');
  if (!alert) return;
  const capabilities = typeof window !== 'undefined' ? window.AlbumHavenCapabilities : null;
  const showLogHistoryLink = options.logHistoryLink === true
    && (!capabilities || capabilities.allows('library.logs.read'));
  const actions = [];
  if (showLogHistoryLink) {
    actions.push(ButtonComponent.renderButton({
      label: 'View details', attributes: { id: 'repair-alert-log-history', 'data-open-log-history-alert': '1', hidden: true },
    }));
  }
  if (options.dismissible !== false) {
    actions.push(ButtonComponent.renderButton({
      label: 'Dismiss', className: 'on-page-alert__dismiss',
      attributes: { 'data-dismiss-repair-alert': '1', 'aria-label': 'Dismiss repair alert' },
    }));
  }
  alert.innerHTML = buildFloatingNotificationAlertHtml(
    options.html ? '' : message,
    variant,
    actions.join(''),
    'repair-alert-message',
    false,
    options.title,
  );
  const messageEl = document.getElementById('repair-alert-message');
  const logHistoryLink = document.getElementById('repair-alert-log-history');
  if (!messageEl) return;
  if (state.repairAlertTimer) {
    clearBrowserTimeout(state.repairAlertTimer);
    state.repairAlertTimer = null;
  }
  if (state.repairAlertHideTimer) {
    clearBrowserTimeout(state.repairAlertHideTimer);
    state.repairAlertHideTimer = null;
  }
  if (options.html) {
    messageEl.innerHTML = String(message || '');
  } else {
    messageEl.textContent = message;
  }
  if (logHistoryLink) {
    logHistoryLink.hidden = !showLogHistoryLink;
    logHistoryLink.dataset.logHistoryEntryId = showLogHistoryLink
      ? String(options.logHistoryEntryId || '')
      : '';
  }
  alert.classList.toggle('has-log-history-link', showLogHistoryLink);
  alert.classList.toggle('is-error', isNotificationErrorVariant(variant));
  alert.hidden = false;
  state.repairAlertPresentationVersion = Number(state.repairAlertPresentationVersion || 0) + 1;
  const presentationVersion = state.repairAlertPresentationVersion;
  registerFloatingNotification(alert, { lane: showLogHistoryLink ? 'top-center' : 'bottom-right', abovePlayer: !showLogHistoryLink, onPlaced() {
    scheduleBrowserAnimationFrame(() => {
      if (state.repairAlertPresentationVersion !== presentationVersion) return;
      alert.classList.add('is-visible');
      if (shouldAutoHideNotification(duration)) state.repairAlertTimer = scheduleBrowserTimeout(hideRepairAlert, duration);
    });
  } });
}

function hideRepairAlert() {
  const alert = document.getElementById('repair-alert');
  if (!alert) return;
  state.repairAlertPresentationVersion = Number(state.repairAlertPresentationVersion || 0) + 1;
  if (state.repairAlertTimer) {
    clearBrowserTimeout(state.repairAlertTimer);
    state.repairAlertTimer = null;
  }
  if (state.repairAlertHideTimer) {
    clearBrowserTimeout(state.repairAlertHideTimer);
    state.repairAlertHideTimer = null;
  }
  alert.classList.remove('is-visible');
  state.repairAlertHideTimer = scheduleBrowserTimeout(() => {
    state.repairAlertHideTimer = null;
    unregisterFloatingNotification(alert);
    alert.hidden = true;
    alert.classList.remove('is-error');
    alert.classList.remove('has-log-history-link');
    const logHistoryLink = document.getElementById('repair-alert-log-history');
    if (logHistoryLink) logHistoryLink.hidden = true;
  }, 260);
}
