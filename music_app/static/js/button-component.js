/* Shared current-web Button primitive for dynamic surfaces. */
(function (scope) {
  'use strict';
  const variants = new Set(['primary', 'secondary', 'icon']);
  const sizes = new Set(['medium', 'small']);
  const types = new Set(['button', 'submit', 'reset']);
  const actionButtonShapes = new Set(['default', 'round']);
  const actionButtonSemantics = new Set(['default', 'destructive']);
  const actionButtonPresentations = new Set(['outlined', 'bare', 'tile']);
  // small: an icon beside a label inside one control (a duplicate copy's tab), no taller than the label.
  const actionButtonSizes = new Set(['medium', 'small']);
  const iconPaths = Object.freeze({
    add: 'M12 5v14M5 12h14',
    addSite: 'M12.5 20H5V4h11v7.5M8 8h5M8 11.5h5M8 15h2.5M18 14.5v7M14.5 18h7',
    calendar: 'M4 5h16v15H4V5ZM8 3v4M16 3v4M4 10h16',
    copy: 'M8 8h12v12H8V8ZM4 16H3V3h13v1M8 4H4v4',
    cover: 'M5 5h14v14H5V5Zm0 10 4-4 4 4 2-2 4 4M14.5 8.5h.01',
    search: 'M16 16l4 4M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Z',
    external: 'M14 5h5v5M11 13l8-8M19 13v5a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5',
    play: 'M9 6.4v11.2l9-5.6-9-5.6Z',
    pause: 'M7.5 6.5h3.25v11H7.5v-11Zm5.75 0h3.25v11h-3.25v-11Z',
    edit: 'm6.5 16.6.55-3.15L15.9 4.6a1.65 1.65 0 0 1 2.35 0l1.15 1.15a1.65 1.65 0 0 1 0 2.35l-8.85 8.85-3.15.55-.9-.9Zm8.3-9.9 2.5 2.5',
    // A record on its sleeve: an album's own page.
    album: 'M4 4h16v16H4V4ZM7 12a5 5 0 1 0 10 0 5 5 0 1 0-10 0ZM11 12a1 1 0 1 0 2 0 1 1 0 1 0-2 0Z',
    sort: 'M4 7h16M4 12h11M4 17h6',
    close: 'm7 7 10 10M17 7 7 17',
    more: 'M6.5 12h.01M12 12h.01M17.5 12h.01',
    delete: 'M8 8.5v9M12 8.5v9M16 8.5v9M5.5 6h13M9 6V4.5h6V6M7 6l.75 14h8.5L17 6',
    back: 'M19 12H5m7-7-7 7 7 7',
    previous: 'm15 6-6 6 6 6',
    next: 'm9 6 6 6-6 6',
    refresh: 'M20 11a8 8 0 1 0-2.34 5.66M20 5v6h-6',
    bolt: 'm13 2-9 12h7l-1 8 10-13h-7z',
    info: 'M12 3.2a2.1 2.1 0 1 1 0 4.2 2.1 2.1 0 1 1 0-4.2ZM8.6 9h5v8.4h1.8v1.8H8.6v-1.8h1.8v-6.6H8.6V9Z',
    folder: 'M5 19l2.76-7.35a1 1 0 0 1 .93-.65H21a1 1 0 0 1 .99 1.16l-1 5.21A2 2 0 0 1 19.03 19H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h4l3 3h7a2 2 0 0 1 2 2v2',
  });
  const escape = value => String(value ?? '').replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
  const validAttribute = name => /^[a-zA-Z][a-zA-Z0-9_.:-]*$/.test(name);
  const validClassList = value => !value || String(value).trim().split(/\s+/).every(token => /^[a-zA-Z_][a-zA-Z0-9_-]*$/.test(token));

  function renderIconSvg(name, options = {}) {
    const path = iconPaths[name];
    if (!path) throw new TypeError('Unknown icon.');
    if (!validClassList(options.className)) throw new TypeError('Invalid icon class.');
    const classes = ['ui-icon', options.className || ''].filter(Boolean).join(' ');
    return `<svg class="${escape(classes)}" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="${path}"/></svg>`;
  }

  function renderButtonMarkup(options, contentHtml) {
    const variant = options.variant || 'secondary';
    const size = options.size || 'medium';
    const type = options.type || 'button';
    if (!variants.has(variant)) throw new TypeError('Unknown Button variant.');
    if (!sizes.has(size)) throw new TypeError('Unknown Button size.');
    if (!types.has(type)) throw new TypeError('Unknown Button type.');
    const classes = ['button', 'ui-button', `ui-button--${variant}`, `ui-button--${size}`];
    if (options.quiet === true) classes.push('ui-button--quiet');
    if (options.className) classes.push(...String(options.className).trim().split(/\s+/).filter(Boolean));
    const attributes = { ...(options.attributes || {}) };
    if (options.action) attributes['data-ui-button-action'] = options.action;
    if (options.ariaLabel) attributes['aria-label'] = options.ariaLabel;
    if (options.title) attributes.title = options.title;
    if (options.hidden) attributes.hidden = true;
    if (options.disabled) {
      attributes.disabled = true;
      attributes['aria-disabled'] = 'true';
    }
    const renderedAttributes = Object.entries(attributes).map(([name, value]) => {
      if (!validAttribute(name)) throw new TypeError('Invalid Button attribute.');
      if (value === false || value == null) return '';
      return value === true ? ` ${name}` : ` ${name}="${escape(value)}"`;
    }).join('');
    return `<button type="${type}" class="${escape(classes.join(' '))}"${renderedAttributes}>${contentHtml}</button>`;
  }

  function renderButton(options = {}) {
    return renderButtonMarkup(
      options,
      `${options.icon ? renderIconSvg(options.icon, { className: 'ui-button__icon' }) : ''}<span class="ui-button__content">${escape(options.label || '')}</span>`,
    );
  }

  function renderActionButton(options = {}) {
    const ariaLabel = String(options.ariaLabel || '').trim();
    const shape = options.shape || 'default';
    const semantic = options.semantic || 'default';
    const presentation = options.presentation || 'outlined';
    const size = options.size || 'medium';
    if (!ariaLabel) throw new TypeError('ActionButton requires an accessible label.');
    if (!actionButtonSizes.has(size)) throw new TypeError('Unknown ActionButton size.');
    if (!actionButtonShapes.has(shape)) throw new TypeError('Unknown ActionButton shape.');
    if (!actionButtonSemantics.has(semantic)) throw new TypeError('Unknown ActionButton semantic.');
    if (!actionButtonPresentations.has(presentation)) throw new TypeError('Unknown ActionButton presentation.');
    if (!validClassList(options.iconClass)) throw new TypeError('Invalid ActionButton icon class.');
    const specializationClasses = [
      size === 'medium' ? '' : `action-button--${size}`,
      shape === 'default' ? '' : `action-button--${shape}`,
      semantic === 'default' ? '' : `action-button--${semantic}`,
      presentation === 'outlined' ? '' : `action-button--${presentation}`,
    ].filter(Boolean);
    const actionOptions = {
      ...options,
      ariaLabel,
      variant: 'icon',
      size: 'medium',
      className: ['action-button', ...specializationClasses, options.className || ''].filter(Boolean).join(' '),
    };
    const iconClasses = ['action-button__icon', options.iconClass || ''].filter(Boolean).join(' ');
    const iconMarkup = options.icon
      ? renderIconSvg(options.icon, { className: `${iconClasses} ui-icon--${options.icon}` })
      : `<span class="${escape(iconClasses)}" aria-hidden="true"></span>`;
    const badge = String(options.badge ?? '').trim();
    if (badge.length > 3) throw new TypeError('ActionButton badge must be at most three characters.');
    if (badge) actionOptions.className += ' action-button--badged';
    const badgeMarkup = badge ? `<span class="action-button__badge" aria-hidden="true">${escape(badge)}</span>` : '';
    return renderButtonMarkup(
      actionOptions,
      `<span class="ui-button__content action-button__content">${iconMarkup}${badgeMarkup}</span>`,
    );
  }

  // Add to Library, beside an album's name: a shelf with one empty place. In the library its golden record is taken out again.
  const shelfDrawing = '<svg viewBox="0 0 36 22" aria-hidden="true">'
    + '<g class="ui-shelf__left"><rect x="2.5" y="6" width="4" height="13.6" rx=".8" fill="#4d9a94"/><rect x="7.4" y="3" width="5" height="16.6" rx=".8" fill="#b4574c"/><path d="M8.6 6.2h2.6M8.6 16.4h2.6" stroke="#f3dcc0" stroke-width=".8"/></g>'
    + '<rect class="ui-shelf__place" x="14.2" y="3.9" width="6" height="15.2" rx="1" stroke-width=".9" stroke-dasharray="1.8 1.7"/><path class="ui-shelf__plus" d="M17.2 9.3v4.4M15 11.5h4.4" stroke-width="1.2"/>'
    + '<g class="ui-shelf__album"><rect x="13.9" y="3.4" width="6.6" height="16.2" rx="1" fill="#e0b45c"/><path d="M15.4 6.3h3.6M15.4 16.7h3.6" stroke="#5d4519" stroke-width=".9"/><path d="M17.2 9.8l1.6 1.7-1.6 1.7-1.6-1.7z" fill="#5d4519"/></g>'
    + '<g class="ui-shelf__right"><rect x="21.9" y="5" width="4.4" height="14.6" rx=".8" fill="#5f7fc0"/><path d="M23 8h2.2" stroke="#dfe7fb" stroke-width=".8"/><rect x="28.1" y="6.2" width="3.6" height="13.6" rx=".8" fill="#8b6cb5" transform="rotate(-9 29.9 19.8)"/></g>'
    + '<path d="M1 20.7h34" stroke="#e0b45c" stroke-width="1.1" stroke-linecap="round"/></svg>';
  function renderShelf(options = {}) {
    const { inLibrary = false, removable = false, attributes } = options;
    if (inLibrary && !removable) return `<span class="ui-shelf is-in" role="img" aria-label="In your library" title="In your library">${shelfDrawing}</span>`;
    const label = shelfLabel(inLibrary);
    return renderButtonMarkup({ ariaLabel: label, title: label, className: `ui-shelf${inLibrary ? ' is-in' : ''}`, attributes }, shelfDrawing);
  }
  function shelfLabel(inLibrary) { return inLibrary ? 'In your library. Remove' : 'Add to Library'; }
  // A shelf on the page after its press: the record slides in, or out.
  function markShelf(button, { inLibrary, removable }) {
    button.classList.toggle('is-in', inLibrary);
    button.title = inLibrary && !removable ? 'In your library' : shelfLabel(inLibrary);
    button.setAttribute('aria-label', button.title);
  }

  // External services shown as an icon and plain text, like MusicBrainz's own links list.
  // Each accepts only its own public artist-page URL shape.
  const externalServices = Object.freeze({
    musicbrainz: { label: 'MusicBrainz', href: /^https:\/\/musicbrainz\.org\/artist\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/ },
    discogs: { label: 'Discogs', href: /^https:\/\/www\.discogs\.com\/artist\/[1-9][0-9]{0,11}$/ },
  });

  function renderExternalServiceLink(options = {}) {
    const service = externalServices[options.service];
    if (!service) throw new TypeError('Unknown external service.');
    const href = String(options.href || '');
    if (!service.href.test(href)) return '';
    const subject = String(options.subject || '').trim();
    const ariaLabel = subject ? `Open ${subject} on ${service.label}` : `Open on ${service.label}`;
    return `<a class="ui-external-link ui-external-link--${escape(options.service)}" href="${escape(href)}" target="_blank" rel="noopener noreferrer" aria-label="${escape(ariaLabel)}">`
      + '<span class="ui-external-link__icon" aria-hidden="true"></span>'
      + `<span class="ui-external-link__text">${escape(service.label)}</span></a>`;
  }

  // Text Switch (owner 2026-11-18): one On/Off setting shown as text, On solid green.
  // - full: both choices side by side; each button carries `attribute` with its value (`on`/`off` by default).
  // - compact: one button naming the current state; it carries `attribute` with `value` and toggles on click.
  // Pages set the state with syncTextSwitch and never restyle the switch.
  function renderTextSwitch(options = {}) {
    const attribute = String(options.attribute || '');
    if (!/^data-[a-z][a-z0-9-]*$/.test(attribute)) throw new TypeError('Invalid text switch attribute.');
    const label = String(options.label || '').trim();
    if (!label) throw new TypeError('A text switch needs a label.');
    const onLabel = options.onLabel || 'On';
    const offLabel = options.offLabel || 'Off';
    if (options.variant === 'compact') {
      return `<button type="button" class="ui-text-switch ui-text-switch--compact" ${attribute}="${escape(options.value ?? '')}" aria-label="${escape(label)}" aria-pressed="false" data-text-switch-on="${escape(onLabel)}" data-text-switch-off="${escape(offLabel)}">${escape(offLabel)}</button>`;
    }
    const choices = [
      { state: 'on', value: options.onValue ?? 'on', text: onLabel },
      { state: 'off', value: options.offValue ?? 'off', text: offLabel },
    ];
    return `<div class="ui-text-switch ui-text-switch--full" role="group" aria-label="${escape(label)}">${choices.map(choice => (
      `<button type="button" class="ui-text-switch__option ui-text-switch__option--${choice.state}" ${attribute}="${escape(choice.value)}" aria-pressed="false">${escape(choice.text)}</button>`
    )).join('')}</div>`;
  }

  // Shows a Text Switch (either variant) as on or off.
  function syncTextSwitch(element, on) {
    if (!element) return;
    if (element.classList?.contains('ui-text-switch--compact')) {
      element.setAttribute('aria-pressed', String(Boolean(on)));
      element.textContent = element.getAttribute(on ? 'data-text-switch-on' : 'data-text-switch-off') || (on ? 'On' : 'Off');
      return;
    }
    element.querySelectorAll?.('.ui-text-switch__option').forEach((button) => {
      button.setAttribute('aria-pressed', String(button.classList.contains('ui-text-switch__option--on') === Boolean(on)));
    });
  }

  function setDisabled(element, disabled) {
    element.disabled = Boolean(disabled);
    element.setAttribute('aria-disabled', String(element.disabled));
  }

  // A button running its action is disabled and marked busy, which the shared CSS shows as a spinner.
  function setBusy(element, busy) {
    setDisabled(element, busy);
    if (busy) element.setAttribute('aria-busy', 'true');
    else element.removeAttribute('aria-busy');
  }

  // Shared dropdown control: like a native select, a primary press opens or closes it,
  // so its menu changes in the same frame as the field's pressed focus, not on release.
  // The page's click owner runs on the press; the release's click (on the field, or on a
  // shared ancestor when the pointer moved off before release) is not delivered again.
  let pressedDropdownField = null;
  scope?.document?.addEventListener?.('mousedown', (event) => {
    pressedDropdownField = null;
    const field = event.button === 0
      && event.target.closest?.('.ui-dropdown-control > input[role="combobox"]:not(:disabled)');
    if (!field) return;
    field.click();
    pressedDropdownField = field;
  });
  scope?.document?.addEventListener?.('click', (event) => {
    const pressed = pressedDropdownField;
    pressedDropdownField = null;
    if (!pressed || event.detail === 0 || !event.target.contains?.(pressed)) return;
    event.stopImmediatePropagation();
  }, true);

  const api = { renderButton, renderActionButton, renderShelf, markShelf, renderIconSvg, renderExternalServiceLink, renderTextSwitch, syncTextSwitch, setDisabled, setBusy };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (scope) scope.ButtonComponent = api;
})(typeof window !== 'undefined' ? window : null);
