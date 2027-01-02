/* Shared current-web Button primitive for dynamic surfaces. */
(function (scope) {
  'use strict';
  // destructive: filled red, for an action that removes something (its look is .ui-button--destructive).
  const variants = new Set(['primary', 'secondary', 'tonal', 'destructive', 'icon']);
  const sizes = new Set(['medium', 'small']);
  const types = new Set(['button', 'submit', 'reset']);
  const actionButtonShapes = new Set(['default', 'round']);
  const actionButtonSemantics = new Set(['default', 'destructive']);
  const actionButtonPresentations = new Set(['outlined', 'bare']);
  // small: an icon beside a label inside one control (a duplicate copy's tab), no taller than the label.
  const actionButtonSizes = new Set(['medium', 'small']);
  const iconPaths = Object.freeze({
    calendar: 'M4 5h16v15H4V5ZM8 3v4M16 3v4M4 10h16',
    copy: 'M8 8h12v12H8V8ZM4 16H3V3h13v1M8 4H4v4',
    cover: 'M5 5h14v14H5V5Zm0 10 4-4 4 4 2-2 4 4M14.5 8.5h.01',
    search: 'M16 16l4 4M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Z',
    import: 'M12 4v11M7.5 10.5 12 15l4.5-4.5M5 19.5h14',
    website: 'M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18M3.6 9h16.8M3.6 15h16.8M11.5 3a17 17 0 0 0 0 18M12.5 3a17 17 0 0 1 0 18',
    external: 'M14 5h5v5M11 13l8-8M19 13v5a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5',
    play: 'M9 6.4v11.2l9-5.6-9-5.6Z',
    pause: 'M7.5 6.5h3.25v11H7.5v-11Zm5.75 0h3.25v11h-3.25v-11Z',
    edit: 'm6.5 16.6.55-3.15L15.9 4.6a1.65 1.65 0 0 1 2.35 0l1.15 1.15a1.65 1.65 0 0 1 0 2.35l-8.85 8.85-3.15.55-.9-.9Zm8.3-9.9 2.5 2.5',
    close: 'm7 7 10 10M17 7 7 17',
    add: 'M12 6v12M6 12h12',
    check: 'm5 12.5 4.5 4.5L19 7.5',
    sort: 'M4 7h16M4 12h11M4 17h6',
    more: 'M6.5 12h.01M12 12h.01M17.5 12h.01',
    delete: 'M8 8.5v9M12 8.5v9M16 8.5v9M5.5 6h13M9 6V4.5h6V6M7 6l.75 14h8.5L17 6',
    back: 'M19 12H5m7-7-7 7 7 7',
    previous: 'm15 6-6 6 6 6',
    next: 'm9 6 6 6-6 6',
    filter: 'M4 4h16l-6 7v7l-4 2v-9L4 4Z',
    refresh: 'M20 11a8 8 0 1 0-2.34 5.66M20 5v6h-6',
    bolt: 'm13 2-9 12h7l-1 8 10-13h-7z',
    info: 'M12 3.2a2.1 2.1 0 1 1 0 4.2 2.1 2.1 0 1 1 0-4.2ZM8.6 9h5v8.4h1.8v1.8H8.6v-1.8h1.8v-6.6H8.6V9Z',
    folder: 'M5 19l2.76-7.35a1 1 0 0 1 .93-.65H21a1 1 0 0 1 .99 1.16l-1 5.21A2 2 0 0 1 19.03 19H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h4l3 3h7a2 2 0 0 1 2 2v2',
  });
  // Focus is outlined for someone who moves by the keyboard, not after a click or tap: a browser also outlines what a
  // closing window gives the focus back to, or a clicked button once any key is pressed (owner 2026-12-29).
  function outlineKeyboardFocusOnly(page) {
    const root = page.documentElement;
    let pressed = new WeakSet();
    let byKeyboard = null;
    let moving = false;
    const show = (visible) => { if (visible) delete root.dataset.focusRing; else root.dataset.focusRing = 'off'; };
    page.addEventListener('pointerdown', (event) => {
      byKeyboard = false;
      const control = event.target.closest?.('button, a, [tabindex], summary, label');
      if (control) pressed.add(control);
      show(false);
    }, true);
    page.addEventListener('keydown', (event) => {
      const inWidget = event.key.startsWith('Arrow') && event.target.closest?.('[role^="menu"], [role="option"], [role="tab"], [role="slider"], [role="radio"], [role="row"], [role="treeitem"]');
      if (event.key !== 'Tab' && !inWidget) return;
      // Tab takes over from the pointer, so what was clicked before is outlined again.
      if (event.key === 'Tab') pressed = new WeakSet();
      byKeyboard = true;
      moving = true;
      show(true);
      scope.setTimeout(() => { moving = false; }, 0);
    }, true);
    page.addEventListener('focusin', (event) => {
      if (moving) pressed.delete(event.target);
      if (byKeyboard !== null) show(byKeyboard && !pressed.has(event.target));
    }, true);
  }
  if (scope?.document?.documentElement?.dataset && scope.document.addEventListener) outlineKeyboardFocusOnly(scope.document);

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
    if (options.truncate === true) classes.push('ui-button--truncate');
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
    return `<button type="${type}" class="${escape(classes.join(' '))}"${renderAttributes(attributes)}>${contentHtml}</button>`;
  }

  function renderAttributes(attributes = {}) {
    return Object.entries(attributes).map(([name, value]) => {
      if (!validAttribute(name)) throw new TypeError('Invalid Button attribute.');
      if (value === false || value == null) return '';
      return value === true ? ` ${name}` : ` ${name}="${escape(value)}"`;
    }).join('');
  }

  function renderButton(options = {}) {
    return renderButtonMarkup(
      options,
      `${options.icon ? renderIconSvg(options.icon, { className: 'action-button__icon ui-button__icon' }) : ''}<span class="ui-button__content">${escape(options.label || '')}</span>`,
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

  // Checkbox: one yes/no choice in the words beside it. The whole line is its target.
  function renderCheckbox(options = {}) {
    const label = String(options.label || '').trim();
    if (!label) throw new TypeError('A checkbox needs a label.');
    if (!validClassList(options.className)) throw new TypeError('Invalid checkbox class.');
    const attributes = Object.entries(options.attributes || {}).map(([name, value]) => {
      if (!/^data-[a-z0-9-]+$/.test(name)) throw new TypeError('Invalid checkbox attribute.');
      return value === true ? ` ${name}` : ` ${name}="${escape(value)}"`;
    }).join('');
    return `<label class="${escape(['ui-checkbox', options.className || ''].filter(Boolean).join(' '))}"><input type="checkbox"${options.checked ? ' checked' : ''}${options.disabled ? ' disabled' : ''}${attributes}><span class="ui-checkbox__box" aria-hidden="true"></span><span>${escape(label)}</span></label>`;
  }

  // External services shown as an icon and plain text, like MusicBrainz's own links list.
  // Each accepts only its own public page URL shape (a MusicBrainz artist, release group, release, series,
  // recording or work, a Discogs artist or release, any Wikipedia article).
  const externalServices = Object.freeze({
    musicbrainz: { label: 'MusicBrainz', href: /^https:\/\/musicbrainz\.org\/(?:artist|release-group|release|series|recording|work)\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/ },
    discogs: { label: 'Discogs', href: /^https:\/\/www\.discogs\.com\/(?:artist|release|label)\/[1-9][0-9]{0,11}$/ },
    wikipedia: { label: 'Wikipedia', href: /^https:\/\/[a-z0-9-]+\.wikipedia\.org\/wiki\/[^\s"<>]+$/ },
  });

  // variant 'icon': the service's icon alone, its name kept as the aria-label and tooltip (`title` names the page instead).
  function renderExternalServiceLink(options = {}) {
    const service = externalServices[options.service];
    if (!service) throw new TypeError('Unknown external service.');
    const href = String(options.href || '');
    if (!service.href.test(href)) return '';
    const subject = String(options.subject || '').trim();
    const ariaLabel = subject ? `Open ${subject} on ${service.label}` : `Open on ${service.label}`;
    const iconOnly = options.variant === 'icon';
    // variant 'text': the name alone, where the service's icon stands beside it in a place of its own.
    const textOnly = options.variant === 'text';
    // text: the linked thing's own name in place of the service's (a band or release inside a sentence).
    const text = String(options.text || '').trim();
    return `<a class="ui-external-link ui-external-link--${escape(options.service)}${iconOnly ? ' ui-external-link--icon-only' : ''}" href="${escape(href)}" target="_blank" rel="noopener noreferrer" aria-label="${escape(ariaLabel)}"${iconOnly ? ` title="${escape(String(options.title || '').trim() || service.label)}"` : ''}>`
      + (textOnly ? '' : '<span class="ui-external-link__icon" aria-hidden="true"></span>')
      + (iconOnly ? '' : `<span class="ui-external-link__text">${escape(text || service.label)}</span>`) + '</a>';
  }

  // A service's own search for a query, opened in a new tab. The address is built here from the query, never
  // taken from a caller. `type` says what MusicBrainz and Discogs search for. Each shows its own icon and name.
  const externalSearches = Object.freeze({
    musicbrainz: { label: 'MusicBrainz',
      url: (query, type) => `https://musicbrainz.org/search?query=${query}&type=${{ album: 'release_group', recording: 'recording', artist: 'artist' }[type] || 'release_group'}&method=indexed` },
    discogs: { label: 'Discogs',
      url: (query, type) => `https://www.discogs.com/search/?q=${query}&type=${{ album: 'release', recording: 'release', artist: 'artist' }[type] || 'release'}` },
    google: { label: 'Google', url: (query) => `https://www.google.com/search?q=${query}` },
    yandex: { label: 'Yandex', url: (query) => `https://yandex.com/search/?text=${query}` },
  });

  // size 'large': the bigger line a detail's "Search for it" uses.
  function renderExternalSearchLink(options = {}) {
    const service = externalSearches[options.service];
    if (!service) throw new TypeError('Unknown search service.');
    const query = String(options.query || '').trim();
    if (!query) return '';
    const large = options.size === 'large' ? ' ui-external-link--large' : '';
    return `<a class="ui-external-link ui-external-link--${escape(options.service)} ui-external-link--search${large}" href="${escape(service.url(encodeURIComponent(query), options.type))}" target="_blank" rel="noopener noreferrer" aria-label="${escape(`Search ${service.label} for ${query}`)}">`
      + '<span class="ui-external-link__icon" aria-hidden="true"></span>'
      + `<span class="ui-external-link__text">${escape(service.label)}</span></a>`;
  }

  // A link inside running text that opens another site (a licence, a source). Nothing is rendered for an address
  // that is not https: the caller shows the plain label instead.
  function renderTextLink(options = {}) {
    const href = String(options.href || '');
    if (!/^https:\/\/[^\s"'<>]+$/.test(href)) return '';
    const rel = ['noopener', 'noreferrer', ...(options.rel === 'license' ? ['license'] : [])].join(' ');
    return `<a class="ui-text-link ui-text-link--underlined" href="${escape(href)}" target="_blank" rel="${rel}">${escape(options.label || '')}</a>`;
  }

  // Text Switch (owner 2026-11-18): one On/Off setting shown as text, On solid green.
  // - full: both choices side by side; each button carries `attribute` with its value (`on`/`off` by default);
  //   `on` (true or false) renders the state, else neither choice is pressed until syncTextSwitch.
  //   `choice: true` makes it a pair of peer options (Grouped/Flat), the selected one solid green whichever it is;
  //   an On/Off setting keeps its neutral Off.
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
    // size 'small': the height of a small Button, for a line of small buttons.
    return `<div class="ui-text-switch ui-text-switch--full${options.choice ? ' ui-text-switch--choice' : ''}${options.size === 'small' ? ' ui-text-switch--small' : ''}" role="group" aria-label="${escape(label)}">${choices.map(choice => (
      `<button type="button" class="ui-text-switch__option ui-text-switch__option--${choice.state}" ${attribute}="${escape(choice.value)}" aria-pressed="${String(options.on !== undefined && (choice.state === 'on') === Boolean(options.on))}">${escape(choice.text)}</button>`
    )).join('')}</div>`;
  }

  // Switch: one setting as a labelled track and knob (styled by .gallery-switch), for anchored menus
  // and rows of controls. inline: as wide as its label and track, for a switch in a row of controls.
  // note: a smaller line under the label.
  function renderSwitch(config = {}) {
    const attributes = {
      disabled: Boolean(config.disabled),
      'data-gallery-source': config.source || null,
      ...(config.attributes || {}),
    };
    return `<button class="gallery-switch${config.inline ? ' gallery-switch--inline' : ''}" id="${escape(config.id || '')}" type="button" role="switch" aria-checked="${config.checked ? 'true' : 'false'}"${renderAttributes(attributes)}>
    <span${config.note ? ' class="gallery-switch__label"' : ''}>${escape(config.label || '')}${config.note ? `<small>${escape(config.note)}</small>` : ''}</span><span class="gallery-switch__track" aria-hidden="true"><span class="gallery-switch__knob"></span></span>
  </button>`;
  }

  // Removable pill: a neutral metadata pill with an x that removes the value it names.
  // The page owns what removing does; attributes go on the x button.
  function renderRemovablePill(config = {}) {
    const label = String(config.label || '').trim();
    if (!label) throw new TypeError('A removable pill needs a label.');
    return `<span class="ui-metadata-pill ui-metadata-pill--removable">${escape(label)}<button type="button" class="ui-metadata-pill__remove" aria-label="Remove ${escape(label)}"${renderAttributes(config.attributes)}>×</button></span>`;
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

  const api = { renderButton, renderActionButton, renderCheckbox, renderIconSvg, renderExternalServiceLink, renderExternalSearchLink, renderTextLink, renderTextSwitch, syncTextSwitch, renderSwitch, renderRemovablePill, setDisabled, setBusy };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (scope) scope.ButtonComponent = api;
})(typeof window !== 'undefined' ? window : null);
