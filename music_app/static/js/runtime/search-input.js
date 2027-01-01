function updateSearchClearAction(input) {
  const clear = input?.closest?.('.search-field-control')?.querySelector?.('[data-search-clear]');
  if (clear) clear.hidden = !input.value || input.disabled || input.readOnly;
  if (input?.id === 'search-input' && typeof syncMobileSearchQueryIndicator === 'function') syncMobileSearchQueryIndicator();
}

document.addEventListener('input', (event) => {
  if (event.target?.matches?.('.search-field input[type="search"]')) {
    updateSearchClearAction(event.target);
  }
});

document.addEventListener('click', (event) => {
  const clear = event.target?.closest?.('[data-search-clear]');
  if (!clear) return;
  const input = clear.closest('.search-field-control')?.querySelector('input[type="search"]');
  if (!input) return;
  input.value = '';
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.focus();
});

document.querySelectorAll('.search-field input[type="search"]').forEach(updateSearchClearAction);

// A search field that offers choices (search_input with choices_id): its list opens under it and shows those whose name
// has what is typed. ``choices`` says what there is to choose now, [{ value, label }]; ``onChoose`` gets the value.
// Returns what takes the listeners off.
function attachSearchChoices(field, { choices, onChoose }) {
  const input = field.querySelector('input[type="search"]');
  const list = field.querySelector('[role="listbox"]');
  const listeners = new AbortController();
  const { signal } = listeners;
  let found = [];
  let active = -1;
  const mark = (index) => {
    list.children[active]?.setAttribute('aria-selected', 'false');
    active = index;
    const row = list.children[active];
    if (!row) {
      input.removeAttribute('aria-activedescendant');
      return;
    }
    row.setAttribute('aria-selected', 'true');
    input.setAttribute('aria-activedescendant', row.id);
    row.scrollIntoView?.({ block: 'nearest' });
  };
  const close = () => {
    if (list.hidden) return;
    list.hidden = true;
    mark(-1);
    input.setAttribute('aria-expanded', 'false');
    if (typeof clearTriggerAnchor === 'function') clearTriggerAnchor(list);
  };
  const show = () => {
    const typed = input.value.trim().toLowerCase();
    found = choices().filter(({ label }) => label.toLowerCase().includes(typed));
    active = -1;
    list.replaceChildren(...(found.length ? found : [{ label: 'No match' }]).map(({ label }, index) => {
      const row = document.createElement('div');
      row.className = 'search-field-choice';
      row.id = `${list.id}-${index}`;
      row.setAttribute('role', 'option');
      if (!found.length) row.setAttribute('aria-disabled', 'true');
      row.textContent = label;
      return row;
    }));
    if (list.hidden) {
      if (typeof activateTriggerSurface === 'function') activateTriggerSurface(list, close);
      list.hidden = false;
      input.setAttribute('aria-expanded', 'true');
      list.scrollIntoView?.({ block: 'nearest' });
    }
    // What is typed is for the first name that has it: Enter takes it.
    mark(typed && found.length ? 0 : -1);
  };
  const choose = (index) => {
    const chosen = found[index];
    if (!chosen) return;
    input.value = '';
    updateSearchClearAction(input);
    close();
    input.focus({ preventScroll: true });
    onChoose(chosen.value);
  };
  input.addEventListener('input', () => show(), { signal });
  // The field keeps the focus while its list is used.
  list.addEventListener('mousedown', event => event.preventDefault(), { signal });
  field.addEventListener('click', (event) => {
    const row = event.target.closest('[role="option"]');
    if (row) choose([...list.children].indexOf(row));
    else if (event.target === input) {
      if (list.hidden) show();
    } else if (event.target.closest('[data-search-submit]')) {
      input.focus({ preventScroll: true });
      if (list.hidden) show();
      else close();
    }
  }, { signal });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (list.hidden) show();
      if (!found.length) return;
      const step = event.key === 'ArrowDown' ? 1 : -1;
      mark(active < 0 ? (step > 0 ? 0 : found.length - 1) : (active + step + found.length) % found.length);
    } else if (event.key === 'Enter') {
      event.preventDefault();
      if (list.hidden) show();
      else choose(active);
    } else if (event.key === 'Escape' && !list.hidden) {
      event.preventDefault();
      event.stopPropagation();
      close();
    }
  }, { signal });
  field.addEventListener('focusout', (event) => {
    if (!field.contains(event.relatedTarget)) close();
  }, { signal });
  return () => {
    close();
    listeners.abort();
  };
}
