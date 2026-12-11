/* Flat navigation presentation shared by Artists and Settings. */
(() => {
  'use strict';
  if (window.NavigationTree) return;
  const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  // HTML slots contain component-rendered markup; resource text uses escaped fields.
  function renderItem({ label, href = '#', key = '', selected = false, icon = '', count = null, variant = 'artists', attributes = {}, action = false, artworkHtml = '', subtitle = '', year = '', countHidden = false, trailingHtml = '', draggable = false, className = '' } = {}) {
    const template = document.getElementById('navigation-tree-item-template')?.textContent;
    if (!template) throw new Error('NavigationTreeItem template is missing.');
    const settings = variant === 'settings';
    const wide = variant === 'wide';
    const panel = variant === 'panel' || wide;
    const legacy = settings ? 'settings-nav-item' : 'artist-link';
    const tag = action ? 'button' : 'a';
    const values = {
      class: legacy + (selected ? (settings ? ' is-active' : ' active') : '') + ' navigation-tree-item' + (wide ? ' navigation-tree-item--wide utility-list-item' : '') + (selected ? ' is-selected' + (wide ? ' is-active' : '') : '') + (className ? ' ' + className : ''),
      'data-navigation-tree-item': wide ? 'wide' : panel ? 'panel' : (settings ? 'settings' : 'artists'),
      'data-navigation-tree-key': key,
    };
    if (action) values.type = panel ? 'button' : 'submit';
    else values.href = /^(?:\/(?!\/)|#)/.test(String(href)) ? href : '#';
    if (draggable) values.draggable = 'true';
    for (const [name, value] of Object.entries(attributes)) {
      if (/^data-[a-z0-9-]+$/.test(name) && !name.startsWith('data-navigation-tree-')) values[name] = value;
    }
    if (selected) values['aria-current'] = settings ? 'page' : 'true';
    const attrs = Object.entries(values).map(([name, value]) => name + '="' + escape(value) + '"').join(' ');
    const identity = wide || (panel && (subtitle || year)) ? '<span class="utility-list-item-title">' + escape(label) + '</span><span class="utility-list-item-meta">' + (subtitle ? '<span class="utility-list-item-subtitle">' + escape(subtitle) + '</span>' : '') + (year ? '<span class="utility-list-item-year">' + escape(year) + '</span>' : '') + '</span>' : escape(label);
    const slots = [tag, attrs, wide ? '<span class="navigation-tree-artwork">' + artworkHtml + '</span>' : icon ? '<span class="navigation-tree-icon" aria-hidden="true">' + escape(icon) + '</span>' : '', identity,
      (count === null ? '' : '<span class="navigation-tree-count artist-count"' + (countHidden ? ' hidden' : '') + '>' + escape(count) + '</span>') + (wide ? trailingHtml : ''), tag];
    let index = 0;
    return template.replace(/%s/g, () => slots[index++]);
  }
  function setItemSelected(item, selected) {
    if (!item?.classList) return;
    const settings = item.getAttribute('data-navigation-tree-item') === 'settings' || item.classList.contains('settings-nav-item');
    const wide = item.getAttribute('data-navigation-tree-item') === 'wide';
    item.classList.toggle(settings ? 'is-active' : 'active', Boolean(selected));
    if (wide) item.classList.toggle('is-active', Boolean(selected));
    item.classList.toggle('is-selected', Boolean(selected));
    const current = selected ? (settings ? 'page' : 'true') : null;
    if (item.getAttribute('aria-current') !== current) {
      if (current === null) item.removeAttribute('aria-current');
      else item.setAttribute('aria-current', current);
    }
  }
  function updateItem(item, { label = '', subtitle = '', year = '', count = null, artworkHtml, artworkLabel } = {}) {
    for (const [selector, value] of [
      ['.utility-list-item-title', label],
      ['.navigation-tree-count', count === null ? '' : count],
    ]) {
      const field = item.querySelector?.(selector);
      if (field && field.textContent !== String(value)) field.textContent = String(value);
    }
    const meta = item.querySelector?.('.utility-list-item-meta');
    if (meta) {
      for (const [className, value] of [['utility-list-item-subtitle', subtitle], ['utility-list-item-year', year]]) {
        let field = meta.querySelector(`.${className}`);
        if (!value) {
          field?.remove();
          continue;
        }
        if (!field) {
          field = document.createElement('span');
          field.className = className;
          meta.insertBefore(field, className === 'utility-list-item-subtitle' ? meta.firstChild : null);
        }
        if (field.textContent !== String(value)) field.textContent = String(value);
      }
    }
    const artwork = item.querySelector?.('.navigation-tree-artwork');
    if (artwork && artworkHtml !== undefined) artwork.innerHTML = artworkHtml;
    if (artwork && artworkLabel !== undefined) {
      const label = String(artworkLabel);
      for (const [selector, attribute] of [['img', 'alt'], ['.album-artbox', 'aria-label']]) {
        const element = artwork.querySelector?.(selector);
        if (element && element.getAttribute(attribute) !== label) {
          element.setAttribute(attribute, label);
        }
      }
    }
  }
  function setSelection(root, key) {
    root?.querySelectorAll('[data-navigation-tree-item]').forEach(item => {
      const selected = String(item.getAttribute('data-navigation-tree-key') || '') === String(key);
      if (item.classList.contains('is-selected') !== selected) setItemSelected(item, selected);
    });
  }
  // A tree waiting for new content (a running search) takes no space, so its scroll container never keeps the
  // previous list's height or scroll position while it is empty.
  function setPending(root, pending) {
    if (!root?.toggleAttribute) return;
    root.toggleAttribute('data-navigation-tree-pending', Boolean(pending));
    root.setAttribute('aria-busy', pending ? 'true' : 'false');
  }
  // A list read a window at a time (the artist tree, migration 0374): `rows` are positions [start, start + rows.length)
  // of `count` items. A position outside the window is unknown here (null), never assumed absent. A plain list is
  // the window of itself. Lists and windows answer `length`, `slice` and `findIndex` alike, in positions.
  function windowedList(rows = [], start = 0, count = rows.length) {
    const first = Math.max(0, Math.floor(Number(start) || 0));
    const end = first + rows.length;
    const length = Math.max(end, Math.floor(Number(count) || 0));
    const at = position => (position >= first && position < end ? rows[position - first] : null);
    return {
      rows, start: first, end, length, at,
      windowed: first > 0 || length > end,
      slice: (from = 0, to = length) => Array.from(
        { length: Math.max(0, Math.min(to, length) - Math.max(0, from)) }, (_, offset) => at(Math.max(0, from) + offset)),
      findIndex(predicate) {
        const index = rows.findIndex(predicate);
        return index < 0 ? -1 : first + index;
      },
      holds: (from, to) => Math.max(0, from) >= first && Math.min(to, length) <= end,
    };
  }
  // The window of `size` positions to read so that [from, to) is held: centred on it, inside [0, count).
  function windowRequest(from, to, count, size) {
    const start = Math.max(0, Math.min(from - Math.floor((size - (to - from)) / 2), count - size));
    return { start, size };
  }
  window.NavigationTree = { renderItem, renderItems: items => items.map(renderItem).join(''), updateItem, setItemSelected, setSelection, setPending, windowedList, windowRequest };
})();
