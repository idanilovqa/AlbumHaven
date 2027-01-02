/* ExtendedDropdown: a small dropdown for a bar. Its drawing says what is chosen; the words beside it go when the bar has no
   room for them. An order that can be turned round ends in one arrow with a press of its own, in the bar and in the list
   (owner, 2027-01-01).

   defineExtendedDropdown(name, {
     label,            what it chooses, for its accessible name: "Sort reviews"
     icon,             its drawing, unless each option has one
     orders: true,     an order gives up its words before a filter does
     options: () => [{ key, label, icon?, turns?: ['highest first', 'lowest first'] }],
     value: () => key, turned: () => boolean,
     choose(key), turn(),
   })
   The first option is the one that filters nothing. */
const EXTENDED_DROPDOWN_ICONS = Object.freeze({
  calendar: '<path d="M2.5 4h11v9.5h-11zM2.5 7h11M5.5 2.3V5M10.5 2.3V5"/>',
  person: '<circle cx="8" cy="5.3" r="2.6"/><path d="M3 13.5c.6-3 2.5-4.3 5-4.3s4.4 1.3 5 4.3"/>',
  disc: '<circle cx="8" cy="8" r="5.7"/><circle cx="8" cy="8" r="1.5"/><path d="M8 4.5A3.5 3.5 0 0 1 11.5 8"/>',
  plays: '<path d="M3 13V9M8 13V3M13 13V6"/>',
  clock: '<circle cx="8" cy="8" r="5.5"/><path d="M8 4.8V8l2.3 1.5"/>',
  hourglass: '<path d="M4 2.5h8M4 13.5h8M5 2.5c0 3 6 3.5 6 5.5s-6 2.5-6 5.5M11 2.5c0 3-6 3.5-6 5.5s6 2.5 6 5.5"/>',
  star: '<path d="m8 2.2 1.75 3.65 4 .55-2.9 2.8.7 4L8 11.3l-3.55 1.9.7-4L2.25 6.4l4-.55z"/>',
  paper: '<path d="M2.5 3h9v10h-9zM11.5 6h2v5.5a1.5 1.5 0 0 1-3 0M4.7 5.7h4.6M4.7 8h4.6M4.7 10.3h2.6"/>',
  shop: '<path d="M3.2 5.5h9.6l.7 8h-11zM5.7 7.3V4.6a2.3 2.3 0 0 1 4.6 0v2.7"/>',
  parcel: '<path d="m8 2.2 5.5 2.7v6.2L8 13.8l-5.5-2.7V4.9zM2.5 4.9 8 7.6l5.5-2.7M8 7.6v6.2M5.2 3.6l5.5 2.7"/>',
});
const extendedDropdowns = new Map();
let extendedDropdownsBound = false;

function defineExtendedDropdown(name, definition) {
  extendedDropdowns.set(name, definition);
}
function extendedDropdownChoice(name) {
  const { options, value } = extendedDropdowns.get(name);
  const listed = options();
  return listed.find(option => option.key === value()) || listed[0];
}
function extendedDropdownName(name) {
  const { label, turned } = extendedDropdowns.get(name);
  const option = extendedDropdownChoice(name);
  return `${label}: ${option.label}${option.turns ? `, ${option.turns[turned() ? 1 : 0]}` : ''}`;
}
function buildExtendedDropdownIconHtml(icon) {
  return `<svg class="extended-dropdown__icon" viewBox="0 0 16 16" aria-hidden="true" focusable="false">${EXTENDED_DROPDOWN_ICONS[icon]}</svg>`;
}
function buildExtendedDropdownTurnHtml(name) {
  const option = extendedDropdownChoice(name);
  const turned = extendedDropdowns.get(name).turned?.() === true;
  const other = option.turns ? `Turn round: ${option.turns[turned ? 0 : 1]}` : '';
  return `<button class="extended-dropdown__turn${turned ? ' is-turned' : ''}" type="button" data-extended-dropdown-turn="${escapeHtml(name)}" aria-label="${escapeHtml(other)}" title="${escapeHtml(other)}"><svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M8 3v10M4.5 9.5 8 13l3.5-3.5"/></svg></button>`;
}
function buildExtendedDropdownPartsHtml(name) {
  const { icon, options } = extendedDropdowns.get(name);
  const option = extendedDropdownChoice(name);
  const named = escapeHtml(extendedDropdownName(name));
  return `<button class="extended-dropdown__trigger" type="button" data-extended-dropdown-open="${escapeHtml(name)}" aria-haspopup="menu" aria-expanded="false" aria-label="${named}" title="${named}">${buildExtendedDropdownIconHtml(option.icon || icon)}<span class="extended-dropdown__words">${escapeHtml(option.label)}</span><svg class="extended-dropdown__chevron" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="m4.5 6.3 3.5 3.5 3.5-3.5"/></svg></button>${options().some(({ turns }) => turns) ? buildExtendedDropdownTurnHtml(name) : ''}`;
}
function buildExtendedDropdownHtml(name) {
  if (!extendedDropdownsBound) {
    extendedDropdownsBound = true;
    window.addEventListener('click', handleExtendedDropdownClick, true);
  }
  return `<span class="extended-dropdown${extendedDropdownClasses(name)}" data-extended-dropdown="${escapeHtml(name)}">${buildExtendedDropdownPartsHtml(name)}</span>`;
}
function extendedDropdownClasses(name) {
  const { options, orders } = extendedDropdowns.get(name);
  const option = extendedDropdownChoice(name);
  return `${option.turns ? ' can-turn' : ''}${!orders && option.key !== options()[0].key ? ' is-set' : ''}`;
}

function buildExtendedDropdownRowHtml(name, option, selected) {
  return `<div class="extended-dropdown-row${selected ? ' is-selected' : ''}" role="none"><button class="extended-dropdown-row__choice" type="button" role="menuitemradio" aria-checked="${selected}" data-extended-dropdown-choice="${escapeHtml(option.key)}">${option.icon ? buildExtendedDropdownIconHtml(option.icon) : ''}<span>${escapeHtml(option.label)}</span></button>${selected && option.turns ? buildExtendedDropdownTurnHtml(name) : ''}</div>`;
}
function fillExtendedDropdownMenu(menu, name) {
  const chosen = extendedDropdownChoice(name);
  menu.innerHTML = extendedDropdowns.get(name).options().map(option => buildExtendedDropdownRowHtml(name, option, option.key === chosen.key)).join('');
}
// One list for all of them, as only one is ever open.
function openExtendedDropdown(trigger, name) {
  let menu = document.getElementById('extended-dropdown-menu');
  if (!menu) {
    menu = document.createElement('div');
    menu.id = 'extended-dropdown-menu';
    menu.className = 'gallery-anchored-menu extended-dropdown-menu';
    menu.hidden = true;
    menu.dataset.triggerAnchorContext = 'content';
    menu.setAttribute('role', 'menu');
    document.body.append(menu);
  }
  const open = openExtendedDropdownName();
  if (open !== name) {
    // The list of another one closes before this one's rows are written into it.
    if (open) closeGalleryMainSurface(false, { immediate: true });
    menu.setAttribute('aria-label', extendedDropdowns.get(name).label);
    menu.style.minWidth = `${Math.round(trigger.getBoundingClientRect().width)}px`;
    fillExtendedDropdownMenu(menu, name);
  }
  trigger.setAttribute('aria-controls', menu.id);
  openGalleryMainSurface(`extended-dropdown:${name}`, trigger, menu);
}
function openExtendedDropdownName() {
  const key = typeof galleryMainSurfaceController === 'undefined' ? '' : String(galleryMainSurfaceController?.current?.()?.key || '');
  return key.startsWith('extended-dropdown:') ? key.slice('extended-dropdown:'.length) : '';
}
function closeExtendedDropdown() {
  if (openExtendedDropdownName()) closeGalleryMainSurface(false);
}
// The bar and an open list show the choice in place: neither is drawn anew, so the list stays at its trigger.
function refreshExtendedDropdown(name) {
  const { icon } = extendedDropdowns.get(name);
  const option = extendedDropdownChoice(name);
  const named = extendedDropdownName(name);
  document.querySelectorAll(`[data-extended-dropdown="${name}"]`).forEach((dropdown) => {
    const trigger = dropdown.querySelector('.extended-dropdown__trigger');
    trigger.title = named;
    trigger.setAttribute('aria-label', named);
    trigger.querySelector('.extended-dropdown__icon').outerHTML = buildExtendedDropdownIconHtml(option.icon || icon);
    trigger.querySelector('.extended-dropdown__words').textContent = option.label;
    dropdown.className = `extended-dropdown${extendedDropdownClasses(name)}${dropdown.classList.contains('is-compact') ? ' is-compact' : ''}`;
    markExtendedDropdownTurn(dropdown.querySelector('.extended-dropdown__turn'), name);
  });
  const menu = document.getElementById('extended-dropdown-menu');
  if (openExtendedDropdownName() !== name || !menu) return;
  menu.querySelectorAll('.extended-dropdown-row').forEach((row) => {
    const choice = row.querySelector('[data-extended-dropdown-choice]');
    const selected = choice.dataset.extendedDropdownChoice === option.key;
    row.classList.toggle('is-selected', selected);
    choice.setAttribute('aria-checked', String(selected));
    const turn = row.querySelector('.extended-dropdown__turn');
    if (!selected || !option.turns) turn?.remove();
    else if (turn) markExtendedDropdownTurn(turn, name);
    else choice.insertAdjacentHTML('afterend', buildExtendedDropdownTurnHtml(name));
  });
  const trigger = document.querySelector(`[data-extended-dropdown-open="${name}"][aria-expanded="true"]`);
  if (trigger) positionGalleryAnchoredSurface(menu, trigger);
}
function markExtendedDropdownTurn(turn, name) {
  if (!turn) return;
  const { turns } = extendedDropdownChoice(name);
  const turned = extendedDropdowns.get(name).turned?.() === true;
  turn.classList.toggle('is-turned', turned);
  turn.title = turns ? `Turn round: ${turns[turned ? 0 : 1]}` : '';
  turn.setAttribute('aria-label', turn.title);
}
function handleExtendedDropdownClick(event) {
  const pressed = event.target.closest?.('[data-extended-dropdown-open], [data-extended-dropdown-turn], [data-extended-dropdown-choice]');
  if (!pressed) return;
  event.preventDefault();
  event.stopPropagation();
  const { extendedDropdownOpen, extendedDropdownTurn, extendedDropdownChoice: key } = pressed.dataset;
  if (extendedDropdownOpen) { openExtendedDropdown(pressed, extendedDropdownOpen); return; }
  const name = extendedDropdownTurn || openExtendedDropdownName();
  const dropdown = extendedDropdowns.get(name);
  if (!dropdown) return;
  if (extendedDropdownTurn) dropdown.turn();
  else {
    const option = dropdown.options().find(listed => listed.key === key);
    // An order that can be turned round leaves the list open for that second step.
    if (!option?.turns) closeGalleryMainSurface(true);
    if (!option || option.key === dropdown.value()) return;
    dropdown.choose(key);
  }
  refreshExtendedDropdown(name);
}
// The words go one dropdown at a time until the bar fits: first an order's, then the last filter's.
function fitExtendedDropdowns(dropdowns, fits) {
  dropdowns.forEach(dropdown => dropdown.classList.remove('is-compact'));
  const isOrder = dropdown => extendedDropdowns.get(dropdown.dataset.extendedDropdown)?.orders === true;
  for (const dropdown of [...dropdowns.filter(isOrder), ...dropdowns.filter(item => !isOrder(item)).reverse()]) {
    if (fits()) return true;
    dropdown.classList.add('is-compact');
  }
  return fits();
}
