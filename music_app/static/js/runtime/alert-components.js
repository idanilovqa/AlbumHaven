function escapeAlertHtml(value) {
  if (typeof escapeHtml === 'function') return escapeHtml(value);
  return String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;').replaceAll('"', '&quot;').replaceAll("'", '&#39;');
}

// The server writes a moment within a text as "2027-01-01 00:00 UTC"; it is read in the viewer's own time zone.
function showLocalTimes(text) {
  return String(text ?? '').replace(/\b(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) UTC\b/g, (written, day, time) => {
    const moment = new Date(`${day}T${time}:00Z`);
    return Number.isNaN(moment.getTime()) ? written
      : `${moment.toLocaleDateString(undefined, { day: 'numeric', month: 'long' })} at ${
        moment.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}`;
  });
}

function normalizeAlertSeverity(value) {
  const severity = String(value || '').trim().toLowerCase();
  return ['error', 'warning', 'info', 'success'].includes(severity) ? severity : 'info';
}

function buildAlertIconHtml(severity) {
  const normalized = normalizeAlertSeverity(severity);
  if (normalized === 'info') {
    return '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle><path d="M12 10.5v6"></path><path d="M12 7.5h.01"></path></svg>';
  }
  if (normalized === 'success') {
    return '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle><path d="m7 12 3 3 7-7"></path></svg>';
  }
  return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M10.3 3.8 2.4 17.5A2 2 0 0 0 4.1 20h15.8a2 2 0 0 0 1.7-2.5L13.7 3.8a2 2 0 0 0-3.4 0Z"></path><path d="M12 9v4"></path><path d="M12 16.5h.01"></path></svg>';
}

function buildSmallAlertAttributes(attributes = {}) {
  if (!attributes || typeof attributes !== 'object') return '';
  return Object.entries(attributes).map(([name, value]) => {
    // The Gallery card's source badges open their album and stay out of the Tab order.
    const allowed = /^(?:aria-label|aria-expanded|aria-controls|tabindex|data-open-musicbrainz-artist-problem|data-toggle-tag-editor-cue-alert|data-open-tracklist|data-album-key|data-album-version-key|data-album)$/.test(name);
    if (!allowed || value == null || value === false) return '';
    return ` ${name}="${escapeAlertHtml(value)}"`;
  }).join('');
}

function buildSmallAlertHtml(config = {}) {
  const severity = normalizeAlertSeverity(config.severity);
  const message = String(config.message || '').trim();
  const className = String(config.className || '').trim();
  const interactive = config.interactive === true;
  // A tone recolors the edge for a domain meaning while preserving the shared alert behavior.
  const tone = ['hoard', 'new_arrivals'].includes(String(config.tone || '')) ? String(config.tone) : '';
  // presentation: 'badge' is the framed icon marker; 'glyph' is that badge without its frame (D2 rows 38/39).
  const presentationClass = { badge: ' small-alert--badge', glyph: ' small-alert--badge small-alert--glyph' }[config.presentation] || '';
  // hoverOpens: a glyph that, where a pointer hovers, grows its frame and name under it. 'start': its host anchors it
  // at its end, so the name comes before the glyph and the glyph keeps its place; 'end': the name follows the glyph.
  const hoverOpensClass = { end: ' small-alert--hover-opens', start: ' small-alert--hover-opens small-alert--opens-to-start' }[config.hoverOpens] || '';
  const toneClass = `${tone ? ` small-alert--tone-${tone}` : ''}${presentationClass}${hoverOpensClass}`;
  const classes = `small-alert small-alert--${severity}${toneClass}${className ? ` ${escapeAlertHtml(className)}` : ''}`;
  const attributes = buildSmallAlertAttributes(config.attributes);
  const iconHtml = String(config.iconHtml || '') || buildAlertIconHtml(severity);
  // dismiss: { ariaLabel, attributes } — owner (2026-11-17): the alert's own close X, inside it and shown only
  // while it is expanded. A button alert cannot hold another button, so only a plain alert can be dismissed.
  const dismissHtml = config.dismiss && !interactive && typeof ButtonComponent !== 'undefined'
    ? ButtonComponent.renderActionButton({
      icon: 'close', presentation: 'bare', className: 'small-alert__dismiss',
      ariaLabel: String(config.dismiss.ariaLabel || 'Dismiss'), attributes: config.dismiss.attributes || {},
    })
    : '';
  const content = `<span class="small-alert__icon">${iconHtml}</span><span class="small-alert__text">${escapeAlertHtml(message)}</span>${dismissHtml}`;
  if (interactive) {
    return `<button class="${classes}" type="button"${attributes} data-small-alert="${severity}">${content}</button>`;
  }
  const focusable = config.focusable === true || dismissHtml ? ' tabindex="0"' : '';
  return `<span class="${classes}" role="status" aria-label="${escapeAlertHtml(message)}" data-small-alert="${severity}"${focusable}>${content}</span>`;
}

function buildAlertLabelAttributes(attributes = {}) {
  if (!attributes || typeof attributes !== 'object') return '';
  return Object.entries(attributes).map(([name, value]) => {
    const allowed = /^(?:id|title|aria-label|data-album-problem-type|data-problem-suggestion-id|data-label-intent|data-problem-exclusion-(?:scope|row-key|reason|row-index))$/.test(name);
    if (!allowed || value == null || value === false) return '';
    return ` ${name}="${escapeAlertHtml(value)}"`;
  }).join('');
}

function buildAlertLabelHtml(config = {}) {
  const severity = normalizeAlertSeverity(config.severity);
  const message = String(config.message || '').trim();
  const interactive = Boolean(config.interactive);
  const pressed = Boolean(config.pressed);
  const disabled = Boolean(config.disabled);
  const className = String(config.className || '').trim();
  const classes = [
    'alert-label',
    `alert-label--${severity}`,
    // wrap: a label holding a value (a suggested tag) wraps within its cell; a label's own text never does.
    config.wrap ? 'alert-label--wrap' : '',
    className,
    interactive && pressed ? 'is-active' : '',
  ].filter(Boolean).join(' ');
  const attributes = buildAlertLabelAttributes(config.attributes);
  if (!interactive) {
    return `<span class="${escapeAlertHtml(classes)}" data-alert-label="${severity}"${attributes}>${escapeAlertHtml(message)}</span>`;
  }
  return `<button class="${escapeAlertHtml(classes)}" data-alert-label="${severity}" type="button"${attributes} aria-pressed="${pressed ? 'true' : 'false'}"${disabled ? ' aria-disabled="true" disabled' : ''}>${escapeAlertHtml(message)}</button>`;
}

// An edit on one center line: the old value muted, an arrow, then the new value as an AlertLabel.
function buildAlertLabelChangeHtml(config = {}) {
  return `<span class="alert-label-change"><span class="alert-label-change__from">${escapeAlertHtml(config.from)}</span>`
    + '<span class="alert-label-change__arrow" aria-hidden="true">→</span>'
    + `${buildAlertLabelHtml({ severity: config.severity || 'info', message: config.to,
      attributes: { title: String(config.to ?? '').trim() } })}</span>`;
}

// Optional determinate progress below the actions: `{ value: 0-100, label, labelAtEnd }`; a compact alert with
// `labelAtEnd` holds the label at its right edge, the title staying at the left.
function buildAlertProgressHtml(progress) {
  if (!progress) return '';
  const value = Math.max(0, Math.min(100, Math.round(Number(progress.value) || 0)));
  const label = escapeAlertHtml(String(progress.label || ''));
  return `<label class="on-page-alert__progress${progress.labelAtEnd ? ' on-page-alert__progress--label-end' : ''}">${label}<progress max="100" value="${value}" aria-label="${label}"></progress></label>`;
}

function buildOnPageAlertHtml(config = {}) {
  const severity = normalizeAlertSeverity(config.severity);
  const title = String(config.title || '').trim();
  const message = String(config.message || '').trim();
  const className = [
    config.actionsPlacement === 'inline' ? 'on-page-alert--inline-actions' : '',
    config.flat === true ? 'on-page-alert--flat' : '',
    // dialog: among a dialog's fields, at their text size (alert-components.css).
    config.dialog === true ? 'on-page-alert--dialog' : '',
    // wrapped: the compact alert for a message of any length, shown whole.
    config.compact === 'wrapped' ? 'on-page-alert--compact on-page-alert--wrapped' : '',
    String(config.className || '').trim(),
  ]
    .filter(Boolean).join(' ');
  const actionsHtml = String(config.actionsHtml || '');
  // Trusted markup shown under the message, such as a list of the lines it summarises.
  const detailsHtml = String(config.detailsHtml || '');
  const role = config.role === 'status' ? 'status' : 'alert';
  const messageId = config.messageId ? ` id="${escapeAlertHtml(String(config.messageId))}"` : '';
  // An empty message line only stays when another element names it by id (it is filled in later).
  const messageHtml = message || messageId ? `<p class="on-page-alert__message"${messageId}>${escapeAlertHtml(message)}</p>` : '';
  return `<section class="on-page-alert on-page-alert--${severity}${className ? ` ${escapeAlertHtml(className)}` : ''}" role="${role}" data-on-page-alert="${severity}"><span class="on-page-alert__icon">${buildAlertIconHtml(severity)}</span><div class="on-page-alert__content">${title ? `<strong class="on-page-alert__title">${escapeAlertHtml(title)}</strong>` : ''}${messageHtml}${detailsHtml}${actionsHtml ? `<div class="on-page-alert__actions">${actionsHtml}</div>` : ''}${buildAlertProgressHtml(config.progress)}</div></section>`;
}

// StatusBadge: short, non-interactive state text. Consumers choose only its label and variant;
// anything actionable is a Button or FilterPill instead. This file also loads standalone beside
// the bundle, so it declares functions only.
function buildStatusBadgeHtml(config = {}) {
  const variant = config.variant || 'neutral';
  if (!['neutral', 'info', 'warning'].includes(variant)) throw new TypeError('Unknown StatusBadge variant.');
  // small: beside small buttons; compact: sized for a table row's text line.
  if (config.size !== undefined && config.size !== 'small' && config.size !== 'compact') throw new TypeError('Unknown StatusBadge size.');
  const size = config.size ? ` ui-status-badge--${config.size}` : '';
  const title = String(config.title || '').trim();
  return `<span class="ui-status-badge ui-status-badge--${variant}${size}"${title ? ` title="${escapeAlertHtml(title)}"` : ''}>${escapeAlertHtml(config.label)}</span>`;
}

if (typeof window !== 'undefined') {
  window.AlertComponent = { normalizeAlertSeverity, buildSmallAlertHtml, buildAlertLabelHtml, buildAlertLabelChangeHtml, buildOnPageAlertHtml, buildStatusBadgeHtml };
}
if (typeof module !== 'undefined' && module.exports) {
  module.exports = { normalizeAlertSeverity, buildSmallAlertHtml, buildAlertLabelHtml, buildAlertLabelChangeHtml, buildOnPageAlertHtml, buildStatusBadgeHtml };
}

function toggleSmallAlertBadge(event) {
  if (event.type === 'keydown' && event.key !== 'Enter' && event.key !== ' ') return;
  const badge = event.target?.closest?.('.small-alert--badge');
  document.querySelectorAll('.small-alert--badge.is-expanded').forEach((node) => { if (node !== badge) node.classList.remove('is-expanded'); });
  if (!badge || badge.closest('[data-badges-fixed]')) return;
  if (event.type === 'keydown') event.preventDefault();
  // Where a pointer hovers, such a glyph opens under the pointer or with focus (alert-components.css), not by a press.
  if (badge.classList.contains('small-alert--hover-opens') && window.matchMedia?.('(hover: hover)').matches) return;
  badge.classList.toggle('is-expanded');
}

// Owner (2026-12-09): an expanding SmallAlert never moves the page and opens straight to its final size. Its text is
// always laid out at its final width (alert-components.css), so on the way in (hover or focus) its open size is
// read from that text, and an alert in the page's flow overlays its neighbours at that size from its collapsed box.
function prepareSmallAlertOverlay(event) {
  const alert = event.target?.closest?.('.small-alert');
  if (!alert || alert.classList.contains('small-alert--badge') || alert.contains(event.relatedTarget)) return;
  const text = alert.querySelector('.small-alert__text');
  // An alert, or a group of them, that its host positions over the page already moves nothing as it grows.
  const floats = (node) => node && ['absolute', 'fixed'].includes(getComputedStyle(node).position);
  if (!text || floats(alert) || floats(alert.parentElement)) return;
  const chrome = 30 + (alert.querySelector('.small-alert__dismiss') ? 26 : 0);
  // It opens within its container's width, as a flex row once shrank it to: its text wraps at the room it has.
  const parent = alert.parentElement.getBoundingClientRect();
  const parentStyle = getComputedStyle(alert.parentElement);
  const room = parent.right - parseFloat(parentStyle.paddingRight) - parseFloat(parentStyle.borderRightWidth)
    - alert.getBoundingClientRect().left;
  text.style.removeProperty('--small-alert-text-room');
  if (Math.ceil(text.getBoundingClientRect().width) + chrome > room) {
    text.style.setProperty('--small-alert-text-room', `${Math.max(0, Math.floor(room) - chrome)}px`);
  }
  const textBox = text.getBoundingClientRect();
  const width = Math.ceil(textBox.width) + chrome;
  const height = Math.max(30, Math.ceil(textBox.height) + 2);
  alert.style.setProperty('--small-alert-open-width', `${width}px`);
  alert.style.setProperty('--small-alert-open-height', `${height}px`);
  alert.classList.add('small-alert--overlay');
  alert.classList.toggle('small-alert--overlay-up', alert.getBoundingClientRect().top + height > smallAlertRoomBottom(alert));
}

// The bottom of the nearest ancestor that clips the alert, or of the window.
function smallAlertRoomBottom(alert) {
  for (let node = alert.parentElement; node && node !== document.body; node = node.parentElement) {
    if (getComputedStyle(node).overflowY !== 'visible') return node.getBoundingClientRect().bottom;
  }
  return window.innerHeight;
}

if (typeof document !== 'undefined' && document.addEventListener) {
  document.addEventListener('click', toggleSmallAlertBadge);
  document.addEventListener('keydown', toggleSmallAlertBadge);
  document.addEventListener('pointerover', prepareSmallAlertOverlay);
  document.addEventListener('focusin', prepareSmallAlertOverlay);
}
