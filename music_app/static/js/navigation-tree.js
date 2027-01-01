/* Flat navigation presentation shared by Artists and Settings. */
(() => {
  'use strict';
  if (window.NavigationTree) return;
  const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  // HTML slots contain component-rendered markup; resource text uses escaped fields.
  function renderItem({ label, href = '#', key = '', selected = false, icon = '', count = null, variant = 'artists', attributes = {}, action = false, artworkHtml = '', subtitle = '', year = '', countHidden = false, trailingHtml = '', draggable = false, className = '', secondaryLabel = '', expanded = null, disabled = false, detail = '', detailLead = '', rating = null, playing = false } = {}) {
    const template = document.getElementById('navigation-tree-item-template')?.textContent;
    if (!template) throw new Error('NavigationTreeItem template is missing.');
    const settings = variant === 'settings';
    const wide = variant === 'wide';
    const panel = variant === 'panel' || wide;
    // A wide item may carry a third line, a path after a lead that is never cut ("7 tracks"); fitPaths cuts the
    // path at its start so that its last part stays readable. Its other lines are cut with an ellipsis.
    const detailed = wide && String(detail || '').trim() !== '';
    const rated = Number.isInteger(rating) && rating >= 1 && rating <= 10;
    const legacy = settings ? 'settings-nav-item' : 'artist-link';
    const tag = action ? 'button' : 'a';
    const values = {
      class: legacy + (selected ? (settings ? ' is-active' : ' active') : '') + ' navigation-tree-item' + (wide ? ' navigation-tree-item--wide utility-list-item' : '') + (detailed ? ' navigation-tree-item--detailed' : '') + (selected ? ' is-selected' + (wide ? ' is-active' : '') : '') + (className ? ' ' + className : ''),
      'data-navigation-tree-item': wide ? 'wide' : panel ? 'panel' : (settings ? 'settings' : 'artists'),
      'data-navigation-tree-key': key,
    };
    if (action) values.type = panel ? 'button' : 'submit';
    else if (!disabled) values.href = /^(?:\/(?!\/)|#)/.test(String(href)) ? href : '#';
    // A row with nothing behind it (a search's 0) cannot be opened (owner 2026-11-21): a button is disabled; a link
    // loses its target and its tab stop.
    if (disabled && action) values.disabled = 'disabled';
    else if (disabled) Object.assign(values, { 'aria-disabled': 'true', tabindex: '-1' });
    if (draggable) values.draggable = 'true';
    for (const [name, value] of Object.entries(attributes)) {
      if (/^data-[a-z0-9-]+$/.test(name) && !name.startsWith('data-navigation-tree-')) values[name] = value;
    }
    if (selected) values['aria-current'] = settings ? 'page' : 'true';
    // A collapsible heading made from the item says whether its group is open.
    if (typeof expanded === 'boolean') values['aria-expanded'] = String(expanded);
    // Rows keep one line and truncate (owner 2026-11-18); the full name shows on hover.
    if (!wide && String(label || '').trim()) values.title = String(label);
    else if (detailed) values.title = [label, subtitle, [detailLead, detail].filter(Boolean).join(' · ')].filter(Boolean).join('\n');
    const attrs = Object.entries(values).map(([name, value]) => name + '="' + escape(value) + '"').join(' ');
    const identity = wide || (panel && (subtitle || year)) ? '<span class="utility-list-item-title">' + escape(label) + '</span><span class="utility-list-item-meta">' + (subtitle ? '<span class="utility-list-item-subtitle">' + escape(subtitle) + '</span>' : '') + (year ? '<span class="utility-list-item-year">' + escape(year) + '</span>' : '') + '</span>'
      + (detailed ? '<span class="navigation-tree-detail">' + (detailLead ? '<span class="navigation-tree-detail__lead">' + escape(detailLead) + '</span>' : '')
        + '<span class="navigation-tree-detail__path" dir="ltr" data-navigation-tree-path="' + escape(detail) + '">' + escape(detail) + '</span></span>' : '') : escape(label) + (secondaryLabel ? ' <span class="navigation-tree-label-secondary">' + escape(secondaryLabel) + '</span>' : '');
    const slots = [tag, attrs, wide || artworkHtml ? '<span class="navigation-tree-artwork">' + artworkHtml + '</span>' : icon ? '<span class="navigation-tree-icon" aria-hidden="true">' + escape(icon) + '</span>' : '', identity,
      (playing ? renderPlayingMark() : '') + (count === null ? '' : '<span class="navigation-tree-count artist-count"' + (countHidden ? ' hidden' : '') + '>' + escape(count) + '</span>')
        // The app's rating, prominent: its filled star and "N/10", never cut.
        + (rated ? '<span class="navigation-tree-rating" role="img" aria-label="Rated ' + rating + ' out of 10"><span class="navigation-tree-rating__star" aria-hidden="true">&#9733;</span>' + rating + '/10</span>' : '')
        + trailingHtml, tag];
    let index = 0;
    return template.replace(/%s/g, () => slots[index++]);
  }
  // The green bars beside what the music is coming from (owner 2026-12-29). They move while it sounds.
  function renderPlayingMark() {
    return '<span class="playing-mark" role="img" aria-label="Playing"><i></i><i></i><i></i></span>';
  }
  function renderSeparator({ label } = {}) {
    return '<div class="navigation-tree-separator" role="separator" aria-label="' + escape(label) + '"></div>';
  }
  // A tree's own empty answer, set close under its leading row (owner 2026-11-21: "No match found").
  function renderEmpty({ text } = {}) {
    return '<p class="navigation-tree-empty" role="status">' + escape(text) + '</p>';
  }
  // Placeholder rows where items will appear while a tree's catalog is still loading; a `status` (a catalog
  // being prepared, with its progress) stands above them in the empty answer's style.
  function renderSkeleton({ count = 4, status = '' } = {}) {
    const row = '<div class="navigation-tree-skeleton" data-navigation-tree-skeleton aria-hidden="true">'
      + '<span class="navigation-tree-skeleton__label"></span><span class="navigation-tree-skeleton__count"></span></div>';
    const label = status ? escape(status) : 'Loading';
    const text = status ? '<p class="navigation-tree-empty" aria-hidden="true">' + label + '</p>' : '';
    return '<div class="navigation-tree-skeletons" role="status" aria-label="' + label + '">' + text
      + row.repeat(Math.max(1, count)) + '</div>';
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
  // The end of a path that fits, cut at its start before a whole character (a grapheme) and led by "…" as text:
  // the path keeps its own order, brackets and direction. `fits` says whether a candidate fits its line.
  // The segmenter is made for the first path that is cut: making one takes over 10 ms, too long for the page's start.
  let graphemes;
  function splitCharacters(value) {
    if (graphemes === undefined) {
      graphemes = typeof Intl !== 'undefined' && typeof Intl.Segmenter === 'function'
        ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }) : null;
    }
    return graphemes ? Array.from(graphemes.segment(value), part => part.segment) : Array.from(value);
  }
  function cutPathStart(text, fits) {
    const value = String(text || '');
    if (fits(value)) return value;
    const characters = splitCharacters(value);
    let low = 1;
    let high = characters.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (fits('\u2026' + characters.slice(middle).join(''))) high = middle;
      else low = middle + 1;
    }
    return '\u2026' + characters.slice(low).join('');
  }
  // Cuts the path lines under `root` to their width now and whenever `root` is resized: one measured cut per path,
  // a few layout reads each, for the handful of items a choice shows.
  function fitPaths(root) {
    const paths = Array.from(root?.querySelectorAll?.('[data-navigation-tree-path]') || []);
    const fit = () => paths.forEach(node => {
      node.textContent = cutPathStart(node.getAttribute('data-navigation-tree-path'), candidate => {
        node.textContent = candidate;
        return node.scrollWidth <= node.clientWidth;
      });
    });
    fit();
    if (!paths.length || typeof ResizeObserver !== 'function') return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      if (!root.isConnected) return observer.disconnect();
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; fit(); });
    });
    observer.observe(root);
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
  window.NavigationTree = {
    cutPathStart, fitPaths, renderItem, renderItems: items => items.map(renderItem).join(''), renderSeparator, renderEmpty, renderSkeleton, renderPlayingMark,
    updateItem, setItemSelected, setSelection, setPending, windowedList, windowRequest,
  };
})();
