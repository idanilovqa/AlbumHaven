/* Shared server-path field: one input plus a folder-browse action, used by Library and Server settings. */
(function (scope) {
  'use strict';
  const escape = value => String(value ?? '').replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));

  function render(options = {}) {
    const buttons = scope.ButtonComponent;
    const inputAttributes = Object.entries(options.inputAttributes || {})
      .filter(([name, value]) => /^(?:id|data-[a-z0-9-]+)$/.test(name) && value !== false && value != null)
      .map(([name, value]) => (value === true ? ` ${name}` : ` ${name}="${escape(value)}"`))
      .join('');
    const browse = buttons.renderActionButton({
      icon: 'folder',
      ariaLabel: options.browseLabel || 'Choose folder',
      title: options.browseLabel || 'Choose folder',
      disabled: Boolean(options.disabled || !options.canBrowse),
      // Browse permission is explicit so hosts can toggle the button without losing it.
      attributes: { 'data-path-input-browse': true, 'data-path-input-browsable': Boolean(options.canBrowse), ...(options.browseAttributes || {}) },
    });
    const input = `<input type="text" autocomplete="off" value="${escape(options.value || '')}" aria-label="${escape(options.ariaLabel || 'Server path')}" placeholder="${escape(options.placeholder || '')}"${options.error ? ' aria-invalid="true"' : ''}${options.disabled ? ' disabled' : ''}${inputAttributes}>`;
    const suffix = options.suffix && String(options.suffix.text || '') ? options.suffix : null;
    // A suffix: dim text the field completes the typed path with, drawn inline right after the typed text (or the
    // placeholder) by a ghost line over the input; bindSuffix keeps it there.
    const field = suffix
      ? `<span class="ui-path-input__field">${input}<span class="ui-path-input__ghost" aria-hidden="true"><span class="ui-path-input__typed">${escape(options.value || options.placeholder || '')}</span><span class="ui-path-input__suffix" data-path-input-suffix${suffix.editable ? ' data-path-input-suffix-editable' : ''}>${escape(suffix.text)}</span></span></span>`
      : input;
    const box = `<div class="ui-path-input ui-input-action${suffix ? ' ui-path-input--suffixed' : ''}${options.error ? ' ui-path-input--invalid' : ''}${options.className ? ` ${escape(options.className)}` : ''}">${field}${browse}${options.trailingHtml || ''}</div>`;
    // What is wrong with the path, under its box.
    return options.error ? `<div class="ui-path-input-checked">${box}<span class="ui-path-input__error" role="alert">${escape(options.error)}</span></div>` : box;
  }

  /* Keeps a rendered suffix right after the typed text: the ghost takes the input's font, its typed part the
     input's value (the placeholder when empty), and it moves with the input's horizontal scroll. A click on an
     editable suffix makes it the user's own text. Returns the function that removes the listeners. */
  function bindSuffix(container, { onAdopt } = {}) {
    const input = container.querySelector('input');
    const ghost = container.querySelector('.ui-path-input__ghost');
    const typed = container.querySelector('.ui-path-input__typed');
    const suffix = container.querySelector('[data-path-input-suffix]');
    if (!input || !ghost || !typed || !suffix) return () => {};
    const style = getComputedStyle(input);
    ghost.style.font = style.font;
    ghost.style.letterSpacing = style.letterSpacing;
    const sync = () => {
      typed.textContent = input.value || input.placeholder || '';
      ghost.style.transform = input.scrollLeft ? `translateX(-${input.scrollLeft}px)` : '';
    };
    const adopt = (event) => {
      if (!suffix.hasAttribute('data-path-input-suffix-editable')) return;
      event?.preventDefault?.();
      input.value = `${input.value}${suffix.textContent}`;
      suffix.remove();
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
      sync();
      if (typeof onAdopt === 'function') onAdopt(input.value);
    };
    input.addEventListener('input', sync);
    input.addEventListener('scroll', sync);
    suffix.addEventListener('click', adopt);
    sync();
    return () => {
      input.removeEventListener('input', sync);
      input.removeEventListener('scroll', sync);
      suffix.removeEventListener('click', adopt);
    };
  }

  /* Browses server-side folders inside the configured bounds and resolves to the chosen path or null. */
  async function choose(options = {}) {
    const showDialog = options.showDialog || scope.showAppFormDialog;
    const request = options.request || scope.fetch?.bind(scope);
    if (typeof showDialog !== 'function' || typeof request !== 'function') throw new Error('Folder picker unavailable.');
    const read = async path => {
      const response = await request(`/library-settings/browse?path=${encodeURIComponent(path)}`, { headers: { Accept: 'application/json' } });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw new Error(data.error || data.detail || 'Unable to browse folders.');
      return data;
    };
    const buttons = scope.ButtonComponent;
    const renderListing = data => `<p>${escape(data.path || 'Choose a configured location')}</p><div class="settings-folder-list">${data.parent_path ? buttons.renderButton({ label: 'Parent folder', attributes: { 'data-folder-path': data.parent_path } }) : ''}${(data.entries || []).map(entry => buttons.renderButton({ label: entry.name, attributes: { 'data-folder-path': entry.path } })).join('')}</div>`;
    const initial = await read('');
    if (options.isCurrent && !options.isCurrent()) return null;
    let selected = '';
    let disposed = false;
    let generation = 0;
    let navigating = false;
    let cleanup = () => {};
    return showDialog({
      title: options.title || 'Choose folder',
      contentHtml: renderListing(initial),
      submitLabel: 'Choose folder',
      submitEnabled: false,
      onMount: (content, dialog) => {
        const sync = () => {
          content.setAttribute?.('aria-busy', String(navigating));
          dialog?.setSubmitEnabled(Boolean(selected) && !navigating);
        };
        const navigate = async event => {
          const button = event.target.closest('[data-folder-path]');
          if (!button) return;
          event.preventDefault();
          const requestGeneration = ++generation;
          selected = '';
          navigating = true;
          sync();
          try {
            const data = await read(button.getAttribute('data-folder-path'));
            if (disposed || requestGeneration !== generation) return;
            selected = String(data.path || '');
            content.innerHTML = renderListing(data);
          } catch (error) {
            if (!disposed && requestGeneration === generation) options.onError?.(error);
          } finally {
            if (!disposed && requestGeneration === generation) {
              navigating = false;
              sync();
            }
          }
        };
        content.addEventListener('click', navigate);
        cleanup = () => content.removeEventListener('click', navigate);
      },
      onClose: () => { disposed = true; cleanup(); },
      onSubmit: () => {
        if (navigating) throw new Error('Wait for the folder to finish loading.');
        if (!selected) throw new Error('Choose a folder first.');
        return selected;
      },
    });
  }

  const api = { render, choose, bindSuffix };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (scope) scope.AlbumHavenPathInput = api;
})(typeof window !== 'undefined' ? window : globalThis);
